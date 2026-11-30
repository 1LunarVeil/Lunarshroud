/**
 * Request generation tracking for "last response wins" loads.
 *
 * AGENTS §2.22 names `createRequestGate` as the required mechanism for async page
 * loads — conversation detail, preset detail, history detail, dashboard
 * subscriptions, parameter command previews. **It did not exist.** The rule was
 * documented, referenced by the invariant list, and never implemented, so every one
 * of those paths was free to let a slow response overwrite a newer selection.
 *
 * This is that implementation, written to the letter of the rule: a response is
 * accepted only if the gate has not been bumped since the request started.
 *
 * The concrete defect it closes (audit M20): `ChatPage.loadConversation` did
 *
 * ```ts
 * setLoadingConversation(true);
 * const detail = await chatsApi.detail(id);
 * setMessages(detail.messages ?? []);
 * ```
 *
 * with no generation check. Clicking conversation A and then B while A's request was
 * still in flight meant A's messages could land **after** B's and be displayed as
 * B's — the transcript showed one conversation's content under another's title. It
 * is a race, so it only appeared on a slow backend, which is why no browser test
 * caught it.
 *
 * Usage:
 *
 * ```ts
 * const gate = createRequestGate();
 * const ticket = gate.begin();
 * const detail = await api.detail(id);
 * if (!gate.isCurrent(ticket)) return;   // a newer request superseded this one
 * setMessages(detail.messages);
 * ```
 *
 * `isCurrent` is deliberately the only read: a gate that also exposed "which request
 * is current" invites comparing ids, and the comparison is where the bug comes back.
 */

export interface RequestGate {
  /** Start a request and return its ticket. Calling this invalidates every older ticket. */
  begin: () => number;
  /** True while `ticket` is still the newest request begun on this gate. */
  isCurrent: (ticket: number) => boolean;
  /**
   * Invalidate every outstanding request without starting a new one.
   *
   * Used when the page unmounts or the target becomes "nothing selected": a response
   * to a question nobody is asking any more must not write state.
   */
  cancel: () => void;
  /** The newest ticket issued, or 0 before the first `begin()`. Diagnostics only. */
  current: () => number;
}

export function createRequestGate(): RequestGate {
  let issued = 0;
  let latest = 0;
  return {
    begin() {
      issued += 1;
      latest = issued;
      return latest;
    },
    isCurrent(ticket: number) {
      // `0` is the "no request has ever begun" value, never a real ticket. Without
      // this guard the very first `isCurrent(0)` returned true, so a caller holding
      // an uninitialised ticket would have written state.
      return ticket > 0 && ticket === latest;
    },
    cancel() {
      // Bumping `issued` rather than clearing `latest` keeps tickets monotonic: an
      // old response must never match a *later* request that happens to reuse a
      // number, and `0` (the pre-first-request value) must match nothing.
      issued += 1;
      latest = issued;
    },
    current() {
      return latest;
    },
  };
}
