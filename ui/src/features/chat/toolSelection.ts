import { enabledToolsParam } from '@/features/chat/settings';

/**
 * The tools pill' checkbox state machine — the UI half of
 * `params.enabled_tools` / `params.enabled_mcp_servers`.
 *
 * The semantics MUST stay exactly `enabledToolsParam()`'s (null/absent = no
 * restriction, `[]` = none, a list = those tools), because `useChatStream` feeds
 * the same record into `filterDeclarationsByEnabledTools`. These helpers are pure
 * so that mapping is testable without a backend, a catalog or React.
 *
 * Why "uncheck one row" writes the **full remaining list** rather than a delta:
 * the key has no "except" form. `null` means everything, so the first unchecked
 * row has to graduate the conversation to explicit-list semantics by writing
 * every still-checked name. That is also what makes the master checkbox honest:
 * "全部内置工具" checked ⇔ the key is absent.
 */

/**
 * Whether each builtin row renders checked.
 *
 * `allChecked` is true exactly when the key is absent (no restriction); an
 * explicit list checks only its members; `[]` checks none — and the master row is
 * unchecked in **both** of those cases, with the row states distinguishing them
 * ("全部" unchecked + all rows unchecked = "this conversation gets no tools",
 * which must not silently read as the default).
 */
export function builtinCheckedState(
  params: Record<string, unknown> | null | undefined,
  builtinNames: ReadonlyArray<string>,
): { allChecked: boolean; checked: ReadonlySet<string> } {
  const enabled = enabledToolsParam(params);
  if (enabled === null) {
    return { allChecked: true, checked: new Set(builtinNames) };
  }
  return { allChecked: false, checked: new Set(enabled) };
}

/**
 * Toggle one builtin row and return the **value to write** for
 * `params.enabled_tools`: `null` = remove the key (no restriction), an array =
 * the explicit allow-list (possibly `[]`).
 *
 * Checking a row from the `[]` state graduates to a one-entry list; unchecking a
 * row from the absent state writes every other builtin — the "no except form"
 * rule above.
 */
export function toggledEnabledTools(
  params: Record<string, unknown> | null | undefined,
  name: string,
  on: boolean,
  builtinNames: ReadonlyArray<string>,
): string[] | null {
  const { checked } = builtinCheckedState(params, builtinNames);
  const next = new Set(checked);
  if (on) next.add(name);
  else next.delete(name);
  if (next.size === builtinNames.length && builtinNames.every((item) => next.has(item))) {
    // Every builtin is back on: that is precisely "no restriction", so the key
    // goes away instead of pinning today's catalogue into the conversation.
    return null;
  }
  // Keep the catalog's order for readability; a Set iterates insertion order and
  // the incoming list may not match the catalog after several toggles.
  return builtinNames.filter((item) => next.has(item));
}

/**
 * Toggle one MCP server row in `params.enabled_mcp_servers`.
 *
 * The MCP binding has no "all" state: absent means **none** (the backend declares
 * no MCP tools without a binding), so rows start unchecked and checking one
 * writes a list. A list that loses its last member becomes absent again rather
 * than an empty array — same state, less noise in the stored params.
 *
 * Returns the value to write for `params.enabled_mcp_servers` (`null` = remove).
 */
export function toggledEnabledMcpServers(
  params: Record<string, unknown> | null | undefined,
  serverId: string,
  on: boolean,
): string[] | null {
  const current = params?.enabled_mcp_servers;
  const list = Array.isArray(current)
    ? current.filter((item): item is string => typeof item === 'string')
    : [];
  const next = new Set(list);
  if (on) next.add(serverId);
  else next.delete(serverId);
  if (!next.size) return null;
  // Keep the stored order for the servers that survive, append ones just added.
  const kept = list.filter((item) => next.has(item));
  for (const item of next) {
    if (!kept.includes(item)) kept.push(item);
  }
  return kept;
}

/** Whether an MCP server row renders checked. */
export function mcpServerChecked(
  params: Record<string, unknown> | null | undefined,
  serverId: string,
): boolean {
  const current = params?.enabled_mcp_servers;
  return Array.isArray(current) && current.includes(serverId);
}
