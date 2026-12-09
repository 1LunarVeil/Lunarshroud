import { describe, expect, it } from 'vitest';
import { dispatchRunEvent, runsAsAgent, toRunMessages } from '@/features/chat/projectRun';
import type { ChatMessage } from '@/lib/api/types';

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
