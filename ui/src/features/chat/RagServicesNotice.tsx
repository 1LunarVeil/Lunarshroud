import { useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Unplug } from 'lucide-react';
import { toast } from 'sonner';
import { knowledgeApi } from '@/lib/api';
import type { KnowledgeServicesStatus } from '@/lib/api/types';
import { localizeBackendError, translate } from '@/lib/i18n';
import { Button } from '@/components/ui/Button';

/**
 * Share the query key with `KnowledgeSettings`'s `KnowledgeServices` panel so a
 * manual unload from either surface refreshes the other one through the cache.
 */
export const RAG_SERVICES_QUERY_KEY = ['knowledge', 'services'] as const;
export const RAG_SERVICES_POLL_MS = 5000;

/**
 * Resident RAG services on the chat home page.
 *
 * Retrieval and indexing acquire embedding / rerank / OCR servers through the
 * launcher's ProcessManager and leave them resident until the ten-minute idle
 * reaper collects them. Before this notice the only manual unload lived in the
 * hidden knowledge settings panel, so a user who saw VRAM held after a chat had
 * no visible way to release it.
 *
 * A chat turn can start the services after the page mounted, and the reaper can
 * stop them later, so the notice polls `services/status`. `refetchInterval` is
 * only active while the document is visible (`refetchIntervalInBackground` is
 * false), and an empty result renders nothing at all: no placeholder, no gap.
 *
 * The button deliberately calls the existing `services/unload` route, which is
 * `release_idle(0.0)`. It never forces a stop: a service with an active lease is
 * in use by a retrieval or index run, and killing it is §2.32's 502 race. When
 * nothing could be released the user gets the real reason instead of a fake
 * "unloaded" toast.
 */
export function RagServicesNotice({
  pollMs = RAG_SERVICES_POLL_MS,
}: {
  /** Poll cadence; overridable so tests do not have to wait five seconds. */
  pollMs?: number;
}) {
  const client = useQueryClient();
  /** Guards same-tick double clicks; `isPending` only disables after re-render. */
  const inFlight = useRef(false);
  const status = useQuery({
    queryKey: RAG_SERVICES_QUERY_KEY,
    queryFn: knowledgeApi.servicesStatus,
    refetchInterval: pollMs,
    refetchIntervalInBackground: false,
  });

  const unload = useMutation({
    mutationFn: () => knowledgeApi.unloadServices(),
    onSuccess: async (result) => {
      // Wait for the refreshed status before choosing the toast: a partial
      // unload (some services leased or still starting) must not look like
      // full success.
      await client.invalidateQueries({ queryKey: RAG_SERVICES_QUERY_KEY });
      const remaining =
        client.getQueryData<KnowledgeServicesStatus>(RAG_SERVICES_QUERY_KEY)?.services
          ?.length ?? 0;
      if (result.released > 0 && remaining === 0) {
        toast.success(translate('knowledge.servicesUnloaded'));
      } else if (result.released > 0) {
        toast.warning(
          translate('ragNotice.servicesPartiallyBusy', { count: remaining }),
        );
      } else {
        toast.warning(translate('ragNotice.servicesStillBusy'));
      }
    },
    onError: (error) => {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    },
    onSettled: () => {
      inFlight.current = false;
    },
  });

  const services = status.data?.services ?? [];
  if (services.length === 0) return null;

  return (
    <div className="px-[var(--thread-pad)]">
      <div
        data-testid="rag-services-notice"
        className="mx-auto mb-2 flex w-full max-w-[var(--thread-max)] flex-wrap items-center gap-x-2 gap-y-1.5 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-2.5 py-1.5 text-[length:var(--text-xs)] text-[var(--text-secondary)]"
      >
        <div
          role="status"
          aria-live="polite"
          className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1"
        >
          <span className="inline-flex shrink-0 items-center gap-1.5 font-medium">
            <Unplug size={13} aria-hidden="true" className="text-[var(--text-tertiary)]" />
            {translate('ragNotice.servicesRunning', { count: services.length })}
          </span>
          <ul className="flex min-w-0 flex-wrap items-center gap-1">
            {services.map((service, index) => (
              <li
                key={service.instance_id ?? `${service.kind}:${service.name ?? index}`}
                data-testid="rag-services-item"
                className="inline-flex min-w-0 max-w-full items-center gap-1 rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-2 py-[1px] text-[length:var(--text-2xs)]"
              >
                <span className="shrink-0 font-mono text-[var(--text-secondary)]">
                  {service.kind}
                </span>
                <span className="min-w-0 max-w-[14rem] truncate text-[var(--text-tertiary)]">
                  {service.name ?? ''}
                </span>
                {service.port ? (
                  <span className="shrink-0 tnum text-[var(--text-tertiary)]">
                    :{service.port}
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
        <Button
          variant="dangerGhost"
          size="sm"
          loading={unload.isPending}
          data-testid="rag-services-unload"
          className="shrink-0"
          onClick={() => {
            if (inFlight.current) return;
            inFlight.current = true;
            unload.mutate();
          }}
        >
          {translate('ragNotice.unload')}
        </Button>
      </div>
    </div>
  );
}
