import { useState } from 'react';
import { toast } from 'sonner';
import { Download } from 'lucide-react';
import { modelsApi } from '@/lib/api';
import { translate, localizeBackendError } from '@/lib/i18n';
import { formatBytes } from '@/lib/utils';
import { Button } from '@/components/ui/Button';
import { Dialog, DialogContent } from '@/components/ui/Dialog';
import { Field, Input } from '@/components/ui/Input';

/**
 * Download one model file from a URL the user types.
 *
 * **No catalogue, no mirror list.** The address is the user's, which is what makes
 * "where did these bytes come from" answerable; the launcher only checks that it can
 * fetch from it safely.
 *
 * The dialog shows the digest the backend computed after the transfer, because that
 * is a fact the user can verify against the publisher's checksum. It does not say
 * "verified" — the launcher verified that the bytes match *what arrived*, not that
 * they are the file the publisher intended. Saying otherwise would be a claim the
 * protocol cannot support.
 *
 * The job runs as one request and the dialog waits: a multi-gigabyte transfer that
 * was started and then forgotten is a worse failure than a modal that blocks the
 * sheet until it finishes. Cancelling writes a marker the backend reads between
 * chunks, so a transfer can be stopped from here.
 */
export function DownloadDialog({
  open,
  onClose,
  onFinished,
}: {
  open: boolean;
  onClose: () => void;
  /** Called after a successful transfer so the model list can refresh. */
  onFinished: () => void;
}) {
  const [url, setUrl] = useState('');
  /**
   * The digest from the publisher, if the user has one.
   *
   * Optional, and the distinction it makes is the point: with a digest the backend
   * **compares** it and refuses a mismatch, so the result can honestly say
   * "verified". Without one the digest is only computed — a fact the user can
   * check, not a claim this program can support.
   */
  const [digest, setDigest] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{
    name: string;
    path: string;
    bytes: number;
    sha256: string;
    sha256_verified?: boolean;
  } | null>(null);

  /**
   * The file name the backend will use, derived the same way it derives it.
   *
   * Audit M21: this was `url.split('/').pop()`, which keeps the query string — a
   * perfectly normal model URL like `…/model.gguf?download=true` produced the name
   * `model.gguf?download=true`, the backend refused it ("must be a .gguf file
   * name"), and the cancel request 400'd. The user could not stop a running
   * multi-gigabyte download *because of the URL syntax*.
   *
   * Stripping the query/fragment and taking the basename mirrors
   * `api/models.py::_download_target` (`rsplit('/')[-1].split('?')[0]` + `Path().name`).
   */
  const targetName = (source: string): string => {
    const trimmed = source.trim();
    const withoutQuery = trimmed.split('#')[0]?.split('?')[0] ?? '';
    const last = withoutQuery.split('/').pop() ?? '';
    // Windows/POSIX separators both appear in copy-pasted URLs.
    return last.split('\\').pop() ?? last;
  };

  /**
   * A download is tracked **independently of the request**.
   *
   * The request has a long but finite timeout (~3 hours). When it expired, `busy`
   * flipped to false, the cancel button disappeared with it, and the backend kept
   * downloading — the user had lost the only control over a transfer that was still
   * running. `downloading` is cleared only by success, by an explicit cancel, or by
   * the user dismissing the dialog, so the button survives a request timeout.
   */
  const [downloading, setDownloading] = useState(false);

  const start = async () => {
    const source = url.trim();
    if (!source) return;
    setBusy(true);
    setDownloading(true);
    setResult(null);
    try {
      const expected = digest.trim();
      const done = await modelsApi.download(source, expected || undefined);
      setResult(done);
      toast.success(translate('models.downloadDone', { name: done.name }));
      onFinished();
    } catch (error) {
      // The backend's own reason, not a generic failure: "the downloader is
      // disabled" and "the source is not a usable URL" are different actions.
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      // A timeout says nothing about the transfer: the backend may still be
      // running, so the cancel control has to stay. Only a rejected request
      // (4xx/5xx) means nothing is in flight.
      if (!(error instanceof Error) || !/\b(timeout|timed out|aborted)\b/i.test(error.message)) {
        setDownloading(false);
      }
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    // The name is the target file's name, which the backend derives from the URL, so
    // it has to be sent back for the marker to land next to the right `.part` file.
    const name = targetName(url);
    if (!name) return;
    try {
      await modelsApi.cancelDownload(name);
      setDownloading(false);
      toast.info(translate('models.downloadCancelling'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? undefined : onClose())}>
      <DialogContent title={translate('models.downloadTitle')} description={translate('models.downloadHint')}>
        <div className="flex flex-col gap-3">
          {/*
            **Where models come from, and what to look for.**

            Reported as "you added a model downloader but the front end is empty —
            where does it download from, which models, how would I choose one?".
            The honest answers are: from **any** direct `.gguf` link you paste
            (there is no built-in catalogue — `docs/OFFLINE.md` requires that "where
            did these bytes come from" has an answer the user typed), over https for
            any host, and http only for loopback. That is a rule set, not guidance,
            so the steps below turn it into something actionable without shipping a
            mirror list.
          */}
          <details
            className="rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-2"
            data-testid="model-download-guide"
          >
            <summary className="cursor-pointer text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
              {translate('models.downloadGuideTitle')}
            </summary>
            <ol className="mt-2 flex list-decimal flex-col gap-1.5 pl-4 text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
              <li>{translate('models.downloadGuideStep1')}</li>
              <li>{translate('models.downloadGuideStep2')}</li>
              <li>{translate('models.downloadGuideStep3')}</li>
              <li>{translate('models.downloadGuideStep4')}</li>
            </ol>
            <p className="mt-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
              {translate('models.downloadGuideNote')}
            </p>
          </details>

          <Field label={translate('models.downloadSource')} htmlFor="model-download-url">
            <Input
              id="model-download-url"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              placeholder={translate('models.downloadSourcePh')}
              className="font-mono"
              disabled={busy}
              data-testid="model-download-url"
            />
          </Field>

          {/*
            Optional digest. Filled in, the backend compares it and a mismatch
            leaves no file; empty, the digest is only reported. The copy below
            changes with the result for exactly that reason.
          */}
          <Field
            label={translate('models.downloadDigest')}
            hint={translate('models.downloadDigestHelp')}
            htmlFor="model-download-sha-input"
          >
            <Input
              id="model-download-sha-input"
              value={digest}
              onChange={(event) => setDigest(event.target.value)}
              placeholder={translate('models.downloadDigestPh')}
              className="font-mono"
              disabled={busy}
              data-testid="model-download-digest"
            />
          </Field>

          <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('models.downloadVerified')}
          </p>

          {result ? (
            <dl className="grid gap-1 rounded-[var(--radius-md)] border border-[var(--border)] p-2 text-[length:var(--text-2xs)]">
              <div className="flex justify-between gap-3">
                <dt className="text-[var(--text-tertiary)]">{translate('models.downloadFile')}</dt>
                <dd className="truncate font-mono">{result.name}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-[var(--text-tertiary)]">{translate('models.fileSize')}</dt>
                <dd className="tnum">{formatBytes(result.bytes)}</dd>
              </div>
              <div className="flex flex-col gap-0.5">
                <dt className="text-[var(--text-tertiary)]">SHA-256</dt>
                <dd className="break-all font-mono" data-testid="model-download-sha">
                  {result.sha256}
                </dd>
                {/*
                  "Matches the digest you supplied" is only printed when the backend
                  actually compared one. `sha256_verified` exists precisely so this
                  line cannot claim more than the transfer proved.
                */}
                <dd
                  data-testid="model-download-sha-state"
                  className={
                    result.sha256_verified
                      ? 'text-[var(--success)]'
                      : 'text-[var(--text-tertiary)]'
                  }
                >
                  {translate(
                    result.sha256_verified
                      ? 'models.downloadDigestMatched'
                      : 'models.downloadDigestUnchecked',
                  )}
                </dd>
              </div>
            </dl>
          ) : null}

          <div className="flex justify-end gap-2">
            {/*
              `downloading`, not `busy`: after a request timeout `busy` is false while
              the backend may still be writing bytes (audit M21). Hiding the only
              control that can stop it is how a timeout turns into an unstoppable
              download.
            */}
            {downloading ? (
              <Button variant="dangerGhost" size="sm" data-testid="model-download-cancel" onClick={() => void cancel()}>
                {translate('common.cancel')}
              </Button>
            ) : null}
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                // Closing is the user saying "I am done here". If a transfer is
                // still in flight we ask the backend to stop it first — leaving it
                // running with no visible control is the defect above.
                if (downloading) void cancel();
                onClose();
              }}
              disabled={busy}
            >
              {translate('common.close')}
            </Button>
            <Button
              variant="primary"
              size="sm"
              data-testid="model-download-start"
              loading={busy}
              disabled={!url.trim()}
              onClick={() => void start()}
            >
              <Download size={13} aria-hidden="true" />
              {translate('models.downloadStart')}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
