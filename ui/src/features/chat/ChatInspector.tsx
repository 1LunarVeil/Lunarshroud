import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { toast } from 'sonner';
import { BookOpen, Cpu, Sliders, Sparkles, Wrench } from 'lucide-react';
import { chatsApi, knowledgeApi, skillsApi } from '@/lib/api';
import { pickPath } from '@/lib/api/client';
import type { Conversation, Instance } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/Button';
import { Field, Input } from '@/components/ui/Input';
import { resolveChatSettings, type ResolvedChatSettings, type ThinkingMode } from '@/features/chat/settings';
import { KnowledgeMultiSelect } from '@/features/chat/KnowledgeMultiSelect';
import { useUiStore } from '@/lib/stores/ui';

/**
 * The chat inspector: how **this conversation** generates, and what it may use.
 *
 * 1.0 had this panel; 2.0 lost it while keeping every part of the mechanism —
 * the store's `inspectorOpen`/`inspectorWidth`, the CSS tokens, and all the i18n
 * copy. Restoring the panel is therefore wiring, not new design.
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
  toolRoot,
  onClose,
  onSaved,
  width = 0,
  webSearchAvailable = false,
}: {
  conversation: Conversation | null;
  instances: Instance[];
  activeInstanceId: string | null;
  toolRoot: string | null;
  onClose: () => void;
  /** Pixels; 0 means "use the CSS default". */
  width?: number;
  onSaved: (settings: ResolvedChatSettings) => void;
  /**
   * 联网搜索可用性由**后端**判定（`/api/system/config` 的
   * `web_search_available`，来自 `core.web_fetch.gate_reason()`）。
   * 不传时为 false：不可用的控件不渲染，与 composer 图标同一份真相。
   */
  webSearchAvailable?: boolean;
}) {
  const resolved = useMemo(() => resolveChatSettings(conversation), [conversation]);
  const [draft, setDraft] = useState(() => ({ ...resolved }));
  const [saving, setSaving] = useState(false);
  /*
    Which half of the inspector is showing. Persisted in the UI store, so the
    choice survives a reload — that is what makes it a preference rather than a
    transient tab. The store value had no reader before this.
  */
  const view_ = useUiStore((state) => state.chatRightView);
  const setChatRightView = useUiStore((state) => state.setChatRightView);

  // Re-seed when the conversation changes; keeping the old draft would apply one
  // conversation's prompt to another.
  useEffect(() => {
    setDraft({ ...resolved });
  }, [resolved]);

  const knowledge = useQuery({ queryKey: ['knowledge'], queryFn: knowledgeApi.list, staleTime: 30_000 });
  const bases = knowledge.data?.bases ?? [];
  const skillsQuery = useQuery({ queryKey: ['skills'], queryFn: () => skillsApi.list(), staleTime: 30_000 });
  const skills = skillsQuery.data?.skills ?? [];
  const patchParams = (changes: Record<string, unknown>) =>
    setDraft((current) => ({ ...current, params: { ...current.params, ...changes } }));

  const save = async () => {
    if (!conversation) return;
    setSaving(true);
    try {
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
      onSaved(next);
      toast.success(translate('chat.settingsSaved'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setSaving(false);
    }
  };

  const chooseRoot = async () => {
    if (!conversation) return;
    const picked = await pickPath('dir', { current: toolRoot ?? undefined });
    if (!picked) return;
    try {
      await chatsApi.update(conversation.id, { tool_root: picked });
      onSaved({ ...draft });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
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

      {/*
        The two-view split is 1.0's: *Configuration* is what shapes the reply
        (instance, knowledge base, system prompt, sampling); *Integrations* is
        what the model may reach (tool root, agent mode, skills, memory, web
        search). `chatRightView` and its whole i18n vocabulary
        (`chat.inspectorViews` / `chat.viewConfig` / `chat.viewIntegrations`)
        already existed in the store and both dictionaries — nothing read them, so
        the persisted preference did nothing.
      */}
      {conversation ? (
        <div
          role="tablist"
          aria-label={translate('chat.inspectorViews')}
          data-testid="inspector-view-tabs"
          className="flex gap-1 border-b border-[var(--border)] px-3 py-1.5"
        >
          {(
            [
              ['config', 'chat.viewConfig'],
              ['integrations', 'chat.viewIntegrations'],
            ] as const
          ).map(([view, labelKey]) => (
            <button
              key={view}
              type="button"
              role="tab"
              aria-selected={view === view_}
              data-testid={`inspector-view-${view}`}
              onClick={() => setChatRightView(view)}
              className={cn(
                'h-7 flex-1 rounded-[var(--radius-sm)] px-2 text-[length:var(--text-2xs)]',
                view_ === view
                  ? 'bg-[var(--selected)] font-medium text-[var(--text)]'
                  : 'text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
              )}
            >
              {translate(labelKey)}
            </button>
          ))}
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        {!conversation ? (
          <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            {translate('chat.inspectorHint')}
          </p>
        ) : view_ === 'integrations' ? (
          <IntegrationsView
            draft={draft}
            patchParams={patchParams}
            toolRoot={toolRoot}
            chooseRoot={chooseRoot}
            skills={skills}
            webSearchAvailable={webSearchAvailable}
          />
        ) : (
          <div className="flex flex-col gap-4" data-testid="inspector-config-view">
            <Field label={<IconLabel icon={<Cpu size={12} />} text={translate('chat.contextSection')} />}>
              <select
                aria-label={translate('chat.contextSection')}
                value={draft.instanceId ?? (draft.model ? '' : activeInstanceId) ?? ''}
                onChange={(event) => {
                  const instanceId = event.target.value || null;
                  if (!instanceId) {
                    // Keep the conversation's existing binding; only detach the
                    // instance selection.
                    setDraft({
                      ...draft,
                      instanceId: null,
                      model: resolved.model,
                      modelKey: resolved.modelKey,
                    });
                    return;
                  }
                  const selected = instances.find((instance) => instance.id === instanceId);
                  setDraft({
                    ...draft,
                    instanceId,
                    model: selected ? selected.model_path || null : draft.model,
                    modelKey: selected ? selected.model_key ?? null : draft.modelKey,
                  });
                }}
                className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)]"
              >
                <option value="">{translate('chat.noInstance')}</option>
                {instances.map((instance) => (
                  <option key={instance.id} value={instance.id}>
                    {instance.name || instance.model_path}
                  </option>
                ))}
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
              {draft.model && !instances.some((instance) => instance.id === draft.instanceId) ? (
                <p
                  data-testid="inspector-model-binding-residency"
                  className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                >
                  {translate('chat.modelBindingResidencyHint')}
                </p>
              ) : null}
            </div>

            {/* 多引擎通道 2026-12-07 移除：会话的模型来源只有正在运行的实例。 */}

            <Field label={<IconLabel icon={<BookOpen size={12} />} text={translate('nav.knowledge')} />}>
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
                  onChange={(ids) => setDraft((current) => ({ ...current, knowledgeBaseIds: ids }))}
                  testIdPrefix="inspector-knowledge"
                  className="max-h-[min(18rem,40vh)]"
                />
              </div>
            </Field>

            <Field
              label={translate('chat.systemPrompt')}
              hint={translate('chat.systemPromptHelp')}
            >
              <textarea
                aria-label={translate('chat.systemPrompt')}
                value={draft.systemPrompt}
                onChange={(event) => setDraft({ ...draft, systemPrompt: event.target.value })}
                rows={5}
                className="w-full resize-y rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 py-1.5 text-[length:var(--text-xs)] leading-[var(--leading-relaxed)]"
              />
            </Field>

            <Field label={translate('chat.thinkingMode')} hint={translate('chat.thinkingHelp')}>
              <div className="flex flex-col gap-1">
                {(
                  [
                    ['off', 'chat.thinkingOff'],
                    ['on', 'chat.thinkingOn'],
                    ['auto', 'chat.thinkingAuto'],
                  ] as Array<[ThinkingMode, string]>
                ).map(([value, key]) => {
                  const active = draft.thinking === value;
                  return (
                    <button
                      key={value}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setDraft({ ...draft, thinking: value })}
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
            </Field>

            <fieldset className="flex flex-col gap-2">
              <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
                {translate('chat.sampling')}
              </legend>
              <NumberRow
                id="inspector-temperature"
                label={translate('chat.temperature')}
                step={0.05}
                value={Number(draft.params.temperature ?? 0.8)}
                onChange={(value) => patchParams({ temperature: value })}
              />
              <NumberRow
                id="inspector-top-p"
                label="top_p"
                step={0.05}
                value={Number(draft.params.top_p ?? 0.95)}
                onChange={(value) => patchParams({ top_p: value })}
              />
              <NumberRow
                id="inspector-max-tokens"
                label={translate('chat.maxTokens')}
                step={128}
                value={Number(draft.params.max_tokens ?? 2048)}
                onChange={(value) => patchParams({ max_tokens: value })}
              />
              <NumberRow
                id="inspector-top-k"
                label="top_k"
                step={1}
                value={Number(draft.params.top_k ?? 40)}
                onChange={(value) => patchParams({ top_k: value })}
              />
              <NumberRow
                id="inspector-repeat-penalty"
                label={translate('chat.repeatPenalty')}
                step={0.05}
                value={Number(draft.params.repeat_penalty ?? 1.1)}
                onChange={(value) => patchParams({ repeat_penalty: value })}
              />
            </fieldset>
          </div>
        )}
      </div>

      {conversation ? (
        <footer className="border-t border-[var(--border)] p-3">
          <Button variant="primary" className="w-full" loading={saving} onClick={() => void save()}>
            {translate('chat.settings')}
          </Button>
        </footer>
      ) : null}
    </aside>
  );
}

function IconLabel({ icon, text }: { icon: React.ReactNode; text: string }) {
  return (
    <span className="flex items-center gap-1.5">
      <span aria-hidden="true" className="text-[var(--text-tertiary)]">
        {icon}
      </span>
      {text}
    </span>
  );
}

function NumberRow({
  id,
  label,
  value,
  step,
  onChange,
}: {
  id: string;
  label: string;
  value: number;
  step: number;
  onChange: (value: number) => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <label htmlFor={id} className="flex-1 text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
        {label}
      </label>
      <input
        id={id}
        type="number"
        step={step}
        value={Number.isFinite(value) ? value : 0}
        onChange={(event) => onChange(Number(event.target.value))}
        className="h-[var(--control-h-sm)] w-20 rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-1.5 text-end text-[length:var(--text-2xs)] tnum"
      />
    </div>
  );
}


/**
 * The integrations half of the inspector.
 *
 * Everything here answers "what may this conversation reach", as opposed to the
 * configuration half which answers "how does it generate". 1.0 made the same
 * split and the copy for it was carried over wholesale
 * (`chat.agentStatus` / `chat.kbServices` / `chat.apiGateway` / …), but 2.0
 * rendered both halves in one column, so the tab control was the only missing
 * piece.
 *
 * The controls are unchanged — only grouped. That matters: moving them must not
 * change what a save writes, and every one of these writes through the same
 * `patchParams` the previous single-column layout used.
 */
function IntegrationsView({
  draft,
  patchParams,
  toolRoot,
  chooseRoot,
  skills,
  webSearchAvailable,
}: {
  draft: ResolvedChatSettings & { params: Record<string, unknown> };
  patchParams: (patch: Record<string, unknown>) => void;
  toolRoot: string | null;
  chooseRoot: () => Promise<void> | void;
  skills: Array<{ id: string; name: string; enabled: boolean }>;
  webSearchAvailable: boolean;
}) {
  return (
    <div className="flex flex-col gap-4" data-testid="inspector-integrations-view">
      <Field label={<IconLabel icon={<Wrench size={12} />} text={translate('chat.toolRoot')} />}>
        <div className="flex gap-1.5">
          <Input readOnly value={toolRoot ?? ''} placeholder={translate('chat.toolNoRoot')} />
          <Button variant="secondary" size="sm" onClick={() => void chooseRoot()}>
            {translate('settings.browse')}
          </Button>
        </div>
      </Field>

      {/*
        **The Agent-mode checkbox is gone** (2026-11-30).

        It was cosmetic for two releases. The declaration path stopped reading that
        conversation param when the project model landed ("having a working folder IS
        the Agent capability"), so checking it changed nothing — while its label
        promised it "allows write_file / edit_file / run_command". A control that
        promises a behaviour the code does not implement is worse than no control:
        the user concludes the write tools are broken, not that the switch is dead.
        Write and command tools are still gated — by the authorized folder plus a
        per-call approval — which is where the boundary actually lives.
      */}

      {/*
        Skills: a pinned choice wins over an `@mention`. Listing only enabled ones
        is deliberate — a disabled skill must not be selectable, and the server
        refuses to resolve one even if a stale id arrives.
      */}
      {skills.length ? (
        <Field label={<IconLabel icon={<Sparkles size={12} />} text={translate('chat.skillLabel')} />}>
          <select
            aria-label={translate('chat.skillLabel')}
            value={String(draft.params.skill_id ?? '')}
            onChange={(event) => patchParams({ skill_id: event.target.value || null })}
            className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)]"
          >
            <option value="">{translate('chat.skillNone')}</option>
            {skills
              .filter((skill) => skill.enabled)
              .map((skill) => (
                <option key={skill.id} value={skill.id}>
                  {skill.name}
                </option>
              ))}
          </select>
        </Field>
      ) : null}

      {/*
        Memory is per conversation, like agent mode: turning it on for a project
        chat must not silently inject notes into every other conversation. The
        editor lives in Settings → 聊天; this is the switch that decides whether
        *this* conversation reads it.
      */}
      <label className="flex items-start gap-2 rounded-[var(--radius-md)] border border-[var(--border)] p-2">
        <input
          type="checkbox"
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

      {/*
        Web search: shown only when the backend reports it available
        (`/api/system/config` 的 `web_search_available`，判定来自
        `web_fetch.gate_reason()`），因为一个按不动的开关比没有开关更糟。
        确认对话框说明查询会离开本机 —— 这是本应用唯一一处会这样做的操作。
      */}
      {webSearchAvailable ? (
        <label className="flex items-start gap-2 rounded-[var(--radius-md)] border border-[var(--border)] p-2">
          <input
            type="checkbox"
            checked={Boolean(draft.params.web_search)}
            onChange={(event) => patchParams({ web_search: event.target.checked })}
            className="mt-0.5 accent-[var(--accent)]"
          />
          <span className="flex-1">
            <span className="block text-[length:var(--text-xs)] font-medium">
              {translate('chat.webSearch')}
            </span>
            <span className="block text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
              {translate('chat.webSearchHelp')}
            </span>
          </span>
        </label>
      ) : null}
    </div>
  );
}
