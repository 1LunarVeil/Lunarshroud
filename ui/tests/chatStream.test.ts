import { describe, expect, it } from 'vitest';
import {
  accumulateToolCalls,
  buildChatStats,
  contextUsage,
  createSseParser,
  extractChunk,
  parseToolArguments,
  planReasoningUpdate,
  reasoningPanelOpen,
} from '@/lib/ported/chatStream';
import { decodeContextNotes, decodeKnowledgeNotes, decodeSources } from '@/features/chat/streamHeaders';
import { knowledgeRequestFields } from '@/features/chat/knowledgeSelection';

/**
 * These cases are ported from the 1.0 `chat.test.mjs` suite, which was written
 * against real llama.cpp output. Their value is that they encode **measured**
 * framing behaviour; if a refactor "simplifies" the parser, they fail.
 */

describe('createSseParser', () => {
  it('emits only complete events when a chunk splits mid-frame', () => {
    const parser = createSseParser();
    expect(parser.push('data: {"a":1}')).toEqual([]);
    expect(parser.push('\n\ndata: {"b":2}\n\n')).toEqual([{ data: { a: 1 } }, { data: { b: 2 } }]);
  });

  it('normalizes CRLF and lone CR to LF', () => {
    const parser = createSseParser();
    expect(parser.push('data: {"a":1}\r\n\r\n')).toEqual([{ data: { a: 1 } }]);
  });

  it('ignores keep-alive comments', () => {
    const parser = createSseParser();
    expect(parser.push(': keep-alive\n\n')).toEqual([]);
  });

  it('recognizes the [DONE] sentinel', () => {
    const parser = createSseParser();
    expect(parser.push('data: [DONE]\n\n')).toEqual([{ done: true }]);
  });

  it('joins multiple data lines in one event', () => {
    const parser = createSseParser();
    expect(parser.push('data: {"a":\ndata: 1}\n\n')).toEqual([{ data: { a: 1 } }]);
  });

  it('returns raw text when the payload is not JSON', () => {
    const parser = createSseParser();
    expect(parser.push('data: not-json\n\n')).toEqual([{ raw: 'not-json' }]);
  });

  it('flush drains a trailing event that never got its blank line', () => {
    const parser = createSseParser();
    parser.push('data: {"a":1}');
    expect(parser.flush()).toEqual([{ data: { a: 1 } }]);
    // A second flush must not repeat it.
    expect(parser.flush()).toEqual([]);
  });
});

describe('extractChunk', () => {
  it('reads content, reasoning_content and reasoning', () => {
    expect(
      extractChunk({ choices: [{ delta: { content: 'hi', reasoning_content: 'think' } }] }),
    ).toMatchObject({ content: 'hi', reasoning: 'think' });

    expect(extractChunk({ choices: [{ delta: { reasoning: 'r' } }] })).toMatchObject({
      reasoning: 'r',
    });
  });

  it('surfaces finish_reason, usage and timings', () => {
    const chunk = extractChunk({
      choices: [{ delta: {}, finish_reason: 'length' }],
      usage: { prompt_tokens: 3, completion_tokens: 4, total_tokens: 7 },
      timings: { predicted_n: 4, predicted_per_second: 12.5 },
    });
    expect(chunk).toMatchObject({
      finishReason: 'length',
      usage: { total_tokens: 7 },
      timings: { predicted_per_second: 12.5 },
    });
  });

  it('extracts an error message from either shape', () => {
    expect(extractChunk({ error: { message: 'boom' } })?.error).toBe('boom');
    expect(extractChunk({ error: 'plain' })?.error).toBe('plain');
  });

  it('returns null for non-objects', () => {
    expect(extractChunk(null)).toBeNull();
    expect(extractChunk('text')).toBeNull();
  });
});

describe('accumulateToolCalls', () => {
  it('merges argument fragments by index instead of overwriting', () => {
    // Measured on b11698: arguments arrive as `{"` then `\"pattern\":\"` ...
    const calls = accumulateToolCalls([], [
      { index: 0, id: 'call-1', type: 'function', function: { name: 'grep', arguments: '{"' } },
    ]);
    accumulateToolCalls(calls, [{ index: 0, function: { arguments: 'pattern":"x"}' } }]);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.id).toBe('call-1');
    expect(calls[0]?.function.name).toBe('grep');
    expect(calls[0]?.function.arguments).toBe('{"pattern":"x"}');
  });

  it('keeps id and name when later fragments omit them', () => {
    const calls = accumulateToolCalls([], [
      { index: 0, id: 'a', function: { name: 'read_file', arguments: '' } },
      { index: 0, function: { arguments: '{}' } },
    ]);
    expect(calls[0]?.id).toBe('a');
    expect(calls[0]?.function.name).toBe('read_file');
  });

  it('allocates sparse indices without dropping earlier calls', () => {
    const calls = accumulateToolCalls([], [
      { index: 1, id: 'b', function: { name: 'grep', arguments: '{}' } },
    ]);
    expect(calls).toHaveLength(2);
    expect(calls[0]?.id).toBe('');
    expect(calls[1]?.id).toBe('b');
  });
});

describe('parseToolArguments', () => {
  it('returns an object for valid JSON', () => {
    expect(parseToolArguments('{"path":"a.txt"}')).toEqual({ path: 'a.txt' });
  });

  it('returns {} for empty input', () => {
    expect(parseToolArguments('')).toEqual({});
    expect(parseToolArguments(null)).toEqual({});
  });

  it('returns null for incomplete JSON instead of throwing', () => {
    // Mid-stream this necessarily fails; the caller must not crash.
    expect(parseToolArguments('{"path":')).toBeNull();
  });
});

describe('contextUsage', () => {
  it('prefers total_tokens from the latest assistant message', () => {
    const usage = contextUsage(
      [
        { role: 'user' },
        { role: 'assistant', stats: { total_tokens: 500 } },
        { role: 'user' },
        { role: 'assistant', stats: { total_tokens: 900 } },
      ],
      1000,
    );
    expect(usage).toEqual({ used: 900, total: 1000, ratio: 0.9, nearLimit: true });
  });

  it('falls back to prompt+completion counters', () => {
    const usage = contextUsage([{ role: 'assistant', stats: { prompt_n: 100, predicted_n: 50 } }], 1000);
    expect(usage.used).toBe(150);
  });

  it('reports used: null rather than inventing a character-based estimate', () => {
    expect(contextUsage([{ role: 'assistant', stats: {} }], 1000).used).toBeNull();
  });

  it('ignores a non-positive context size', () => {
    expect(contextUsage([{ role: 'assistant', stats: { total_tokens: 5 } }], 0).ratio).toBe(0);
  });
});

describe('buildChatStats', () => {
  it('keeps usage and timings, and never stores reasoning text', () => {
    const stats = buildChatStats({
      usage: { prompt_tokens: 10, completion_tokens: 20, total_tokens: 30 },
      timings: { predicted_n: 20, predicted_per_second: 8, prompt_n: 10 },
      elapsedMs: 1234.6,
      content: 'hello',
      reasoningChars: 42,
    });
    expect(stats).toMatchObject({
      elapsed_ms: 1235,
      chars: 5,
      reasoning_chars: 42,
      prompt_tokens: 10,
      completion_tokens: 20,
      total_tokens: 30,
      predicted_n: 20,
      predicted_per_second: 8,
      prompt_n: 10,
    });
    // Only the *length* is recorded — no `reasoning` text key. `stats_json` has a
    // 16 KiB budget, so prose here would be silently truncated at write time.
    expect(stats).not.toHaveProperty('reasoning');
    expect(stats).not.toHaveProperty('reasoning_text');
  });
});

describe('reasoningPanelOpen', () => {
  const base = { hasReasoning: true };

  it('auto opens while streaming and closes when finished', () => {
    expect(reasoningPanelOpen({ ...base, streaming: true })).toBe(true);
    expect(reasoningPanelOpen({ ...base, streaming: false })).toBe(false);
  });

  it('a manual toggle beats the automatic policy', () => {
    // The rule that matters: without it, the panel snaps shut on the message the
    // user just opened, which reads as a broken control.
    expect(reasoningPanelOpen({ ...base, streaming: true, touched: true, chosen: false })).toBe(false);
    expect(reasoningPanelOpen({ ...base, streaming: false, touched: true, chosen: true })).toBe(true);
  });

  it('expand/collapse preferences apply until touched', () => {
    expect(reasoningPanelOpen({ ...base, mode: 'expand', streaming: false })).toBe(true);
    expect(reasoningPanelOpen({ ...base, mode: 'collapse', streaming: true })).toBe(false);
  });

  it('an unknown mode degrades to auto', () => {
    expect(reasoningPanelOpen({ ...base, mode: 'bogus', streaming: true })).toBe(true);
  });

  it('is closed when there is nothing to show', () => {
    expect(reasoningPanelOpen({ hasReasoning: false, streaming: true })).toBe(false);
  });
});

describe('planReasoningUpdate', () => {
  it('creates on the first frame that has text', () => {
    expect(planReasoningUpdate({ hasPanel: false, shouldOpen: true, textLength: 5 })).toEqual({
      action: 'create',
      open: true,
    });
  });

  it('skips when the length is unchanged', () => {
    expect(
      planReasoningUpdate({ hasPanel: true, shouldOpen: true, textLength: 5, renderedLength: '5' }),
    ).toEqual({ action: 'none', open: true });
  });

  it('updates when new text arrived', () => {
    expect(
      planReasoningUpdate({ hasPanel: true, shouldOpen: true, textLength: 9, renderedLength: 5 }),
    ).toEqual({ action: 'update', open: true });
  });

  it('does nothing without text', () => {
    expect(planReasoningUpdate({ textLength: 0 })).toEqual({ action: 'none', open: false });
  });
});

/**
 * Multi-knowledge-base contract on the wire and in the header decoders.
 *
 * The request side is tested through `knowledgeRequestFields` — the same function
 * `useChatStream` merges into the body — because the interesting property is
 * **omission**, not emptiness: an empty binding must add no key at all (the
 * `enabled_tools` discipline), or every non-knowledge conversation starts sending
 * `knowledge_base_ids: []` and the diff between "untouched" and "cleared" is lost.
 */
describe('knowledge binding on the request', () => {
  it('carries knowledge_base_ids when bases are bound, and never the legacy scalar', () => {
    const fields = knowledgeRequestFields(['kb_a', 'kb_b'], 'contract term?', 'en-US');
    expect(fields.knowledge_base_ids).toEqual(['kb_a', 'kb_b']);
    expect(fields).not.toHaveProperty('knowledge_base_id');
    expect(fields.knowledge_query).toBe('contract term?');
    expect(fields.locale).toBe('en-US');
  });

  it('omits every knowledge key when the binding is empty', () => {
    const fields = knowledgeRequestFields([], 'contract term?', 'en-US');
    expect(Object.keys(fields)).toEqual([]);
  });

  it('normalises (dedupes, validates, caps) before sending', () => {
    const fields = knowledgeRequestFields(
      ['kb_b', 'kb_a', 'kb_b', 'not valid'],
      'q',
      'zh-CN',
    );
    expect(fields.knowledge_base_ids).toEqual(['kb_b', 'kb_a']);
  });
});

/** base64url of a UTF-8 JSON payload, the way the backend encodes both headers. */
function encodeHeader(payload: unknown): string {
  const bytes = new TextEncoder().encode(JSON.stringify(payload));
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

describe('decodeSources', () => {
  it('keeps base attribution when the backend sent it', () => {
    const header = encodeHeader([
      {
        index: 1,
        title: '民法典.pdf',
        snippet: '第五百条',
        page: 12,
        base_id: 'kb_law',
        base_name: '法律法规',
        ocr: false,
      },
      { index: 2, title: '合同模板.docx', snippet: '第一条', base_id: 'kb_tpl', base_name: '模板库' },
    ]);
    const citations = decodeSources(header);
    expect(citations).toHaveLength(2);
    expect(citations[0]).toMatchObject({
      index: 1,
      title: '民法典.pdf',
      page: 12,
      base_id: 'kb_law',
      base_name: '法律法规',
    });
    expect(citations[1]?.base_name).toBe('模板库');
  });

  it('leaves a legacy entry without attribution byte-identical in shape', () => {
    const header = encodeHeader([{ index: 1, title: 'old.pdf', snippet: 'text' }]);
    const [citation] = decodeSources(header);
    expect(citation).not.toHaveProperty('base_id');
    expect(citation).not.toHaveProperty('base_name');
    expect(citation).toMatchObject({ index: 1, title: 'old.pdf', page: null, heading: null });
  });

  it('ignores an empty-string attribution instead of emitting an empty badge', () => {
    const header = encodeHeader([{ index: 1, title: 't', snippet: 's', base_id: '', base_name: '' }]);
    const [citation] = decodeSources(header);
    expect(citation).not.toHaveProperty('base_name');
  });

  it('returns [] for a malformed header rather than throwing', () => {
    expect(decodeSources('!!!not-base64!!!')).toEqual([]);
    expect(decodeSources(encodeHeader({ not: 'an array' }))).toEqual([]);
  });
});

describe('decodeKnowledgeNotes', () => {
  it('maps the header to the coerced warning list', () => {
    const header = encodeHeader({
      notes: [
        'knowledge base has no indexed content: kb_empty',
        'knowledge retrieval failed for kb_broken: connection refused',
      ],
    });
    expect(decodeKnowledgeNotes(header)).toEqual([
      'knowledge base has no indexed content: kb_empty',
      'knowledge retrieval failed for kb_broken: connection refused',
    ]);
  });

  it('an absent header means nothing to render', () => {
    expect(decodeKnowledgeNotes(null)).toEqual([]);
    expect(decodeKnowledgeNotes('')).toEqual([]);
  });

  it('drops non-strings, blanks and absurd counts instead of trusting the header', () => {
    const header = encodeHeader({
      notes: [42, { text: 'x' }, '   ', 'ok', ...Array.from({ length: 30 }, (_, i) => `n${i}`)],
    });
    const notes = decodeKnowledgeNotes(header);
    expect(notes[0]).toBe('ok');
    expect(notes).toHaveLength(16);
    expect(notes.every((note) => typeof note === 'string')).toBe(true);
  });

  it('truncates a single oversized note to the backend budget', () => {
    const header = encodeHeader({ notes: ['a'.repeat(900)] });
    expect(decodeKnowledgeNotes(header)[0]).toHaveLength(300);
  });

  it('returns [] when the payload has no notes array', () => {
    expect(decodeKnowledgeNotes(encodeHeader({ notes: 'one' }))).toEqual([]);
    expect(decodeKnowledgeNotes('garbage')).toEqual([]);
  });
});

describe('decodeContextNotes', () => {
  it('reads the reason history was trimmed', () => {
    const header = encodeHeader({ notes: ['no-compression-model'] });
    expect(decodeContextNotes(header)).toEqual(['no-compression-model']);
  });

  it('an absent header is the normal case', () => {
    expect(decodeContextNotes(null)).toEqual([]);
    expect(decodeContextNotes('')).toEqual([]);
    expect(decodeContextNotes('garbage')).toEqual([]);
  });
});
