import { useEffect, useMemo, useRef, useState } from 'react';
import { translate, type TranslateParams } from '@/lib/i18n';

/**
 * The live tool-status strip (the Unsloth contract): while a tool call is in
 * flight in the current streaming turn, a slim strip above the composer says
 * *what* is running and for *how long* — instead of a bare spinner in a collapsed
 * block the user has to hunt for.
 *
 * Two contracts shape this module:
 * - **300 ms debounce.** A tool call that resolves almost immediately must never
 *   flash a strip for a fraction of a second; the strip appears only once a call
 *   has actually been pending longer than the debounce window.
 * - **aria-live="polite".** The label is announced by screen readers when it
 *   appears and when it changes, but it must not interrupt one.
 *
 * The source of truth is the same stream buffer `ToolBlocks` renders from:
 * `useChatStream` accumulates `tool_calls` deltas into `live.toolCalls`, and the
 * last entry with a name is the call that is running *now*.
 */

interface ToolCallShape {
  id?: string;
  function?: { name?: string };
}

/**
 * The name of the most recent accumulated tool call, or `null`.
 *
 * Pure so the derivation is exhaustively testable: chunks arrive out of order and
 * partial (index without name first), so "last entry wins" has to skip the
 * nameless placeholders rather than report an empty label.
 */
export function deriveActiveToolName(toolCalls: ReadonlyArray<unknown>): string | null {
  for (let index = toolCalls.length - 1; index >= 0; index -= 1) {
    const call = toolCalls[index] as ToolCallShape | null | undefined;
    const name = call?.function?.name;
    if (typeof name === 'string' && name.trim()) return name.trim();
  }
  return null;
}

type Translate = (key: string, params?: TranslateParams) => string;

/**
 * Localized activity label for a running tool.
 *
 * Recognizable names get a semantic sentence ("正在联网搜索"), MCP names get a
 * namespace-level label (the wire name `mcp__<server>__<tool>` is not readable
 * enough to show verbatim), and anything else shows the tool name itself — a
 * name the UI cannot vouch for is still more honest than a generic "working".
 */
export function toolActivityLabel(name: string, t: Translate = translate): string {
  if (name === 'web_search') return t('chat.toolActivitySearch');
  if (name === 'web_fetch') return t('chat.toolActivityFetch');
  if (name.startsWith('mcp__')) return t('chat.toolActivityMcp');
  return t('chat.toolActivityNamed', { name });
}

export interface ToolActivity {
  /** True when the strip should render (pending longer than the debounce window). */
  visible: boolean;
  /** The running tool's name, whether or not the strip is visible yet. */
  name: string | null;
  /** Elapsed milliseconds since the strip's start instant; ticks while visible. */
  elapsedMs: number;
}

/**
 * Track the in-flight tool call with the 300 ms debounce and the ticking clock.
 *
 * State transitions, all deliberate:
 * - pending → shown only after `debounceMs` of continuous pending-ness. A call
 *   that resolves inside the window never flashes the strip.
 * - a **new** call while the strip is already visible keeps it visible and
 *   restarts the clock: a chain of quick calls in one turn must not flicker the
 *   strip off and on (that flicker is exactly what the debounce exists to
 *   prevent), and the elapsed counter then describes the call the label names.
 * - pending → not pending hides immediately. The turn has moved on; a lingering
 *   "running" strip would be a lie.
 * - while visible, a 500 ms interval reticks `elapsedMs`. One timer, not one per
 *   chunk: the stream already schedules a render per animation frame, and the
 *   strip's clock only needs second-ish resolution.
 */
export function useToolActivity(
  toolCalls: ReadonlyArray<unknown>,
  streaming: boolean,
  debounceMs = 300,
): ToolActivity {
  const name = useMemo(() => deriveActiveToolName(toolCalls), [toolCalls]);
  const pending = streaming && name !== null;

  const [visible, setVisible] = useState(false);
  const [startedAt, setStartedAt] = useState(0);
  const [now, setNow] = useState(0);
  // Refs mirror the current pending/visible state for timer callbacks, so a
  // stale timeout can never show the strip for a call that already finished.
  const pendingRef = useRef(false);
  const visibleRef = useRef(false);

  useEffect(() => {
    pendingRef.current = pending;
    if (!pending) {
      visibleRef.current = false;
      setVisible(false);
      return;
    }
    if (visibleRef.current) {
      // Already showing: a new call swaps the label and restarts its clock.
      const at = Date.now();
      setStartedAt(at);
      setNow(at);
    }
    const timer = window.setTimeout(() => {
      if (!pendingRef.current) return;
      const at = Date.now();
      visibleRef.current = true;
      setStartedAt(at);
      setNow(at);
      setVisible(true);
    }, debounceMs);
    return () => window.clearTimeout(timer);
  }, [pending, name, debounceMs]);

  useEffect(() => {
    if (!visible) return;
    const interval = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(interval);
  }, [visible]);

  return { visible, name, elapsedMs: visible ? Math.max(0, now - startedAt) : 0 };
}
