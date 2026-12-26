/**
 * Integration package panel: pick a llama.cpp build output directory, see what it
 * can do, and bind it.
 *
 * The panel is a **report plus one action**. Detection is read-only (it spawns the
 * package's own binaries for `--version`), so showing the matrix before saving
 * costs nothing and catches a wrong directory — the repo root, a model folder —
 * before it becomes a stored record.
 *
 * Three states are kept apart on purpose:
 *
 * * **ready** — launchable here;
 * * **distributable** — ready *and* free of build/runtime gaps, i.e. safe to hand
 *   to someone else;
 * * **unavailable** — the directory is gone.
 *
 * Collapsing them would either hide a real blocker (a missing runtime DLL) or
 * bury the user in warnings about a build that works fine on their own machine.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { Button } from '@/components/ui/Button';
import { PathInput } from '@/components/ui/Input';
import { translate, localizeBackendError } from '@/lib/i18n';
import {
  packagesApi,
  type PackageGap,
  type PackageInterfaceStatus,
  type PackageManifest,
} from '@/lib/api';

const LAYER_ORDER = ['runtime', 'server', 'tool-impl', 'tool-exe', 'media'] as const;

const GAP_ORDER = ['component', 'runtime', 'model', 'build'] as const;

/**
 * A gap's text in the UI language.
 *
 * The backend writes `detail` in Chinese, for the API and the log. The page shows
 * `packages.gapText.<code>` instead and falls back to `detail` only when a code
 * has no translation — which a contract test keeps from happening in either
 * language. `translate` returns the key itself when it finds nothing, and that is
 * the signal used here.
 */
export function gapText(gap: PackageGap): string {
  const params = { ...gap.params };
  // A runtime library's name is translated too; otherwise an English page would
  // read "缺少 … " around an English sentence.
  if (params.name) params.name = translate(`packages.dep.${params.name}`);
  const key = `packages.gapText.${gap.code}`;
  const text = gap.code ? translate(key, params) : key;
  return text === key ? gap.detail : text;
}

function GapList({ manifest }: { manifest: PackageManifest }) {
  const groups = manifest.gaps_by_category ?? {};
  const grouped = GAP_ORDER.map((category) => ({
    category,
    items: groups[category] ?? manifest.gaps.filter((gap) => gap.category === category),
  })).filter((entry) => entry.items.length > 0);

  if (!grouped.length) {
    return (
      <p className="text-[length:var(--text-2xs)] text-[var(--success)]">
        {translate('packages.noGaps')}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-1.5">
      {grouped.map(({ category, items }) => (
        <div key={category}>
          <span className="text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]">
            {translate(`packages.gap.${category}`)}
          </span>
          <ul className="mt-0.5 flex list-disc flex-col gap-0.5 pl-4">
            {items.map((gap, index) => (
              <li
                key={String(gap.key ?? index)}
                data-resolution={gap.resolution || undefined}
                // "Found on PATH" is not a problem on this machine, so it is not
                // worded or styled like something that is missing.
                className={
                  gap.resolution === 'path'
                    ? 'text-[length:var(--text-2xs)] text-[var(--text-secondary)]'
                    : 'text-[length:var(--text-2xs)] text-[var(--text-tertiary)]'
                }
              >
                {gapText(gap)}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

/**
 * An entry point's name in the UI language (`packages.interface.<name>`).
 *
 * The key is built at runtime, so the i18n sweep cannot see it; a test in the
 * backend reconciles the detector's whole name table against both dictionaries.
 * The raw name is the last resort, and reads better than the key itself.
 */
export function interfaceName(name: string): string {
  const key = `packages.interface.${name}`;
  const text = translate(key);
  return text === key ? name : text;
}

/**
 * What the package's entry points are to **this launcher**.
 *
 * A build output directory holds a dozen executables. Most of them are not
 * features of the product — nothing here runs `llama-quantize` or `llama-bench` —
 * and a report that only counts files leaves the user to assume they are. The
 * list says which ones the launcher drives and which it merely found.
 */
export function InterfaceList({ manifest }: { manifest: PackageManifest }) {
  const interfaces = manifest.interfaces ?? [];
  const names = (status: PackageInterfaceStatus) =>
    interfaces
      .filter((row) => row.status === status)
      .map((row) => interfaceName(row.name))
      .join(', ');
  const wired = names('wired');
  const registered = names('registered');

  // A directory with no server has nothing the launcher can drive; the "connected"
  // line is then omitted rather than shown with an empty list.
  if (!wired && !registered) return null;
  return (
    <div data-testid="package-interfaces" className="flex flex-col gap-0.5">
      {wired ? (
        <span data-status="wired">
          {translate('packages.status.wired')}: {wired}
        </span>
      ) : null}
      {registered ? (
        <span data-status="registered">
          {translate('packages.status.registered')}: {registered}
        </span>
      ) : null}
    </div>
  );
}

function PackageSummary({ manifest }: { manifest: PackageManifest }) {
  const counts = manifest.counts ?? {};
  const totalMiB = Math.round((manifest.total_bytes ?? 0) / (1024 * 1024));
  return (
    <div className="flex flex-col gap-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
        <span>{manifest.version ?? translate('packages.unknownVersion')}</span>
        <span>{totalMiB} MiB</span>
        <span>
          {translate('packages.backends')}:{' '}
          {manifest.build_flags.backends.length
            ? manifest.build_flags.backends
                .map((name) => name.replace(/^ggml-/, '').replace(/\.dll$/, ''))
                .join(', ')
            : translate('packages.cpuOnly')}
        </span>
        <span>
          {translate('packages.cpuVariants')}:{' '}
          {manifest.build_flags.cpu_multiversion
            ? manifest.build_flags.cpu_variants
            : translate('packages.cpuSingle')}
        </span>
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
        {LAYER_ORDER.map((layer) => (
          <span key={layer}>
            {translate(`packages.layer.${layer}`)}: {counts[layer] ?? 0}
          </span>
        ))}
      </div>
      <InterfaceList manifest={manifest} />
    </div>
  );
}

export function PackagePanel() {
  const client = useQueryClient();
  const [path, setPath] = useState('');
  const [detected, setDetected] = useState<PackageManifest | null>(null);
  /** Which saved row is expanded, if any — the list omits the per-layer detail. */
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const packages = useQuery({ queryKey: ['packages'], queryFn: packagesApi.list });
  const detail = useQuery({
    queryKey: ['packages', 'detail', expandedId],
    queryFn: () => packagesApi.detail(expandedId as string),
    enabled: Boolean(expandedId),
  });

  const detect = useMutation({
    mutationFn: (target: string) => packagesApi.detect(target),
    onSuccess: (manifest) => setDetected(manifest),
    onError: (error: unknown) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const saveAndBind = useMutation({
    mutationFn: async (target: string) => {
      const manifest = await packagesApi.create(target);
      const bound = await packagesApi.bind(manifest.id);
      return bound;
    },
    onSuccess: async (bound) => {
      setDetected(null);
      setPath('');
      await client.invalidateQueries({ queryKey: ['packages'] });
      await client.invalidateQueries({ queryKey: ['runtimes'] });
      await client.invalidateQueries({ queryKey: ['runtimes', 'preferences'] });
      await client.invalidateQueries({ queryKey: ['params', 'schema'] });
      toast.success(translate('packages.bound', { name: bound.runtime.display_name }));
    },
    onError: (error: unknown) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const remove = useMutation({
    mutationFn: (id: string) => packagesApi.remove(id),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ['packages'] });
      toast.success(translate('packages.removed'));
    },
    onError: (error: unknown) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const list = packages.data?.packages ?? [];

  return (
    <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-5">
      <div>
        <h3 className="text-[length:var(--text-sm)] font-medium text-[var(--text)]">
          {translate('packages.title')}
        </h3>
        <p className="mt-0.5 text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
          {translate('packages.help')}
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <PathInput
          kind="dir"
          value={path}
          onValueChange={setPath}
          placeholder={translate('packages.pickDirectory')}
          prompt={translate('packages.pickDirectory')}
          inputSize="sm"
          className="min-w-0 flex-1"
        />
        <Button
          size="sm"
          variant="secondary"
          loading={detect.isPending}
          disabled={!path.trim()}
          onClick={() => detect.mutate(path.trim())}
        >
          {translate('packages.detect')}
        </Button>
      </div>

      {detected ? (
        <div
          data-testid="package-detected"
          data-ready={detected.ready ? 'true' : 'false'}
          className="flex flex-col gap-2 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-3 py-2"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[length:var(--text-xs)] font-medium text-[var(--text)]">
              {detected.path}
            </span>
            <span
              className={
                detected.ready
                  ? 'text-[length:var(--text-2xs)] text-[var(--success)]'
                  : 'text-[length:var(--text-2xs)] text-[var(--danger)]'
              }
            >
              {detected.ready ? translate('packages.ready') : translate('packages.notReady')}
            </span>
            {detected.ready && !detected.distributable ? (
              <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('packages.notDistributable')}
              </span>
            ) : null}
          </div>
          <PackageSummary manifest={detected} />
          <GapList manifest={detected} />
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="primary"
              loading={saveAndBind.isPending}
              disabled={!detected.ready}
              onClick={() => saveAndBind.mutate(detected.path)}
            >
              {translate('packages.bind')}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setDetected(null)}>
              {translate('common.cancel')}
            </Button>
          </div>
        </div>
      ) : null}

      <ul className="flex flex-col gap-1.5">
        {list.map((manifest) => (
          <li
            key={manifest.id}
            className="flex flex-wrap items-center gap-2 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              <p className="truncate text-[length:var(--text-xs)] text-[var(--text)]">
                {manifest.path}
              </p>
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {manifest.available
                  ? translate('packages.ready')
                  : manifest.availability_reason || translate('packages.notReady')}
                {manifest.version ? ` · ${manifest.version}` : ''}
              </p>
            </div>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setExpandedId(expandedId === manifest.id ? null : manifest.id)}
            >
              {expandedId === manifest.id
                ? translate('common.cancel')
                : translate('packages.details')}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => remove.mutate(manifest.id)}
            >
              {translate('common.delete')}
            </Button>
          </li>
        ))}
      </ul>

      {/*
        The list view omits the per-layer inventory and the gap detail (a saved
        record can be large, and most visits only need "which build is bound").
        Expanding one row is what `detail` is for.
      */}
      {expandedId && detail.data ? (
        <div
          data-testid="package-detail"
          className="flex flex-col gap-2 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-3 py-2"
        >
          <span className="truncate text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {detail.data.path}
          </span>
          <PackageSummary manifest={detail.data} />
          <GapList manifest={detail.data} />
        </div>
      ) : null}
    </section>
  );
}
