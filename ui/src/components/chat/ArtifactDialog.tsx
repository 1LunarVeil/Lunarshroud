import { useEffect, useState } from 'react';
import { FileText } from 'lucide-react';
import type { AgentArtifactMetadata } from '@/lib/api/types';
import { agentApi } from '@/lib/agent/client';
import { localizeBackendError, translate } from '@/lib/i18n';
import { Button } from '@/components/ui/Button';
import { Dialog, DialogContent } from '@/components/ui/Dialog';

/**
 * The "view full output" affordance plus its on-demand dialog.
 *
 * Shared by the standalone tool-result row and each settled call inside a
 * thinking run, so cached artifacts are reachable wherever the capped output is
 * shown. `preventDefault`/`stopPropagation` keep the entry inside a `<summary>`
 * from toggling the disclosure it belongs to.
 */
export function ArtifactLink({ artifact }: { artifact?: AgentArtifactMetadata | null }) {
  const [open, setOpen] = useState(false);
  if (!artifact) return null;
  return (
    <>
      <button
        type="button"
        data-testid="artifact-open"
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          setOpen(true);
        }}
        className="ms-1 inline-flex h-5 shrink-0 items-center gap-1 rounded-[var(--radius-xs)] border border-[var(--border-control)] bg-[var(--surface)] px-1.5 text-[length:var(--text-2xs)] font-normal text-[var(--accent-text)] hover:bg-[var(--hover)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]"
      >
        <FileText size={11} aria-hidden="true" />
        {translate('chat.artifactViewFull')}
      </button>
      <ArtifactDialog
        artifact={open ? artifact : null}
        onClose={() => setOpen(false)}
      />
    </>
  );
}

/**
 * On-demand viewer for one cached full tool output.
 *
 * The transcript only holds the capped, model-facing text plus a small artifact
 * reference. The full body is fetched when this dialog opens, with the normal
 * authenticated API transport (never a URL token), and rendered as plain text in
 * a `<pre>` so cached tool output cannot inject markup. Radix Dialog provides
 * the focus trap, Escape handling and focus restoration.
 */
export function ArtifactDialog({
  artifact,
  onClose,
}: {
  artifact: AgentArtifactMetadata | null;
  onClose: () => void;
}) {
  const artifactId = artifact?.id ?? null;
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!artifactId) return;
    let cancelled = false;
    setText(null);
    setError(null);
    agentApi
      .artifact(artifactId)
      .then((body) => {
        if (cancelled) return;
        setText(typeof body === 'string' ? body : '');
      })
      .catch((reason: unknown) => {
        if (cancelled) return;
        setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => {
      cancelled = true;
    };
  }, [artifactId]);

  if (!artifact) return null;
  const loading = text === null && error === null;

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent
        size="lg"
        title={translate('chat.artifactDialogTitle')}
        description={translate('chat.artifactDialogDescription', {
          tool: artifact.tool,
          bytes: artifact.bytes,
          lines: artifact.lines,
        })}
      >
        <div className="flex flex-col gap-2 px-5 py-3">
          {artifact.truncated ? (
            <p
              data-testid="artifact-truncated-notice"
              role="note"
              className="rounded-[var(--radius-md)] border border-[var(--warning)] bg-[var(--warning-subtle)] px-2.5 py-1.5 text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
            >
              {translate('chat.artifactTruncatedNotice')}
            </p>
          ) : null}
          {loading ? (
            <p
              data-testid="artifact-loading"
              role="status"
              className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]"
            >
              {translate('chat.artifactLoading')}
            </p>
          ) : null}
          {error !== null ? (
            <p
              data-testid="artifact-error"
              role="alert"
              className="rounded-[var(--radius-md)] border border-[var(--danger)]/40 bg-[var(--danger-subtle)] px-2.5 py-1.5 text-[length:var(--text-xs)] text-[var(--danger)]"
            >
              {translate('chat.artifactLoadFailed')}: {localizeBackendError(error)}
            </p>
          ) : null}
          {text !== null ? (
            text.length > 0 ? (
              <pre
                data-testid="artifact-content"
                tabIndex={0}
                className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-anywhere rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface-sunken)] p-2.5 font-mono text-[length:var(--text-xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]"
              >
                {text}
              </pre>
            ) : (
              <p
                data-testid="artifact-empty"
                className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]"
              >
                {translate('chat.artifactEmpty')}
              </p>
            )
          ) : null}
          <div className="flex justify-end">
            <Button variant="secondary" size="sm" onClick={onClose}>
              {translate('common.close')}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
