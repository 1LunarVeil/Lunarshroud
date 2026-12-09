import type { ChatMessage } from '@/lib/api/types';

/**
 * Project-mode agent run: the "Agent workbench" half of the product.
 *
 * **Why this is a separate module and not a branch inside `streamTurn`.**
 *
 * The two paths answer different questions. A plain chat is a chatbox: stream one
 * reply, show it, done. A conversation inside a project is a workbench: it may run
 * for 24 turns, ask for approval mid-flight, spawn sub-agents. Their budgets,
 * approval timing and stop semantics all differ, and the server already implements
 * the second one properly (`agent_progress` + `agent_batch`, with the four-tier
 * permission dial and persisted turns).
 *
 * Folding them into one function would mean one function that has to ask "which
 * product am I right now" at a dozen points — which is exactly how the two paths
 * drifted apart before. Keeping the workbench logic here means `streamTurn` stays
 * a chat loop and this stays a run driver.
 *
 * **What is deliberately NOT here:** tool execution. The run's worker thread
 * executes tools; this module only starts the run, relays events to the page, and
 * forwards the two things the user decides — approve and cancel.
 */

/** What the page needs to render one run without knowing the event schema. */
export interface ProjectRunHandlers {
  /** Incremental assistant text (content or reasoning), appended in arrival order. */
  onDelta?: (kind: 'content' | 'reasoning', text: string) => void;
  /** One completed assistant turn: replaces the streamed buffer. */
  onAssistant?: (content: string, reasoning: string) => void;
  /** A tool the run wants to execute; the page renders an approval card. */
  onApprovalRequested?: (request: {
    approvalId: string;
    tool: string;
    summary: string;
    arguments: Record<string, unknown>;
    risk: string;
  }) => void;
  /** A tool finished, with its already-truncated output. */
  onToolResult?: (call: { callId: string; tool: string; ok: boolean; output: string }) => void;
  /**
   * The model proposed a plan for the user to approve.
   *
   * Separate from `onToolResult` even though a `plan_write` call also produces one:
   * the plan is the artifact a human reads and approves, and making the page scrape
   * JSON out of a transcript row is how "I approved a plan" and "the agent did seven
   * things" drift apart.
   */
  onPlanProposed?: (plan: { goal: string; steps: string[] }) => void;
  /** A call was refused by the user or by policy. */
  onToolDenied?: (call: { callId: string; tool: string }) => void;
  /** The run ended. `status` is the loop's terminal status. */
  onEnd?: (status: string) => void;
  /** A readable failure (transport or loop). */
  onError?: (message: string) => void;
  /**
   * A transient failure is retrying.
   *
   * Without this the loop sits silently for up to three seconds per attempt, which
   * the user reads as a hang. The page renders it as a status line, not an error —
   * it is information, and the retry may well succeed.
   */
  onRetry?: (info: { attempt: number; delaySeconds: number; reason: string }) => void;
}

/** Events the loop emits that this driver understands. Anything else is ignored. */
type RunEvent = {
  type: string;
  seq?: number;
  [key: string]: unknown;
};

/**
 * Translate one run event into a handler call.
 *
 * Extracted so it can be unit-tested without a browser or a live run — the mapping
 * is where the two sides (loop schema, page state) actually meet, and it is small
 * enough that a wrong field name would otherwise only show up as a blank card.
 *
 * Unknown event types are ignored on purpose: the loop's schema is allowed to grow,
 * and a page that threw on a new `type` would break for every user on the release
 * that added it.
 */
export function dispatchRunEvent(event: RunEvent, handlers: ProjectRunHandlers): void {
  switch (event.type) {
    case 'assistant_delta': {
      const kind = event.kind === 'reasoning' ? 'reasoning' : 'content';
      const text = typeof event.text === 'string' ? event.text : '';
      if (text) handlers.onDelta?.(kind, text);
      return;
    }
    case 'assistant_message': {
      handlers.onAssistant?.(
        typeof event.content === 'string' ? event.content : '',
        typeof event.reasoning === 'string' ? event.reasoning : '',
      );
      return;
    }
    case 'approval_requested': {
      /*
        `approval_id`, not `id` — verified against
        `agent_approvals.ApprovalRequest.to_dict()`, which is what
        `agent_batch` spreads into the event. Reading `event.id` here produced
        "approval event without an id" for **every** approval, so no card ever
        rendered and the run sat waiting for a decision nobody could make.
      */
      const approvalId =
        typeof event.approval_id === 'string' ? event.approval_id : '';
      const preview = (event.preview ?? {}) as Record<string, unknown>;
      if (!approvalId) {
        handlers.onError?.('approval event without an id');
        return;
      }
      handlers.onApprovalRequested?.({
        approvalId,
        tool: typeof event.tool === 'string' ? event.tool : '',
        summary: typeof preview.summary === 'string' ? preview.summary : '',
        arguments: (preview.arguments ?? {}) as Record<string, unknown>,
        risk: typeof preview.risk === 'string' ? preview.risk : 'normal',
      });
      return;
    }
    case 'plan_proposed': {
      const steps = Array.isArray(event.steps)
        ? event.steps.filter((item): item is string => typeof item === 'string')
        : [];
      // A plan with no steps is not a plan; rendering an empty card would ask the
      // user to approve nothing.
      if (steps.length === 0) {
        handlers.onError?.('plan event without steps');
        return;
      }
      handlers.onPlanProposed?.({
        goal: typeof event.goal === 'string' ? event.goal : '',
        steps,
      });
      return;
    }
    case 'tool_result': {
      handlers.onToolResult?.({
        callId: typeof event.call_id === 'string' ? event.call_id : '',
        tool: typeof event.tool === 'string' ? event.tool : '',
        ok: event.ok === true,
        output: typeof event.output === 'string' ? event.output : '',
      });
      return;
    }
    case 'tool_denied': {
      handlers.onToolDenied?.({
        callId: typeof event.call_id === 'string' ? event.call_id : '',
        tool: typeof event.tool === 'string' ? event.tool : '',
      });
      return;
    }
    case 'error': {
      handlers.onError?.(
        typeof event.message === 'string' ? event.message : 'the run failed',
      );
      return;
    }
    case 'turn_retry': {
      handlers.onRetry?.({
        attempt: typeof event.attempt === 'number' ? event.attempt : 1,
        delaySeconds: typeof event.delay_seconds === 'number' ? event.delay_seconds : 0,
        reason: typeof event.reason === 'string' ? event.reason : '',
      });
      return;
    }
    default:
      // `turn_started`, `tool_call`, `tool_started`, `done`, `cancelled` and any
      // future type: the page has no separate rendering for them.
      return;
  }
}

/**
 * Build the message list a run expects.
 *
 * The loop takes `{role, content}` objects and re-attaches the system prompt itself,
 * so the conversation's own prompt is passed separately (see `agentApi.start`).
 * Anything else in a stored message — stats, attachments, ids — is not part of the
 * model-facing transcript and is dropped here rather than forwarded as noise.
 */
export function toRunMessages(
  messages: readonly ChatMessage[],
): Array<{ role: 'user' | 'assistant'; content: string }> {
  return messages
    .filter(
      (message): message is ChatMessage & { role: 'user' | 'assistant' } =>
        message.role === 'user' || message.role === 'assistant',
    )
    .map((message) => ({
      role: message.role,
      // `content` is `string | unknown` on the wire; the model-facing form is text.
      content: typeof message.content === 'string' ? message.content : '',
    }))
    .filter((message) => message.content.trim().length > 0);
}

/**
 * Whether a conversation belongs to the Agent-workbench path.
 *
 * One predicate, not an inline truthiness check at each call site: the rule is the
 * product's mode switch, and a page that tested `projectId` in two places would
 * eventually disagree with itself.
 */
export function runsAsAgent(settings: { projectId: string | null; toolRoot: string | null }): boolean {
  // A project **without** a working folder is grouping only — no files, no commands,
  // so there is nothing for the workbench loop to do that the chat loop cannot. That
  // is the documented meaning of `working_folder: null`.
  return Boolean(settings.projectId) && Boolean(settings.toolRoot);
}
