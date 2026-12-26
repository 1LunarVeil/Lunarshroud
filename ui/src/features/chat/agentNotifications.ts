import type { AgentNotificationsResponse } from '@/lib/agent/client';

/** Per-conversation badge counts derived from one notifications response. */
export interface ConversationUnread {
  /** Durable terminal results not yet read (`read_at === null`). */
  unread: number;
  /** Live approval cards waiting for a human answer. */
  pending: number;
}

/**
 * Group unread terminal notifications and live pending approvals by conversation.
 *
 * The notifications feed includes already-read history (so callers can page by
 * id); only rows with `read_at === null` count. Pending approvals are never
 * "read": they stay on the conversation until resolved, timed out or cancelled,
 * and disappear on the next poll after that.
 */
export function aggregateUnreadByConversation(
  payload: AgentNotificationsResponse | null | undefined,
): Record<string, ConversationUnread> {
  const result: Record<string, ConversationUnread> = {};
  if (!payload) return result;
  const bucket = (conversationId: string): ConversationUnread => {
    const existing = result[conversationId];
    if (existing) return existing;
    const created: ConversationUnread = { unread: 0, pending: 0 };
    result[conversationId] = created;
    return created;
  };
  for (const notification of payload.notifications ?? []) {
    if (notification.read_at !== null) continue;
    bucket(notification.conversation_id).unread += 1;
  }
  for (const approval of payload.pending_approvals ?? []) {
    bucket(approval.conversation_id).pending += 1;
  }
  return result;
}
