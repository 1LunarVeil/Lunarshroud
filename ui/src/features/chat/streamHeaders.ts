import type { Citation } from '@/lib/api/types';

/**
 * Decoders for the chat proxy's custom response headers.
 *
 * Both headers are base64url JSON so the payload stays ASCII-only on the wire
 * (the sources header can carry CJK document titles, and request/response header
 * bytes are not guaranteed to survive as UTF-8). They live here rather than inside
 * `useChatStream` so the decoding rules can be tested without mounting a hook —
 * and so the "malformed header must never break the turn" rule is stated once.
 *
 * Two behaviours are deliberate and easy to regress:
 *
 * - **A malformed header decodes to "nothing", never to an exception.** The answer
 *   itself is still valid; losing citations is a smaller harm than losing the reply.
 * - **`base_id` / `base_name` are only attached when the backend sent them.** Legacy
 *   turns (persisted before multi-base support) have citations without attribution,
 *   and adding an empty-string field to those would make the UI render an empty
 *   badge where there is no information.
 */

function decodeBase64UrlJson(header: string | null): unknown {
  if (!header) return null;
  try {
    // base64url → standard base64 with padding restored for `atob`.
    const normalized = header.replace(/-/g, '+').replace(/_/g, '/');
    const padded = normalized.padEnd(Math.ceil(normalized.length / 4) * 4, '=');
    const binary = atob(padded);
    const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
    return JSON.parse(new TextDecoder('utf-8').decode(bytes));
  } catch {
    return null;
  }
}

/** `X-LunarShroud-Sources` → citations, attributing each one to its base. */
export function decodeSources(header: string | null): Citation[] {
  const parsed = decodeBase64UrlJson(header);
  if (!Array.isArray(parsed)) return [];
  return parsed
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item, index) => {
      const citation: Citation = {
        index: typeof item.index === 'number' ? item.index : index + 1,
        title: String(item.title ?? item.document_name ?? ''),
        page: typeof item.page === 'number' ? item.page : null,
        heading: typeof item.heading === 'string' ? item.heading : null,
        snippet: String(item.snippet ?? item.text ?? ''),
        ocr: Boolean(item.ocr),
      };
      if (typeof item.base_id === 'string' && item.base_id) citation.base_id = item.base_id;
      if (typeof item.base_name === 'string' && item.base_name) citation.base_name = item.base_name;
      return citation;
    });
}

/** Mirrors `chat.py::_knowledge_notes_header`'s own budget (16 notes × 300 chars). */
const MAX_NOTES = 16;
const MAX_NOTE_CHARS = 300;

/**
 * `X-LunarShroud-Knowledge-Notes` → the list of "which bases were skipped" notes.
 *
 * This is a **notice**, not an error: the turn still ran on the remaining bases.
 * An absent header (the common case — every base answered) yields `[]`, so callers
 * render nothing rather than an empty container.
 */
export function decodeKnowledgeNotes(header: string | null): string[] {
  const parsed = decodeBase64UrlJson(header);
  if (!parsed || typeof parsed !== 'object') return [];
  const notes = (parsed as Record<string, unknown>).notes;
  if (!Array.isArray(notes)) return [];
  const cleaned: string[] = [];
  for (const note of notes) {
    if (typeof note !== 'string') continue;
    const text = note.trim().slice(0, MAX_NOTE_CHARS);
    if (!text) continue;
    cleaned.push(text);
    if (cleaned.length >= MAX_NOTES) break;
  }
  return cleaned;
}

/**
 * `X-LunarShroud-Context-Note` → why the sent history was trimmed.
 *
 * The backend only writes this header when the reason is actionable (currently:
 * history was truncated and no compression model is configured). An absent
 * header is the normal case and yields `[]`.
 */
export function decodeContextNotes(header: string | null): string[] {
  return decodeKnowledgeNotes(header);
}
