import { useRef, useState } from 'react';
import { ShieldAlert } from 'lucide-react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/Button';
import { useUiStore } from '@/lib/stores/ui';
import { toolDisplay } from '@/features/tools/toolLabels';
import type { RunApprovalItem } from '@/features/chat/projectRun';

export type { RunApprovalItem };

export type RunApprovalChoice = 'allow_once' | 'allow_session' | 'deny';

export interface RunApprovalDecisionInput {
  approval_id: string;
  decision: RunApprovalChoice;
}

export interface RunApprovalPanelProps {
  items: RunApprovalItem[];
  onDecide: (decisions: RunApprovalDecisionInput[]) => Promise<void> | void;
  busy?: boolean;
  /** Optional escape hatch that cancels the whole server run. */
  onCancelRun?: () => void;
}

const SESSION_WRITE_TOOLS = new Set(['write_file', 'edit_file', 'create_directory']);

/** Only routine directory writes at non-high risk get batch session trust. */
export function canBatchSessionAllow(item: RunApprovalItem): boolean {
  return SESSION_WRITE_TOOLS.has(item.tool) && item.risk !== 'high';
}

function riskLabel(risk: string): string {
  const known = risk === 'normal' || risk === 'write' || risk === 'command' || risk === 'high';
  return known ? translate(`agent.risk.${risk}`) : risk || translate('agent.risk.high');
}

/**
 * Compact target summary shown above the fold.
 *
 * `run_command` deliberately returns no command line: joining `argv` into a shell
 * string suggests shell syntax that `shell=False` execution never uses (§2.37,
 * §2.75). Full `argv`/arguments live in the collapsed `<details>` block.
 */
function keyArgumentLine(item: RunApprovalItem): string {
  if (item.tool === 'run_command') return '';
  const args = item.arguments;
  if (typeof args.path === 'string' && args.path) return args.path;
  if (typeof args.query === 'string' && args.query) return args.query;
  if (typeof args.url === 'string' && args.url) return args.url;
  return '';
}

/**
 * Unified approval surface for one server-side Agent run.
 *
 * Lives above the composer (rendered by `ChatThread`) rather than as synthetic
 * transcript messages. Every item maps to a real `approval_id` on the run, and all
 * buttons funnel into `agentApi.approveBatch` via `onDecide`. An in-flight ref
 * lock plus `disabled` prevents double submission.
 */
export function RunApprovalPanel({ items, onDecide, busy = false, onCancelRun }: RunApprovalPanelProps) {
  const inFlightRef = useRef(false);
  const [localBusy, setLocalBusy] = useState(false);
  const locale = useUiStore((state) => state.locale);
  const locked = busy || localBusy;

  const submit = async (decisions: RunApprovalDecisionInput[]) => {
    if (inFlightRef.current || busy || decisions.length === 0) return;
    inFlightRef.current = true;
    setLocalBusy(true);
    try {
      await onDecide(decisions);
    } finally {
      inFlightRef.current = false;
      setLocalBusy(false);
    }
  };

  if (items.length === 0) return null;

  return (
    <section
      data-testid="run-approval-panel"
      aria-label={translate('chat.runApprovalTitle', { count: items.length })}
      className="mx-auto mb-2 w-full max-w-[var(--thread-max)] overflow-hidden rounded-[var(--radius-md)] border border-[var(--accent)] bg-[var(--surface)] shadow-[var(--shadow-pop)]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border)] bg-[var(--accent-subtle)] px-3 py-2">
        <div className="flex items-center gap-1.5 text-[length:var(--text-xs)] font-semibold text-[var(--accent-text)]">
          <ShieldAlert size={14} aria-hidden="true" />
          <span>{translate('chat.runApprovalTitle', { count: items.length })}</span>
        </div>
      </div>

      <ul className="flex max-h-[18rem] flex-col divide-y divide-[var(--border)] overflow-y-auto">
        {items.map((item) => {
          const planInfo = item.preview?.plan as { ok?: unknown; reason?: unknown } | undefined;
          const reason =
            item.preview && item.preview.ok === false && typeof item.preview.reason === 'string'
              ? item.preview.reason
              : planInfo && planInfo.ok === false && typeof planInfo.reason === 'string'
                ? planInfo.reason
                : null;
          const detailLine = keyArgumentLine(item);
          const displayName = toolDisplay(item.tool, locale).name || item.tool || 'tool';
          return (
            <li
              key={item.approvalId}
              data-testid="run-approval-item"
              data-approval-id={item.approvalId}
              data-tool={item.tool}
              className="flex flex-col gap-1.5 px-3 py-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <span className="text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                    {displayName}
                  </span>
                  <span
                    data-testid="run-approval-item-risk"
                    className={cn(
                      'rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-1.5 py-[1px]',
                      'text-[length:var(--text-2xs)] text-[var(--text-tertiary)]',
                    )}
                  >
                    {riskLabel(item.risk)}
                  </span>
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={locked}
                    data-testid="run-approval-item-deny"
                    onClick={() =>
                      void submit([{ approval_id: item.approvalId, decision: 'deny' }])
                    }
                  >
                    {translate('chat.toolDeny')}
                  </Button>
                  {canBatchSessionAllow(item) ? (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={locked}
                      data-testid="run-approval-item-allow-session"
                      onClick={() =>
                        void submit([{ approval_id: item.approvalId, decision: 'allow_session' }])
                      }
                    >
                      {translate('chat.toolApproveSession')}
                    </Button>
                  ) : null}
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={locked}
                    data-testid="run-approval-item-allow"
                    onClick={() =>
                      void submit([{ approval_id: item.approvalId, decision: 'allow_once' }])
                    }
                  >
                    {translate('chat.toolApprove')}
                  </Button>
                </div>
              </div>
              <p className="text-[length:var(--text-xs)] text-[var(--text-secondary)]">
                {item.summary}
              </p>
              {detailLine ? (
                <p className="truncate font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]" title={detailLine}>
                  {detailLine}
                </p>
              ) : null}
              {reason ? (
                <p data-testid="run-approval-item-reason" className="text-[length:var(--text-2xs)] text-[var(--danger)]">
                  {reason}
                </p>
              ) : null}
              <details className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                <summary className="cursor-pointer select-none">
                  {translate('chat.runApprovalArguments')}
                </summary>
                <pre className="mt-1 max-h-40 overflow-auto rounded-[var(--radius-sm)] bg-[var(--surface-sunken)] p-2 font-mono text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
                  {JSON.stringify(item.arguments, null, 2)}
                </pre>
              </details>
            </li>
          );
        })}
      </ul>
      <footer className="border-t border-[var(--border)] bg-[var(--surface)] px-3 py-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            variant="primary"
            size="sm"
            disabled={locked}
            loading={localBusy}
            data-testid="run-approval-approve-all"
            onClick={() =>
              void submit(
                items.map((item) => ({ approval_id: item.approvalId, decision: 'allow_once' })),
              )
            }
          >
            {translate('chat.runApprovalAllowOnceAll')}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={locked}
            title={translate('chat.runApprovalSessionScopeHint')}
            data-testid="run-approval-allow-session-writes"
            onClick={() =>
              void submit(
                items.map((item) => ({
                  approval_id: item.approvalId,
                  decision: canBatchSessionAllow(item) ? 'allow_session' : 'allow_once',
                })),
              )
            }
          >
            {translate('chat.runApprovalAllowSessionWrites')}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={locked}
            data-testid="run-approval-deny-all"
            onClick={() =>
              void submit(items.map((item) => ({ approval_id: item.approvalId, decision: 'deny' })))
            }
          >
            {translate('chat.runApprovalDenyAll')}
          </Button>
          {onCancelRun ? (
            <Button
              variant="ghost"
              size="sm"
              disabled={locked}
              data-testid="run-approval-cancel-run"
              onClick={onCancelRun}
            >
              {translate('chat.runApprovalCancelRun')}
            </Button>
          ) : null}
        </div>
      </footer>
    </section>
  );
}
