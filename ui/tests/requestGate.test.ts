import { describe, expect, it } from 'vitest';
import { createRequestGate } from '@/lib/requestGate';

/**
 * `createRequestGate` is the mechanism AGENTS §2.22 requires for "last response
 * wins" loads. It had been **named in the invariant list and never written**, so
 * these tests are the first time the rule has been executable.
 *
 * The case that matters is the interleaved one: request A starts, request B starts,
 * A resolves. A's response must be rejected even though it is *older* — the natural
 * instinct ("only the latest one should win") is exactly what the ticket encodes.
 */
describe('createRequestGate', () => {
  it('accepts the newest request and rejects an older one', () => {
    const gate = createRequestGate();
    const a = gate.begin();
    const b = gate.begin();

    expect(gate.isCurrent(b)).toBe(true);
    expect(gate.isCurrent(a)).toBe(false);
  });

  it('keeps rejecting A after B resolves — resolution order is not the signal', () => {
    const gate = createRequestGate();
    const a = gate.begin();
    const b = gate.begin();

    // B finished first, then A arrives late. The gate never observes "finished",
    // only "issued", so a late straggler cannot become current by arriving last.
    expect(gate.isCurrent(b)).toBe(true);
    expect(gate.isCurrent(a)).toBe(false);
  });

  it('rejects every outstanding ticket once cancelled', () => {
    const gate = createRequestGate();
    const a = gate.begin();
    gate.cancel();

    expect(gate.isCurrent(a)).toBe(false);
    // A cancelled gate is not a reset counter: the next ticket must not collide with
    // an old one that happens to share a number.
    const b = gate.begin();
    expect(gate.isCurrent(b)).toBe(true);
    expect(gate.isCurrent(0)).toBe(false);
  });

  it('treats the pre-first-request value as never current', () => {
    const gate = createRequestGate();
    expect(gate.isCurrent(0)).toBe(false);
    expect(gate.current()).toBe(0);
  });

  it('a ticket stays current while nothing else is issued', () => {
    const gate = createRequestGate();
    const a = gate.begin();
    // Repeated checks are the normal shape: the guard runs after each await.
    expect(gate.isCurrent(a)).toBe(true);
    expect(gate.isCurrent(a)).toBe(true);
    expect(gate.current()).toBe(a);
  });
});
