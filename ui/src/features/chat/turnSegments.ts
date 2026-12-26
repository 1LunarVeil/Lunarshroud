import type { AgentArtifactMetadata, ChatToolCall } from '@/lib/api/types';

/**
 * Splitting one assistant turn into the blocks it should be drawn as.
 *
 * **The problem this solves.** A turn that thinks and calls tools currently renders
 * as two independent things side by side: one `ReasoningPanel` for the thinking
 * text and one full-width card per tool call, each showing pretty-printed JSON
 * arguments. Measured 2026-12-09 on a single question ("你知道12月5号发生了什么吗")
 * that produced six `kb_search` attempts: six white cards, ~140 lines of JSON, and
 * the actual answer pushed off screen. The transcript read as a log file.
 *
 * **The rule.** A *run* is a maximal stretch of a turn that is not answer text:
 * reasoning, tool calls, and blank text all belong to it. Only **non-blank answer
 * text** ends a run. So a turn draws as
 *
 *     [ run: thinking + 6 tool calls ] [ answer ] [ run: 2 more calls ] [ answer ]
 *
 * which is what the transcript was always describing — the model thinking, acting,
 * thinking again, then speaking.
 *
 * This file is deliberately pure: no React, no store, no CSS. The rule is the whole
 * contract, and it is tested on its own (`ui/tests/turnSegments.test.ts`).
 *
 * Design reference: Unsloth Studio's `thinking-fold.ts` states the same rule in a
 * comment ("one Thinking block holds a span's run-up to the answer: its thoughts,
 * tool calls and later thinking. Only non-blank answer text ends a span"). That
 * project is AGPL-3.0 and none of its code is copied here; the rule is re-derived
 * from the behaviour we need.
 */

/** One tool call the model requested, paired with whatever result we have. */
export interface SegmentCall {
  call: ChatToolCall;
  /** Resolved result for this call id, when one exists (live or reloaded). */
  result?: {
    ok: boolean;
    content: string;
    unknown?: boolean;
    artifact?: AgentArtifactMetadata;
  };
  /** Server/client preview verdict, when the caller has one. */
  plan?: { ok: boolean; summary: string; reason?: string; risk?: string };
  /** Parsed arguments; `null` when the JSON was unparseable. */
  args: Record<string, unknown> | null;
}

export type TurnSegment =
  | {
      kind: 'run';
      /** Key stable across re-renders of the same turn. */
      key: string;
      /** Concatenated reasoning text inside this run, in order. */
      reasoning: string;
      /** Tool calls inside this run, in order. */
      calls: SegmentCall[];
    }
  | { kind: 'answer'; key: string; text: string };

/** What a run is built from; the caller supplies an ordered part list. */
export type TurnPart =
  | { type: 'reasoning'; text: string }
  | { type: 'tool'; call: SegmentCall }
  | { type: 'text'; text: string };

/** A text part with nothing readable in it belongs to the surrounding run. */
function isBlankText(part: TurnPart): boolean {
  return part.type === 'text' && part.text.trim() === '';
}

function belongsToRun(part: TurnPart): boolean {
  return part.type === 'reasoning' || part.type === 'tool' || isBlankText(part);
}

/**
 * Turn an ordered part list into drawable segments.
 *
 * `startIndex` is only used to build keys, so a segment does not remount when an
 * earlier part of the same turn changes during streaming.
 */
export function turnSegments(parts: readonly TurnPart[], startIndex = 0): TurnSegment[] {
  const segments: TurnSegment[] = [];
  let index = 0;

  while (index < parts.length) {
    const head = parts[index];
    if (!head) break;

    if (belongsToRun(head)) {
      const runStart = index;
      const reasoning: string[] = [];
      const calls: SegmentCall[] = [];
      while (index < parts.length) {
        const current = parts[index];
        if (!current || !belongsToRun(current)) break;
        if (current.type === 'reasoning') {
          const text = current.text.trim();
          if (text) reasoning.push(text);
        } else if (current.type === 'tool') {
          calls.push(current.call);
        }
        index += 1;
      }
      segments.push({
        kind: 'run',
        key: `run-${startIndex + runStart}`,
        reasoning: reasoning.join('\n\n'),
        calls,
      });
      continue;
    }

    // Non-blank text. Consecutive text parts are joined so one answer paragraph
    // split across chunks does not become several markdown blocks.
    const answerStart = index;
    const chunks: string[] = [];
    while (index < parts.length) {
      const current = parts[index];
      if (!current || current.type !== 'text') break;
      chunks.push(current.text);
      index += 1;
    }
    const text = chunks.join('');
    if (text.trim()) {
      segments.push({ kind: 'answer', key: `text-${startIndex + answerStart}`, text });
    }
  }

  /*
    Drop runs that carry neither reasoning nor a call. A turn consisting only of
    whitespace would otherwise produce an empty run, and `ThinkingRun` would draw a
    collapsed header over nothing. Dropping it here keeps "a run means something
    happened" true at the only place that can enforce it.
  */
  return segments.filter(
    (segment) => segment.kind !== 'run' || segment.reasoning || segment.calls.length > 0,
  );
}

/**
 * Whether a run contains a call that is still waiting on the user.
 *
 * A run that needs an answer must render expanded: folding the Allow/Deny buttons
 * behind a collapsed header would hide the one interaction the turn is blocked on.
 * `pending` mirrors `MessageRow`'s meaning — "this turn has settled, so a call with
 * no result is genuinely awaiting a decision" rather than "still streaming".
 */
export function runAwaitsDecision(
  segment: TurnSegment,
  options: { pending: boolean; sessionAllowed?: ReadonlySet<string>; canSessionAllow?: (name: string) => boolean },
): boolean {
  if (segment.kind !== 'run') return false;
  if (!options.pending) return false;
  return segment.calls.some(({ call, result, plan }) => {
    if (result) return false;
    if (plan && !plan.ok) return false; // refused outright: nothing to approve
    const name = call.function.name || '';
    if (options.sessionAllowed?.has(name)) return false;
    // An auto-executed call never waits; but we cannot know that here, so treat a
    // known-eligible-for-session call as still awaiting. Callers that auto-run pass
    // `pending: false` for the settled turn, which short-circuits above.
    return true;
  });
}

/** A collapsed header summary: `kb_search × 3 · memory_read_notes × 2`. */
export function describeRunCalls(calls: readonly SegmentCall[], limit = 3): string {
  const counts = new Map<string, number>();
  for (const { call } of calls) {
    const name = call.function.name || 'tool';
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  const entries = [...counts.entries()];
  const shown = entries.slice(0, limit).map(([name, count]) =>
    count > 1 ? `${name} × ${count}` : name,
  );
  if (entries.length > limit) {
    shown.push(`+${entries.length - limit}`);
  }
  return shown.join(' · ');
}
