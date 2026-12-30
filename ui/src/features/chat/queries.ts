import { useQuery, type QueryClient } from '@tanstack/react-query';
import { chatsApi, instancesApi } from '@/lib/api';
import { agentApi } from '@/lib/agent/client';
import type { Instance } from '@/lib/api/types';

/** Query keys, centralised so invalidation cannot drift from the readers. */
export const chatKeys = {
  conversations: (limit = 400) => ['chats', 'list', limit] as const,
  search: (query: string) => ['chats', 'search', query] as const,
  instances: () => ['chat', 'instances'] as const,
};

/** Agent-workbench server state: notifications, artifact cache, run history. */
export const agentKeys = {
  notifications: () => ['agent', 'notifications'] as const,
  cacheStatus: () => ['agent', 'cache-status'] as const,
  runs: (conversationId: string | null) => ['agent', 'runs', conversationId] as const,
};

export function useConversations(limit = 400) {
  return useQuery({
    queryKey: chatKeys.conversations(limit),
    queryFn: () => chatsApi.list(limit),
    staleTime: 3000,
  });
}

export function useChatSearch(query: string) {
  const trimmed = query.trim();
  return useQuery({
    queryKey: chatKeys.search(trimmed),
    queryFn: () => chatsApi.search(trimmed, 30),
    enabled: trimmed.length > 0,
    staleTime: 2000,
  });
}

/**
 * Instances that can accept chat completions, including ones still `starting`.
 *
 * **`starting` rows stay in the list and keep the query polling.** A freshly
 * spawned instance is `starting` until llama-server answers `/health`; the chat
 * page has to show the launch target during that window and flip to
 * `running` on its own. Without the short `refetchInterval` the page was served
 * a stale pre-launch list (staleTime 1.5 s, no focus refetch) and the composer
 * stayed disabled until some unrelated pill click invalidated the query — the
 * "pseudo UI that only works after clicking a feature box" report.
 */
export function useChatInstances() {
  return useQuery({
    queryKey: chatKeys.instances(),
    queryFn: () => instancesApi.list(),
    staleTime: 1500,
    refetchOnWindowFocus: true,
    // Poll fast only while a chat instance is still coming up; stop once every
    // row is stable (`running` / failed / stopped), so an idle page is quiet.
    refetchInterval: (query) => {
      const list = query.state.data;
      return Array.isArray(list) &&
        list.some((instance) => instance.serves_chat && instance.status === 'starting')
        ? 700
        : false;
    },
    select: (list) =>
      list.filter(
        (instance) =>
          instance.serves_chat &&
          (instance.status === 'running' || instance.status === 'starting'),
      ),
  });
}

/**
 * Durable unread terminal notifications + live pending approvals.
 *
 * Polls every 5 s only while the page is visible; a failed request is a normal
 * query error (no toast, no unhandled rejection) so a backend restart cannot
 * interrupt the chat that is already on screen.
 */
export function useAgentNotifications() {
  return useQuery({
    queryKey: agentKeys.notifications(),
    queryFn: () => agentApi.notifications({ limit: 200, unreadOnly: true }),
    staleTime: 1500,
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

/** Cache quota/warning state; refreshed on mount, after runs and after a clear. */
export function useAgentCacheStatus() {
  return useQuery({
    queryKey: agentKeys.cacheStatus(),
    queryFn: () => agentApi.cacheStatus(),
    staleTime: 0,
    retry: false,
  });
}

/** Recent runs for one conversation, including persisted terminal rows. */
export function useAgentRuns(conversationId: string | null) {
  return useQuery({
    queryKey: agentKeys.runs(conversationId),
    queryFn: () =>
      agentApi.list({ conversationId: conversationId ?? undefined, activeOnly: false }),
    enabled: Boolean(conversationId),
    staleTime: 2000,
    retry: false,
  });
}

/**
 * Make a just-created instance visible to the chat page **before** it mounts.
 *
 * Launching navigates immediately; `useChatInstances` is then served from whatever
 * the cache held, and its 1.5 s `staleTime` means a recent list would not refetch on
 * mount at all — the new instance never appeared and the page silently bound to the
 * first old one (the "runtime lost" report). Writing the create response into the
 * cache closes that window; invalidating afterwards lets the server list settle the
 * status/port without ever dropping the binding.
 */
export function rememberLaunchedInstance(client: QueryClient, instance: Instance): void {
  client.setQueryData<Instance[]>(chatKeys.instances(), (current) => {
    const list = current ?? [];
    return list.some((item) => item.id === instance.id) ? list : [...list, instance];
  });
  void client.invalidateQueries({ queryKey: chatKeys.instances() });
}
