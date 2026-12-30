/**
 * The consent dial, in the client's terms.
 *
 * Mirrors `backend/core/tool_permissions.py`, which remains the authority: the
 * backend refuses an unknown level and does the path confinement. This module
 * exists so **the chat page can decide whether to render an approval card**, and
 * so the composer can show the current level without a round trip.
 *
 * The important asymmetry, repeated here because it is easy to erase:
 * `auto` and `full` both stop asking, but only `full` lifts the authorized-folder
 * boundary. Treating them as one is how someone picks "full" expecting "stop
 * asking about my folder" and grants the model the whole disk instead.
 */

export const PERMISSION_LEVELS = ['request', 'delegate', 'auto', 'full'] as const;
export type PermissionLevel = (typeof PERMISSION_LEVELS)[number];
export const DEFAULT_PERMISSION_LEVEL: PermissionLevel = 'request';

/** Risk levels `delegate` still asks about; mirrors `DELEGATE_PROMPT_RISK`. */
const DELEGATE_PROMPT_RISK = new Set(['high']);

/**
 * The product's outbound network channel; mirrors `NETWORK_TOOLS`.
 *
 * Declared as a set rather than as inline string comparisons so the backend gate
 * (`test_frontend_contracts.py::test_the_approval_decision_is_the_same_on_both_sides`)
 * can reconcile the two sides. Inline comparisons worked, but they could not be
 * checked, and an uncheckable mirror is how `CONTRACT_TOOLS` went missing.
 */
const NETWORK_TOOLS = new Set(['web_search', 'web_fetch']);

/** Tools that must stop at `request` even though they touch nothing.
 *
 * Mirrors `tool_permissions.CONTRACT_TOOLS`. `plan_write` is the reason it
 * exists: a plan is a **contract**, and plan mode means the human sees it before
 * the agent executes against it. It is not a write tool (nothing on disk
 * changes), so the read branch below would return `false` and the chat page
 * would render no approval card — the plan would be published and acted on in
 * the same turn, which is exactly the behaviour plan mode exists to prevent.
 *
 * Only `request` stops. `delegate`/`auto`/`full` are the user saying "don't ask
 * me about the how", and a plan is part of the how.
 */
const CONTRACT_TOOLS = new Set(['plan_write']);

export function normalizePermissionLevel(value: unknown): PermissionLevel {
  const text = String(value ?? '').trim().toLowerCase();
  return (PERMISSION_LEVELS as readonly string[]).includes(text)
    ? (text as PermissionLevel)
    : DEFAULT_PERMISSION_LEVEL;
}

/** Whether paths must stay inside the authorized folder. Only `full` lifts it. */
export function confinesToRoot(level: PermissionLevel): boolean {
  return level !== 'full';
}

/**
 * Whether one call must stop and wait for a human.
 *
 * `risk` is `agent_preview.describe`'s level (`normal` / `write` / `command` /
 * `high`); `isWrite` comes from the tool's risk class. Reads never ask at any
 * level — they change nothing and are still validated and reported.
 */
export function requiresApproval(
  level: PermissionLevel,
  options: { isWrite: boolean; risk: string; tool: string; autoApproveWeb?: boolean },
): boolean {
  // **The read-only network pair runs silently by default** (AGENTS §2.48).
  // `web_tools_auto_approve=false` restores per-call approval at every level;
  // the backend refuses to store the flag as anything but a boolean.
  if (NETWORK_TOOLS.has(options.tool)) return options.autoApproveWeb === false;
  // Checked before `isWrite`: a contract tool is not a write, so the read branch
  // would let it through at `request`.
  if (CONTRACT_TOOLS.has(options.tool)) return level === 'request';
  if (!options.isWrite) return false;
  if (level === 'request') return true;
  if (level === 'delegate') return DELEGATE_PROMPT_RISK.has(options.risk);
  return false;
}
