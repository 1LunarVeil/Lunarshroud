/**
 * Which instance the chat page is talking to.
 *
 * Extracted because the precedence is the whole bug (Task 1.4): a launch happens on
 * one page and the chat page observes it on another, so the list it reads may still
 * be the pre-launch cache. Resolving "the conversation's instance first" meant that
 * race selected an old instance — or nothing — and the user had to re-pick the model
 * they had just started.
 *
 * The rules, in order:
 *
 * 1. **A launch wins.** The instance returned by `POST /api/instances` outranks both
 *    the open conversation and the list's first row. While the list has not caught
 *    up, the launch response itself is used: it already carries the model path,
 *    port and host, which is exactly what the chat page has to display.
 * 2. **The list's copy settles the details.** Once the same id appears in the list,
 *    that row wins: its port/status changed after the create response.
 * 3. **Otherwise the conversation's binding**, when that instance is running.
 * 4. **Otherwise the first selectable instance**, or `null` when none exist.
 *
 * A launch stays in force until the caller clears it (see `ChatPage`, which clears
 * it when the user explicitly selects a conversation or saves a different instance),
 * so loading a conversation with a stale `instanceId` mid-launch cannot rebind the
 * page to the model the user just left behind.
 */
export interface SelectableInstance {
  id: string;
  /** Successor of a restart: this stopped generation was replaced by that id. */
  replaced_by?: string | null;
}

export interface ChatInstanceSelection<T extends SelectableInstance> {
  /** The selectable instances the list currently reports. */
  instances: readonly T[];
  /** The instance a launch just returned; may not be in `instances` yet. */
  launched?: T | null;
  /** The instance id the open conversation is bound to. */
  conversationInstanceId?: string | null;
}

export function selectChatInstance<T extends SelectableInstance>({
  instances,
  launched,
  conversationInstanceId,
}: ChatInstanceSelection<T>): T | null {
  if (launched) {
    return instances.find((instance) => instance.id === launched.id) ?? launched;
  }

  if (conversationInstanceId) {
    const bound = resolveInstanceChain(instances, conversationInstanceId);
    if (bound) return bound;
  }

  return instances[0] ?? null;
}

/**
 * Follow the restart chain (`replaced_by`) from an instance id to its current
 * generation.
 *
 * A restart creates a **new instance id** and leaves the old row stopped with
 * `replaced_by` pointing at the successor. The conversation keeps the id it was
 * created with, so selecting that row directly made the chat page say "instance
 * not running" even though the same model was running under the new id (audit
 * D-01). Walking the chain is read-only: the backend also resolves old ids for
 * runs, and display/selection follows the same tail. The walk is cycle-guarded
 * and stops when a successor is not present in the list.
 */
export function resolveInstanceChain<T extends SelectableInstance>(
  instances: readonly T[],
  instanceId: string | null | undefined,
): T | null {
  if (!instanceId) return null;
  const start = instances.find((instance) => instance.id === instanceId);
  if (!start) return null;
  let current: T = start;
  const seen = new Set<string>();
  for (;;) {
    if (seen.has(current.id)) break;
    seen.add(current.id);
    const nextId = current.replaced_by;
    if (!nextId) break;
    const next = instances.find((instance) => instance.id === nextId);
    if (!next) break;
    current = next;
  }
  return current;
}

/** True only for an instance whose status is actually `running` (not `starting`). */
export function isRunningInstance<T extends { status?: string | null }>(
  instance: T | null | undefined,
): instance is T {
  return Boolean(instance && instance.status === 'running');
}

/**
 * A chat-ready instance: `selectChatInstance`'s winner, but only when its status
 * is `running`. A `starting` handoff instance may be shown as a label, never sent
 * `/chat/completions` before it is actually up (P1-11 dead-instance ready state).
 */
export function selectRunningChatInstance<
  T extends SelectableInstance & { status?: string | null },
>(options: ChatInstanceSelection<T>): T | null {
  const selected = selectChatInstance(options);
  return isRunningInstance(selected) ? selected : null;
}
