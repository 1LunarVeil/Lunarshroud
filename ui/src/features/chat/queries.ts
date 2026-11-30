import { useQuery } from '@tanstack/react-query';
import { chatsApi, instancesApi } from '@/lib/api';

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
