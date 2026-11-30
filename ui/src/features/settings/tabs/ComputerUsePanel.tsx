import { useState } from 'react';
import { toast } from 'sonner';
import { Monitor, MousePointerClick, ShieldAlert } from 'lucide-react';
import { computerUseApi } from '@/lib/api';
import { translate, localizeBackendError } from '@/lib/i18n';
import { Button } from '@/components/ui/Button';
import { Field, Input } from '@/components/ui/Input';
import { Badge, SectionHeader } from '@/components/ui/Feedback';

/**
 * Computer use: look at the screen, then approve one input at a time.
 *
 * **The approval is per action, and it is a separate click from the capture.** That
 * is deliberate: seeing the screen and clicking on it are different permissions, and
 * a panel that fused them would let a model that can look also act. AGENTS §2.37
 * makes the same point for the agent tools — a pending action parks, it never
 * auto-runs.
 *
 * The panel never sends `approved: true` without a human click, and the click always
 * happens **after** the screenshot it is based on: approving a coordinate without
 * seeing what is under it is not informed consent.
 */
export function ComputerUsePanel() {
  const [screen, setScreen] = useState<{
    width: number;
    height: number;
    png_base64: string;
    process: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [point, setPoint] = useState<{ x: number; y: number } | null>(null);
  const [text, setText] = useState('');
  const [keys, setKeys] = useState('');
  /** Set once the user has chosen an action; the next click approves it. */
  const [pending, setPending] = useState<Record<string, unknown> | null>(null);

  const capture = async () => {
    setBusy(true);
    setPending(null);
    setPoint(null);
    try {
      const shot = await computerUseApi.capture();
      setScreen(shot);
    } catch (error) {
      // A 403 here is the feature working: the foreground app is blocked or not on
      // the allow-list, and the message says which.
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      setScreen(null);
    } finally {
      setBusy(false);
    }
  };

  const approve = async () => {
    if (!pending) return;
    setBusy(true);
    try {
      await computerUseApi.act({ action: pending, approved: true });
      toast.success(translate('computer.executed'));
      setPending(null);
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  /** Map a click on the <img> to the capture's own pixel space. */
  const onImageClick = (event: React.MouseEvent<HTMLImageElement>) => {
    if (!screen) return;
    const box = event.currentTarget.getBoundingClientRect();
    // The image is scaled to fit; the backend validates against capture pixels, so
    // the scale factor has to be undone here or every click lands somewhere else.
    const x = Math.round(((event.clientX - box.left) / box.width) * screen.width);
    const y = Math.round(((event.clientY - box.top) / box.height) * screen.height);
    setPoint({ x, y });
    setPending({ kind: 'click', x, y });
  };

  return (
    <div className="flex flex-col gap-4">
      <SectionHeader title={translate('computer.title')} description={translate('computer.subtitle')} />

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          size="sm"
          data-testid="computer-capture"
          loading={busy && !pending}
          onClick={() => void capture()}
        >
          <Monitor size={13} aria-hidden="true" />
          {translate('computer.capture')}
        </Button>
        {screen ? (
          <>
            <Badge tone="info" dot>
              {screen.width}×{screen.height}
            </Badge>
            <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
              {translate('computer.currentApp')}: <span className="font-mono">{screen.process || '—'}</span>
            </span>
          </>
        ) : null}
      </div>

      <p className="flex items-start gap-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        <ShieldAlert size={12} aria-hidden="true" className="mt-0.5 shrink-0" />
        {translate('computer.blockedHint')}
      </p>

      {screen ? (
        <div className="flex flex-col gap-3">
          {/*
            Clicking the image selects a point and stages a click; it does not send
            anything. The staged action is shown below with its own Approve button.
          */}
          <img
            src={`data:image/png;base64,${screen.png_base64}`}
            alt={translate('computer.title')}
            data-testid="computer-screen"
            onClick={onImageClick}
            className="max-h-[28rem] w-full cursor-crosshair rounded-[var(--radius-md)] border border-[var(--border)] object-contain"
          />

          {point ? (
            <p className="text-[length:var(--text-2xs)] tnum text-[var(--text-secondary)]">
              <MousePointerClick size={12} aria-hidden="true" className="me-1 inline" />
              {translate('computer.click')} ({point.x}, {point.y})
            </p>
          ) : null}

          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={translate('computer.type')} htmlFor="computer-text">
              <Input
                id="computer-text"
                value={text}
                onChange={(event) => setText(event.target.value)}
              />
            </Field>
            <Field label={translate('computer.key')} htmlFor="computer-keys">
              <Input
                id="computer-keys"
                value={keys}
                onChange={(event) => setKeys(event.target.value)}
                placeholder="ctrl+s"
              />
            </Field>
          </div>

          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              size="sm"
              disabled={!text.trim()}
              data-testid="computer-stage-type"
              onClick={() => setPending({ kind: 'type', text: text.trim() })}
            >
              {translate('computer.type')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              disabled={!keys.trim()}
              data-testid="computer-stage-key"
              onClick={() =>
                setPending({
                  kind: 'key',
                  keys: keys
                    .split('+')
                    .map((part) => part.trim())
                    .filter(Boolean),
                })
              }
            >
              {translate('computer.key')}
            </Button>
          </div>

          {pending ? (
            <div
              data-testid="computer-approval"
              className="flex flex-wrap items-center gap-2 rounded-[var(--radius-md)] border border-[var(--warning)]/50 bg-[var(--warning-subtle)] px-2.5 py-2"
            >
              <span className="flex-1 font-mono text-[length:var(--text-2xs)] text-[var(--warning)]">
                {JSON.stringify(pending)}
              </span>
              <Button size="sm" variant="ghost" onClick={() => setPending(null)}>
                {translate('computer.deny')}
              </Button>
              <Button
                size="sm"
                variant="primary"
                data-testid="computer-approve"
                loading={busy}
                onClick={() => void approve()}
              >
                {translate('computer.approve')}
              </Button>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
