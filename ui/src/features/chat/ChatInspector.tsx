import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { BookOpen, Cpu, Sliders, Sparkles, Star } from 'lucide-react';
import { chatPresetsApi, chatsApi, knowledgeApi } from '@/lib/api';
import type { Conversation, Instance, ModelEntry, Preset } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/Button';
import { Field, Input } from '@/components/ui/Input';
import {
  CHAT_PARAM_DEFAULTS,
  resolveChatSettings,
  type ResolvedChatSettings,
} from '@/features/chat/settings';
import { KnowledgeMultiSelect } from '@/features/chat/KnowledgeMultiSelect';
import { libraryModelKey, sameModelPath } from '@/features/chat/agentRunTarget';
import {
  applyPresetToDraftParams,
  formatPresetIssues,
  presetMatchesDraft,
  presetParamsFromDraft,
  validatePresetParams,
  PRESET_PARAM_FIELDS,
  PRESET_THINKING_OPTIONS,
} from '@/features/chat/presetParams';
import { ParamNumberRow } from '@/features/chat/ParamNumberRow';
import { CHAT_PRESETS_QUERY_KEY, PresetManager } from '@/features/chat/PresetManager';

/**
 * The chat inspector: how **this conversation** generates.
 *
 * 2.3.1 removed the old two-view split. The "Integrations" half (tool root,
 * skills, web-search switch) duplicated controls that now live in the composer
 * pills — the one place tools are chosen — and the next major release replaces
 * the tool/integration model wholesale. Keeping a second, half-wired control
 * surface in the inspector promised a "configuration" that the product no
 * longer had. The only capability left here is the per-conversation "use
 * memory" switch, which has no composer pill.
 *
 * Two rules are load-bearing:
 *
 * - The panel edits a **draft**. Nothing is sent until Save, so a half-typed
 *   system prompt cannot leak into the next message. On failure the draft is
 *   kept and the error is shown (§2.20: never report success for a failed save).
 * - The system prompt is stored under `params.system`, which is the key
 *   `chat_store.PARAM_KEYS` accepts. The previous build wrote `system_prompt`,
 *   which the allow-list dropped silently — the panel said "saved" and the prompt
 *   never reached the model.
 */
export function ChatInspector({
  conversation,
  instances,
  activeInstanceId,
  onClose,
  onSaved,
  width = 0,
  libraryModels = [],
  onLoadOtherModel,
  modelSwitchBlocked = false,
}: {
  conversation: Conversation | null;
  instances: Instance[];
  activeInstanceId: string | null;
  onClose: () => void;
  /** Pixels; 0 means "use the CSS default". */
  width?: number;
  onSaved: (settings: ResolvedChatSettings) => void;
  /**
   * Chat models that are not running, offered for an on-demand binding. The
   * parent owns the scan so this panel and the conversation's model switcher
   * list the same library.
   */
  libraryModels?: ModelEntry[];
  /** Opens the parameter page, where a stopped model is launched. */
  onLoadOtherModel?: () => void;
  /** A live run is using the current binding; a switch waits for the next turn. */
  modelSwitchBlocked?: boolean;
}) {
  const resolved = useMemo(() => resolveChatSettings(conversation), [conversation]);
  const [draft, setDraft] = useState(() => ({ ...resolved }));
  const [saving, setSaving] = useState(false);
  const [managerOpen, setManagerOpen] = useState(false);
  const queryClient = useQueryClient();
  /**
   * Fields the user has edited in the current draft.
   *
   * A conversation refresh with the **same id** (a pill write, a knowledge
   * binding, a model PATCH) must not wipe unsaved edits, but fields the user has
   * not touched still need to follow the server (the memory checkbox, for
   * example). Only a different conversation (or a successful save) re-seeds the
   * whole draft; otherwise untouched fields merge from `resolved`.
   */
  const dirtyFieldsRef = useRef<Set<string>>(new Set());
  const draftConversationIdRef = useRef<string | null>(null);
  const touch = (field: string) => {
    dirtyFieldsRef.current.add(field);
  };

  // Full re-seed when the conversation changes — keeping the old draft would
  // apply one conversation's prompt to another. Same conversation: merge only the
  // fields the user has not edited, so an unrelated server refresh cannot drop a
  // half-typed system prompt (audit D4-4 / P2-22).
  useEffect(() => {
    const id = conversation?.id ?? null;
    if (draftConversationIdRef.current !== id) {
      draftConversationIdRef.current = id;
      dirtyFieldsRef.current.clear();
      setDraft({ ...resolved });
      return;
    }
    if (!conversation) return;
    setDraft((current) => {
      const dirty = dirtyFieldsRef.current;
      const params: Record<string, unknown> = { ...resolved.params };
      for (const field of dirty) {
        if (!field.startsWith('params.')) continue;
        const key = field.slice('params.'.length);
        if (key in current.params) params[key] = current.params[key];
        else delete params[key];
      }
      return {
        ...current,
        instanceId: dirty.has('instanceId') ? current.instanceId : resolved.instanceId,
        model: dirty.has('model') ? current.model : resolved.model,
        modelKey: dirty.has('modelKey') ? current.modelKey : resolved.modelKey,
        projectId: resolved.projectId,
        knowledgeBaseIds: dirty.has('knowledgeBaseIds')
          ? current.knowledgeBaseIds
          : resolved.knowledgeBaseIds,
        systemPrompt: dirty.has('systemPrompt') ? current.systemPrompt : resolved.systemPrompt,
        thinking: dirty.has('thinking') ? current.thinking : resolved.thinking,
        params,
      };
    });
  }, [conversation, resolved]);

  const knowledge = useQuery({ queryKey: ['knowledge'], queryFn: knowledgeApi.list, staleTime: 30_000 });
  const bases = knowledge.data?.bases ?? [];
  const presetsQuery = useQuery({
    queryKey: CHAT_PRESETS_QUERY_KEY,
    queryFn: chatPresetsApi.list,
    staleTime: 30_000,
  });
  const presets = useMemo(() => presetsQuery.data?.presets ?? [], [presetsQuery.data]);
  const defaultPresetId = presetsQuery.data?.default_preset_id ?? null;

  const patchParams = (changes: Record<string, unknown>) => {
    for (const key of Object.keys(changes)) touch(`params.${key}`);
    setDraft((current) => ({ ...current, params: { ...current.params, ...changes } }));
  };

  const draftPresetParams = useMemo(
    () => presetParamsFromDraft(draft.params, draft.thinking),
    [draft.params, draft.thinking],
  );
  const draftIssues = useMemo(() => validatePresetParams(draftPresetParams), [draftPresetParams]);
  const matchedPresetId = useMemo(
    () => presets.find((preset) => presetMatchesDraft(preset, draft))?.id ?? '',
    [presets, draft],
  );

  const applyPresetToDraft = (preset: Preset) => {
    touch('systemPrompt');
    touch('thinking');
    for (const field of PRESET_PARAM_FIELDS) touch(`params.${field.key}`);
    touch('params.seed');
    setDraft((current) => ({
      ...current,
      systemPrompt: preset.system,
      thinking: preset.params.thinking,
      params: applyPresetToDraftParams(current.params, preset),
    }));
  };

  const choosePreset = (id: string) => {
    const preset = presets.find((item) => item.id === id);
    if (!preset) return;
    applyPresetToDraft(preset);
    toast.success(translate('chat.presetAppliedDraft'));
  };

  const draftInstance = draft.instanceId
    ? instances.find((instance) => instance.id === draft.instanceId)
    : undefined;
  const libraryMatch = draft.model
    ? libraryModels.find((entry) => sameModelPath(entry.path, draft.model))
    : undefined;
  const draftModelSelectValue = draft.instanceId
    ? draft.instanceId
    : draft.model
      ? `model:${draft.model}`
      : (activeInstanceId ?? '');
  const draftModelSource = !draft.model
    ? draftInstance
      ? translate('chat.modelSourceRunning', {
          name: draftInstance.name || draftInstance.model_path,
        })
      : translate('chat.modelSourceUnbound')
    : draftInstance?.status === 'running'
      ? translate('chat.modelSourceRunning', {
          name: draftInstance.name || draftInstance.model_path,
        })
      : draftInstance?.status === 'starting'
        ? translate('chat.modelSourceStarting', {
            name: draftInstance.name || draftInstance.model_path,
          })
        : translate('chat.modelSourceOnDemand');

  const persistConversation = async (): Promise<ResolvedChatSettings> => {
    if (!conversation) throw new Error('no conversation');
    const params: Record<string, unknown> = { ...draft.params, thinking: draft.thinking };
    if (draft.systemPrompt.trim()) params.system = draft.systemPrompt;
    else delete params.system;

    // The instance picker and the model binding move together. A selected
    // running instance always supplies its own path/key (never a stale binding
    // left from a previous pick); choosing "no instance" keeps the
    // conversation's bound model so residency can still load it on demand.
    const selectedInstance = draft.instanceId
      ? instances.find((instance) => instance.id === draft.instanceId)
      : undefined;
    const model = selectedInstance ? selectedInstance.model_path || null : draft.model;
    const modelKey = selectedInstance ? selectedInstance.model_key ?? null : draft.modelKey;
    const next: ResolvedChatSettings = { ...draft, model, modelKey };

    await chatsApi.update(conversation.id, {
      instance_id: draft.instanceId,
      model,
      model_key: modelKey,
      /*
        The array is the only binding field on the wire. The backend mirrors
        `knowledge_base_id = ids[0]` itself (both columns are written from one
        body), so sending the scalar as well would be a second opinion about the
        primary — the one thing the server cannot arbitrate. `setKnowledgeBases`
        in ChatPage follows the same rule.
      */
      knowledge_base_ids: draft.knowledgeBaseIds,
      params,
    });
    return next;
  };

  const save = async () => {
    if (!conversation) return;
    if (draftIssues.length) {
      toast.error(formatPresetIssues(draftIssues));
      return;
    }
    setSaving(true);
    try {
      const next = await persistConversation();
      dirtyFieldsRef.current.clear();
      onSaved(next);
      toast.success(translate('chat.settingsSaved'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setSaving(false);
    }
  };

  /**
   * Save this conversation, then make the same system prompt + generation
   * params the defaults for every **new** conversation.
   *
   * The two writes are sequential on purpose: if the conversation PATCH fails we
   * must not silently change what future chats inherit, and if the defaults PUT
   * fails the user still sees that the conversation itself was saved. Existing
   * conversations keep their own params — only new ones read these defaults.
   */
  const saveAsDefault = async () => {
    if (!conversation) return;
    if (draftIssues.length) {
      toast.error(formatPresetIssues(draftIssues));
      return;
    }
    setSaving(true);
    try {
      const next = await persistConversation();
      dirtyFieldsRef.current.clear();
      onSaved(next);
      const state = await chatPresetsApi.saveDefaults({
        system: draft.systemPrompt,
        params: presetParamsFromDraft(draft.params, draft.thinking),
      });
      queryClient.setQueryData(CHAT_PRESETS_QUERY_KEY, state);
      void queryClient.invalidateQueries({ queryKey: CHAT_PRESETS_QUERY_KEY });
      toast.success(translate('chat.presetSavedAsDefault'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setSaving(false);
    }
  };

  return (
    <aside
      data-testid="chat-inspector"
      aria-label={translate('chat.inspector')}
      /*
        `--inspector-w` is the default; a stored/configured width overrides it inline.
        Without the override the store's `inspectorWidth` (fed from
        `chat_panel_width`) reached nothing, which is why the setting had no visible
        effect even after the config key was hydrated.
      */
      style={width > 0 ? ({ ['--inspector-w' as string]: `${width}px` } as React.CSSProperties) : undefined}
      className="flex min-h-0 w-[var(--inspector-w)] shrink-0 flex-col border-s border-[var(--border)] bg-[var(--panel)]"
    >
      <header className="flex items-center gap-2 border-b border-[var(--border)] px-3 py-2">
        <Sliders size={14} aria-hidden="true" className="text-[var(--text-tertiary)]" />
        <h2 className="flex-1 truncate text-[length:var(--text-xs)] font-medium">
          {translate('chat.inspector')}
        </h2>
        <Button variant="ghost" size="sm" onClick={onClose} aria-label={translate('common.close')}>
          ×
        </Button>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        {!conversation ? (
          <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            {translate('chat.inspectorHint')}
          </p>
        ) : (
          <div className="flex flex-col gap-4" data-testid="inspector-config-view">
            <section className="flex flex-col gap-1.5" aria-labelledby="inspector-section-preset">
              <SectionTitle id="inspector-section-preset" icon={<Star size={12} />}>
                {translate('inspector.sectionPreset')}
              </SectionTitle>
              <div className="flex items-center gap-1.5">
                <select
                  aria-label={translate('chat.presetLabel')}
                  data-testid="inspector-preset-select"
                  value={matchedPresetId}
                  onChange={(event) => choosePreset(event.target.value)}
                  className="h-[var(--control-h)] min-w-0 flex-1 rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)]"
                >
                  <option value="">{translate('chat.presetNone')}</option>
                  {presets.map((preset) => (
                    <option key={preset.id} value={preset.id}>
                      {preset.name}
                      {preset.id === defaultPresetId
                        ? ` · ${translate('chat.presetDefaultBadge')}`
                        : ''}
                    </option>
                  ))}
                </select>
                <Button
                  variant="secondary"
                  size="sm"
                  data-testid="inspector-preset-manage"
                  onClick={() => setManagerOpen(true)}
                >
                  {translate('chat.presetManage')}
                </Button>
              </div>
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('chat.presetDraftHint')}
              </p>
            </section>

            <section className="flex flex-col gap-2" aria-labelledby="inspector-section-model">
              <SectionTitle id="inspector-section-model" icon={<Cpu size={12} />}>
                {translate('inspector.sectionModel')}
              </SectionTitle>
              <Field label={translate('chat.contextSection')}>
                <select
                  aria-label={translate('chat.contextSection')}
                  data-testid="inspector-model-select"
                  value={draftModelSelectValue}
                  disabled={modelSwitchBlocked}
                  onChange={(event) => {
                    const value = event.target.value;
                    touch('instanceId');
                    touch('model');
                    touch('modelKey');
                    if (value.startsWith('model:')) {
                      const path = value.slice('model:'.length);
                      const entry = libraryModels.find((model) => sameModelPath(model.path, path));
                      setDraft((current) => ({
                        ...current,
                        instanceId: null,
                        model: entry?.path ?? path,
                        modelKey: libraryModelKey(
                          entry?.path ?? path,
                          entry?.manifest?.model_key,
                        ),
                      }));
                      return;
                    }
                    const instanceId = value || null;
                    if (!instanceId) {
                      // Keep the conversation's existing binding; only detach the
                      // instance selection.
                      setDraft((current) => ({
                        ...current,
                        instanceId: null,
                        model: resolved.model,
                        modelKey: resolved.modelKey,
                      }));
                      return;
                    }
                    const selected = instances.find((instance) => instance.id === instanceId);
                    setDraft((current) => ({
                      ...current,
                      instanceId,
                      model: selected ? selected.model_path || null : current.model,
                      modelKey: selected ? selected.model_key ?? null : current.modelKey,
                    }));
                  }}
                  className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)]"
                >
                  <option value="">{translate('chat.noInstance')}</option>
                  {instances.map((instance) => (
                    <option key={instance.id} value={instance.id}>
                      {instance.name || instance.model_path}
                    </option>
                  ))}
                  {libraryModels.length || (draft.model && !draft.instanceId) ? (
                    <optgroup label={translate('chat.modelGroupLibrary')}>
                      {draft.model && !draft.instanceId && !libraryMatch ? (
                        <option value={`model:${draft.model}`}>
                          {`${draft.model.split(/[\\/]/).pop() || draft.model} · ${translate('chat.modelLibrarySuffix')}`}
                        </option>
                      ) : null}
                      {libraryModels.map((entry) => (
                        <option key={entry.path} value={`model:${entry.path}`}>
                          {`${entry.filename} · ${translate('chat.modelLibrarySuffix')}`}
                        </option>
                      ))}
                    </optgroup>
                  ) : null}
                </select>
              </Field>

              <div
                data-testid="inspector-model-binding"
                className="rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface-sunken)] px-2.5 py-2"
              >
                <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {translate('chat.modelBindingLabel')}
                </p>
                <p
                  data-testid="inspector-model-binding-value"
                  title={draft.model ?? undefined}
                  className="mt-0.5 break-all font-mono text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
                >
                  {draft.model || translate('chat.modelBindingNone')}
                </p>
                {draft.modelKey ? (
                  <p className="mt-0.5 break-all text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {translate('chat.modelBindingKey', { key: draft.modelKey })}
                  </p>
                ) : null}
                <p
                  data-testid="inspector-model-binding-source"
                  className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                >
                  {draftModelSource}
                </p>
                {modelSwitchBlocked ? (
                  <p
                    data-testid="inspector-model-switch-blocked"
                    className="mt-1 text-[length:var(--text-2xs)] text-[var(--warning)]"
                  >
                    {translate('chat.modelSwitchBlocked')}
                  </p>
                ) : null}
                {draft.model && !instances.some((instance) => instance.id === draft.instanceId) ? (
                  <p
                    data-testid="inspector-model-binding-residency"
                    className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                  >
                    {translate('chat.modelBindingResidencyHint')}
                  </p>
                ) : null}
                {onLoadOtherModel ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="mt-1 px-0"
                    data-testid="inspector-load-other-model"
                    onClick={onLoadOtherModel}
                  >
                    {translate('chat.loadOtherModel')}
                  </Button>
                ) : null}
              </div>
            </section>

            <section className="flex flex-col gap-2" aria-labelledby="inspector-section-knowledge">
              <SectionTitle id="inspector-section-knowledge" icon={<BookOpen size={12} />}>
                {translate('inspector.sectionKnowledge')}
              </SectionTitle>
              {/*
                The SAME component the composer pill renders. The old control was a
                `<select>`, which could only ever express one base — the column's
                multi-base payload existed but had no surface. Extracting the list
                is what keeps the two surfaces one state (AGENTS §2.27): this one
                edits the *draft*, the pill writes the record directly, and both
                read the same `knowledgeBaseIds` shape.
              */}
              <div className="rounded-[var(--radius-md)] border border-[var(--border)]">
                <KnowledgeMultiSelect
                  bases={bases}
                  value={draft.knowledgeBaseIds}
                  onChange={(ids) => {
                    touch('knowledgeBaseIds');
                    setDraft((current) => ({ ...current, knowledgeBaseIds: ids }));
                  }}
                  testIdPrefix="inspector-knowledge"
                  className="max-h-[min(18rem,40vh)]"
                />
              </div>
            </section>

            <section className="flex flex-col gap-2" aria-labelledby="inspector-section-prompt">
              <SectionTitle id="inspector-section-prompt">{translate('inspector.sectionPrompt')}</SectionTitle>
              <textarea
                aria-label={translate('chat.systemPrompt')}
                data-testid="inspector-system-prompt"
                value={draft.systemPrompt}
                onChange={(event) => {
                  touch('systemPrompt');
                  setDraft((current) => ({ ...current, systemPrompt: event.target.value }));
                }}
                rows={5}
                className="w-full resize-y rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 py-1.5 text-[length:var(--text-xs)] leading-[var(--leading-relaxed)]"
              />
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('chat.systemPromptHelp')}
              </p>
            </section>

            <section className="flex flex-col gap-2" aria-labelledby="inspector-section-thinking">
              <SectionTitle id="inspector-section-thinking">{translate('inspector.sectionThinking')}</SectionTitle>
              <div className="flex flex-col gap-1">
                {PRESET_THINKING_OPTIONS.map(([value, key]) => {
                  const active = draft.thinking === value;
                  return (
                    <button
                      key={value}
                      type="button"
                      data-testid={`inspector-thinking-${value}`}
                      aria-pressed={active}
                      onClick={() => {
                        touch('thinking');
                        setDraft((current) => ({ ...current, thinking: value }));
                      }}
                      className={cn(
                        'min-h-[var(--control-h-sm)] rounded-[var(--radius-sm)] border px-2 text-start text-[length:var(--text-2xs)]',
                        active
                          ? 'border-[var(--accent)] bg-[var(--accent-subtle)] text-[var(--accent-text)]'
                          : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
                      )}
                    >
                      {translate(key)}
                    </button>
                  );
                })}
              </div>
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('chat.thinkingHelp')}
              </p>
            </section>

            <section className="flex flex-col gap-2" aria-labelledby="inspector-section-sampling">
              <SectionTitle id="inspector-section-sampling">{translate('inspector.sectionSampling')}</SectionTitle>
              <fieldset className="flex flex-col gap-2">
                <legend className="sr-only">{translate('chat.sampling')}</legend>
                {PRESET_PARAM_FIELDS.map((field) => {
                  const value = Number(draft.params[field.key] ?? CHAT_PARAM_DEFAULTS[field.key]);
                  return (
                    <ParamNumberRow
                      key={field.key}
                      field={field}
                      label={translate(field.labelKey)}
                      value={value}
                      testId={`inspector-${field.key.replace(/_/g, '-')}`}
                      describedBy={draftIssues.length ? 'inspector-params-error' : undefined}
                      onChange={(next) => patchParams({ [field.key]: next })}
                    />
                  );
                })}
                <Field label={translate('chat.presetSeedLabel')} htmlFor="inspector-seed">
                  <Input
                    id="inspector-seed"
                    data-testid="inspector-seed"
                    value={
                      typeof draft.params.seed === 'number' ||
                      typeof draft.params.seed === 'string'
                        ? String(draft.params.seed)
                        : ''
                    }
                    inputMode="numeric"
                    placeholder={translate('chat.presetSeedPlaceholder')}
                    aria-describedby={draftIssues.length ? 'inspector-params-error' : undefined}
                    onChange={(event) => {
                      const raw = event.target.value;
                      const trimmed = raw.trim();
                      touch('params.seed');
                      setDraft((current) => {
                        const params = { ...current.params };
                        if (!trimmed) delete params.seed;
                        else if (/^[+-]?\d+$/.test(trimmed)) params.seed = Number(trimmed);
                        // Keep invalid text as-is so validation flags it instead of
                        // silently dropping the user's input.
                        else params.seed = raw;
                        return { ...current, params };
                      });
                    }}
                  />
                </Field>
                <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {translate('chat.presetSeedHelp')}
                </p>
                {draftIssues.length ? (
                  <p
                    id="inspector-params-error"
                    role="alert"
                    data-testid="inspector-params-error"
                    className="text-[length:var(--text-2xs)] text-[var(--danger)]"
                  >
                    {formatPresetIssues(draftIssues)}
                  </p>
                ) : null}
              </fieldset>
            </section>

            <section className="flex flex-col gap-2" aria-labelledby="inspector-section-capabilities">
              <SectionTitle id="inspector-section-capabilities" icon={<Sparkles size={12} />}>
                {translate('inspector.sectionCapabilities')}
              </SectionTitle>
              {/*
                Memory is per conversation, like agent mode: turning it on for a project
                chat must not silently inject notes into every other conversation. The
                editor lives in Settings → 聊天; this is the switch that decides whether
                *this* conversation reads it. It is the one capability with no composer
                pill, which is why it stays here after the Integrations view was removed.
              */}
              <label className="flex items-start gap-2 rounded-[var(--radius-md)] border border-[var(--border)] p-2">
                <input
                  type="checkbox"
                  data-testid="inspector-memory"
                  checked={Boolean(draft.params.memory)}
                  onChange={(event) => patchParams({ memory: event.target.checked })}
                  className="mt-0.5 accent-[var(--accent)]"
                />
                <span className="flex-1">
                  <span className="block text-[length:var(--text-xs)] font-medium">
                    {translate('chat.useMemory')}
                  </span>
                  <span className="block text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {translate('chat.useMemoryHelp')}
                  </span>
                </span>
              </label>
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('inspector.capabilitiesHint')}
              </p>
            </section>
          </div>
        )}
      </div>

      {conversation ? (
        <footer className="flex flex-col gap-2 border-t border-[var(--border)] p-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              variant="primary"
              className="min-w-[8rem] flex-1"
              loading={saving}
              onClick={() => void save()}
              data-testid="inspector-save"
            >
              {translate('chat.settings')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              loading={saving}
              onClick={() => void saveAsDefault()}
              data-testid="inspector-save-default"
              title={translate('inspector.saveAsDefaultHint')}
            >
              {translate('inspector.saveAsDefault')}
            </Button>
          </div>
        </footer>
      ) : null}

      <PresetManager
        open={managerOpen}
        onClose={() => setManagerOpen(false)}
        onApply={(preset) => {
          applyPresetToDraft(preset);
          toast.success(translate('chat.presetAppliedDraft'));
        }}
      />
    </aside>
  );
}

function SectionTitle({
  id,
  icon,
  children,
}: {
  id: string;
  icon?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <h3
      id={id}
      className="flex items-center gap-1.5 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]"
    >
      {icon ? (
        <span aria-hidden="true" className="text-[var(--text-tertiary)]">
          {icon}
        </span>
      ) : null}
      {children}
    </h3>
  );
}
