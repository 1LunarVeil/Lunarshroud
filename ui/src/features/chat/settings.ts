import type { Conversation } from '@/lib/api/types';
import { normalizeKnowledgeIds } from '@/features/chat/knowledgeSelection';

/**
 * Per-conversation generation settings, resolved from the stored conversation.
 *
 * The backend persists only a small allow-list of chat parameters
 * (`chat_store.PARAM_KEYS`), so the UI resolves a complete settings object from
 * that partial record rather than scattering `??` fallbacks through components.
 *
 * `thinking` is a three-state control with a subtlety worth spelling out: it is a
 * **per-request** template switch (`chat_template_kwargs.enable_thinking`), not the
 * process-level `--reasoning` flag. `auto` sends nothing at all, letting the
 * model's own template decide.
 */
export type ThinkingMode = 'on' | 'off' | 'auto';

export interface ResolvedChatSettings {
  instanceId: string | null;
  model: string | null;
  /** Explicit model key paired with `model`; null when the record has none. */
  modelKey: string | null;
  /**
   * The project this conversation belongs to, or null when ungrouped.
   *
   * **This is the product's mode switch** (2026-12-06): a conversation inside a
   * project runs on the server-side Agent loop (24 turns, plan, sub-agents,
   * approval cards, persisted turns), while an ungrouped conversation stays on the
   * lightweight chat path (streaming, knowledge, vision, light tools). That is the
   * "chatbox vs Agent workbench" split the product is built around, so the value is
   * resolved here once rather than read ad hoc at each call site.
   */
  projectId: string | null;
  /**
   * The authoritative binding: every base this conversation may retrieve from,
   * **in user-selected order** (the first one is the primary).
   *
   * This replaces the single `knowledgeBaseId` scalar. The scalar survives only as
   * a *derived* value (`primaryKnowledgeBaseId`) for the two legacy spots that
   * genuinely need one id: the mirrored `knowledge_base_id` cache field and the
   * chat-proxy compatibility path. Nothing may write it independently — a second
   * writer is how a "primary" drifts from `ids[0]`.
   */
  knowledgeBaseIds: string[];
  systemPrompt: string;
  thinking: ThinkingMode;
  params: Record<string, unknown>;
}

/** Defaults that match what a fresh conversation should send. */
export const CHAT_PARAM_DEFAULTS: Record<string, unknown> = {
  temperature: 0.8,
  top_p: 0.95,
  max_tokens: 2048,
};

/**
 * Everything `resolveChatSettings` reads. `knowledge_base_ids` is optional so a
 * caller holding a partial row (or an older fixture) still type-checks — the
 * resolver falls back to the mirrored scalar when the list is absent.
 */
export type ChatSettingsSource = Pick<
  Conversation,
  'instance_id' | 'model' | 'model_key' | 'knowledge_base_id' | 'params'
> & { knowledge_base_ids?: string[] | null; project_id?: string | null };

export function resolveChatSettings(
  conversation: ChatSettingsSource | null,
): ResolvedChatSettings {
  const params = conversation?.params ?? {};
  const thinkingValue = params.thinking;
  const thinking: ThinkingMode =
    thinkingValue === 'on' || thinkingValue === 'off' ? thinkingValue : 'auto';

  // `system` is the key `chat_store.PARAM_KEYS` accepts. A previous version read
  // and wrote `system_prompt`, which the allow-list silently dropped — the panel
  // said "saved", the prompt never reached the model, and nothing failed. Accept
  // the legacy spelling on read so a conversation saved by that build still opens
  // with its prompt visible.
  const systemPrompt =
    typeof params.system === 'string'
      ? params.system
      : typeof (params as Record<string, unknown>).system_prompt === 'string'
        ? String((params as Record<string, unknown>).system_prompt)
        : '';

  // Drop the UI-only keys before sending them upstream: the backend rejects
  // unknown fields by dropping them silently, which would hide a typo. The
  // system prompt travels as `messages[0]` (see `useChatStream`), never as a
  // sampling parameter.
  const {
    thinking: _thinking,
    system: _system,
    system_prompt: _legacySystem,
    ...rest
  } = params as Record<string, unknown>;

  // The list wins; the scalar is the fallback for a row from a build that only
  // wrote the mirrored single column. `normalizeKnowledgeIds` drops ids the API
  // pattern cannot accept, so a stored garbage id cannot become a permanent 400
  // on the next save.
  const boundIds = normalizeKnowledgeIds(conversation?.knowledge_base_ids);
  const legacyIds = normalizeKnowledgeIds(
    conversation?.knowledge_base_id ? [conversation.knowledge_base_id] : [],
  );
  const knowledgeBaseIds = boundIds.length ? boundIds : legacyIds;

  return {
    instanceId: conversation?.instance_id ?? null,
    model: conversation?.model ?? null,
    modelKey: conversation?.model_key ?? null,
    projectId: conversation?.project_id ?? null,
    knowledgeBaseIds,
    systemPrompt,
    thinking,
    params: { ...CHAT_PARAM_DEFAULTS, ...rest },
  };
}

/**
 * The conversation's `params.enabled_tools` — the per-conversation tool allow-list.
 *
 * `null`/absent means "no restriction": every tool the gates declare is offered.
 * An **empty** array is a real choice ("this conversation gets no tools") and must
 * survive as `[]`, not be normalized to `null` — collapsing it would silently
 * re-enable everything the user just turned off. Non-string entries are dropped
 * rather than rejecting the whole list: one bad entry is recoverable, a rejected
 * list would re-enable every tool.
 */
export function enabledToolsParam(
  params: Record<string, unknown> | null | undefined,
): string[] | null {
  const value = params?.enabled_tools;
  if (!Array.isArray(value)) return null;
  const names = value.filter((item): item is string => typeof item === 'string');
  return names;
}

/**
 * Merge pill/inspector param changes into a params record.
 *
 * A `null` change **deletes** the key. That is deliberate and has to match the
 * backend: `_normalize_params` skips every null value, so `enabled_tools: null`
 * arrives as "key absent" (= no restriction) — and a local record that kept the
 * null would disagree with the stored one on the next reload. The composer pills
 * and the inspector's save both flow through this one merge, so the two surfaces
 * cannot produce different shapes from the same intent.
 */
export function applyParamChanges(
  params: Record<string, unknown>,
  changes: Record<string, unknown>,
): Record<string, unknown> {
  const next = { ...params };
  for (const [key, value] of Object.entries(changes)) {
    if (value === null) delete next[key];
    else next[key] = value;
  }
  return next;
}

/** Turn the three-state control into the `chat_template_kwargs` fragment. */
export function thinkingTemplateArgs(thinking: ThinkingMode): Record<string, unknown> {
  if (thinking === 'auto') return {};
  return { chat_template_kwargs: { enable_thinking: thinking === 'on' } };
}
