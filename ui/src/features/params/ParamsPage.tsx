import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Play } from 'lucide-react';
import { useHandoffStore } from '@/lib/stores/handoff';
import { useUiStore } from '@/lib/stores/ui';
import { instancesApi, modelsApi, paramsApi, runtimesApi } from '@/lib/api';
import type { PathFilter } from '@/lib/api/client';
import type { ParamMeta } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { basename, cn } from '@/lib/utils';
import { ErrorState, LoadingState } from '@/components/ui/Feedback';
import { Dialog, DialogContent } from '@/components/ui/Dialog';
import { Button } from '@/components/ui/Button';
import { Field, Input, PathInput, Switch } from '@/components/ui/Input';
import { Hint } from '@/components/ui/Hint';
import { usePreflightGate } from '@/components/launch/PreflightGate';
import {
  isParamActive,
  paramsInScope,
} from '@/features/params/dependencies';

/**
 * Parameter editor: the schema-driven launch form.
 *
 * **This screen answers exactly one question — will this model start.** Everything
 * that can be tuned *while* using the model was moved out of it:
 *
 * - sampling (`scope: runtime`) → the chat inspector, per turn;
 * - listen address / port / key (`scope: service`) → the API server page; an
 *   instance gets its port from the launcher itself;
 * - tool and MCP switches (`scope: conversation`) → the conversation / settings.
 *
 * The user's report that drove this rewrite was spatial: 92 rows in one column,
 * each with a summary line and an "展开说明" link, took many full scrolls to cross.
 * LM Studio fits the same set in a couple of swipes because every row is one
 * control high and the prose is behind a `?`. Both rules are load-bearing and are
 * pinned by `settings-and-params.spec.ts` (row height) and the `?`-only help
 * assertion.
 *
 * Behaviours carried over from earlier rounds (each learned the hard way):
 * 1. **Capability probes are debounced** — `model` is a text field, and every
 *    keystroke would otherwise run `llama-server --help`.
 * 2. **`ctx_size` is clamped to the model's native context** as an actual `max`;
 *    exceeding it is allowed but warned (RoPE scaling is a real use).
 * 3. **Static help and dynamic state stay separate**: the `?` carries prose;
 *    "this build does not support the flag" and "context above native" stay inline
 *    because they change with the value.
 * 4. **Values live in one object**; switching groups re-renders, so every input
 *    writes back immediately — a draft-per-group scheme would silently drop edits.
 */
export function ParamsPage() {
  const pendingModel = useHandoffStore((state) => state.takeModel());
  const locale = useUiStore((state) => state.locale);
  const zh = locale.startsWith('zh');
  const [runtimeId, setRuntimeId] = useState('');
  const [modelPath, setModelPath] = useState(pendingModel ?? '');
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [launching, setLaunching] = useState(false);
  const navigate = useUiStore((state) => state.navigate);
  const client = useQueryClient();
  /** The shared pre-launch gate; see `components/launch/PreflightGate.tsx`. */
  const preflight = usePreflightGate({ onOpenGuide: () => navigate('help') });

  const runtimes = useQuery({ queryKey: ['runtimes'], queryFn: runtimesApi.list, staleTime: 30_000 });
  const profiles = runtimes.data?.runtimes ?? [];
  const effectiveRuntime = runtimeId || profiles[0]?.id || '';

  const schema = useQuery({
    queryKey: ['params', 'schema', effectiveRuntime],
    queryFn: () => paramsApi.schema(effectiveRuntime || undefined),
    staleTime: 60_000,
  });

  const defaults = useQuery({
    queryKey: ['params', 'defaults'],
    queryFn: paramsApi.defaults,
    staleTime: 60_000,
  });

  // Seed values from defaults once, then let the model path drive the rest.
  useEffect(() => {
    if (defaults.data && Object.keys(values).length === 0) {
      setValues({ ...defaults.data });
    }
  }, [defaults.data, values]);

  // Debounced capability probe: `model` is typed, so the request must not fire per key.
  const [probedPath, setProbedPath] = useState('');
  useEffect(() => {
    const handle = setTimeout(() => setProbedPath(modelPath.trim()), 350);
    return () => clearTimeout(handle);
  }, [modelPath]);

  /**
   * VRAM estimate **for the values currently in the form**, not for the defaults.
   *
   * The query used to send only `model`, so `estimate_for_model` fell back to
   * `ctx_size=8192`, `n_gpu_layers=99`, `cache_type_k/v=f16` no matter what the
   * user had selected. The KV-cache term is linear in `ctx_size` and halves again
   * with a `q8_0` cache, so the panel could report "fits comfortably" for a
   * configuration it had never actually estimated.
   */
  const estimateInputs = useMemo(
    () => ({
      ctx_size: Number(values.ctx_size ?? 8192) || 8192,
      n_gpu_layers: String(values.n_gpu_layers ?? '99'),
      cache_type_k: String(values.cache_type_k ?? 'f16'),
      cache_type_v: String(values.cache_type_v ?? 'f16'),
      parallel: Number(values.parallel ?? 1) || 1,
      mmproj: typeof values.mmproj === 'string' && values.mmproj ? values.mmproj : undefined,
    }),
    [
      values.ctx_size,
      values.n_gpu_layers,
      values.cache_type_k,
      values.cache_type_v,
      values.parallel,
      values.mmproj,
    ],
  );

  const capabilities = useQuery({
    queryKey: ['capabilities', probedPath, effectiveRuntime, estimateInputs],
    queryFn: () => modelsApi.vramEstimate({ model: probedPath, ...estimateInputs }),
    enabled: Boolean(probedPath) && probedPath.toLowerCase().endsWith('.gguf'),
    staleTime: 60_000,
  });

  /**
   * Per-model defaults for the path in the field.
   *
   * This is also **the store behind "Remember settings for <model>"**: the same
   * endpoint that answers "what does this model want" already persists a user
   * layer (`PUT /api/models/defaults` → `model-defaults/md_<hash>.json`). Keeping
   * the remembered draft there rather than in `localStorage` means it follows the
   * data directory to another machine, and it is validated by the backend instead
   * of being an untyped JSON blob in a browser profile.
   */
  const modelDefaults = useQuery({
    queryKey: ['models', 'defaults', probedPath],
    queryFn: () => modelsApi.defaults(probedPath),
    enabled: Boolean(probedPath) && probedPath.toLowerCase().endsWith('.gguf'),
    staleTime: 30_000,
    retry: false,
  });

  const [savingDefaults, setSavingDefaults] = useState(false);

  const countSources = (source: string): number =>
    modelDefaults.data
      ? Object.values(modelDefaults.data.sources ?? {}).filter((value) => value === source).length
      : 0;

  /**
   * Whether this model's remembered values are loaded into the form.
   *
   * The checkbox is the user's instruction and is now **read by both directions**:
   * on, the editor restores the stored user layer and saves the draft on a
   * successful launch; off, it does neither. (Before, the box was cosmetic — save
   * and restore ran regardless, which is why unchecking it changed nothing.)
   */
  const [rememberForModel, setRememberForModel] = useState(true);
  /** Set once the restore has run for this model, so re-renders do not re-apply. */
  const [restoredFor, setRestoredFor] = useState('');

  const clearModelDefaults = async () => {
    if (!probedPath) return;
    setSavingDefaults(true);
    try {
      await modelsApi.clearDefaults(probedPath);
      await modelDefaults.refetch();
      setRestoredFor('');
      toast.success(translate('params.memoryCleared'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setSavingDefaults(false);
    }
  };

  const schemaGroups = schema.data?.groups ?? [];
  const params = schema.data?.params ?? [];

  /*
    **Show advanced settings** (LM Studio's contract).

    Off: only the two controls that decide whether the model fits at all — context
    length and GPU layers. Everything else stays at its default, so a first launch
    is two decisions instead of ninety-two.

    On: every `launch`-scoped parameter, one dense row each.
  */
  const [showAdvanced, setShowAdvanced] = useState(false);

  /**
   * The controls that decide whether a model fits at all.
   *
   * LM Studio's non-advanced view is deliberately almost empty: context length and
   * GPU offload. Everything else has a sane default and only matters to someone
   * tuning.
   */
  const CORE_PARAM_KEYS = useMemo(() => new Set(['ctx_size', 'n_gpu_layers']), []);

  /**
   * Parameters shown in the model section of the schema are **already asked for
   * above**: the dialog's own model picker is the single source of the model path,
   * and `model_dir` (scan directory) is a library setting, not a launch parameter.
   */
  const DUPLICATED_ABOVE = useMemo(() => new Set(['model', 'model_dir']), []);

  const [query, setQuery] = useState('');

  /**
   * Groups and rows for the single scrolling column.
   *
   * Three filters, in this order, because each answers a different question:
   *
   * 1. **scope** — `launch` only. Sampling/service/conversation parameters belong
   *    to other screens; rendering them here is what made the form 92 rows long.
   * 2. **advanced** — with the switch off, only the two core keys.
   * 3. **dependency** — `depends_on*` evaluated against the current values, so a
   *    parameter whose precondition is unmet is hidden instead of editable-but-
   *    ignored (the backend drops it from argv, which looked like a silent bug).
   *
   * A search cuts across all three (it is still limited to `launch` scope: finding
   * a sampling parameter here would be a dead end, since this launch sends it
   * nowhere).
   */
  const visibleSections = useMemo(() => {
    const launchParams = paramsInScope(params, 'launch').filter(
      (param) => !DUPLICATED_ABOVE.has(param.key),
    );
    const needle = query.trim().toLowerCase();
    const matches = (param: ParamMeta) => {
      if (!needle) return true;
      return [
        param.key,
        param.label,
        param.label_en,
        param.summary,
        param.summary_en,
        param.help,
        param.help_en,
        param.cli,
      ]
        .filter(Boolean)
        .some((field) => String(field).toLowerCase().includes(needle));
    };

    const enabled = new Set(launchParams.filter((param) => isParamActive(param, values)).map((p) => p.key));
    const hiddenByDependency = launchParams.length - enabled.size;

    const sections = schemaGroups.map((group) => {
      const all = launchParams.filter((param) => param.group === group.key);
      const rows = all.filter(
        (param) =>
          matches(param) &&
          (needle ? true : enabled.has(param.key)) &&
          (showAdvanced || CORE_PARAM_KEYS.has(param.key) || Boolean(needle)),
      );
      return { ...group, rows, total: all.length };
    });
    return { sections: sections.filter((section) => section.rows.length > 0), hiddenByDependency };
  }, [schemaGroups, params, query, showAdvanced, values, CORE_PARAM_KEYS, DUPLICATED_ABOVE]);

  /** Total rows shown, for the search counter. */
  const totalHits = visibleSections.sections.reduce((sum, section) => sum + section.rows.length, 0);

  const command = useQuery({
    queryKey: ['params', 'command', effectiveRuntime, values, modelPath],
    queryFn: () =>
      paramsApi.buildCommand({ ...values, model: modelPath.trim() || undefined }, effectiveRuntime || undefined),
    enabled: Boolean(schema.data),
    staleTime: 5_000,
  });

  /*
    The estimate is `{total_gib, gpu_gib, …}` — see `VramEstimate`. The panel used
    to read `estimated_bytes`, a field no route sends, so it showed `—` for every
    model while the numbers behind it were correct and tested.
  */
  const estimate = capabilities.data;
  const estimateReady = estimate?.probed === true;
  const vramGpuGib = typeof estimate?.gpu_gib === 'number' ? estimate.gpu_gib : null;
  const vramTotalGib = typeof estimate?.total_gib === 'number' ? estimate.total_gib : null;
  /**
   * The model's native context ceiling, now that the VRAM reply carries it.
   *
   * This used to be `const nativeContext = 0` with a comment saying the real fix
   * was "one backend field". `0` still means "unknown" and keeps the no-ceiling
   * behaviour: an unprobed model must not produce a warning derived from a
   * missing number.
   */
  const nativeContext =
    typeof estimate?.context_length === 'number' && estimate.context_length > 0
      ? estimate.context_length
      : 0;
  const nativeContextKnown = nativeContext > 0;
  const ctxTooHigh = nativeContextKnown && Number(values.ctx_size ?? 0) > nativeContext;

  /*
    **Restore the remembered draft** once per (runtime, model) pair.

    Deliberately not a dependency on `values`: writing the merge back into `values`
    would re-run the effect and loop. `restoredFor` records which model the merge
    was applied to, so a re-render, a probe refresh or a failed save cannot clear
    what the user is editing.
  */
  useEffect(() => {
    if (!rememberForModel) return;
    if (!probedPath || restoredFor === probedPath) return;
    const data = modelDefaults.data;
    if (!data) return;
    const userKeys = Object.entries(data.sources ?? {})
      .filter(([, source]) => source === 'user')
      .map(([key]) => key);
    setRestoredFor(probedPath);
    if (userKeys.length === 0) return;
    setValues((current) => {
      const next = { ...current };
      for (const key of userKeys) next[key] = data.params[key];
      return next;
    });
    toast.info(translate('params.memoryRestored', { count: userKeys.length }));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by model, not by values
  }, [probedPath, modelDefaults.data, rememberForModel, restoredFor]);

  const launch = async () => {
    if (!modelPath.trim()) {
      toast.error(translate('params.modelRequired'));
      return;
    }
    setLaunching(true);
    try {
      const body = { ...values, model: modelPath.trim() };
      if (!(await preflight.check(body, effectiveRuntime))) return;
      const instance = await instancesApi.create({
        params: body,
        runtime_id: effectiveRuntime || undefined,
      });
      /*
        Remember only what actually launched: a draft that failed the gate is not
        a configuration the user endorsed. Written to the backend's per-model
        layer, and only while the box is ticked — unticking it is an instruction,
        not a decoration.
      */
      if (rememberForModel) {
        try {
          /*
            **Managed keys are not part of "the settings you tuned".** `PUT
            /api/models/defaults` refuses `model` / `model_dir` / host / port /
            api_key / cors_origins / path / log_file by design: a model-scoped file
            must not be able to redirect which GGUF loads or widen the listener's
            security boundary. The editor's `values` legitimately contains `model`,
            so it is stripped here — before this, every save was a 400 and the
            feature looked broken.
          */
          const MODELS_KEY_SETTINGS = new Set([
            'model',
            'model_dir',
            'host',
            'port',
            'api_key',
            'cors_origins',
            'path',
            'log_file',
            'extra_args',
          ]);
          const remembered = Object.fromEntries(
            Object.entries(values).filter(([key]) => !MODELS_KEY_SETTINGS.has(key)),
          );
          await modelsApi.saveDefaults(modelPath.trim(), remembered);
          await modelDefaults.refetch();
        } catch (error) {
          // A failed memory write must not report the launch as failed: the model
          // is already running, and the toast would send the user looking for a
          // problem that is not there.
          toast.warning(
            translate('params.memorySaveFailed') +
              ': ' +
              localizeBackendError(error instanceof Error ? error.message : error),
          );
        }
      }
      await client.invalidateQueries({ queryKey: ['chats'] });
      /*
        **Leave the editor and land in the conversation.** Launching used to leave
        the modal open with a toast in the corner, so the user had to close the
        dialog and switch pages by hand to actually use the model that had just
        started. Navigating with the new instance's id in the handoff slot lets the
        chat page bind to it immediately instead of falling back to "first running".
      */
      useHandoffStore.getState().requestChatInstance(instance.id);
      navigate('chat');
      toast.success(
        translate('dash.launched', {
          name: instance.name || basename(modelPath.trim()),
          port: String(instance.port ?? '—'),
        }),
      );
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setLaunching(false);
    }
  };

  // Ctrl/Cmd+Enter launches from anywhere in the editor, including the search box.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey)) return;
      event.preventDefault();
      if (!launching) void launch();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
    // `launch` reads the latest values from the closure of this render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [launching, values, modelPath, effectiveRuntime, rememberForModel]);

  if (schema.isPending || defaults.isPending) return <LoadingState />;
  if (schema.isError) {
    return (
      <ErrorState
        message={localizeBackendError(schema.error instanceof Error ? schema.error.message : schema.error)}
        action={
          <Button variant="secondary" onClick={() => void schema.refetch()}>
            {translate('common.retry')}
          </Button>
        }
      />
    );
  }

  /*
    **A floating window, not a page.** LM Studio's parameter editor is a large
    modal over whatever you were doing; the page version forced a context switch.
    Fixed height + internal scroll keeps the frame still when groups change.
  */
  return (
    <>
      {preflight.element}
      <Dialog open onOpenChange={(open) => { if (!open) navigate('chat'); }}>
        <DialogContent
          /*
            **Narrower than `xl`** (2026-11-29). `xl` is 1120px, which on a 1280px
            window is 87% of the screen — the user's words were "the floating window
            is barely smaller than the whole product". LM Studio's editor is a
            comfortable column, not a second window: 760px keeps the label/control
            row readable and leaves the page visible around it.
          */
          title={translate('params.title')}
          className="h-[min(780px,calc(100vh-4rem))] w-[min(760px,calc(100vw-4rem))]"
        >
          <div className="flex h-full min-h-0 flex-col" data-testid="params-dialog">
            {/*
              **Top: the memory verdict, always visible.**

              LM Studio puts "Estimated Memory Usage | GPU 4.84 GB | Total 4.84 GB"
              in a fixed band above the form, so the number that decides whether the
              launch will work is never scrolled away.
            */}
            <div className="shrink-0 border-b border-[var(--border)] px-5 py-2.5">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
                <span className="text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
                  {translate('params.vramEstimate')}
                </span>
                {estimateReady && vramGpuGib !== null ? (
                  <span className="flex items-center gap-3 tnum text-[length:var(--text-xs)]">
                    <span className="text-[var(--text-tertiary)]">
                      GPU <span className="text-[var(--text)]">{vramGpuGib.toFixed(2)} GiB</span>
                    </span>
                    <span className="text-[var(--text-tertiary)]">
                      {translate('params.vramTotal')}{' '}
                      <span className="text-[var(--text)]">
                        {vramTotalGib !== null ? `${vramTotalGib.toFixed(2)} GiB` : '—'}
                      </span>
                    </span>
                    {typeof estimate?.kv_cache_gib === 'number' ? (
                      <span className="text-[var(--text-tertiary)]">
                        {translate('params.vramKv')}{' '}
                        <span className="text-[var(--text)]">
                          {estimate.kv_cache_gib.toFixed(2)} GiB
                        </span>
                      </span>
                    ) : null}
                  </span>
                ) : (
                  <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {estimate?.error || translate('params.vramCaveat')}
                  </span>
                )}
                {estimate?.is_moe && estimate.expert_count ? (
                  <span
                    data-testid="vram-moe-note"
                    className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                  >
                    {translate('params.vramMoeNote', {
                      used: String(estimate.expert_used_count ?? '?'),
                      total: String(estimate.expert_count),
                      active: `${Math.round((estimate.active_weight_fraction ?? 1) * 100)}%`,
                    })}
                  </span>
                ) : null}
                {estimate?.partial ? (
                  <span className="text-[length:var(--text-2xs)] text-[var(--warning)]">
                    {translate('params.vramPartialKv')}
                  </span>
                ) : null}
              </div>
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-4 pt-3">
              <div className="flex flex-wrap items-end gap-3">
                <Field label={translate('params.runtimeSelect')} className="min-w-[16rem] flex-1">
                  <select
                    value={effectiveRuntime}
                    onChange={(event) => setRuntimeId(event.target.value)}
                    className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
                  >
                    {profiles.map((profile) => (
                      <option key={profile.id} value={profile.id}>
                        {profile.display_name}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field
                  label={translate('params.model')}
                  htmlFor="param-model-path"
                  className="min-w-[20rem] flex-[2]"
                >
                  <PathInput
                    id="param-model-path"
                    kind="file"
                    value={modelPath}
                    onValueChange={setModelPath}
                    placeholder={translate('dash.model')}
                    filters={pathFiltersFor('model')}
                  />
                </Field>
              </div>

              {ctxTooHigh ? (
                <p className="mt-2 rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-2.5 py-1.5 text-[length:var(--text-xs)] text-[var(--warning)]">
                  {translate('params.ctxAboveNative', { native: nativeContext.toLocaleString() })}
                </p>
              ) : null}

              {/*
                Search only exists for the advanced view: with two rows on screen
                there is nothing to search, and an always-present empty box reads as
                broken.
              */}
              {showAdvanced ? (
                <div className="mt-3 flex items-center gap-2">
                  <Input
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder={translate('params.searchPlaceholder')}
                    aria-label={translate('params.searchPlaceholder')}
                    data-testid="params-search"
                    inputSize="sm"
                    // Wide enough for the whole placeholder: at `max-w-sm` it was
                    // clipped mid-word ("Search parameters (name / desc"), which
                    // reads as a rendering defect rather than an input hint.
                    className="w-full max-w-md"
                  />
                  {query.trim() ? (
                    <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)] tnum">
                      {totalHits > 0
                        ? translate('params.groupCount', { count: totalHits })
                        : translate('params.noMatch', { query: query.trim() })}
                    </span>
                  ) : null}
                </div>
              ) : null}

              {/*
                **Dense rows, no per-row chrome.** Each group is a card whose rows
                are separated by a hairline; the row itself is one control high.
                Rendering every parameter inside its own bordered box was the
                "too much vertical space" complaint — box padding alone added ~20px
                per row.
              */}
              <div className="mt-3 flex flex-col gap-4">
                {visibleSections.sections.map((section) => (
                  <section key={section.key} data-testid={`param-group-${section.key}`}>
                    <h3 className="mb-1 px-1 text-[length:var(--text-2xs)] font-medium uppercase tracking-[var(--tracking-wide)] text-[var(--text-tertiary)]">
                      {groupLabel(section, zh)}
                    </h3>
                    <div className="divide-y divide-[var(--border)] rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--panel)]">
                      {section.rows.map((param) => (
                        <ParamControl
                          key={param.key}
                          param={param}
                          value={values[param.key]}
                          onChange={(next) =>
                            setValues((current) => ({ ...current, [param.key]: next }))
                          }
                          nativeContext={param.key === 'ctx_size' ? nativeContext : 0}
                          preferZh={zh}
                        />
                      ))}
                    </div>
                  </section>
                ))}
                {visibleSections.sections.length === 0 ? (
                  <p className="py-6 text-center text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                    {translate('common.none')}
                  </p>
                ) : null}
                {/*
                  Rows hidden by their own `depends_on` conditions are counted, not
                  silent: "where did the draft model field go?" is otherwise a
                  support question. The i18n key already existed with no call site.
                */}
                {showAdvanced && !query.trim() && visibleSections.hiddenByDependency > 0 ? (
                  <p
                    data-testid="params-hidden-by-dependency"
                    className="px-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                  >
                    {translate('params.hiddenByDependency', {
                      count: visibleSections.hiddenByDependency,
                    })}
                  </p>
                ) : null}
              </div>

              {/*
                Per-model defaults stay reachable in the advanced view, because they
                are the *backend's* record of "this model always wants these" — the
                same file the remember-toggle writes, with its sources visible.
              */}
              {probedPath && showAdvanced ? (
                <div className="mt-3 flex flex-wrap items-center gap-2 rounded-[var(--radius-sm)] bg-[var(--surface)] px-2.5 py-1.5">
                  <span className="flex-1 text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
                    {modelDefaults.data
                      ? translate('params.modelDefaultsNote', {
                          manifest: countSources('manifest'),
                          user: countSources('user'),
                        })
                      : translate('params.modelDefaultsNothing')}
                  </span>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={countSources('user') === 0 || savingDefaults}
                    onClick={() => void clearModelDefaults()}
                  >
                    {translate('params.memoryClear')}
                  </Button>
                </div>
              ) : null}

              {/*
                The command preview belongs **here**, folded away: it is evidence for
                "what will actually run", not a thing to read on every visit.
              */}
              <details className="mt-3 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--panel)]">
                <summary className="cursor-pointer px-3 py-2 text-[length:var(--text-xs)] text-[var(--text-secondary)]">
                  {translate('params.cmdTitle')}
                </summary>
                <div className="border-t border-[var(--border)] p-2.5">
                  {command.data ? (
                    <>
                      <pre className="max-h-[14rem] overflow-auto whitespace-pre-wrap break-anywhere rounded-[var(--radius-sm)] bg-[var(--code-bg)] p-2 font-mono text-[length:var(--text-2xs)] text-[var(--code-fg)]">
                        {command.data.command}
                      </pre>
                      {command.data.suppressed.length ? (
                        <p className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                          {translate('params.suppressedTitle')}: {command.data.suppressed.join(', ')}
                        </p>
                      ) : null}
                    </>
                  ) : (
                    <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                      {translate('params.cmdEmpty')}
                    </p>
                  )}
                </div>
              </details>
            </div>

            {/*
              **Bottom bar: LM Studio's exact contract.**

              A tick for "remember these settings for <this model>", a switch for
              "show advanced settings", and the two actions. The switch is here
              rather than in the scrolling area so it is reachable in both states —
              it is the control that decides how much of the form exists.
            */}
            <footer className="shrink-0 border-t border-[var(--border)] px-5 py-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-4">
                  <label className="flex items-center gap-2 text-[length:var(--text-xs)] text-[var(--text-secondary)]">
                    <input
                      type="checkbox"
                      checked={rememberForModel}
                      onChange={(event) => setRememberForModel(event.target.checked)}
                      data-testid="param-remember"
                      className="accent-[var(--accent)]"
                    />
                    {translate('params.rememberFor', {
                      model: modelPath.trim()
                        ? basename(modelPath.trim())
                        : translate('params.rememberNoModel'),
                    })}
                  </label>
                  <Switch
                    checked={showAdvanced}
                    onCheckedChange={setShowAdvanced}
                    label={translate('params.showAdvanced')}
                    testId="param-show-advanced"
                  />
                </div>
                <div className="flex items-center gap-2">
                  <Button variant="secondary" onClick={() => navigate('chat')}>
                    {translate('common.cancel')}
                  </Button>
                  <Button variant="primary" onClick={() => void launch()} loading={launching}>
                    <Play size={14} aria-hidden="true" />
                    {translate('params.launchNow')}
                  </Button>
                </div>
              </div>
            </footer>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}

/**
 * One dense parameter row: `label [?] … control`.
 *
 * The row is **one line of control height**. The explanation lives behind the `?`
 * trigger, which is the whole reason this layout fits: the previous version put a
 * summary paragraph plus an "展开说明" link under every control, so a group of five
 * parameters occupied most of a screen.
 */
function ParamControl({
  param,
  value,
  onChange,
  nativeContext,
  preferZh,
}: {
  param: ParamMeta;
  value: unknown;
  onChange: (next: unknown) => void;
  nativeContext: number;
  preferZh: boolean;
}) {
  const unsupported = param.supported === false;
  const label = paramText(param.label, param.label_en, preferZh) || param.key;
  const summary = paramText(param.summary, param.summary_en, preferZh) || null;
  const detail = paramText(param.help, param.help_en, preferZh) || null;

  /**
   * Control type, taken from the backend's vocabulary.
   *
   * The backend emits `switch` / `float` / `password` / `multi`; an earlier
   * renderer tested for `'boolean'` and fell through everything else to a text
   * input. The consequences were not cosmetic: 14 switches rendered as a text box
   * holding `"true"`, 7 floats as text, and the single `password` parameter
   * (`api_key`) rendered **in clear text**.
   */
  const kind = String(param.type);

  const hint = (
    <Hint
      content={
        <span className="flex flex-col gap-1">
          {summary ? <span className="font-medium">{summary}</span> : null}
          {detail ? <span className="whitespace-pre-wrap">{detail}</span> : null}
        </span>
      }
      label={translate('params.helpFor', { name: label })}
    />
  );

  if (kind === 'switch' || kind === 'boolean') {
    return (
      <Field label={label} orientation="compact">
        {hint}
        <label className="inline-flex h-[var(--control-h)] items-center">
          <input
            type="checkbox"
            checked={Boolean(value)}
            disabled={unsupported}
            onChange={(event) => onChange(event.target.checked)}
            aria-label={label}
            className={cn(
              'relative h-[22px] w-[38px] cursor-pointer appearance-none rounded-[var(--radius-pill)]',
              'border border-[var(--border-control)] bg-[var(--surface-sunken)]',
              'transition-colors duration-100',
              'checked:border-[var(--accent)] checked:bg-[var(--accent)]',
              'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
              'disabled:cursor-not-allowed disabled:border-[var(--border)]',
              "before:absolute before:top-1/2 before:start-[2px] before:size-[16px] before:-translate-y-1/2",
              'before:rounded-full before:bg-[var(--surface)] before:shadow-[var(--shadow-sm)]',
              'before:transition-[inset-inline-start] before:duration-100',
              'checked:before:start-[18px]',
            )}
          />
        </label>
        {unsupported ? <Unsupported /> : null}
      </Field>
    );
  }

  if (kind === 'select' || kind === 'multi') {
    const options = param.upstream_options ?? param.options ?? [];
    const labels = param.option_labels ?? {};
    const current = Array.isArray(value) ? value.map(String) : [String(value ?? '')];
    return (
      <Field label={label} htmlFor={`param-${param.key}`} orientation="compact">
        {hint}
        <select
          id={`param-${param.key}`}
          value={current[0] ?? ''}
          onChange={(event) => onChange(event.target.value)}
          disabled={unsupported}
          multiple={kind === 'multi'}
          className="h-[var(--control-h)] w-full max-w-[16rem] rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)] disabled:cursor-not-allowed"
        >
          <option value="">{translate('common.none')}</option>
          {options.map((option) => (
            // `option_labels` carries the human wording for CLI values; showing
            // the raw flag value is what made selects read like config files.
            <option key={option} value={option}>
              {labels[option] ?? option}
            </option>
          ))}
        </select>
        {unsupported ? <Unsupported /> : null}
      </Field>
    );
  }

  // Path fields get the native picker; everything else is a text/number box.
  if (kind === 'file' || kind === 'dir') {
    return (
      <Field label={label} htmlFor={`param-${param.key}`} orientation="compact">
        {hint}
        <PathInput
          id={`param-${param.key}`}
          kind={kind}
          value={value === null || value === undefined ? '' : String(value)}
          onValueChange={onChange}
          placeholder={param.placeholder ?? undefined}
          disabled={unsupported}
          filters={pathFiltersFor(param.key)}
          inputSize="sm"
          className="max-w-[22rem]"
        />
        {unsupported ? <Unsupported /> : null}
      </Field>
    );
  }

  const numeric = kind === 'number' || kind === 'float';
  return (
    <Field label={label} htmlFor={`param-${param.key}`} orientation="compact">
      {hint}
      <Input
        id={`param-${param.key}`}
        // `password` was falling through to `text`, printing the API key on screen.
        type={kind === 'password' ? 'password' : numeric ? 'number' : 'text'}
        step={kind === 'float' ? (param.step ?? 'any') : undefined}
        inputSize="sm"
        className="max-w-[14rem]"
        value={value === null || value === undefined ? '' : String(value)}
        onChange={(event) => {
          const raw = event.target.value;
          if (numeric) {
            onChange(raw === '' ? '' : Number(raw));
          } else {
            onChange(raw);
          }
        }}
        // The native ceiling is a state, not a description: it belongs on the control.
        min={param.min ?? undefined}
        max={param.key === 'ctx_size' && nativeContext > 0 ? nativeContext : (param.max ?? undefined)}
        placeholder={param.placeholder ?? undefined}
        disabled={unsupported}
        trailing={
          param.unit ? <span className="text-[length:var(--text-2xs)]">{param.unit}</span> : undefined
        }
      />
      {unsupported ? <Unsupported /> : null}
    </Field>
  );
}

/** "This build does not accept the flag" — dynamic state, so it stays visible. */
function Unsupported() {
  return (
    <span className="shrink-0 text-[length:var(--text-2xs)] text-[var(--warning)]">
      {translate('params.unsupported')}
    </span>
  );
}

/**
 * Extension filters per parameter, so the picker does not make the user hunt.
 *
 * Keyed by the parameter's own key rather than by label text, and deliberately
 * narrow: only `.gguf` for models and `.exe` for the server binary. Anything else
 * gets an unfiltered dialog rather than a wrong filter that hides the real file.
 */
function pathFiltersFor(key: string): PathFilter[] | undefined {
  if (['model', 'model_draft', 'mmproj', 'embedding_model', 'embedding_model_path'].includes(key)) {
    return [{ name: 'GGUF model', extensions: ['gguf'] }];
  }
  if (['llama_server_path', 'runtime_path', 'executable_path'].includes(key)) {
    return [{ name: 'Executable', extensions: ['exe'] }];
  }
  return undefined;
}

/** Localized group title; the schema ships both `label` and `label_en`. */
function groupLabel(
  section: { label: string; label_en?: string },
  preferZh: boolean,
): string {
  return paramText(section.label, section.label_en, preferZh) || section.label;
}

export default ParamsPage;

/**
 * Pick the localized variant of a schema string, falling back to the other one.
 *
 * The schema always ships both languages for `label`/`summary`/`help`. Before this
 * helper the page rendered the Chinese field regardless of locale, so an English
 * UI showed "模型与基础 / 模型文件路径" beside "Launch now".
 *
 * Empty is treated as absent: a blank `summary_en` must fall back to the Chinese
 * one rather than render an empty line.
 */
function paramText(zh: string | undefined | null, en: string | undefined | null, preferZh: boolean): string {
  const primary = preferZh ? zh : en;
  const secondary = preferZh ? en : zh;
  const first = (primary ?? '').trim();
  if (first) return first;
  return (secondary ?? '').trim();
}
