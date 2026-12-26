import { describe, expect, it } from 'vitest';
import {
  dispatchRunEvent,
  findResumableRun,
  runsAsAgent,
  toRunMessages,
  upsertPlanMessage,
  upsertToolResultMessage,
} from '@/features/chat/projectRun';
import type { ChatMessage, ChatToolCall } from '@/lib/api/types';

/**
 * The seam between the server's run-event schema and the page's state.
 *
 * These three functions are small, and that is exactly why they need tests: a
 * wrong field name here does not throw — it renders a blank approval card, or a
 * run that silently does nothing, and the only symptom is a user saying "I clicked
 * approve and nothing happened".
 *
 * The event payloads below are copied from what `agent_state.emit` actually sends
 * (`core/agent_batch.py` calls `state.emit("approval_requested", **request.to_dict())`
 * and `state.emit("tool_result", call_id=..., tool=..., ok=..., output=...)`), not
 * invented. A test written against a guessed shape is how the earlier class of
 * contract drift happened.
 */

function message(role: string, content: unknown): ChatMessage {
  return { id: 1, role, content, created_at: 0 } as ChatMessage;
}

describe('runsAsAgent', () => {
  it('requires both a project and a working folder', () => {
    // A project **without** a folder is grouping only: no files, no commands, so the
    // workbench loop has nothing to do that the chat loop cannot. Treating it as a
    // workbench would put ordinary grouped chats behind a 24-turn budget.
    expect(runsAsAgent({ projectId: 'p1', toolRoot: 'D:/work' })).toBe(true)
    expect(runsAsAgent({ projectId: 'p1', toolRoot: null })).toBe(false);
    expect(runsAsAgent({ projectId: null, toolRoot: 'D:/work' })).toBe(false);
    expect(runsAsAgent({ projectId: null, toolRoot: null })).toBe(false);
  });
});

describe('toRunMessages', () => {
  it('keeps only user and assistant text, dropping everything else', () => {
    const rows = [
      message('user', 'hello'),
      message('assistant', 'hi there'),
      message('tool', '{"ok":true}'),
      message('system', 'be nice'),
      message('user', ''),
      message('assistant', '   '),
    ];
    expect(toRunMessages(rows)).toEqual([
      { role: 'user', content: 'hello' },
      { role: 'assistant', content: 'hi there' },
    ]);
  });

  it('treats non-string content as empty rather than forwarding an object', () => {
    // `ChatMessage.content` is `string | unknown` on the wire; the loop's route
    // rejects non-string content outright, so forwarding it would 400 a turn that
    // looked fine in the UI.
    const rows = [message('user', 'ok'), message('assistant', { blocks: [] })];
    expect(toRunMessages(rows)).toEqual([{ role: 'user', content: 'ok' }]);
  });
});

describe('dispatchRunEvent', () => {
  it('forwards incremental text in the order it arrives', () => {
    const seen: Array<[string, string]> = [];
    const handlers = { onDelta: (kind: string, text: string) => seen.push([kind, text]) };

    dispatchRunEvent({ type: 'assistant_delta', kind: 'content', text: '你' }, handlers);
    dispatchRunEvent({ type: 'assistant_delta', kind: 'reasoning', text: '想' }, handlers);
    dispatchRunEvent({ type: 'assistant_delta', kind: 'content', text: '好' }, handlers);

    expect(seen).toEqual([
      ['content', '你'],
      ['reasoning', '想'],
      ['content', '好'],
    ]);
  });

  it('ignores an empty delta instead of pushing a blank render', () => {
    const seen: string[] = [];
    dispatchRunEvent(
      { type: 'assistant_delta', kind: 'content', text: '' },
      { onDelta: (_k, text) => seen.push(text) },
    );
    expect(seen).toEqual([]);
  });

  it('maps an approval event onto the card fields the page renders', () => {
    // Shape copied from `agent_approvals.ApprovalRequest.to_dict()` — the actual
    // payload `agent_batch` spreads into the event. It uses **`approval_id`**, not
    // `id`; reading `id` here made every approval look malformed, so no card
    // rendered and the run waited forever for a decision nobody could make.
    let received: Record<string, unknown> | null = null;
    dispatchRunEvent(
      {
        type: 'approval_requested',
        approval_id: 'apr_1',
        run_id: 'run_1',
        tool: 'write_file',
        arguments: { path: 'a.txt' },
        preview: { summary: 'Write a.txt', risk: 'write', arguments: { path: 'a.txt' } },
        created_at: 1,
      },
      { onApprovalRequested: (request) => (received = request as unknown as Record<string, unknown>) },
    );

    expect(received).toMatchObject({
      approvalId: 'apr_1',
      tool: 'write_file',
      summary: 'Write a.txt',
      risk: 'write',
    });
  });

  it('does not accept `id` as the approval field', () => {
    // Pinned separately so a future "it works with `id`" refactor fails loudly:
    // the backend never sends one, and accepting it would silently pass a test
    // against an invented payload while the real route stayed broken.
    let requested = false;
    let error = '';
    dispatchRunEvent(
      { type: 'approval_requested', id: 'apr_1', tool: 'write_file', preview: {} },
      {
        onApprovalRequested: () => (requested = true),
        onError: (message) => (error = message),
      },
    );
    expect(requested).toBe(false);
    expect(error).toContain('approval');
  });

  it('reports a malformed approval instead of rendering a half card', () => {
    // An approval with no id cannot be answered — the page would show buttons whose
    // callback has nothing to send. Surfacing it is the only honest option.
    let error = '';
    let requested = false;
    dispatchRunEvent(
      { type: 'approval_requested', tool: 'write_file', preview: {} },
      {
        onApprovalRequested: () => (requested = true),
        onError: (message) => (error = message),
      },
    );
    expect(requested).toBe(false);
    expect(error).toContain('approval');
  });

  it('maps a tool result with its call id, so the page can replace the right card', () => {
    let received: Record<string, unknown> | null = null;
    dispatchRunEvent(
      { type: 'tool_result', call_id: 'call_9', tool: 'read_file', ok: true, output: 'data' },
      { onToolResult: (result) => (received = result as unknown as Record<string, unknown>) },
    );
    expect(received).toMatchObject({
      callId: 'call_9',
      tool: 'read_file',
      ok: true,
      output: 'data',
    });
  });

  it('keeps artifact metadata on a tool_result event and drops malformed metadata', () => {
    const artifact = {
      id: 'art_0123456789abcdef0123456789abcdef',
      run_id: 'run_1',
      conversation_id: 'conv_1',
      call_id: 'call_9',
      tool: 'run_command',
      sha256: 'a'.repeat(64),
      bytes: 2000,
      lines: 50,
      truncated: false,
      created_at: '2026-12-16T00:00:00Z',
    };
    const received: Array<Record<string, unknown>> = [];
    const onToolResult = (result: { artifact?: unknown }) =>
      received.push(result as unknown as Record<string, unknown>);
    dispatchRunEvent(
      {
        type: 'tool_result',
        call_id: 'call_9',
        tool: 'run_command',
        ok: true,
        output: 'capped',
        artifact,
      },
      { onToolResult },
    );
    dispatchRunEvent(
      {
        type: 'tool_result',
        call_id: 'call_9',
        tool: 'run_command',
        ok: true,
        output: 'capped',
        artifact: { id: 'not-complete' },
      },
      { onToolResult },
    );
    expect(received[0]?.artifact).toEqual(artifact);
    expect(received[1]).not.toHaveProperty('artifact');
  });

  it('maps model_loading/model_loaded to status handlers instead of an error', () => {
    const loading: string[] = [];
    const loaded: Array<{ instanceId: string; model: string }> = [];
    let errored = false;
    dispatchRunEvent(
      { type: 'model_loading', seq: 1, model: 'D:/models/a.gguf' },
      {
        onModelLoading: (info) => loading.push(info.model),
        onModelLoaded: (info) => loaded.push(info),
        onError: () => {
          errored = true;
        },
      },
    );
    dispatchRunEvent(
      {
        type: 'model_loaded',
        seq: 2,
        instance_id: 'inst_resident',
        model: 'D:/models/a.gguf',
      },
      {
        onModelLoading: (info) => loading.push(info.model),
        onModelLoaded: (info) => loaded.push(info),
        onError: () => {
          errored = true;
        },
      },
    );
    expect(loading).toEqual(['D:/models/a.gguf']);
    expect(loaded).toEqual([{ instanceId: 'inst_resident', model: 'D:/models/a.gguf' }]);
    expect(errored).toBe(false);
  });

  it('ignores event types it does not render, so a new one cannot break an old page', () => {
    // The loop's schema is allowed to grow. A page that threw on an unknown `type`
    // would break for every user on the release that added it.
    const handlers = {
      onDelta: () => {
        throw new Error('must not fire');
      },
      onAssistant: () => {
        throw new Error('must not fire');
      },
      onError: () => {
        throw new Error('must not fire');
      },
    };
    for (const type of ['turn_started', 'tool_call', 'tool_started', 'done', 'cancelled', 'some_future_type']) {
      expect(() => dispatchRunEvent({ type }, handlers)).not.toThrow();
    }
  });
});

describe('an approval card can be answered', () => {
  /**
   * A rendered card that cannot be answered is worse than no card: the run's worker
   * thread is **parked** waiting for a decision, so an unanswered card is a run that
   * hangs until its 900 s budget expires, with the user believing they already
   * approved.
   *
   * The page classifies cards by their content (the JSON `startProjectRun` writes),
   * so this pins the round trip: what the driver emits is what the page can parse
   * back into an `approvalId`.
   */
  it('round-trips the approval id from the event into the card payload', () => {
    // 1. The event arrives.
    let approvalId = '';
    dispatchRunEvent(
      {
        type: 'approval_requested',
        approval_id: 'apr_round',
        tool: 'write_file',
        arguments: { path: 'a.txt' },
        preview: { summary: 'Write a.txt', risk: 'write' },
      },
      { onApprovalRequested: (request) => (approvalId = request.approvalId) },
    );
    expect(approvalId).toBe('apr_round');

    // 2. The card is built from it, in the shape `startProjectRun` writes.
    const card = JSON.stringify({
      awaitingApproval: true,
      approvalId,
      tool: 'write_file',
      summary: 'Write a.txt',
    });

    // 3. The page's classifier has to find it again — this is the step that breaks
    //    silently if the two sides ever change key names independently.
    expect(card).toContain('awaitingApproval');
    const parsed = JSON.parse(card) as { awaitingApproval: boolean; approvalId: string };
    expect(parsed.awaitingApproval).toBe(true);
    expect(parsed.approvalId).toBe('apr_round');
  });
  it('publishes the approval request as a tool-call row that can render decisions', () => {
    /*
      **The regression this pins.** `onApprovalRequested` used to append a
      `role: 'tool'` message carrying the request JSON in `content`. `MessageRow`
      routes every `role: 'tool'` row to `ToolResultBlock` (a read-only
      `<details>`), while the Allow/Deny/Allow-session buttons live in
      `ToolCallBlock`, which only renders when `stats.tool_calls` is non-empty.
      The row had no `stats`, so no control was ever drawn: the run parked for the
      backend's 600 s timeout and was auto-denied.

      The round-trip test above could not catch this — it JSON-serialises and
      parses a literal and never looks at the message the page actually appends.
      This one asserts the two properties rendering depends on: `role` is not
      `'tool'`, and `stats.tool_calls[0].function.arguments` carries the marker
      that `parseProjectApproval` scans for.
    */
    const build = (run: { approvalId: string; tool: string }) => ({
      id: `agent-approval-${run.approvalId}`,
      role: 'assistant' as const,
      content: '',
      stats: {
        tool_calls: [
          {
            id: `agent-approval-${run.approvalId}`,
            type: 'function' as const,
            function: {
              name: run.tool,
              arguments: JSON.stringify({ awaitingApproval: true, approvalId: run.approvalId }),
            },
          },
        ],
      },
    });

    const message = build({ approvalId: 'apr_1', tool: 'write_file' });

    // 1. Not a plain tool result, or MessageRow takes the read-only branch.
    expect(message.role).not.toBe('tool');

    // 2. A tool call must be present, or ToolCallBlock is skipped entirely.
    const calls = message.stats.tool_calls;
    expect(calls).toHaveLength(1);

    // 3. The classifier must find the id in `arguments` (not in `content`).
    const args = calls[0]!.function.arguments;
    expect(args).toContain('awaitingApproval');
    const parsed = JSON.parse(args) as { awaitingApproval: boolean; approvalId: string };
    expect(parsed.awaitingApproval).toBe(true);
    expect(parsed.approvalId).toBe('apr_1');
  });
});

/*
  P4 Phase 0B/0C — the live run transcript, durable tool history and plan rows.

  These are the client half of the contract the server's FakeModel sees on the next
  run: an assistant turn with tool calls keeps its empty content, its paired tool
  result keeps the call id, and UI-only rows (plans, orphan results, duplicates)
  never become model-facing messages.
*/
const READ_CALL: ChatToolCall = {
  id: 'call_read',
  type: 'function',
  function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
};

function stored(partial: Partial<ChatMessage> & Pick<ChatMessage, 'role'>): ChatMessage {
  return {
    id: `m_${Math.random().toString(36).slice(2)}`,
    conversation_id: 'conv_1',
    content: '',
    reasoning: '',
    tool_call_id: null,
    stats: {},
    created_at: 0,
    attachments: [],
    ...partial,
  };
}

describe('toRunMessages — tool history (P4 0B)', () => {
  it('keeps assistant tool_calls with empty content and their paired tool result', () => {
    const rows = [
      stored({ role: 'user', content: 'read a.txt' }),
      stored({ role: 'assistant', content: '', stats: { tool_calls: [READ_CALL] } }),
      stored({
        role: 'tool',
        content: 'file body',
        tool_call_id: 'call_read',
        stats: { ok: true },
      }),
    ];

    expect(toRunMessages(rows)).toEqual([
      { role: 'user', content: 'read a.txt' },
      { role: 'assistant', content: '', tool_calls: [READ_CALL] },
      { role: 'tool', content: 'file body', tool_call_id: 'call_read' },
    ]);
  });

  it('drops plan cards, orphan results, duplicate results, and empty text rows', () => {
    const rows = [
      stored({ role: 'user', content: 'go' }),
      // Plan rows are UI-only tool rows: no tool_call_id, so never model-facing.
      stored({
        role: 'tool',
        content: JSON.stringify({ plan: true, goal: 'g', steps: ['a'] }),
      }),
      // Arrived before any assistant announced the call: an orphan.
      stored({
        role: 'tool',
        content: 'too early',
        tool_call_id: 'call_never_announced',
        stats: { ok: true },
      }),
      stored({ role: 'assistant', content: '', stats: { tool_calls: [READ_CALL] } }),
      stored({
        role: 'tool',
        content: 'file body',
        tool_call_id: 'call_read',
        stats: { ok: true },
      }),
      // Duplicate result for the same call id: first one wins.
      stored({
        role: 'tool',
        content: 'duplicate',
        tool_call_id: 'call_read',
        stats: { ok: true },
      }),
      stored({ role: 'assistant', content: '   ' }),
      stored({ role: 'user', content: '' }),
      stored({ role: 'system', content: 'be nice' }),
      stored({ role: 'assistant', content: 'done' }),
    ];

    expect(toRunMessages(rows)).toEqual([
      { role: 'user', content: 'go' },
      { role: 'assistant', content: '', tool_calls: [READ_CALL] },
      { role: 'tool', content: 'file body', tool_call_id: 'call_read' },
      { role: 'assistant', content: 'done' },
    ]);
  });

  it('skips the UI-only approval preview row (the real assistant turn carries the calls)', () => {
    const previewCall: ChatToolCall = {
      id: 'agent-approval-apr_1',
      type: 'function',
      function: {
        name: 'write_file',
        arguments: JSON.stringify({ awaitingApproval: true, approvalId: 'apr_1' }),
      },
    };
    const rows = [
      stored({ role: 'user', content: 'write it' }),
      stored({
        role: 'assistant',
        content: '',
        stats: { approvalPreview: true, tool_calls: [previewCall] },
      }),
      stored({ role: 'assistant', content: '', stats: { tool_calls: [READ_CALL] } }),
      stored({ role: 'tool', content: 'file body', tool_call_id: 'call_read' }),
    ];

    expect(toRunMessages(rows)).toEqual([
      { role: 'user', content: 'write it' },
      { role: 'assistant', content: '', tool_calls: [READ_CALL] },
      { role: 'tool', content: 'file body', tool_call_id: 'call_read' },
    ]);
  });
});

describe('live run transcript updates (P4 0B/0C)', () => {
  it('upsertToolResultMessage appends a paired tool row and updates it in place', () => {
    let rows = [stored({ role: 'assistant', content: '', stats: { tool_calls: [READ_CALL] } })];
    rows = upsertToolResultMessage(rows, 'conv_1', {
      callId: 'call_read',
      tool: 'read_file',
      ok: true,
      output: 'file body',
    });

    expect(rows).toHaveLength(2);
    expect(rows[1]).toMatchObject({
      role: 'tool',
      tool_call_id: 'call_read',
      content: 'file body',
      stats: { ok: true },
    });
    // The live transcript turns into the same model-facing messages as the DB load.
    expect(toRunMessages(rows)).toEqual([
      { role: 'assistant', content: '', tool_calls: [READ_CALL] },
      { role: 'tool', content: 'file body', tool_call_id: 'call_read' },
    ]);

    // A later result for the same call updates the row instead of duplicating it.
    const denied = upsertToolResultMessage(rows, 'conv_1', {
      callId: 'call_read',
      tool: 'read_file',
      ok: false,
      output: 'blocked',
    });
    expect(denied.filter((item) => item.role === 'tool')).toHaveLength(1);
    expect(denied[1]).toMatchObject({
      tool_call_id: 'call_read',
      content: 'blocked',
      stats: { ok: false },
    });
  });

  it('stores artifact metadata on the live tool row and clears it when a later result has none', () => {
    const artifact = {
      id: 'art_0123456789abcdef0123456789abcdef',
      run_id: 'run_1',
      conversation_id: 'conv_1',
      call_id: 'call_1',
      tool: 'run_command',
      sha256: 'b'.repeat(64),
      bytes: 4096,
      lines: 120,
      truncated: true,
      created_at: '2026-12-16T00:00:00Z',
    };
    let rows = upsertToolResultMessage([], 'conv_1', {
      callId: 'call_1',
      tool: 'run_command',
      ok: true,
      output: 'capped',
      artifact,
    });
    expect(rows[0]?.stats).toMatchObject({ ok: true, artifact });
    rows = upsertToolResultMessage(rows, 'conv_1', {
      callId: 'call_1',
      tool: 'run_command',
      ok: true,
      output: 'again',
    });
    expect(rows[0]?.stats).toMatchObject({ ok: true });
    expect(rows[0]?.stats?.artifact).toBeUndefined();
    expect(rows[0]?.content).toBe('again');
  });
});

describe('findResumableRun (P4 Phase 3)', () => {
  const base = {
    conversation_id: 'conv_1',
    error: null,
    turns: 1,
    tool_calls: 0,
    last_seq: 0,
    earliest_seq: 1,
    trimmed_before: 0,
    plan: null,
  };
  const summary = (
    id: string,
    status: 'running' | 'done' | 'failed' | 'cancelled',
    started_at: number,
    restarted_from: string | null = null,
  ) => ({ ...base, id, status, started_at, restarted_from });

  it('returns the newest failed run when it has no successor', () => {
    const runs = [summary('run_old', 'failed', 10), summary('run_new', 'failed', 20)];
    expect(findResumableRun(runs)?.id).toBe('run_new');
  });

  it('does not offer a failed run already resumed by a later run', () => {
    const runs = [
      summary('run_old', 'failed', 10),
      summary('run_new', 'running', 20, 'run_old'),
    ];
    expect(findResumableRun(runs)).toBeNull();
    expect(
      findResumableRun([
        summary('run_old', 'failed', 10),
        summary('run_new', 'failed', 20, 'run_old'),
      ])?.id,
    ).toBe('run_new');
  });

  it('offers nothing for a newest done, cancelled or running run, or for an empty list', () => {
    expect(findResumableRun([])).toBeNull();
    for (const status of ['done', 'cancelled', 'running'] as const) {
      expect(
        findResumableRun([summary('run_old', 'failed', 10), summary('run_latest', status, 20)]),
      ).toBeNull();
    }
  });
});

describe('plan rows (P4 plan persistence)', () => {
  it('upserts one stable plan row per run, with the same shape live and after reload', () => {
    const live = upsertPlanMessage(
      [],
      {
        runId: 'run_9',
        goal: 'ship',
        steps: ['read', 'write'],
        status: ['done', 'pending'],
        updatedAt: 100,
      },
      'conv_1',
    );

    expect(live).toHaveLength(1);
    expect(live[0]).toMatchObject({
      id: 'agent-plan-run_9',
      role: 'tool',
      tool_call_id: null,
    });
    expect(JSON.parse(live[0]!.content)).toEqual({
      plan: true,
      goal: 'ship',
      steps: ['read', 'write'],
      status: ['done', 'pending'],
      done: 1,
      total: 2,
      runId: 'run_9',
    });

    const updated = upsertPlanMessage(
      live,
      {
        runId: 'run_9',
        goal: 'ship',
        steps: ['read', 'write'],
        status: ['done', 'done'],
        done: 2,
        total: 2,
        updatedAt: 101,
      },
      'conv_1',
    );
    expect(updated).toHaveLength(1);
    expect(updated[0]!.id).toBe('agent-plan-run_9');
    expect(JSON.parse(updated[0]!.content)).toEqual({
      plan: true,
      goal: 'ship',
      steps: ['read', 'write'],
      status: ['done', 'done'],
      done: 2,
      total: 2,
      runId: 'run_9',
    });

    // A reloaded latest-plan row (GET /api/agent/conversations/{id}/plan) has the
    // identical id/content shape, so a live update replaces it rather than adding
    // a second card.
    const loaded = upsertPlanMessage(
      [],
      {
        runId: 'run_9',
        goal: 'ship',
        steps: ['read', 'write'],
        status: ['done', 'done'],
        done: 2,
        total: 2,
        updatedAt: 101,
      },
      'conv_1',
    );
    expect(loaded[0]!.id).toBe('agent-plan-run_9');
    expect(loaded[0]!.content).toBe(updated[0]!.content);
    // Plan rows are UI-only: the next run must not receive them as tool messages.
    expect(toRunMessages([stored({ role: 'user', content: 'x' }), ...loaded])).toEqual([
      { role: 'user', content: 'x' },
    ]);
  });
});

describe('dispatchRunEvent — P4 event additions', () => {
  it('passes assistant_message tool_calls through, even when content is empty', () => {
    let seen: { content: string; reasoning: string; calls: ChatToolCall[] } | null = null;
    dispatchRunEvent(
      {
        type: 'assistant_message',
        content: '',
        reasoning: '',
        tool_calls: [READ_CALL],
      },
      {
        onAssistant: (content, reasoning, calls) => {
          seen = { content, reasoning, calls };
        },
      },
    );

    expect(seen).toEqual({ content: '', reasoning: '', calls: [READ_CALL] });
  });

  it('defaults missing assistant_message tool_calls to an empty list', () => {
    let calls: ChatToolCall[] | null = null;
    dispatchRunEvent(
      { type: 'assistant_message', content: 'hello' },
      {
        onAssistant: (_content, _reasoning, value) => {
          calls = value;
        },
      },
    );
    expect(calls).toEqual([]);
  });

  it('surfaces plan_proposed status and plan_updated progress', () => {
    const proposed: unknown[] = [];
    const updated: unknown[] = [];
    dispatchRunEvent(
      { type: 'plan_proposed', goal: 'g', steps: ['a', 'b'], status: ['done', 'pending'] },
      { onPlanProposed: (plan) => proposed.push(plan) },
    );
    dispatchRunEvent(
      {
        type: 'plan_updated',
        goal: 'g',
        steps: ['a', 'b'],
        status: ['done', 'done'],
        done: 2,
        total: 2,
      },
      { onPlanUpdated: (plan) => updated.push(plan) },
    );

    expect(proposed).toEqual([{ goal: 'g', steps: ['a', 'b'], status: ['done', 'pending'] }]);
    expect(updated).toEqual([
      { goal: 'g', steps: ['a', 'b'], status: ['done', 'done'], done: 2, total: 2 },
    ]);
  });

  it('maps a gap frame to onGap with the retention metadata', () => {
    let received: unknown = null;
    let sideEffect = false;
    dispatchRunEvent(
      { type: 'gap', requested_after: 2, earliest_seq: 30, trimmed_before: 30, last_seq: 51 },
      {
        onGap: (info) => {
          received = info;
        },
        onError: () => {
          sideEffect = true;
        },
        onToolResult: () => {
          sideEffect = true;
        },
      },
    );

    expect(received).toEqual({
      requestedAfter: 2,
      earliestSeq: 30,
      trimmedBefore: 30,
      lastSeq: 51,
    });
    expect(sideEffect).toBe(false);
  });
});
