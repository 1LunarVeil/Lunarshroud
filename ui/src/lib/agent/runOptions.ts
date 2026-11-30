/**
 * The Agent workbench's dynamic tool bindings for one run.
 *
 * `POST /api/agent/runs` accepts two **optional** fields beyond the original body:
 * `mcp_server_ids` (max 50 non-empty ids) and `include_tool_packs`. Absent means
 * exactly the pre-MCP behaviour — built-in declarations only — so an untouched
 * form must produce a byte-identical request to the one the workbench sent before
 * these options existed. That contract is the reason this module, not the
 * component, decides whether the keys exist: `buildStartPayload` only creates a
 * key when it has a value, and the unit test asserts the empty case through
 * `Object.keys` rather than through `JSON.stringify`, which would hide the
 * difference by dropping `undefined`.
 *
 * Two filters live here rather than in the click handler:
 *
 * - **The catalog is the authority, not the checkbox.** A server ticked while the
 *   catalog said `enabled: true` can be disabled (or deleted) on the Tools page
 *   before Start is pressed. The local selection is stale by then; sending it
 *   would bind a server the registry refuses, and the run would silently lose
 *   tools the user believes are there.
 * - **Duplicates collapse.** A repeated id would ask the backend to declare the
 *   same tools twice.
 *
 * `summarizeStartPayload` reads the **payload the UI actually sent**, not the
 * current form or server state, so the console line cannot claim a binding that
 * the run never received.
 */

/** One server as the catalog reports it (the fields this module needs). */
export interface McpServerChoice {
  id: string;
  enabled: boolean;
}

/** The workbench's local form state plus the catalog it was rendered from. */
export interface RunOptionsForm {
  /** Ticked server ids. May contain ids the catalog has since disabled. */
  mcpServerIds: readonly string[];
  includeToolPacks: boolean;
  /** `mcp_servers` from the last `GET /api/tools/catalog` reply. */
  servers: readonly McpServerChoice[];
}

/**
 * The optional half of the start request.
 *
 * Both keys are optional on purpose: an absent key is the compatibility contract,
 * and `[]` / `false` are **not** substitutes (`mcp_server_ids: []` is accepted by
 * the backend but would make the request non-identical to today's).
 */
export interface RunOptionsPayload {
  mcp_server_ids?: string[];
  include_tool_packs?: boolean;
}

/**
 * The selected ids that may actually be bound, in catalog order.
 *
 * Registry-disabled servers and ids the catalog no longer lists are dropped; the
 * remainder is de-duplicated. Catalog order (rather than click order) keeps the
 * request stable across re-renders and refetches.
 */
export function bindableServerIds(
  selected: readonly string[],
  servers: readonly McpServerChoice[],
): string[] {
  const chosen = new Set(selected);
  const seen = new Set<string>();
  const ids: string[] = [];
  for (const server of servers) {
    if (!server.enabled) continue;
    if (!chosen.has(server.id)) continue;
    if (seen.has(server.id)) continue;
    seen.add(server.id);
    ids.push(server.id);
  }
  return ids;
}

/** Turn the form into the optional request fields, omitting what does not apply. */
export function buildStartPayload(form: RunOptionsForm): RunOptionsPayload {
  const payload: RunOptionsPayload = {};
  const ids = bindableServerIds(form.mcpServerIds, form.servers);
  if (ids.length > 0) payload.mcp_server_ids = ids;
  if (form.includeToolPacks) payload.include_tool_packs = true;
  return payload;
}

/** What the console's one-line summary is derived from. */
export interface RunOptionsSummary {
  mcpCount: number;
  includeToolPacks: boolean;
  /** False when the run used neither option, so the line stays hidden. */
  active: boolean;
}

/** Read the summary from the request that was sent, not from the form. */
export function summarizeStartPayload(payload: RunOptionsPayload): RunOptionsSummary {
  const mcpCount = payload.mcp_server_ids?.length ?? 0;
  const includeToolPacks = payload.include_tool_packs === true;
  return { mcpCount, includeToolPacks, active: mcpCount > 0 || includeToolPacks };
}

/** Add or remove one server id from the local selection. */
export function toggledServerSelection(
  selected: readonly string[],
  id: string,
  checked: boolean,
): string[] {
  if (!checked) return selected.filter((item) => item !== id);
  return selected.includes(id) ? [...selected] : [...selected, id];
}
