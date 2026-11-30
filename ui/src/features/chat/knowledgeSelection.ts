/**
 * Multi-knowledge-base binding: the one place that decides what a conversation's
 * `knowledge_base_ids` may contain.
 *
 * The backend is authoritative (it validates, de-dupes and caps at 8), but the UI
 * must apply the *same* rules locally for two reasons that are not guesswork:
 *
 * 1. **The cap has to be visible before the write.** A 9th checkbox that looks
 *    clickable and then 400s is a worse experience than a disabled row with a
 *    sentence saying why. The server still enforces the limit; this copy exists so
 *    the user never has to discover it by failure.
 * 2. **Selection order is the primary-base order.** `knowledge_base_id` remains
 *    the mirrored "primary" column, and the backend derives it as `ids[0]`. A UI
 *    that deduped through a `Set` without preserving insertion order would silently
 *    make the *last* click the primary base, so a single-base legacy reader would
 *    retrieve from a different base than the one the user picked first.
 *
 * The id pattern mirrors `chat_store.normalize_knowledge_base_ids`
 * (`^[A-Za-z0-9_-]{1,64}$`). Ids that fail it are dropped rather than sent: a
 * malformed id would make the whole PATCH a 400, and there is no reading of a
 * garbage id that is worth failing the user's click over.
 */

/** Mirrors `chat_store.MAX_KNOWLEDGE_BASES`. */
export const MAX_KNOWLEDGE_BASES = 8;

/** Mirrors the backend's accepted id shape. */
export const KNOWLEDGE_BASE_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

export type KnowledgeToggleRefusal = 'cap' | 'invalid';

export type KnowledgeToggleResult =
  | { ok: true; ids: string[] }
  | { ok: false; ids: string[]; reason: KnowledgeToggleRefusal };

/**
 * Normalise any wire value into the list the UI is allowed to show.
 *
 * Order is preserved (first occurrence wins), invalid ids and non-strings are
 * dropped, and the list stops at the cap. `[]` is a meaningful value — it means
 * "this conversation binds no base" — and is never treated as "absent".
 */
export function normalizeKnowledgeIds(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const ids: string[] = [];
  for (const item of value) {
    if (typeof item !== 'string') continue;
    const id = item.trim();
    if (!KNOWLEDGE_BASE_ID_PATTERN.test(id) || seen.has(id)) continue;
    seen.add(id);
    ids.push(id);
    if (ids.length >= MAX_KNOWLEDGE_BASES) break;
  }
  return ids;
}

/**
 * Apply one checkbox intent to the current selection.
 *
 * - unchecking removes the id and always succeeds;
 * - checking an already-checked id is a no-op that also succeeds (the native
 *   checkbox already cannot produce it, but the inspector's draft can be seeded
 *   from a server row that changed underneath);
 * - checking when the list is full is **refused** and returns the unchanged list
 *   plus a reason, so the caller can point at the cap hint instead of silently
 *   dropping the click.
 */
export function toggledKnowledgeBases(
  current: readonly string[],
  id: string,
  checked: boolean,
): KnowledgeToggleResult {
  const ids = normalizeKnowledgeIds(current);
  if (!checked) {
    return { ok: true, ids: ids.filter((item) => item !== id) };
  }
  if (!KNOWLEDGE_BASE_ID_PATTERN.test(id)) {
    return { ok: false, ids, reason: 'invalid' };
  }
  if (ids.includes(id)) return { ok: true, ids };
  if (ids.length >= MAX_KNOWLEDGE_BASES) {
    return { ok: false, ids, reason: 'cap' };
  }
  return { ok: true, ids: [...ids, id] };
}

/** The mirrored `knowledge_base_id` column: the first selected base, or null. */
export function primaryKnowledgeBaseId(ids: readonly string[]): string | null {
  return ids[0] ?? null;
}

/**
 * Build the chat-proxy fields for a bound selection.
 *
 * **Empty means "send nothing"**, matching `enabled_tools`' omit-untouched
 * discipline: the backend treats an absent `knowledge_base_ids` as "no retrieval"
 * and there is no partial state to express, so an empty array would only add a key
 * that every request from a non-knowledge conversation would carry.
 *
 * `knowledge_query` and `locale` travel together with the binding because the
 * backend reads `locale` to pick the retrieval prompt's language; sending the base
 * list without it would answer in the wrong language for English users.
 */
export function knowledgeRequestFields(
  ids: readonly string[] | null | undefined,
  query: string,
  locale: string,
): Record<string, unknown> {
  const normalized = normalizeKnowledgeIds(ids ?? []);
  if (!normalized.length) return {};
  const fields: Record<string, unknown> = { knowledge_base_ids: normalized };
  const trimmed = typeof query === 'string' ? query.trim() : '';
  if (trimmed) fields.knowledge_query = trimmed.slice(0, 2000);
  if (locale) fields.locale = locale;
  return fields;
}
