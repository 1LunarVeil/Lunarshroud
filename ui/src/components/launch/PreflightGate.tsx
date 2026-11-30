import { useCallback, useRef, useState } from 'react';
import { instancesApi } from '@/lib/api';
import type { DiagnosisEntry } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Feedback';
import { Dialog, DialogContent } from '@/components/ui/Dialog';

/**
 * The pre-launch gate.
 *
 * 1.0 asked before starting an instance when the preflight found a blocking error
 * or (under the `warn` guardrail) a warning. 2.0 kept the diagnosis call but
 * rendered the result **inline** and `return`ed on a blocking check — which means
 * the launch silently did nothing. The user pressed "Launch", got a paragraph of
 * text they might not connect to the click, and no instance. `preflight.*` (six
 * keys) was ported into both dictionaries and left unread.
 *
 * Three rules this keeps from 1.0, each for a reason:
 *
 * 1. **A failed preflight does not block.** `diagnose` itself can fail (backend
 *    restarting, timeout); that is not evidence the launch is bad. The instance
 *    start path re-validates and reports its own error.
 * 2. **Blocking is decided by the backend.** `guardrail: 'strict'` folds warnings
 *    into `blocking` server-side; re-deriving that here would let the two disagree
 *    the moment the config changes.
 * 3. **"Launch anyway" only appears for warnings.** A blocking error has no
 *    override — the launch would fail, so offering it would just produce a more
 *    confusing failure later.
 *
 * Lives under `components/launch/` because more than one surface launches an
 * instance (the parameter editor, the model picker, a preset's "launch now"), and
 * each must ask the same question. It used to live inside the dashboard page,
 * which made every other caller import from a page it did not otherwise use.
 */
export interface PreflightOutcome {
  proceed: boolean;
}

/**
 * Run the preflight and, when it needs a decision, show a dialog.
 *
 * Returns a promise the caller awaits **before** creating the instance, so the
 * launch form stays mounted underneath and a cancel costs nothing.
 */
export function usePreflightGate(options: { onOpenGuide?: () => void } = {}): {
  /** Resolves `true` when the launch should proceed. */
  check: (body: Record<string, unknown>, runtimeId?: string) => Promise<boolean>;
  /** Mount this once, next to the form that calls `check`. */
  element: React.ReactNode;
} {
  const { onOpenGuide } = options;
  const [pending, setPending] = useState<{
    entries: DiagnosisEntry[];
    blocked: boolean;
    resolve: (outcome: boolean) => void;
  } | null>(null);
  /** Guards against a second dialog while one is open (double-clicked Launch). */
  const busy = useRef(false);

  const check = useCallback(
    async (body: Record<string, unknown>, runtimeId?: string): Promise<boolean> => {
      if (busy.current) return false;
      busy.current = true;
      let entries: DiagnosisEntry[];
      let blocked: boolean;
      try {
        const result = await instancesApi.diagnose({
          params: body,
          runtime_id: runtimeId || undefined,
        });
        const blocking = result.blocking ?? [];
        const warnings = result.warnings ?? [];
        // The backend owns the strictness decision: `guardrail: 'strict'` puts
        // warnings into `blocking` before this code ever sees them.
        blocked = blocking.length > 0;
        entries = [...blocking, ...warnings];
      } catch (error) {
        // Rule 1: a diagnostic failure is not a launch defect.
        busy.current = false;
        void error;
        return true;
      } finally {
        busy.current = false;
      }

      if (entries.length === 0) return true;
      return new Promise<boolean>((resolve) => {
        setPending({ entries, blocked, resolve });
      });
    },
    [],
  );

  const settle = (proceed: boolean) => {
    pending?.resolve(proceed);
    setPending(null);
  };

  const element = (
    <Dialog open={Boolean(pending)} onOpenChange={(next) => (next ? undefined : settle(false))}>
      {pending ? (
        <DialogContent
          title={translate(pending.blocked ? 'preflight.blockedTitle' : 'preflight.warnTitle')}
          size="md"
        >
          <div className="flex flex-col gap-3 p-5" data-testid="preflight-dialog">
            <p className="text-[length:var(--text-sm)] text-[var(--text-secondary)]">
              {translate(pending.blocked ? 'preflight.blockedIntro' : 'preflight.warnIntro')}
            </p>
            <ul className="flex flex-col gap-2">
              {pending.entries.map((entry) => (
                <li
                  key={`${entry.code}-${entry.message.slice(0, 24)}`}
                  className="rounded-[var(--radius-md)] border border-[var(--border)] p-2.5"
                >
                  <p className="flex items-center gap-1.5 text-[length:var(--text-xs)] font-medium">
                    <Badge
                      tone={
                        entry.severity === 'error'
                          ? 'danger'
                          : entry.severity === 'warning'
                            ? 'warning'
                            : 'info'
                      }
                      dot
                    >
                      {translate(`diag.severity.${entry.severity}`)}
                    </Badge>
                    {localizeCode(entry.code, 'title')}
                  </p>
                  {/* The backend's own detail is evidence — shown verbatim so it can
                      be searched for in the log, never translated. */}
                  <p className="mt-1 break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {entry.message}
                  </p>
                  {localizeCode(entry.code, 'fix') ? (
                    <p className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
                      <span className="font-medium">{translate('diag.fixLabel')}</span>
                      {localizeCode(entry.code, 'fix')}
                    </p>
                  ) : null}
                </li>
              ))}
            </ul>
            <div className="flex flex-wrap justify-end gap-2">
              {/*
                "Open guide" on a **blocked** result: 1.0's button, and the only
                useful action when the launch cannot proceed. A blocked check names
                what is wrong, but the fix usually needs the setup page (where the
                per-GPU build table and the model-directory field live), and sending
                the user back to the form they just failed to submit would be a loop.
                `preflight.openGuide` was ported from 1.0 and never rendered.
              */}
              {pending.blocked && onOpenGuide ? (
                <Button
                  variant="secondary"
                  size="sm"
                  data-testid="preflight-open-guide"
                  onClick={() => {
                    onOpenGuide();
                    settle(false);
                  }}
                >
                  {translate('preflight.openGuide')}
                </Button>
              ) : null}
              <Button variant="secondary" size="sm" onClick={() => settle(false)}>
                {translate('app.cancel')}
              </Button>
              {!pending.blocked ? (
                <Button
                  variant="primary"
                  size="sm"
                  data-testid="preflight-launch-anyway"
                  onClick={() => settle(true)}
                >
                  {translate('preflight.launchAnyway')}
                </Button>
              ) : null}
            </div>
          </div>
        </DialogContent>
      ) : null}
    </Dialog>
  );

  return { check, element };
}

/**
 * `diag.<code>.title` / `diag.<code>.fix`, falling back to the raw code.
 *
 * A code with no translation must show as the code, not as a raw i18n key: the
 * code is at least searchable, while `diag.foo.title` on screen is noise that looks
 * like a bug in the app rather than a gap in the copy.
 */
function localizeCode(code: string, part: 'title' | 'fix'): string {
  const key = `diag.${code}.${part}`;
  const text = translate(key);
  if (text === key) return part === 'title' ? code : '';
  return text;
}
