import type { ChatMessage } from '@/lib/api/types';

/**
 * Group the persisted transcript into the units the reader actually perceives.
 *
 * The database records one assistant row per model iteration (each tool batch is
 * its own row, paired with `role: 'tool'` rows). Drawing every row as an
 * independent card gave one question three author chips, three stats lines and
 * three action bars (the "N 个气泡碎块" complaint). A *turn* is everything from
 * one user message up to the next user or system message: all assistant and tool
 * rows inside it belong to a single render unit.
 *
 * Tool rows stay in `rows` so their `stats.ok` can feed result pairing; they are
 * never rendered as separate cards (§2.75). This is a pure view-model transform:
 * SQLite storage and the backend transcript contract are unchanged.
 */
export type TranscriptGroup =
  | { kind: 'user'; key: string; startIndex: number; message: ChatMessage }
  | { kind: 'system'; key: string; startIndex: number; message: ChatMessage }
  | { kind: 'assistant'; key: string; startIndex: number; rows: ChatMessage[] };

export function groupTranscript(messages: readonly ChatMessage[]): TranscriptGroup[] {
  const groups: TranscriptGroup[] = [];
  let pending: ChatMessage[] = [];
  let pendingStart = 0;

  const flush = () => {
    if (!pending.length) return;
    const first = pending[0];
    groups.push({
      kind: 'assistant',
      key: `assistant-${first?.id ?? groups.length}`,
      startIndex: pendingStart,
      rows: pending,
    });
    pending = [];
  };

  messages.forEach((message, index) => {
    if (message.role === 'assistant' || message.role === 'tool') {
      if (!pending.length) pendingStart = index;
      pending.push(message);
      return;
    }
    flush();
    groups.push({
      kind: message.role === 'system' ? 'system' : 'user',
      key: `${message.role}-${message.id}`,
      startIndex: index,
      message,
    });
  });
  flush();
  return groups;
}
