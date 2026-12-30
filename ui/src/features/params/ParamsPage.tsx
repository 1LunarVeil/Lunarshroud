import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Play } from 'lucide-react';
import { useHandoffStore } from '@/lib/stores/handoff';
import { useUiStore } from '@/lib/stores/ui';
import { instancesApi, modelsApi, paramsApi, runtimesApi, systemApi } from '@/lib/api';
import type { PathFilter } from '@/lib/api/client';
import type { FitPreview, ParamMeta, RuntimeProfile } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { basename, cn } from '@/lib/utils';
import { useShortcutBindings } from '@/lib/shortcuts';
import { LoadingState } from '@/components/ui/Feedback';
import { Dialog, DialogContent } from '@/components/ui/Dialog';
import { Button } from '@/components/ui/Button';
import { Field, Input, PathInput, Switch } from '@/components/ui/Input';
import { Hint } from '@/components/ui/Hint';
import { usePreflightGate } from '@/components/launch/PreflightGate';
import {
  isParamActive,
  paramsInScope,
  withoutLauncherOwnedKeys,
} from '@/features/params/dependencies';
import { FitPreviewBlock } from '@/features/params/FitPreviewBlock';
import {
  fitBackfill,
  fitLayersLabel,
  fitOutcome,
  fitPreviewRequest,
} from '@/features/params/fitPreview';
import type { FitPreviewRequest } from '@/features/params/fitPreview';
import { rememberLaunchedInstance } from '@/features/chat/queries';
import {
  instanceWaitFailureMessages,
  isAbortedInstanceWait,
  waitForInstanceReady,
} from '@/lib/instanceWait';

/**
 * Parameter editor: the schema-driven launch form.
 *
 * **This screen answers exactly one question — will this model start.** Everything
 * that can be tuned *while* using the model was moved out of it:
 *
 * - sampling (`scope: runtime`) → the chat inspector, per turn;
 * - listen address / port / key (`scope: service`) → the API server page; an
 *   instance gets its port from the launcher itself. The advanced view may name a
 *   **one-shot** port override for this launch only; it is never persisted and
 *   never becomes part of the remembered per-model defaults.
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
  /*
    Read the pending model **without consuming it during render**.

    This used to be `useHandoffStore((state) => state.takeModel())`, which mutates
    the store as part of the render. Under React 19 StrictMode the component body
    runs twice: the first pass took the path and cleared the slot, and the second
    pass saw `null`, so the editor could open with an empty model field — a user
    "picked a model" and landed on a blank form. The value seeds the field here and
    is consumed in the effect below, exactly once.
  */
  const pendingModel = useHandoffStore((state) => state.modelPath);
  const takeModel = useHandoffStore((state) => state.takeModel);
  const locale = useUiStore((state) => state.locale);
  const zh = locale.startsWith('zh');
  const [runtimeId, setRuntimeId] = useState('');
  const [modelPath, setModelPath] = useState(pendingModel ?? '');
  useEffect(() => {
    if (!pendingModel) return;
    setModelPath(pendingModel);
    takeModel();
  }, [pendingModel, takeModel]);
  const [values, setValues] = useState<Record<string, unknown>>({});
  /**
   * Single-launch port override (advanced).
   *
   * Deliberately **not** part of `values`: `values` is what gets remembered per
   * model, and `PUT /api/models/defaults` refuses launcher-owned keys. Keeping it
   * in its own state makes "this launch only" the structurally obvious reading.
   */
  const [portOverride, setPortOverride] = useState('');
  const [relocatePath, setRelocatePath] = useState('');
  const [newRuntimePath, setNewRuntimePath] = useState('');
  const [runtimeBusy, setRuntimeBusy] = useState(false);
  const [launching, setLaunching] = useState(false);
  /** Backend `error_message` (+ diagnosis) of the last failed load, shown inline. */
  const [launchError, setLaunchError] = useState<string | null>(null);
  /** Cancels a load that is still waiting when the editor closes/unmounts. */
  const launchAbortRef = useRef<AbortController | null>(null);
  useEffect(() => () => launchAbortRef.current?.abort(), []);
  const navigate = useUiStore((state) => state.navigate);
  const openSettings = useUiStore((state) => state.openSettings);
  const client = useQueryClient();
  /** The shared pre-launch gate; see `components/launch/PreflightGate.tsx`. */
  const preflight = usePreflightGate({ onOpenGuide: () => navigate('help') });

  /**
   * Runtime profiles carry per-item availability from the backend.
   *
   * `available` / `executable_exists` / `availability_reason` are added by
   * `GET /api/runtimes`; the shared `RuntimeProfile` type has not grown them yet,
   * so the page widens it locally instead of guessing from `status` alone (a stale
   * `status: "ok"` used to look usable after the exe had been moved).
   */
  type RuntimeProfileView = RuntimeProfile & {
    available?: boolean;
    executable_exists?: boolean;
    availability_reason?: string | null;
  };
  const runtimes = useQuery({ queryKey: ['runtimes'], queryFn: runtimesApi.list, staleTime: 30_000 });
  const profiles = useMemo(
    () => (runtimes.data?.runtimes ?? []) as RuntimeProfileView[],
    [runtimes.data?.runtimes],
  );
  const runtimePreferences: Record<string, string | null> = runtimes.data?.preferences ?? {};
  const usable = (profile: RuntimeProfileView) =>
    profile.available ?? profile.status === 'ok';
  /** The configured default wins, but only while it is usable. */
  const preferredId = String(runtimePreferences.gguf ?? '').trim();
  const preferredRuntime = profiles.find((profile) => profile.id === preferredId && usable(profile));
  /** With no usable candidate, still surface the configured one so it can be repaired. */
  const brokenPreferred = profiles.some((profile) => profile.id === preferredId) ? preferredId : '';
  const fallbackRuntime =
    preferredRuntime?.id ||
    profiles.find(usable)?.id ||
    brokenPreferred ||
    profiles[0]?.id ||
    '';
  // A removed profile must not keep pinning the select: derive from what exists.
  const explicitRuntime = profiles.some((profile) => profile.id === runtimeId) ? runtimeId : '';
  const effectiveRuntime = explicitRuntime || fallbackRuntime;
  const selectedRuntime = profiles.find((profile) => profile.id === effectiveRuntime) ?? null;
  const selectedRuntimeUsable = selectedRuntime ? usable(selectedRuntime) : true;

  const config = useQuery({
    queryKey: ['system', 'config'],
    queryFn: systemApi.getConfig,
    staleTime: 30_000,
  });
  const portStart = Number(config.data?.instance_port_start ?? 0) || 0;
  const portEnd = Number(config.data?.instance_port_end ?? 0) || 0;
  const portRangeText = portStart > 0 && portEnd > 0 ? ` (${portStart}–${portEnd})` : '';

  const schema = useQuery({
    queryKey: ['params', 'schema', effectiveRuntime],
    queryFn: () => paramsApi.schema(effectiveRuntime || undefined),
    staleTime: 60_000,
    enabled: !runtimes.isPending,
    // A 400 ("runtime executable is missing") does not heal by asking again; the
    // notice offers an explicit Retry and repair actions instead.
    retry: false,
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
  /**
   * `ctx_size` = 0 means "leave `-c` unset so `--fit` sizes the context at launch".
   * There is nothing to estimate beforehand: `--fit` starts from the model's trained
   * limit and only shrinks it if that does not fit, so the answer depends on the VRAM
   * free at launch time. `Number(0) || 8192` used to turn the sentinel into a
   * confident number for a context the launch would not use.
   */
  const contextIsAuto = String(values.ctx_size ?? '').trim() === '0';

  const estimateInputs = useMemo(
    () => ({
      // With the auto sentinel the request still needs a concrete length (the route
      // rejects 0). The reply is then used only for `context_length`, never for the
      // totals — see the band that renders `contextIsAuto` first.
      ctx_size: contextIsAuto
        ? Number(defaults.data?.ctx_size ?? 8192)
        : Number(values.ctx_size ?? 8192) || 8192,
      n_gpu_layers: String(values.n_gpu_layers ?? '99'),
      cache_type_k: String(values.cache_type_k ?? 'f16'),
      cache_type_v: String(values.cache_type_v ?? 'f16'),
      parallel: Number(values.parallel ?? 1) || 1,
      mmproj: typeof values.mmproj === 'string' && values.mmproj ? values.mmproj : undefined,
      // Mirror the launch-time fit inputs into the estimate: the vision encoder
      // offload, KV-cache placement and MoE CPU switches all move the GPU total.
      mmproj_offload: typeof values.mmproj_offload === 'boolean' ? values.mmproj_offload : true,
      kv_offload: typeof values.kv_offload === 'boolean' ? values.kv_offload : true,
      cpu_moe: typeof values.cpu_moe === 'boolean' ? values.cpu_moe : false,
      n_cpu_moe: Number(values.n_cpu_moe ?? 0) || 0,
    }),
    [
      contextIsAuto,
      defaults.data?.ctx_size,
      values.ctx_size,
      values.n_gpu_layers,
      values.cache_type_k,
      values.cache_type_v,
      values.parallel,
      values.mmproj,
      values.mmproj_offload,
      values.kv_offload,
      values.cpu_moe,
      values.n_cpu_moe,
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

  /**
   * The runtime a model was last launched with, remembered in its per-model file.
   *
   * Some models only load on one build (a quant can be rejected by another build's
   * llama.cpp), so the model's settings carry the runtime that worked. Apply it as
   * the initial selection once per model, only while that profile still exists and
   * is usable, and never over a runtime the user picked by hand for this model.
   */
  const [runtimeSeededFor, setRuntimeSeededFor] = useState('');
  const manualRuntimeRef = useRef('');
  useEffect(() => {
    if (!probedPath || runtimeSeededFor === probedPath) return;
    // Wait for the per-model read to settle (a disabled query stays pending for
    // non-gguf paths, which is fine: there is nothing to restore there).
    if (modelDefaults.isPending) return;
    setRuntimeSeededFor(probedPath);
    if (manualRuntimeRef.current === probedPath) return;
    const stored =
      typeof modelDefaults.data?.runtime_id === 'string'
        ? modelDefaults.data.runtime_id.trim()
        : '';
    if (!stored) {
      // A model with no remembered runtime uses the configured preference again.
      setRuntimeId('');
      return;
    }
    const profile = profiles.find((item) => item.id === stored);
    const profileUsable = profile ? (profile.available ?? profile.status === 'ok') : false;
    setRuntimeId(profile && profileUsable ? stored : '');
  }, [probedPath, modelDefaults.isPending, modelDefaults.data, runtimeSeededFor, profiles]);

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

  const schemaGroups = useMemo(() => schema.data?.groups ?? [], [schema.data?.groups]);
  const params = useMemo(() => schema.data?.params ?? [], [schema.data?.params]);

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
    queryKey: ['params', 'command', effectiveRuntime, values, modelPath, portOverride],
    queryFn: () => {
      /*
        **The preview applies the same filter as the launch.**
        `values` is seeded from `GET /api/params/defaults`, which carries
        `port: 8080` and `host`; posting it verbatim is what made the preview show
        `--port 8080` while the actual launch body stripped them. With an explicit
        override, only `port` survives (`keep: ['port']`); `host` and the rest stay
        out so the preview can never claim a listener the request will not send.
      */
      const trimmedPort = portOverride.trim();
      const params = withoutLauncherOwnedKeys(
        values,
        trimmedPort ? { keep: ['port'] } : undefined,
      );
      if (trimmedPort) params.port = Number(trimmedPort);
      return paramsApi.buildCommand(
        { ...params, model: modelPath.trim() || undefined },
        effectiveRuntime || undefined,
      );
    },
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

  /**
   * Write several parameters at once.
   *
   * The merge the remembered-settings restore uses, lifted so that a second
   * writer — the fit preview's backfill — changes the form the same way and the
   * two cannot drift apart.
   */
  const applyValues = useCallback((patch: Record<string, unknown>) => {
    setValues((current) => ({ ...current, ...patch }));
  }, []);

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
    applyValues(Object.fromEntries(userKeys.map((key) => [key, data.params[key]])));
    toast.info(translate('params.memoryRestored', { count: userKeys.length }));
  }, [probedPath, modelDefaults.data, rememberForModel, restoredFor, applyValues]);

  /*
    **Ask the engine what it would choose.**

    The VRAM band above the form is arithmetic on the file. The fitter that
    ships with the runtime knows better: compute buffers, and the memory free at
    this moment. The answer is filed under the request that produced it and
    shown only while that is still the form on screen — another model, runtime
    or `--fit` knob makes it describe a launch the user is no longer looking at.
  */
  const fitRequest = fitPreviewRequest(values, probedPath);
  const fitRequestKey = JSON.stringify(fitRequest);
  const [fit, setFit] = useState<{
    requestKey: string;
    answer: FitPreview | null;
    /** The backend's message as sent; localized when rendered. */
    error: string | null;
  } | null>(null);
  const fitPreview = useMutation({
    mutationFn: (request: FitPreviewRequest) => paramsApi.fitPreview(request),
    onSuccess: (answer, request) =>
      setFit({ requestKey: JSON.stringify(request), answer, error: null }),
    onError: (error, request) =>
      setFit({
        requestKey: JSON.stringify(request),
        answer: null,
        error: error instanceof Error ? error.message : String(error),
      }),
  });
  const fitIsCurrent = fit !== null && fit.requestKey === fitRequestKey;
  const fitAnswer = fitIsCurrent ? fit.answer : null;
  const fitError = fitIsCurrent ? fit.error : null;
  const fitVerdict = fitAnswer ? fitOutcome(fitAnswer) : null;
  const fitCanRun = probedPath.toLowerCase().endsWith('.gguf') && selectedRuntimeUsable;
  /*
    A backfill must not lose to the restore above: that merge writes the same two
    keys. While this model's remembered settings are still on their way, the
    button waits, so what the user wrote back is what stays in the form.
  */
  const rememberedSettingsLoading =
    rememberForModel && Boolean(probedPath) && modelDefaults.isPending;

  const applyFit = () => {
    if (!fitAnswer || fitVerdict?.kind !== 'apply') return;
    const fitted = fitBackfill(fitAnswer);
    applyValues(fitted);
    toast.info(
      translate('params.fit.applied', {
        ctx: fitted.ctx_size.toLocaleString(),
        layers: fitLayersLabel(fitAnswer.n_gpu_layers),
      }),
    );
  };

  const launch = async () => {
    if (launching) return;
    if (!modelPath.trim()) {
      toast.error(translate('params.modelRequired'));
      return;
    }
    const trimmedPort = portOverride.trim();
    if (trimmedPort) {
      const parsed = Number(trimmedPort);
      if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
        toast.error(translate('err.portRange'));
        return;
      }
    }
    setLaunchError(null);
    setLaunching(true);
    const abort = new AbortController();
    launchAbortRef.current?.abort();
    launchAbortRef.current = abort;
    try {
      /*
        **The launch body carries only parameters the launcher does not own.**
        `values` is seeded from `GET /api/params/defaults`, which includes
        `port: 8080`; sending that made every launch name a port explicitly and
        defeated `instance_port_start` (see `LAUNCHER_OWNED_KEYS`). Stripping it
        lets `start_instance` auto-allocate from the configured range.

        The advanced field is the one documented exception: when the user typed a
        port, `keep: ['port']` carries that single value and nothing else — `host`
        and the rest of the listener identity stay stripped.
      */
      const body = {
        ...withoutLauncherOwnedKeys(values, trimmedPort ? { keep: ['port'] } : undefined),
        ...(trimmedPort ? { port: Number(trimmedPort) } : {}),
        model: modelPath.trim(),
      };
      if (!(await preflight.check(body, effectiveRuntime))) return;
      /*
        The create request only spawns the process (`status: "starting"`).
        Success — the toast, the handoff and leaving the editor — waits until the
        backend reports the instance `running`, i.e. llama-server answered `/health`.
        A failed, stopped or timed-out load stays in the editor with the backend's
        real error and diagnosis instead of announcing a launch that did not happen
        (AGENTS §2.20/§2.53).
      */
      const created = await instancesApi.create({
        params: body,
        runtime_id: effectiveRuntime || undefined,
      });
      const instance = await waitForInstanceReady(created.id, { signal: abort.signal });
      if (abort.signal.aborted) return;
      /*
        Remember only what actually launched: a draft that failed the gate is not
        a configuration the user endorsed. Written to the backend's per-model
        layer, and only while the box is ticked — unticking it is an instruction,
        not a decoration.
      */
      if (rememberForModel) {
        try {
          /*
            Same list as the launch body: `PUT /api/models/defaults` refuses these
            keys by design, so a save that included them was a 400 and the feature
            looked broken. One definition, two call sites — the launch path used to
            have its own copy and forgot one of them (see `LAUNCHER_OWNED_KEYS`).
          */
          const remembered = withoutLauncherOwnedKeys(values);
          // Remember the runtime with the launch parameters: a model that only
          // loads on a specific build (fork vs main) must keep that build next
          // time — both here and in the model library's "load now".
          await modelsApi.saveDefaults(modelPath.trim(), remembered, effectiveRuntime || undefined);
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
        **Hand over the running instance itself, then leave the editor.**
        Launching used to leave the modal open with a toast in the corner, so the
        user had to close the dialog and switch pages by hand to actually use the
        model that had just started. The handoff carries the whole instance (id,
        model path, address) because the chat page's instance list can still be the
        pre-launch cache when it mounts; an id alone would fail to resolve and the
        page would fall back to an old instance.
      */
      rememberLaunchedInstance(client, instance);
      useHandoffStore.getState().requestChatInstance(instance);
      navigate('chat');
      toast.success(
        translate('dash.launched', {
          name: instance.name || basename(modelPath.trim()),
          port: String(instance.port ?? '—'),
        }),
      );
    } catch (error) {
      // A cancelled wait (dialog closed / page unmounted) is not a failure.
      if (isAbortedInstanceWait(error) || abort.signal.aborted) return;
      const { summary, detail } = instanceWaitFailureMessages(error);
      setLaunchError(detail);
      toast.error(summary);
    } finally {
      if (launchAbortRef.current === abort) launchAbortRef.current = null;
      setLaunching(false);
    }
  };

  /**
   * Repair actions for the selected runtime, kept inside the editor.
   *
   * The failure this answers: a profile whose `executable_path` had been moved
   * turned the whole parameter page into an error screen, and the only way to fix
   * it was to leave for Settings. Re-locating / removing / registering now happen
   * where the user hit the problem.
   */
  const registerRuntime = async () => {
    const target = newRuntimePath.trim();
    if (!target) return;
    setRuntimeBusy(true);
    try {
      const created = await runtimesApi.register({ path: target });
      await client.invalidateQueries({ queryKey: ['runtimes'] });
      setRuntimeId(created.id);
      setNewRuntimePath('');
      toast.success(translate('runtimes.added', { name: created.display_name }));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setRuntimeBusy(false);
    }
  };

  const relocateRuntime = async () => {
    if (!selectedRuntime) return;
    const target = relocatePath.trim();
    if (!target) return;
    setRuntimeBusy(true);
    try {
      const updated = await runtimesApi.relocate(selectedRuntime.id, target);
      await client.invalidateQueries({ queryKey: ['runtimes'] });
      // Same runtime id, now pointing at a working exe: the schema key did not
      // change, so refetch it explicitly instead of leaving the old 400 cached.
      await client.invalidateQueries({ queryKey: ['params', 'schema'] });
      setRuntimeId(updated.id);
      setRelocatePath('');
      toast.success(translate('runtimes.probeSuccess'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setRuntimeBusy(false);
    }
  };

  const removeRuntime = async () => {
    if (!selectedRuntime) return;
    if (!window.confirm(translate('runtimes.confirmRemove', { name: selectedRuntime.display_name }))) {
      return;
    }
    setRuntimeBusy(true);
    try {
      await runtimesApi.remove(selectedRuntime.id);
      await client.invalidateQueries({ queryKey: ['runtimes'] });
      setRuntimeId('');
      toast.success(translate('runtimes.removed'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setRuntimeBusy(false);
    }
  };

  // The launch chord comes from the backend catalogue (`shortcut_launch_params`),
  // not a literal: rebinding it in Settings changes this handler too.
  const { matches: matchesShortcut } = useShortcutBindings();

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!matchesShortcut('launch_params', event)) return;
      event.preventDefault();
      if (!launching) void launch();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
    // `launch` reads the latest values from the closure of this render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [matchesShortcut, launching, values, modelPath, effectiveRuntime, rememberForModel, portOverride]);

  const schemaError = schema.isError
    ? localizeBackendError(schema.error instanceof Error ? schema.error.message : schema.error)
    : null;
  const selectedRuntimeProblem = selectedRuntime
    ? selectedRuntime.executable_exists === false
      ? translate('err.serverNotFound')
      : translate('runtimes.probeFailed')
    : '';

  // Initial load only. A failing schema/recipes/capabilities query must degrade
  // in place below, never replace the editor with a full-page error.
  if (defaults.isPending || runtimes.isPending) return <LoadingState />;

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
            **A comfortable column, not a second window.** `xl` (1120px) covered 87%
            of a 1280px screen, which the user called out as "the floating window is
            barely smaller than the whole product". LM Studio's editor sits near
            660px; 680px keeps the label/control row readable, matches the reference
            proportion, and leaves the page visible around it.
          */
          title={translate('params.title')}
          className="h-[min(48.75rem,calc(100vh-4rem))] w-[min(42.5rem,calc(100vw-4rem))]"
        >
          <div className="flex h-full min-h-0 flex-col" data-testid="params-dialog">
            {/*
              **Top: the memory verdict, always visible.**

              LM Studio puts "Estimated Memory Usage | GPU 4.84 GB | Total 4.84 GB"
              in a fixed band above the form, so the number that decides whether the
              launch will work is never scrolled away.
            */}
            <div className="shrink-0 border-b border-[var(--border)] bg-[var(--panel)] px-[var(--space-4)] py-[var(--space-2)]">
              <div className="flex flex-wrap items-baseline justify-between gap-x-[var(--space-4)] gap-y-[var(--space-1)]">
                <span className="text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
                  {translate('params.vramEstimate')}
                </span>
                {contextIsAuto ? (
                  <span
                    data-testid="vram-auto-context"
                    className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                  >
                    {translate('params.vramAutoContext')}
                  </span>
                ) : estimateReady && vramGpuGib !== null ? (
                  <span className="flex flex-wrap items-center gap-x-[var(--space-3)] gap-y-[var(--space-1)] tnum text-[length:var(--text-xs)]">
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
              </div>
              {estimate?.is_moe && estimate.expert_count ? (
                <p
                  data-testid="vram-moe-note"
                  className="mt-[var(--space-1)] text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                >
                  {translate('params.vramMoeNote', {
                    used: String(estimate.expert_used_count ?? '?'),
                    total: String(estimate.expert_count),
                    active: `${Math.round((estimate.active_weight_fraction ?? 1) * 100)}%`,
                  })}
                </p>
              ) : null}
              {command.data?.warnings?.length ? (
                <p
                  data-testid="params-gpu-fit-notice"
                  role="status"
                  className="mt-[var(--space-1)] text-[length:var(--text-2xs)] text-[var(--warning)]"
                >
                  <span className="font-medium">{translate('params.gpuFitNotice')}: </span>
                  {command.data.warnings.join(' ')}
                </p>
              ) : null}
              {estimate?.partial ? (
                <p className="mt-[var(--space-1)] text-[length:var(--text-2xs)] text-[var(--warning)]">
                  {translate('params.vramPartialKv')}
                </p>
              ) : null}
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto px-[var(--space-4)] pb-[var(--space-3)] pt-[var(--space-3)]">
              {/*
                The load failed after the spawn: the model is not usable, so the
                user stays here with the backend's real error (and diagnosis
                evidence) instead of landing in a chat bound to a dead instance.
              */}
              {launchError ? (
                <div
                  data-testid="params-launch-error"
                  role="alert"
                  className="mb-[var(--space-2)] rounded-[var(--radius-sm)] bg-[var(--danger-subtle)] px-[var(--space-3)] py-[var(--space-2)] text-[length:var(--text-xs)] text-[var(--danger)]"
                >
                  <p className="font-medium">{translate('dash.launchFailed')}</p>
                  <p className="mt-[var(--space-0-5)] break-anywhere">{launchError}</p>
                </div>
              ) : null}
              {/*
                **Recoverable notices, in the editor itself.** The page used to
                return a full-screen `ErrorState` when the schema query failed, so a
                moved llama-server.exe hid the runtime selector and every parameter
                row. These banners keep the form mounted and put the fix next to the
                failure.
              */}
              {runtimes.isError ? (
                <div
                  data-testid="params-runtimes-notice"
                  className="mb-[var(--space-2)] flex flex-wrap items-center gap-[var(--space-2)] rounded-[var(--radius-sm)] bg-[var(--danger-subtle)] px-[var(--space-2)] py-[var(--space-1)] text-[length:var(--text-xs)] text-[var(--danger)]"
                >
                  <span className="min-w-0 flex-1">
                    {translate('runtimes.loadFailed')}:{' '}
                    {localizeBackendError(runtimes.error instanceof Error ? runtimes.error.message : runtimes.error)}
                  </span>
                  <Button size="sm" variant="ghost" onClick={() => void runtimes.refetch()}>
                    {translate('common.retry')}
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => openSettings('system')}>
                    {translate('help.openRuntimes')}
                  </Button>
                </div>
              ) : null}

              {!runtimes.isPending && !runtimes.isError && profiles.length === 0 ? (
                <div
                  data-testid="params-runtime-empty"
                  className="mb-[var(--space-2)] rounded-[var(--radius-sm)] border border-[var(--border)] bg-[var(--surface)] px-[var(--space-3)] py-[var(--space-2)]"
                >
                  <p className="text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                    {translate('runtimes.empty')}
                  </p>
                  <p className="mt-[var(--space-0-5)] text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {translate('runtimes.emptySub')}
                  </p>
                  <div className="mt-[var(--space-1-5)] flex flex-wrap items-center gap-[var(--space-2)]">
                    <PathInput
                      kind="file"
                      value={newRuntimePath}
                      onValueChange={setNewRuntimePath}
                      placeholder={translate('runtimes.pathPrompt')}
                      prompt={translate('runtimes.pathPrompt')}
                      filters={[{ name: 'Executable', extensions: ['exe'] }]}
                      inputSize="sm"
                      className="flex-1"
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={runtimeBusy}
                      disabled={!newRuntimePath.trim()}
                      onClick={() => void registerRuntime()}
                    >
                      {translate('runtimes.add')}
                    </Button>
                  </div>
                </div>
              ) : null}

              {schemaError ? (
                <div
                  data-testid="params-schema-notice"
                  className="mb-[var(--space-2)] flex flex-wrap items-center gap-[var(--space-2)] rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-[var(--space-2)] py-[var(--space-1)] text-[length:var(--text-xs)] text-[var(--warning)]"
                >
                  <span className="min-w-0 flex-1">
                    {translate('params.schemaFailed')}: {schemaError}
                  </span>
                  <Button size="sm" variant="ghost" onClick={() => void schema.refetch()}>
                    {translate('common.retry')}
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => openSettings('system')}>
                    {translate('help.openRuntimes')}
                  </Button>
                </div>
              ) : null}

              {selectedRuntime && !selectedRuntimeUsable ? (
                <div
                  data-testid="params-runtime-notice"
                  className="mb-[var(--space-2)] rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-[var(--space-3)] py-[var(--space-2)] text-[length:var(--text-xs)] text-[var(--warning)]"
                >
                  <p className="font-medium">
                    {selectedRuntime.display_name}: {selectedRuntimeProblem}
                  </p>
                  {selectedRuntime.availability_reason ? (
                    <p className="mt-[var(--space-0-5)] break-anywhere text-[length:var(--text-2xs)]">
                      {selectedRuntime.availability_reason}
                    </p>
                  ) : null}
                  <div className="mt-[var(--space-1-5)] flex flex-wrap items-center gap-[var(--space-2)]">
                    <PathInput
                      kind="file"
                      value={relocatePath}
                      onValueChange={setRelocatePath}
                      placeholder={translate('runtimes.pathPrompt')}
                      prompt={translate('runtimes.pathPrompt')}
                      filters={[{ name: 'Executable', extensions: ['exe'] }]}
                      inputSize="sm"
                      className="flex-1"
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={runtimeBusy}
                      disabled={!relocatePath.trim()}
                      onClick={() => void relocateRuntime()}
                    >
                      {translate('settings.systemAddRuntime')}
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={runtimeBusy}
                      onClick={() => void removeRuntime()}
                    >
                      {translate('runtimes.remove')}
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => openSettings('system')}>
                      {translate('help.openRuntimes')}
                    </Button>
                  </div>
                </div>
              ) : null}

              {/*
                **Launch target: two dense label-left rows.** LM Studio keeps the
                model identifier on one line with its name beside it. Stacking a
                label above each control cost a full text line per field and set
                the controls on a different left edge than the parameter list.
              */}
              <div className="flex flex-col divide-y divide-[var(--border)]">
                <Field label={translate('params.runtimeSelect')} orientation="compact">
                  <select
                    value={effectiveRuntime}
                    onChange={(event) => {
                      // An explicit choice outranks the model's remembered runtime.
                      manualRuntimeRef.current = probedPath;
                      setRuntimeId(event.target.value);
                    }}
                    data-testid="param-runtime-select"
                    className="h-[var(--control-h-sm)] w-full rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-[var(--space-2)] text-[length:var(--text-xs)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
                  >
                    {profiles.map((profile) => (
                      <option key={profile.id} value={profile.id}>
                        {profile.display_name}
                        {usable(profile)
                          ? ''
                          : ` — ${
                              profile.executable_exists === false
                                ? translate('err.serverNotFound')
                                : translate('runtimes.probeFailed')
                            }`}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field
                  label={translate('params.model')}
                  htmlFor="param-model-path"
                  orientation="compact"
                >
                  <PathInput
                    id="param-model-path"
                    kind="file"
                    value={modelPath}
                    onValueChange={setModelPath}
                    placeholder={translate('dash.model')}
                    filters={pathFiltersFor('model')}
                    inputSize="sm"
                    className="w-full"
                  />
                </Field>
              </div>

              {ctxTooHigh ? (
                <p className="mt-[var(--space-2)] rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-[var(--space-2)] py-[var(--space-1)] text-[length:var(--text-xs)] text-[var(--warning)]">
                  {translate('params.ctxAboveNative', { native: nativeContext.toLocaleString() })}
                </p>
              ) : null}

              {/*
                Search only exists for the advanced view: with two rows on screen
                there is nothing to search, and an always-present empty box reads as
                broken.
              */}
              {showAdvanced ? (
                <div className="mt-[var(--space-3)] flex items-center gap-[var(--space-2)]">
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
                **Advanced: single-launch port override.** Empty means the launcher
                allocates from `instance_port_start–instance_port_end`; a value is
                sent as this launch's `port` only and is never written to the
                per-model defaults (`PUT /api/models/defaults` refuses it).
              */}
              {showAdvanced ? (
                <div className="mt-[var(--space-2)] flex flex-wrap items-end gap-[var(--space-2)]">
                  <Field label={translate('dash.launchPort')} htmlFor="param-port-override">
                    <div className="flex flex-wrap items-center gap-[var(--space-2)]">
                      <Input
                        id="param-port-override"
                        type="number"
                        inputSize="sm"
                        min={1}
                        max={65535}
                        value={portOverride}
                        onChange={(event) => setPortOverride(event.target.value)}
                        placeholder={translate('dash.launchPortPh')}
                        className="max-w-[10rem]"
                      />
                      <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                        {translate('dash.launchPortHelp')}
                        {portRangeText}
                      </span>
                    </div>
                  </Field>
                </div>
              ) : null}

              {/*
                **Dense rows, no per-row chrome, no card per group.** The LM Studio
                editor is one calm column: a quiet section label, then rows divided
                by hairlines. Wrapping each group in a bordered, tinted card read as
                decoration and added padding around every row.
              */}
              <div className="mt-[var(--space-3)] flex flex-col gap-[var(--space-3)]">
                {visibleSections.sections.map((section) => (
                  <section
                    key={section.key}
                    data-testid={`param-group-${section.key}`}
                    className="flex flex-col"
                  >
                    <h3 className="mb-[var(--space-1)] px-[var(--space-3)] text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
                      {groupLabel(section, zh)}
                    </h3>
                    <div className="divide-y divide-[var(--border)]">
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
                    {['ctx_size', 'n_gpu_layers'].every((key) =>
                      section.rows.some((row) => row.key === key),
                    ) ? (
                      <FitPreviewBlock
                        canRun={fitCanRun}
                        busy={fitPreview.isPending}
                        answer={fitAnswer}
                        error={fitError ? localizeBackendError(fitError) : null}
                        outcome={fitVerdict}
                        canApply={!rememberedSettingsLoading}
                        onRun={() => fitPreview.mutate(fitRequest)}
                        onApply={applyFit}
                      />
                    ) : null}
                  </section>
                ))}
                {visibleSections.sections.length === 0 ? (
                  <p className="py-[var(--space-6)] text-center text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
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
                    className="px-[var(--space-3)] text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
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
                <div className="mt-[var(--space-3)] flex flex-wrap items-center gap-[var(--space-2)] border-t border-[var(--border)] pt-[var(--space-2)]">
                  <span className="flex-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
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
              <details className="mt-[var(--space-3)] border-t border-[var(--border)] pt-[var(--space-2)]">
                <summary className="cursor-pointer text-[length:var(--text-xs)] text-[var(--text-secondary)]">
                  {translate('params.cmdTitle')}
                </summary>
                <div className="pt-[var(--space-2)]">
                  {/*
                    The preview states the port policy for **this** launch: the
                    launcher's range when the field is empty, the explicit value
                    when it is not. Previously the preview just showed `--port 8080`
                    from the defaults, which was never sent.
                  */}
                  <p
                    data-testid="params-port-policy"
                    className="mb-[var(--space-1)] text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                  >
                    {portOverride.trim()
                      ? `${translate('dash.launchPort')}: ${portOverride.trim()}`
                      : `${translate('dash.launchPortHelp')}${portRangeText}`}
                  </p>
                  {command.isError ? (
                    <p
                      data-testid="params-command-notice"
                      className="mb-[var(--space-1)] text-[length:var(--text-2xs)] text-[var(--warning)]"
                    >
                      {translate('params.cmdBuildFailed')}:{' '}
                      {localizeBackendError(
                        command.error instanceof Error ? command.error.message : command.error,
                      )}
                    </p>
                  ) : null}
                  {command.data ? (
                    <>
                      <pre className="max-h-[14rem] overflow-auto whitespace-pre-wrap break-anywhere rounded-[var(--radius-sm)] bg-[var(--code-bg)] p-[var(--space-2)] font-mono text-[length:var(--text-2xs)] text-[var(--code-fg)]">
                        {command.data.command}
                      </pre>
                      {command.data.suppressed?.length ? (
                        <p className="mt-[var(--space-1)] text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                          {translate('params.suppressedTitle')}: {command.data.suppressed.join(', ')}
                        </p>
                      ) : null}
                      {command.data.adjusted?.length ? (
                        <p
                          data-testid="params-adjusted-notice"
                          className="mt-[var(--space-1)] text-[length:var(--text-2xs)] text-[var(--warning)]"
                        >
                          {translate('params.adjustedContext', {
                            value: String(defaults.data?.ctx_size ?? ''),
                          })}
                        </p>
                      ) : null}
                    </>
                  ) : command.isError ? null : (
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
            <footer className="shrink-0 border-t border-[var(--border)] px-[var(--space-4)] py-[var(--space-2)]">
              <div className="flex flex-wrap items-center justify-between gap-[var(--space-3)]">
                <div className="flex flex-wrap items-center gap-[var(--space-4)]">
                  <label className="flex items-center gap-[var(--space-2)] text-[length:var(--text-xs)] text-[var(--text-secondary)]">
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
                <div className="flex items-center gap-[var(--space-2)]">
                  {launching ? (
                    <span
                      data-testid="params-launch-status"
                      role="status"
                      aria-live="polite"
                      className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                    >
                      {translate('dash.launching')}
                    </span>
                  ) : null}
                  <Button variant="secondary" onClick={() => navigate('chat')}>
                    {translate('common.cancel')}
                  </Button>
                  <Button
                    variant="primary"
                    data-testid="params-launch"
                    onClick={() => void launch()}
                    loading={launching}
                  >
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
        <span className="flex flex-col gap-[var(--space-1)]">
          {summary ? <span className="font-medium">{summary}</span> : null}
          {detail ? <span className="whitespace-pre-wrap">{detail}</span> : null}
        </span>
      }
      label={translate('params.helpFor', { name: label })}
    />
  );

  if (kind === 'switch' || kind === 'boolean') {
    return (
      <Field label={label} orientation="compact" adornment={hint}>
        <input
          type="checkbox"
          checked={Boolean(value)}
          disabled={unsupported}
          onChange={(event) => onChange(event.target.checked)}
          aria-label={label}
          className={cn(
            'relative h-[1.375rem] w-[2.375rem] cursor-pointer appearance-none rounded-[var(--radius-pill)]',
            'border border-[var(--border-control)] bg-[var(--surface-sunken)]',
            'transition-colors duration-100',
            'checked:border-[var(--accent)] checked:bg-[var(--accent)]',
            'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
            'disabled:cursor-not-allowed disabled:border-[var(--border)]',
            "before:absolute before:top-1/2 before:start-[0.125rem] before:size-[1rem] before:-translate-y-1/2",
            'before:rounded-full before:bg-[var(--surface)] before:shadow-[var(--shadow-sm)]',
            'before:transition-[inset-inline-start] before:duration-100',
            'checked:before:start-[1.125rem]',
          )}
        />
        {unsupported ? <Unsupported /> : null}
      </Field>
    );
  }

  if (kind === 'select' || kind === 'multi') {
    const options = param.upstream_options ?? param.options ?? [];
    const labels = param.option_labels ?? {};
    const current = Array.isArray(value) ? value.map(String) : [String(value ?? '')];
    return (
      <Field
        label={label}
        htmlFor={`param-${param.key}`}
        orientation="compact"
        adornment={hint}
      >
        <select
          id={`param-${param.key}`}
          value={current[0] ?? ''}
          onChange={(event) => onChange(event.target.value)}
          disabled={unsupported}
          multiple={kind === 'multi'}
          className="h-[var(--control-h-sm)] w-full max-w-[16rem] rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-[var(--space-2)] text-[length:var(--text-xs)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)] disabled:cursor-not-allowed"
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
      <Field
        label={label}
        htmlFor={`param-${param.key}`}
        orientation="compact"
        adornment={hint}
      >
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
    <Field
      label={label}
      htmlFor={`param-${param.key}`}
      orientation="compact"
      adornment={hint}
    >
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
