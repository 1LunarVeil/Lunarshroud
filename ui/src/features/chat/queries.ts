import { useQuery, type QueryClient } from '@tanstack/react-query';
import { chatsApi, instancesApi } from '@/lib/api';
import type { Instance } from '@/lib/api/types';

/** Query keys, centralised so invalidation cannot drift from the readers. */
export const chatKeys = {
  conversations: (limit = 400) => ['chats', 'list', limit] as const,
  search: (query: string) => ['chats', 'search', query] as const,
  instances: () => ['chat', 'instances'] as const,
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

/** Running instances that can accept chat completions. */
export function useChatInstances() {
  return useQuery({
    queryKey: chatKeys.instances(),
    queryFn: () => instancesApi.list(),
    staleTime: 1500,
    select: (list) =>
      list.filter(
        (instance) =>
          instance.serves_chat &&
          (instance.status === 'running' || instance.status === 'starting'),
      ),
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
