import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useVirtualizer } from '@tanstack/react-virtual';
import { useRef } from 'react';
import { FolderOpen, Download, RefreshCw, Search } from 'lucide-react';
import { useUiStore } from '@/lib/stores/ui';
import { useHandoffStore } from '@/lib/stores/handoff';
import { instancesApi, modelsApi, systemApi } from '@/lib/api';
import type { ModelEntry } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { toast } from 'sonner';
import { cn, formatBytes } from '@/lib/utils';
import { Badge, EmptyState, ErrorState, LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { ManifestEditor } from '@/features/models/ManifestEditor';
import { DownloadDialog } from '@/features/models/DownloadDialog';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { usePreflightGate } from '@/components/launch/PreflightGate';
import { withoutLauncherOwnedKeys } from '@/features/params/dependencies';
import { rememberLaunchedInstance } from '@/features/chat/queries';
import {
  instanceWaitFailureMessages,
  isAbortedInstanceWait,
  waitForInstanceReady,
} from '@/lib/instanceWait';

/**
 * Model library.
 *
 * The list is **virtualized**: a model folder routinely holds hundreds of GGUF files,
 * and rendering every row with its capability badges made the page stutter in 1.0. Only
 * the rows in view are mounted.
 *
 * Capability data has two costs, and the page keeps them separate (a 1.0 lesson worth
 * preserving): the scan attaches a cheap summary per file (native context, quantisation,
 * whether it is an mmproj/draft head), while identifying what companion files *are*
 * requires reading each one's header and happens only for the selected model. The list
 * never pays that price per row.
 */
export function ModelsPage() {
  const navigate = useUiStore((state) => state.navigate);
  const client = useQueryClient();
  const config = useQuery({ queryKey: ['system', 'config'], queryFn: systemApi.getConfig });
  const directory = String(config.data?.default_model_dir ?? '');

  const [search, setSearch] = useState('');
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [downloadOpen, setDownloadOpen] = useState(false);
  const [launchingPath, setLaunchingPath] = useState<string | null>(null);
  /** Backend `error_message` (+ diagnosis) of a failed load, shown in the detail panel. */
  const [launchError, setLaunchError] = useState<{ path: string; message: string } | null>(null);
  /** Cancels a load that is still waiting when the page unmounts. */
  const launchAbortRef = useRef<AbortController | null>(null);
  useEffect(() => () => launchAbortRef.current?.abort(), []);
  const preflight = usePreflightGate({ onOpenGuide: () => navigate('help') });
  /** Off by default in `DEFAULT_CONFIG`; the button only appears when it is on. */
  const downloadEnabled = config.data?.model_download_enabled === true;

  /**
   * Launch a model straight from the library.
   *
   * The label has always said "Load now" while the handler only opened the
   * parameter editor — a promise the button did not keep, and part of why a launch
   * always left the user on a different screen than the conversation.
   *
   * Two paths, and the distinction matters:
   *
   * - **No stored settings for this model yet** → open the editor with the model
   *   handed over. There is nothing to launch blind; the editor restores nothing
   *   and the user picks context length and layers, which is exactly the first-run
   *   decision.
   * - **Stored settings exist** → run the same preflight the editor runs and POST
   *   them, then land in chat. A blocked preflight opens the editor instead, so
   *   the problem is visible and fixable rather than reported as a toast over a
   *   screen with no controls.
   */
  const launchNow = async (model: ModelEntry) => {
    if (launchingPath) return;
    setLaunchError(null);
    setLaunchingPath(model.path);
    const abort = new AbortController();
    launchAbortRef.current?.abort();
    launchAbortRef.current = abort;
    try {
      let stored: Awaited<ReturnType<typeof modelsApi.defaults>> | null = null;
      try {
        stored = await modelsApi.defaults(model.path);
      } catch {
        stored = null;
      }
      const hasStored = Boolean(
        stored && Object.values(stored.sources ?? {}).includes('user'),
      );
      if (!hasStored) {
        useHandoffStore.getState().requestModel(model.path);
        navigate('params');
        return;
      }
      /*
        A stored per-model file written before the launch-path fix may still carry
        `port` (and the other launcher-owned keys). Passing it through here keeps
        such a file from pinning the port again — the backend reads an absent
        `port` as "auto-allocate from `instance_port_start`".
      */
      const body = {
        ...withoutLauncherOwnedKeys(stored?.params ?? {}),
        model: model.path,
      };
      /*
        A model's remembered runtime travels with its launch: a quant that only one
        build accepts (e.g. a fork build for a non-standard ggml type) must start on
        that build again, not fall back to the default preference.
      */
      const runtimeId =
        typeof stored?.runtime_id === 'string' ? stored.runtime_id.trim() : '';
      if (!(await preflight.check(body, runtimeId || undefined))) {
        useHandoffStore.getState().requestModel(model.path);
        navigate('params');
        return;
      }
      /*
        The create response is only `starting`; the model is usable when the backend
        reports `running` (llama-server answered `/health`). The handoff, navigation
        and success toast all wait for that — a failed, stopped or timed-out load
        stays in the library with its real error and diagnosis.
      */
      const created = await instancesApi.create({
        params: body,
        ...(runtimeId ? { runtime_id: runtimeId } : {}),
      });
      const instance = await waitForInstanceReady(created.id, { signal: abort.signal });
      if (abort.signal.aborted) return;
      /*
        Same handoff as the parameter editor: the chat page's instance list may still
        be a pre-launch cache, so it needs the launch response itself and a cache
        seed to select the model that just started.
      */
      rememberLaunchedInstance(client, instance);
      useHandoffStore.getState().requestChatInstance(instance);
      navigate('chat');
      toast.success(
        translate('dash.launched', {
          name: instance.name || model.filename,
          port: String(instance.port ?? '—'),
        }),
      );
    } catch (error) {
      // A cancelled wait (page unmounted) is not a failure.
      if (isAbortedInstanceWait(error) || abort.signal.aborted) return;
      const { summary, detail } = instanceWaitFailureMessages(error);
      setLaunchError({ path: model.path, message: detail });
      toast.error(summary);
    } finally {
      if (launchAbortRef.current === abort) launchAbortRef.current = null;
      setLaunchingPath(null);
    }
  };

  const scan = useQuery({
    queryKey: ['models', 'scan', directory],
    queryFn: () => modelsApi.scan(directory, true, true),
    enabled: Boolean(directory),
    staleTime: 60_000,
  });

  const models = useMemo(() => {
    const list = scan.data?.models ?? [];
    const needle = search.trim().toLowerCase();
    const filtered = needle
      ? list.filter(
          (model) =>
            model.filename.toLowerCase().includes(needle) ||
            (model.quant ?? '').toLowerCase().includes(needle) ||
            (model.manifest?.model_key ?? '').toLowerCase().includes(needle),
        )
      : list;
    // Companion files are not loadable models; keep them out of the primary list.
    return filtered.filter((model) => !model.capabilities?.is_mmproj && !model.capabilities?.is_draft);
  }, [scan.data, search]);

  const selected = models.find((model) => model.path === selectedPath) ?? models[0] ?? null;

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const virtualizer = useVirtualizer({
    count: models.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 44,
    overscan: 12,
  });

  if (!directory) {
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center p-6">
        <EmptyState
          icon={<FolderOpen size={20} />}
          title={translate('models.noDir')}
          description={translate('models.noDirSub')}
          action={
            <Button variant="primary" onClick={() => navigate('settings')}>
              {translate('settings.modelDir')}
            </Button>
          }
        />
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <div className="border-b border-[var(--border)] px-5 pb-3 pt-4">
        <SectionHeader
          title={translate('nav.models')}
          description={directory}
          action={
            <div className="flex items-center gap-2">
              {/*
                The downloader is hidden unless the backend has it enabled. A button
                that always fails with 403 because the setting is off is worse than
                no button: the user reads it as "the app is broken" rather than "this
                feature is opt-in". `docs/OFFLINE.md` requires the global switch.
              */}
              {downloadEnabled ? (
                <Button
                  variant="secondary"
                  size="sm"
                  data-testid="models-download-open"
                  onClick={() => setDownloadOpen(true)}
                >
                  <Download size={13} aria-hidden="true" />
                  {translate('models.download')}
                </Button>
              ) : null}
              <Button
                variant="secondary"
                size="sm"
                onClick={() => void scan.refetch()}
                loading={scan.isFetching}
              >
                <RefreshCw size={13} aria-hidden="true" />
                {translate('models.rescan')}
              </Button>
            </div>
          }
        />
        <div className="mt-3 flex items-center gap-2">
          <Input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder={translate('models.searchPh')}
            leading={<Search size={13} aria-hidden="true" />}
            className="max-w-md"
          />
          <span className="text-[length:var(--text-2xs)] tnum text-[var(--text-tertiary)]">
            {String(models.length)}
          </span>
        </div>
      </div>

      <div className="flex min-h-0 flex-1">
        <div
          ref={scrollRef}
          className="min-h-0 flex-1 overflow-y-auto"
          data-testid="model-list"
        >
          {scan.isPending ? (
            <LoadingState />
          ) : scan.isError && !scan.data ? (
            <ErrorState
              message={localizeBackendError(scan.error instanceof Error ? scan.error.message : scan.error)}
              action={
                <Button variant="secondary" onClick={() => void scan.refetch()}>
                  {translate('common.retry')}
                </Button>
              }
            />
          ) : models.length === 0 ? (
            /*
              **An empty state that says what to do next.**

              The old copy was "No matching models / try another keyword, or make
              sure .gguf files are in the directory" — accurate and useless. On a
              fresh install the directory *is* empty, so it told the user to confirm
              something they had just been told did not exist, and the downloader
              (behind an opt-in switch in Settings) was invisible. Reported as "the
              front end is empty, there is nothing there".

              Three actions, in the order a new user needs them: choose where models
              live, put one there by hand, or fetch one from a URL they trust.
            */
            <div className="flex flex-col gap-3 px-5 py-8" data-testid="models-empty">
              <EmptyState
                title={search ? translate('models.empty') : translate('models.emptyNoneInstalled')}
                description={search ? undefined : translate('models.emptyNoneInstalledSub')}
              />
              {search ? null : (
                <div className="mx-auto flex max-w-lg flex-col gap-2">
                  <ol className="flex flex-col gap-1.5 text-[length:var(--text-xs)] text-[var(--text-secondary)]">
                    <li>{translate('models.emptyStep1')}</li>
                    <li>{translate('models.emptyStep2')}</li>
                    <li>{translate('models.emptyStep3')}</li>
                  </ol>
                  <div className="flex flex-wrap items-center justify-center gap-2">
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={() => {
                        /*
                          Opening the downloader from here must not require a second
                          trip to Settings first. Two cases, and both are honest:
                          enabled → open the dialog; disabled → say why and where the
                          switch is, instead of a button that 403s.
                        */
                        if (downloadEnabled) {
                          setDownloadOpen(true);
                          return;
                        }
                        toast.info(translate('models.downloadNeedsEnable'));
                      }}
                      data-testid="models-empty-download"
                    >
                      <Download size={13} aria-hidden="true" />
                      {translate('models.emptyDownload')}
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => {
                        // Same destination as the header button: the directory field
                        // lives in the General tab.
                        useUiStore.getState().openSettings('general');
                      }}
                      data-testid="models-empty-settings"
                    >
                      {translate('models.emptyChooseFolder')}
                    </Button>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
              {virtualizer.getVirtualItems().map((item) => {
                const model = models[item.index];
                if (!model) return null;
                return (
                  <div
                    key={model.path}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      transform: `translateY(${item.start}px)`,
                    }}
                  >
                    <ModelRow
                      model={model}
                      active={selected?.path === model.path}
                      onSelect={() => setSelectedPath(model.path)}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <aside className="w-[22rem] shrink-0 overflow-y-auto border-s border-[var(--border)] bg-[var(--panel)] p-4">
          {selected ? (
            <ModelDetail
              model={selected}
              onConfigure={() => {
                useHandoffStore.getState().requestModel(selected.path);
                navigate('params');
              }}
              /*
                "Launch now" really launches when this model has remembered
                settings, and opens the editor when it does not. The old version
                *always* opened the editor despite the label — see `launchNow`.
              */
              onLaunch={() => void launchNow(selected)}
              launching={launchingPath === selected.path}
              launchBusy={launchingPath !== null}
              launchError={launchError?.path === selected.path ? launchError.message : null}
            />
          ) : (
            <EmptyState compact title={translate('models.selectHint')} />
          )}
        </aside>
      </div>

      <DownloadDialog
        open={downloadOpen}
        onClose={() => setDownloadOpen(false)}
        onFinished={() => void scan.refetch()}
      />
    </div>
  );
}

function ModelRow({
  model,
  active,
  onSelect,
}: {
  model: ModelEntry;
  active: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={active ? 'true' : undefined}
      data-testid="model-row"
      className={cn(
        'flex h-11 w-full items-center gap-3 border-b border-[var(--border-faint,var(--border))] px-4 text-start',
        'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
        active ? 'bg-[var(--selected)]' : 'hover:bg-[var(--hover)]',
      )}
    >
      <span className="min-w-0 flex-1 truncate text-[length:var(--text-sm)]" title={model.path}>
        {model.filename}
      </span>
      {model.quant ? <Badge tone="neutral">{model.quant}</Badge> : null}
      <span className="w-20 shrink-0 text-end text-[length:var(--text-2xs)] tnum text-[var(--text-tertiary)]">
        {formatBytes(model.size_bytes)}
      </span>
    </button>
  );
}

function ModelDetail({
  model,
  onConfigure,
  onLaunch,
  launching = false,
  launchBusy = false,
  launchError = null,
}: {
  model: ModelEntry;
  onConfigure: () => void;
  onLaunch: () => void;
  /** This model is loading: preflight + spawn + waiting for `running`. */
  launching?: boolean;
  /** Another model's load is in flight; this row's button must not start a second one. */
  launchBusy?: boolean;
  /** Backend failure (error_message + diagnosis evidence) for this model's last load. */
  launchError?: string | null;
}) {
  const caps = model.capabilities ?? {};
  /*
    `context_length` is the field the route actually sends (`model_summary`).
    `n_ctx_train` was listed first and has never been sent by anything, so it only
    acted as a decoy: the expression worked because of the fallback, and the bad
    name would have silently won the day one route started sending it.
  */
  const nativeContext = Number(caps.context_length ?? 0);
  /*
    A companion file is not a launchable model. 1.0 explained *why* instead of
    offering a button that cannot work; the backend already classifies these.
  */
  const canLaunch = !caps.is_mmproj && !caps.is_draft;

  const copyPath = async () => {
    try {
      await navigator.clipboard.writeText(model.path);
      toast.success(translate('app.copied'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <div>
        <p className="break-anywhere text-[length:var(--text-sm)] font-medium">{model.filename}</p>
        <p className="mt-1 break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {model.path}
        </p>
      </div>

      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-[length:var(--text-2xs)]">
        {/*
          Two different facts were both labelled "Quantization": the first row
          renders `formatBytes(model.size_bytes)`, which is the file size. The
          detail panel therefore showed the same label twice, with a byte count
          under the first.
        */}
        <dt className="text-[var(--text-tertiary)]">{translate('models.fileSize')}</dt>
        <dd className="tnum text-[var(--text)]">{formatBytes(model.size_bytes)}</dd>
        <dt className="text-[var(--text-tertiary)]">{translate('models.quant')}</dt>
        <dd className="text-[var(--text)]">{model.quant ?? '—'}</dd>
        <dt className="text-[var(--text-tertiary)]">{translate('models.ctx')}</dt>
        <dd className="tnum text-[var(--text)]">{nativeContext ? nativeContext.toLocaleString() : '—'}</dd>
        <dt className="text-[var(--text-tertiary)]">{translate('models.arch')}</dt>
        <dd className="text-[var(--text)]">{String(caps.architecture ?? '—')}</dd>
      </dl>

      <div className="flex flex-wrap gap-1.5">
        {caps.has_vision_encoder ? <Badge tone="accent">{translate('models.badgeVision')}</Badge> : null}
        {caps.is_draft ? <Badge tone="info">{translate('models.badgeAssistant')}</Badge> : null}
        {caps.is_mmproj ? <Badge tone="info">mmproj</Badge> : null}
        {model.manifest?.model_key ? <Badge tone="success">{translate('models.manifestKey')}</Badge> : null}
      </div>

      {caps.error ? (
        <p className="rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-2 py-1 text-[length:var(--text-2xs)] text-[var(--warning)]">
          {String(caps.error)}
        </p>
      ) : null}

      {/*
        1.0's two actions, restored: copy the absolute path, and launch this file
        directly. Copying matters because the path is the one thing a user needs in
        a terminal, and selecting text out of a truncated single line does not work.

        `launch now` is hidden for companion files rather than disabled with a
        tooltip: a mmproj or an assistant head genuinely cannot be started on its
        own, and the explanation is more useful than a greyed-out button.
      */}
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" onClick={onConfigure}>
          {translate('models.useInEditor')}
        </Button>
        <Button variant="secondary" data-testid="models-copy-path" onClick={() => void copyPath()}>
          {translate('models.copyPath')}
        </Button>
        {canLaunch ? (
          <Button
            variant="secondary"
            data-testid="models-launch-now"
            loading={launching}
            disabled={launchBusy && !launching}
            onClick={onLaunch}
          >
            {translate('models.launchNow')}
          </Button>
        ) : (
          <p className="self-center text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {caps.is_mmproj
              ? translate('models.mmprojNotLaunchable')
              : translate('models.assistantNotLaunchable')}
          </p>
        )}
      </div>

      {launching ? (
        <p
          data-testid="models-launch-status"
          role="status"
          aria-live="polite"
          className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
        >
          {translate('dash.launching')}
        </p>
      ) : null}

      {launchError ? (
        <div
          data-testid="models-launch-error"
          role="alert"
          className="break-anywhere rounded-[var(--radius-sm)] bg-[var(--danger-subtle)] px-2 py-1 text-[length:var(--text-2xs)] text-[var(--danger)]"
        >
          <span className="font-medium">{translate('dash.launchFailed')}: </span>
          {launchError}
        </div>
      ) : null}

      {/*
        The manifest editor was the missing entrance: seven routes and a full test
        suite existed, and this panel showed only the paragraph that used to live
        below. A manifest is where a model's context length and mmproj pairing are
        recorded next to the file, so it belongs here rather than on a page of its own.
      */}
      <ManifestEditor modelPath={model.path} />
    </div>
  );
}

export default ModelsPage;
