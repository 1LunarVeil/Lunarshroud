import { AlertTriangle } from 'lucide-react';
import { useRef, useState } from 'react';
import type { AgentCacheStatus } from '@/lib/agent/client';
import { describeAgentCache } from '@/features/chat/agentCache';
import { translate } from '@/lib/i18n';
import { Button } from '@/components/ui/Button';
import { Dialog, DialogContent } from '@/components/ui/Dialog';

/**
 * Persistent warning when the backend reports the agent artifact cache at or
 * above its warning threshold (`status.warning`).
 *
 * This is deliberately not a toast: the quota will not resolve itself, and
 * clearing is a manual, confirmed action. It never deletes conversations or
 * history, and the component carries no automatic-clear path.
 */
export function AgentCacheBanner({
  status,
  clearing = false,
  onClear,
}: {
  status: AgentCacheStatus | null | undefined;
  /** True while the clear request is in flight; disables the button(s). */
  clearing?: boolean;
  /** Resolve `true` when the cache was cleared; `false`/throw keeps the dialog. */
  onClear: () => Promise<boolean | void> | boolean | void;
}) {
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const busy = clearing || submitting;
  if (!status?.warning) return null;
  const amounts = describeAgentCache(status);

  const confirm = async () => {
    if (busy || submittingRef.current) return;
    submittingRef.current = true;
    setSubmitting(true);
    try {
      const cleared = await onClear();
      if (cleared !== false) setConfirmOpen(false);
    } catch {
      // The page reports the localized error; keep the confirmation open.
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <>
      <div
        data-testid="agent-cache-warning"
        role="status"
        aria-live="polite"
        className="flex flex-wrap items-center gap-2 border-b border-[var(--warning)] bg-[var(--warning-subtle)] px-3 py-2"
      >
        <AlertTriangle
          size={14}
          aria-hidden="true"
          className="shrink-0 text-[var(--warning)]"
        />
        <p className="min-w-[16rem] flex-1 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]">
          {translate('chat.agentCacheWarning', amounts)}
        </p>
        <Button
          variant="secondary"
          size="sm"
          data-testid="agent-cache-clear"
          loading={busy}
          disabled={busy}
          onClick={() => setConfirmOpen(true)}
        >
          {translate('chat.agentCacheClear')}
        </Button>
      </div>
      <Dialog
        open={confirmOpen}
        onOpenChange={(open) => {
          if (!busy) setConfirmOpen(open);
        }}
      >
        <DialogContent
          size="sm"
          title={translate('chat.agentCacheClearTitle')}
          description={translate('chat.agentCacheClearBody')}
        >
          <div className="flex items-center justify-end gap-2 px-5 py-3">
            <Button
              variant="ghost"
              size="sm"
              disabled={busy}
              onClick={() => setConfirmOpen(false)}
            >
              {translate('common.cancel')}
            </Button>
            <Button
              variant="danger"
              size="sm"
              data-testid="agent-cache-clear-confirm"
              loading={busy}
              disabled={busy}
              onClick={() => void confirm()}
            >
              {busy
                ? translate('chat.agentCacheClearing')
                : translate('chat.agentCacheClearConfirm')}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
