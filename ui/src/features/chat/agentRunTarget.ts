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
}

export interface AgentRunTarget {
  instanceId?: string;
  model?: string;
  modelKey?: string;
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
    if (activeInstance && sameModelPath(boundModel, activeInstance.model_path)) {
      const instanceKey = clean(activeInstance.model_key);
      // Both keys present and different ⇒ not the bound model, even if the path
      // looks the same (e.g. a manifest variant reusing the file path).
      if (!boundKey || !instanceKey || boundKey === instanceKey) {
        target.instanceId = activeInstance.id;
      }
    }
    return target;
  }

  if (activeInstance) return { instanceId: activeInstance.id };
  return null;
}
