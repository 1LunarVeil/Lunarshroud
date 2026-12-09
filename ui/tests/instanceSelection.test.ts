import { describe, expect, it } from 'vitest';
import { selectChatInstance } from '@/features/chat/instanceSelection';

/**
 * Task 1.4: the chat page must bind to the instance a launch just returned.
 *
 * The defect chain was a timing/precedence bug, so the tests are named after the
 * three timings the task calls out: the list not yet refreshed, the instance already
 * present, and a repeated launch. Each one is a case that used to resolve to the
 * conversation's old instance (or to `instanceList[0]`) instead of the new model.
 */

type Row = {
  id: string;
  model_path: string;
  port: number;
  status: 'running' | 'starting';
};

const A: Row = { id: 'inst_a', model_path: 'a.gguf', port: 8080, status: 'running' };
const B: Row = { id: 'inst_b', model_path: 'b.gguf', port: 8081, status: 'starting' };
const C: Row = { id: 'inst_c', model_path: 'c.gguf', port: 8082, status: 'starting' };

describe('selectChatInstance', () => {
  it('list not yet refreshed: the launch response is used, not a stale binding', () => {
    const selected = selectChatInstance({
      instances: [A],
      launched: B,
      conversationInstanceId: A.id,
    });

    expect(selected).toBe(B);
    expect(selected?.model_path).toBe('b.gguf');
    expect(selected?.port).toBe(8081);
  });

  it('instance already present: the launched id wins over the conversation binding', () => {
    const selected = selectChatInstance({
      instances: [A, B],
      launched: B,
      conversationInstanceId: A.id,
    });

    expect(selected?.id).toBe(B.id);
  });

  it('instance already present: the list copy is preferred once it arrives', () => {
    // The create response says 8081; the list later observes the real port. The
    // list row is fresher, so it must be the one displayed.
    const fresher: Row = { ...B, port: 8099, status: 'running' };
    const selected = selectChatInstance({
      instances: [A, fresher],
      launched: B,
      conversationInstanceId: A.id,
    });

    expect(selected).toBe(fresher);
  });

  it('repeated launch: rebinds to the newest instance', () => {
    // First launch B is still the launch target in this page; the user launches C
    // and the newest handoff must win immediately, even before the list catches up.
    expect(
      selectChatInstance({ instances: [A, B], launched: C, conversationInstanceId: A.id })?.id,
    ).toBe(C.id);

    expect(
      selectChatInstance({ instances: [A, B, C], launched: C, conversationInstanceId: A.id })?.id,
    ).toBe(C.id);
  });

  it('a launch is idempotent: resolving twice returns the same instance', () => {
    const input = { instances: [A], launched: B, conversationInstanceId: A.id };
    expect(selectChatInstance(input)).toBe(selectChatInstance(input));
  });

  it('without a launch, the conversation binding wins, then the first instance', () => {
    expect(
      selectChatInstance({ instances: [A, B], conversationInstanceId: B.id })?.id,
    ).toBe(B.id);

    // A bound id that is no longer running falls back to the first selectable row.
    expect(
      selectChatInstance({ instances: [A, B], conversationInstanceId: 'gone' })?.id,
    ).toBe(A.id);

    expect(selectChatInstance({ instances: [A, B], conversationInstanceId: null })?.id).toBe(A.id);
    expect(selectChatInstance({ instances: [], conversationInstanceId: null })).toBeNull();
  });
});
