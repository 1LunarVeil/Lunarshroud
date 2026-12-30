import { resolveInstanceChain } from '@/features/chat/instanceSelection';

/**
 * Choose the model target for one Agent run.
 *
 * The conversation's explicit binding (`settings.model` / `settings.modelKey`)
 * is authoritative. A running instance is only named when it is demonstrably
 * the same model: naming a different instance makes the backend reject the run
 * ("the bound model does not match the running instance"), and naming an
 * instance when the bound model is stopped would bypass residency entirely.
 * Without a matching instance the request carries only the binding, letting the
 * backend load it on demand through the residency worker (or return a readable
 * error when on-demand loading is off).
 *
 * When the conversation has no explicit model at all, the legacy instance-only
 * shape is kept: a running instance is enough and no binding is invented.
 */
export interface AgentModelBinding {
  model?: string | null;
  modelKey?: string | null;
}

export interface AgentRunInstanceSource {
  id: string;
  model_path?: string | null;
  model_key?: string | null;
  status?: string | null;
  serves_chat?: boolean;
}

export interface AgentRunTarget {
  instanceId?: string;
  model?: string;
  modelKey?: string;
}

/** A model choice the user made for one conversation. */
export type ChatModelChoice =
  | { kind: 'instance'; instance: AgentRunInstanceSource }
  | { kind: 'model'; model: string; modelKey?: string | null };

/** The exact fields a binding change must persist so the next run agrees with it. */
export interface ChatModelBindingUpdate {
  instance_id: string | null;
  model: string | null;
  model_key: string | null;
}

function clean(value: string | null | undefined): string {
  return typeof value === 'string' ? value.trim() : '';
}

/** Compare two model paths the way the backend's Windows path check does. */
export function sameModelPath(left: string | null | undefined, right: string | null | undefined): boolean {
  const normalize = (value: string | null | undefined) =>
    clean(value).replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
  const a = normalize(left);
  const b = normalize(right);
  return Boolean(a) && a === b;
}

export function boundModelAvailable(binding: AgentModelBinding): boolean {
  return clean(binding.model).length > 0;
}

/**
 * Canonical form of a `local:<path>` model key.
 *
 * The backend's `model_identity` uses `Path.resolve()`; on Windows that yields a
 * capital drive letter and backslashes, while `/api/models/scan` echoes the
 * directory the user configured (often a lowercase drive and sometimes forward
 * slashes). The backend compares `local:` keys by canonical path (resolve +
 * normcase), so the UI mirrors that: backslashes, collapsed duplicates, lowercase,
 * no trailing separator (except a drive root). Manifest (`model:...`) keys are
 * exact identities and are never rewritten.
 */
export function canonicalModelKey(key: string | null | undefined): string {
  const trimmed = clean(key);
  if (!trimmed) return '';
  if (!trimmed.toLowerCase().startsWith('local:')) return trimmed;
  return `local:${canonicalModelPath(trimmed.slice('local:'.length))}`;
}

/** Canonicalize the path part of a local model key (lowercase, backslashes). */
export function canonicalModelPath(path: string | null | undefined): string {
  let value = clean(path).replace(/\//g, '\\').replace(/\\+/g, '\\');
  // Strip trailing separators, except for a drive root such as `D:\`.
  if (/^[A-Za-z]:\\$/.test(value)) return value.toLowerCase();
  value = value.replace(/\\+$/, '');
  return value.toLowerCase();
}

/**
 * The identity a launched instance would carry for this GGUF: its manifest
 * `model_key`, or `local:<canonical path>` when there is no manifest. Mirroring
 * the backend's `model_identity` keeps a library switch and a launched instance
 * of the same file from disagreeing about the conversation's binding.
 */
export function libraryModelKey(path: string, manifestKey?: string | null): string {
  const cleanPath = clean(path);
  const key = clean(manifestKey);
  if (key) return key;
  return cleanPath ? `local:${canonicalModelPath(cleanPath)}` : '';
}

/**
 * Whether a running instance is demonstrably the same model the conversation
 * binds. Both a different path and a different non-empty model key mean "not the
 * same model" — a manifest variant can reuse the same GGUF path.
 */
export function instanceMatchesBinding(
  instance: AgentRunInstanceSource,
  binding: AgentModelBinding,
): boolean {
  if (!sameModelPath(binding.model, instance.model_path)) return false;
  const boundKey = clean(binding.modelKey);
  const instanceKey = clean(instance.model_key);
  if (!boundKey || !instanceKey) return true;
  const boundIsLocal = boundKey.toLowerCase().startsWith('local:');
  const instanceIsLocal = instanceKey.toLowerCase().startsWith('local:');
  // `local:` keys are derived from the path that has already been proven equal;
  // their case/separator differences are not a different model. Only two
  // non-local manifest keys can name genuinely different variants of one file.
  if (boundIsLocal || instanceIsLocal) return true;
  return boundKey === instanceKey;
}

/**
 * Build the PATCH body for switching one conversation to another model.
 *
 * - A **running instance** bind names the instance and copies its path/key, so
 *   the next message is answered by that exact instance.
 * - A **library model** bind clears `instance_id` and carries only the model
 *   binding the backend's residency worker can acquire on demand. Leaving the
 *   old instance id in place would make the run name an instance of the previous
 *   model and the backend would reject it as a mismatch.
 */
export function buildModelBindingUpdate(choice: ChatModelChoice): ChatModelBindingUpdate {
  if (choice.kind === 'instance') {
    return {
      instance_id: choice.instance.id,
      model: clean(choice.instance.model_path) || null,
      model_key: clean(choice.instance.model_key) || null,
    };
  }
  return {
    instance_id: null,
    model: clean(choice.model) || null,
    model_key: clean(choice.modelKey) || null,
  };
}

export function selectAgentRunTarget(options: {
  binding: AgentModelBinding;
  activeInstance: AgentRunInstanceSource | null;
}): AgentRunTarget | null {
  const { binding, activeInstance } = options;
  const boundModel = clean(binding.model);
  const boundKey = clean(binding.modelKey);

  if (boundModel) {
    const target: AgentRunTarget = { model: boundModel };
    if (boundKey) target.modelKey = boundKey;
    if (activeInstance && instanceMatchesBinding(activeInstance, binding)) {
      target.instanceId = activeInstance.id;
    }
    return target;
  }

  if (activeInstance) return { instanceId: activeInstance.id };
  return null;
}

/**
 * Pick the running instance a queued/retried turn may be sent to.
 *
 * The conversation's own binding wins: the bound instance's restart-chain tail
 * when it is running and chat-capable, otherwise a running chat instance whose
 * path/key demonstrably matches the bound model. With no match the caller gets
 * `null` and passes only the binding, letting the backend's residency resolve
 * the model. It must never be "the first running instance" — that silently
 * answered a conversation with another model (audit D-05).
 */
export function selectChatRunInstance<
  T extends AgentRunInstanceSource & { id: string; status?: string | null; serves_chat?: boolean },
>(
  instances: readonly T[],
  binding: AgentModelBinding,
  conversationInstanceId: string | null | undefined,
): T | null {
  if (conversationInstanceId) {
    const tail = resolveInstanceChain(instances, conversationInstanceId);
    if (tail && tail.status === 'running' && tail.serves_chat !== false) return tail;
  }
  const boundModel = clean(binding.model);
  if (!boundModel) return null;
  return (
    instances.find(
      (row) =>
        row.status === 'running' &&
        row.serves_chat !== false &&
        instanceMatchesBinding(row, binding),
    ) ?? null
  );
}
