import { getLocale } from '@/lib/i18n';
import { toolDisplay } from '@/features/tools/toolLabels';
import { summaryOf } from '@/components/chat/toolViews';
import type { SegmentCall } from './turnSegments';

/** The outcome of one call, derived from persisted results first, preview second. */
export type CallOutcome = 'ok' | 'failed' | 'denied' | 'pending' | 'unknown';

export function callOutcome(entry: SegmentCall): CallOutcome {
  if (entry.result) {
    if (entry.result.unknown) return 'unknown';
    return entry.result.ok ? 'ok' : 'failed';
  }
  if (entry.plan && !entry.plan.ok) return 'denied';
  return 'pending';
}

/**
 * Chinese/English action label plus the concrete target for one timeline row.
 *
 * Labels come from the single bilingual label table (`toolDisplay`), never from
 * a second hand-written map. `run_command` deliberately stays structured — no
 * shell string is fabricated (§2.75).
 */
export function describeCallAction(
  name: string,
  args: Record<string, unknown> | null,
): { action: string; target: string } {
  const action = toolDisplay(name || 'tool', getLocale()).name || name || 'tool';
  const raw = summaryOf(name, args);
  const target = raw.length > 72 ? `${raw.slice(0, 71)}…` : raw;
  return { action, target };
}

export interface TimelineSummary {
  /** `读取文件 × 3 · 检索知识库 × 2` — at most three action groups. */
  phrase: string;
  ok: number;
  failed: number;
  denied: number;
  pending: number;
}

export function summarizeTimeline(calls: readonly SegmentCall[]): TimelineSummary {
  const outcomes = calls.map(callOutcome);
  const ok = outcomes.filter((item) => item === 'ok').length;
  const failed = outcomes.filter((item) => item === 'failed' || item === 'unknown').length;
  const denied = outcomes.filter((item) => item === 'denied').length;
  const pending = outcomes.filter((item) => item === 'pending').length;

  const byAction = new Map<string, number>();
  for (const entry of calls) {
    const action = describeCallAction(entry.call.function.name, entry.args).action;
    byAction.set(action, (byAction.get(action) ?? 0) + 1);
  }
  const phrase = [...byAction.entries()]
    .slice(0, 3)
    .map(([action, count]) => (count > 1 ? `${action} × ${count}` : action))
    .join(' · ');

  return { phrase, ok, failed, denied, pending };
}
