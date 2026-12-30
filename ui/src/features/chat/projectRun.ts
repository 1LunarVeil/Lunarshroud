import type { AgentArtifactMetadata, ChatMessage, ChatToolCall } from '@/lib/api/types';
import type { RunMessage, RunPendingApproval } from '@/lib/agent/client';

/** One item rendered by the server-run approval panel (`RunApprovalPanel`). */
export interface RunApprovalItem {
  approvalId: string;
  runId: string;
  tool: string;
  summary: string;
  arguments: Record<string, unknown>;
  risk: string;
  callId?: string;
  preview?: Record<string, unknown>;
  createdAt?: number;
}

export function runApprovalItemFromPending(item: RunPendingApproval, fallbackRunId: string): RunApprovalItem {
  return {
    approvalId: item.approval_id,
    runId: item.run_id || fallbackRunId,
    tool: item.tool,
    summary: item.summary || item.tool,
    arguments:
      item.arguments && typeof item.arguments === 'object' && !Array.isArray(item.arguments)
        ? item.arguments
        : {},
    risk: item.risk || 'high',
    ...(item.call_id ? { callId: item.call_id } : {}),
    ...(item.preview && typeof item.preview === 'object' ? { preview: item.preview } : {}),
    ...(typeof item.created_at === 'number' ? { createdAt: item.created_at } : {}),
  };
}

export function upsertRunApprovalItem(
  map: Record<string, Record<string, RunApprovalItem>>,
  item: RunApprovalItem,
): Record<string, Record<string, RunApprovalItem>> {
  const bucket = map[item.runId] ?? {};
  const existing = bucket[item.approvalId];
  return {
    ...map,
    [item.runId]: {
      ...bucket,
      [item.approvalId]: { ...item, createdAt: item.createdAt ?? existing?.createdAt },
    },
  };
}

export function removeRunApprovals(
  map: Record<string, Record<string, RunApprovalItem>>,
  runId: string,
  predicate: (item: RunApprovalItem) => boolean,
): Record<string, Record<string, RunApprovalItem>> {
  const bucket = map[runId];
  if (!bucket) return map;
  const next: Record<string, RunApprovalItem> = {};
  for (const [id, item] of Object.entries(bucket)) {
    if (!predicate(item)) next[id] = item;
  }
  if (Object.keys(next).length === Object.keys(bucket).length) return map;
  return { ...map, [runId]: next };
}

export function clearRunApprovalItems(
  map: Record<string, Record<string, RunApprovalItem>>,
  runId: string,
): Record<string, Record<string, RunApprovalItem>> {
  if (!(runId in map)) return map;
  const next = { ...map };
  delete next[runId];
  return next;
}

export function replaceRunApprovalItems(
  map: Record<string, Record<string, RunApprovalItem>>,
  runId: string,
  pending: readonly RunPendingApproval[],
): Record<string, Record<string, RunApprovalItem>> {
  const bucket: Record<string, RunApprovalItem> = {};
  for (const entry of pending) {
    if (!entry || typeof entry.approval_id !== 'string' || !entry.approval_id) continue;
    const item = runApprovalItemFromPending(entry, runId);
    item.runId = runId;
    bucket[item.approvalId] = item;
  }
  return { ...map, [runId]: bucket };
}

/**
 * Unified chat server-run driver (all conversations, with or without a folder).
 *
 * Stage B retired the `runsAsAgent` split: every chat turn runs on the server-side
 * loop (`agent_progress` + `agent_batch`, with the four-tier permission dial and
 * persisted turns). This module relays run events to the page, while tool
 * execution itself stays entirely on the server worker thread.
 *
 * **What is deliberately NOT here:** tool execution. The run's worker thread
 * executes tools; this module only starts/relays a run and forwards the two things
 * the user decides — approve and cancel.
 */

/** What the page needs to render one run without knowing the event schema. */
export interface ProjectRunHandlers {
  /** A new model turn started in the run loop; any previous turn is already committed. */
  onTurnStart?: (turn: number) => void;
  /** Incremental assistant text (content or reasoning), appended in arrival order. */
  onDelta?: (kind: 'content' | 'reasoning', text: string) => void;
  /**
   * One completed assistant turn: replaces the streamed buffer.
   *
   * `toolCalls` is the turn's `tool_calls` array (possibly empty). A turn that only
   * requested tools has empty `content` but non-empty `toolCalls`; the page still
   * records it so its card can be paired and the next run can replay the history.
   */
  onAssistant?: (content: string, reasoning: string, toolCalls: ChatToolCall[]) => void;
  /** A tool the run wants to execute; the page renders an approval card. */
  onApprovalRequested?: (request: {
    approvalId: string;
    runId?: string;
    callId?: string;
    tool: string;
    summary: string;
    arguments: Record<string, unknown>;
    risk: string;
    preview?: Record<string, unknown>;
  }) => void;
  /** A tool finished, with its already-truncated output and optional cache metadata. */
  onToolResult?: (call: {
    callId: string;
    tool: string;
    ok: boolean;
    output: string;
    artifact?: AgentArtifactMetadata;
  }) => void;
  /**
   * The model proposed a plan for the user to approve.
   *
   * Separate from `onToolResult` even though a `plan_write` call also produces one:
   * the plan is the artifact a human reads and approves, and making the page scrape
   * JSON out of a transcript row is how "I approved a plan" and "the agent did seven
   * things" drift apart.
   */
  onPlanProposed?: (plan: {
    goal: string;
    steps: string[];
    status?: string[];
    done?: number;
    total?: number;
  }) => void;
  /** The same run's plan steps changed state; upsert by run id, do not append twice. */
  onPlanUpdated?: (plan: {
    goal: string;
    steps: string[];
    status: string[];
    done: number;
    total: number;
  }) => void;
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
  /**
   * Replay from the cursor lost events the server has already trimmed.
   *
   * A notice, not a terminal error: the stream continues and retained control
   * events (approvals, plans) are still delivered after this callback.
   */
  onGap?: (info: RunEventGap) => void;
  /** The run worker is acquiring the bound model through residency. */
  onModelLoading?: (info: { model: string }) => void;
  /** The residency worker loaded (or reused) the instance for this run. */
  onModelLoaded?: (info: { instanceId: string; model: string }) => void;
}

/** Retention metadata from a synthetic `gap` frame (no `seq`, never moves a cursor). */
export interface RunEventGap {
  requestedAfter: number;
  earliestSeq: number;
  trimmedBefore: number;
  lastSeq: number;
}

/** Events the loop emits that this driver understands. Anything else is ignored. */
type RunEvent = {
  type: string;
  seq?: number;
  [key: string]: unknown;
};

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string')
    : [];
}

/** Validate the artifact metadata attached to a `tool_result` event. */
export function readArtifactMetadata(value: unknown): AgentArtifactMetadata | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const record = value as Record<string, unknown>;
  if (
    typeof record.id !== 'string' ||
    typeof record.run_id !== 'string' ||
    typeof record.conversation_id !== 'string' ||
    typeof record.call_id !== 'string' ||
    typeof record.tool !== 'string' ||
    typeof record.sha256 !== 'string' ||
    typeof record.bytes !== 'number' ||
    !Number.isFinite(record.bytes) ||
    typeof record.lines !== 'number' ||
    !Number.isFinite(record.lines) ||
    typeof record.truncated !== 'boolean' ||
    typeof record.created_at !== 'string'
  ) {
    return undefined;
  }
  return {
    id: record.id,
    run_id: record.run_id,
    conversation_id: record.conversation_id,
    call_id: record.call_id,
    tool: record.tool,
    sha256: record.sha256,
    bytes: record.bytes,
    lines: record.lines,
    truncated: record.truncated,
    created_at: record.created_at,
  };
}

/**
 * Read the `tool_calls` array out of an event or a stored stats record.
 *
 * The wire is untyped JSON; a malformed entry is dropped rather than rendered (or
 * sent back to the model) as a call without an id or function name.
 */
function readToolCalls(value: unknown): ChatToolCall[] {
  if (!Array.isArray(value)) return [];
  const calls: ChatToolCall[] = [];
  for (const item of value) {
    if (!item || typeof item !== 'object') continue;
    const record = item as Record<string, unknown>;
    const fn = record.function;
    if (!fn || typeof fn !== 'object') continue;
    const fnRecord = fn as Record<string, unknown>;
    const id = typeof record.id === 'string' ? record.id : '';
    const name = typeof fnRecord.name === 'string' ? fnRecord.name : '';
    if (!id || !name) continue;
    const rawArguments = fnRecord.arguments;
    const args =
      typeof rawArguments === 'string'
        ? rawArguments
        : rawArguments === undefined || rawArguments === null
          ? '{}'
          : JSON.stringify(rawArguments);
    calls.push({ id, type: 'function', function: { name, arguments: args } });
  }
  return calls;
}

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
    case 'turn_started': {
      handlers.onTurnStart?.(typeof event.turn === 'number' ? event.turn : 0);
      return;
    }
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
        readToolCalls(event.tool_calls),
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
      const preview =
        event.preview && typeof event.preview === 'object' && !Array.isArray(event.preview)
          ? (event.preview as Record<string, unknown>)
          : {};
      if (!approvalId) {
        handlers.onError?.('approval event without an id');
        return;
      }
      const eventArgs =
        event.arguments && typeof event.arguments === 'object' && !Array.isArray(event.arguments)
          ? (event.arguments as Record<string, unknown>)
          : null;
      const previewArgs =
        preview.arguments && typeof preview.arguments === 'object' && !Array.isArray(preview.arguments)
          ? (preview.arguments as Record<string, unknown>)
          : {};
      const summary =
        typeof event.summary === 'string' && event.summary
          ? event.summary
          : typeof preview.summary === 'string' && preview.summary
            ? preview.summary
            : typeof event.tool === 'string'
              ? event.tool
              : '';
      handlers.onApprovalRequested?.({
        approvalId,
        ...(typeof event.run_id === 'string' ? { runId: event.run_id } : {}),
        ...(typeof event.call_id === 'string'
          ? { callId: event.call_id }
          : typeof preview.call_id === 'string'
            ? { callId: preview.call_id }
            : {}),
        tool: typeof event.tool === 'string' ? event.tool : '',
        summary,
        arguments: eventArgs ?? previewArgs,
        risk:
          typeof preview.risk === 'string'
            ? preview.risk
            : typeof event.risk === 'string'
              ? event.risk
              : 'high',
        preview,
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
      const status = Array.isArray(event.status) ? stringList(event.status) : undefined;
      const done =
        typeof event.done === 'number' && Number.isFinite(event.done) ? event.done : undefined;
      const total =
        typeof event.total === 'number' && Number.isFinite(event.total) ? event.total : undefined;
      handlers.onPlanProposed?.({
        goal: typeof event.goal === 'string' ? event.goal : '',
        steps,
        ...(status ? { status } : {}),
        ...(done !== undefined ? { done } : {}),
        ...(total !== undefined ? { total } : {}),
      });
      return;
    }
    case 'plan_updated': {
      const steps = stringList(event.steps);
      if (steps.length === 0) {
        handlers.onError?.('plan event without steps');
        return;
      }
      const status = stringList(event.status);
      handlers.onPlanUpdated?.({
        goal: typeof event.goal === 'string' ? event.goal : '',
        steps,
        status,
        done:
          typeof event.done === 'number' && Number.isFinite(event.done)
            ? event.done
            : status.filter((item) => item === 'done').length,
        total:
          typeof event.total === 'number' && Number.isFinite(event.total)
            ? event.total
            : steps.length,
      });
      return;
    }
    case 'tool_result': {
      const artifact = readArtifactMetadata(event.artifact);
      handlers.onToolResult?.({
        callId: typeof event.call_id === 'string' ? event.call_id : '',
        tool: typeof event.tool === 'string' ? event.tool : '',
        ok: event.ok === true,
        output: typeof event.output === 'string' ? event.output : '',
        ...(artifact ? { artifact } : {}),
      });
      return;
    }
    case 'model_loading': {
      handlers.onModelLoading?.({
        model: typeof event.model === 'string' ? event.model : '',
      });
      return;
    }
    case 'model_loaded': {
      handlers.onModelLoaded?.({
        instanceId: typeof event.instance_id === 'string' ? event.instance_id : '',
        model: typeof event.model === 'string' ? event.model : '',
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
    case 'done':
    case 'failed':
    case 'cancelled': {
      handlers.onEnd?.(event.type);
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
    case 'gap': {
      handlers.onGap?.({
        requestedAfter: typeof event.requested_after === 'number' ? event.requested_after : 0,
        earliestSeq: typeof event.earliest_seq === 'number' ? event.earliest_seq : 0,
        trimmedBefore: typeof event.trimmed_before === 'number' ? event.trimmed_before : 0,
        lastSeq: typeof event.last_seq === 'number' ? event.last_seq : 0,
      });
      return;
    }
    default:
      // `tool_call`, `tool_started` and any future type: the page has no separate
      // rendering for them.
      return;
  }
}

/**
 * Build the message list a run expects.
 *
 * The loop takes OpenAI-shaped messages and re-attaches the system prompt itself,
 * so the conversation's own prompt is passed separately (see `agentApi.start`).
 *
 * **Tool history is part of the transcript.** An assistant row's persisted
 * `stats.tool_calls` is forwarded as `tool_calls`, and a `role: 'tool'` row is
 * forwarded with its `tool_call_id` only when that id was announced by an earlier
 * assistant turn and has not already been answered (first result wins). UI-only
 * rows are skipped: plan cards (role `tool` without a `tool_call_id`), orphan or
 * mismatched results, duplicate results, and empty text turns. An assistant turn
 * with empty content but non-empty `tool_calls` is kept — it is the request that
 * the paired tool result answers.
 */
export function toRunMessages(
  messages: readonly ChatMessage[],
): RunMessage[] {
  const result: RunMessage[] = [];
  // Call ids announced by an earlier assistant turn. A tool result only pairs when
  // its id is in here, so an orphan result can never be sent ahead of its call.
  const announced = new Set<string>();
  // Call ids that already have a result in the output; duplicate results for the
  // same call are dropped (first one wins).
  const answered = new Set<string>();

  for (const message of messages) {
    if (message.role === 'user') {
      const content = typeof message.content === 'string' ? message.content : '';
      const attachments = Array.isArray(message.attachments)
        ? message.attachments
            .filter((item) => item && typeof item.content === 'string' && item.content.length > 0)
            .map((item) => ({ name: String(item.name || 'file'), content: item.content }))
        : [];
      if (content.trim().length > 0 || attachments.length > 0) {
        result.push(attachments.length > 0 ? { role: 'user', content, attachments } : { role: 'user', content });
      }
      continue;
    }
    if (message.role === 'assistant') {
      // Approval preview rows are UI-only: their synthetic `agent-approval-*` call
      // only renders the Approve/Deny card. The real assistant turn (with the
      // actual tool calls) and the paired tool result are persisted separately.
      if (message.stats?.approvalPreview === true) continue;
      const content = typeof message.content === 'string' ? message.content : '';
      const toolCalls = readToolCalls(message.stats?.tool_calls);
      if (toolCalls.length > 0) {
        for (const call of toolCalls) announced.add(call.id);
        result.push({ role: 'assistant', content, tool_calls: toolCalls });
      } else if (content.trim().length > 0) {
        result.push({ role: 'assistant', content });
      }
      continue;
    }
    if (message.role === 'tool') {
      const callId = typeof message.tool_call_id === 'string' ? message.tool_call_id : '';
      // Plan cards and other UI-only tool rows have no call id; orphan results have
      // a call id no earlier assistant announced; duplicates are already answered.
      if (!callId || !announced.has(callId) || answered.has(callId)) continue;
      answered.add(callId);
      result.push({
        role: 'tool',
        content: typeof message.content === 'string' ? message.content : '',
        tool_call_id: callId,
      });
      continue;
    }
    // `system` and unknown roles are not part of this model-facing list: the
    // conversation's prompt is passed separately as `system_prompt`.
  }
  return result;
}

/**
 * Append or update the paired `role: 'tool'` row for one call id.
 *
 * Live runs used to have no such row at all (only a search for an existing row
 * whose content contained the call id), so the transcript before a reload could
 * never pair the result and the next run had no tool history. This writes the
 * same shape a reload reads from the database: `tool_call_id`, the output as
 * `content`, and `stats.ok`. A failed or denied call is represented the same way
 * with `ok: false`. Re-reporting the same call updates the row in place.
 */
export function upsertToolResultMessage(
  messages: readonly ChatMessage[],
  conversationId: string,
  result: {
    callId: string;
    tool?: string;
    ok: boolean;
    output: string;
    artifact?: AgentArtifactMetadata;
  },
): ChatMessage[] {
  const callId = typeof result.callId === 'string' ? result.callId : '';
  const output = typeof result.output === 'string' ? result.output : '';
  let found = false;
  const updated = messages.map((message) => {
    if (callId && message.role === 'tool' && message.tool_call_id === callId) {
      found = true;
      const stats = { ...message.stats, ok: result.ok };
      if (result.artifact) stats.artifact = result.artifact;
      else delete stats.artifact;
      return {
        ...message,
        content: output,
        stats,
      } as ChatMessage;
    }
    return message;
  });
  if (found) return updated;
  return [
    ...messages,
    {
      id: callId ? `agent-tool-${callId}` : `agent-tool-${Date.now()}-${messages.length}`,
      conversation_id: conversationId,
      role: 'tool',
      content: output,
      reasoning: '',
      tool_call_id: callId || null,
      stats: { ok: result.ok, ...(result.artifact ? { artifact: result.artifact } : {}) },
      created_at: Date.now(),
      attachments: [],
    } as ChatMessage,
  ];
}

export interface PlanRowInput {
  runId: string;
  goal: string;
  steps: readonly string[];
  status?: readonly string[];
  done?: number;
  total?: number;
  updatedAt?: number;
}

/**
 * Render a plan (live `plan_proposed`/`plan_updated`, or the latest plan loaded
 * from the conversation route) as the single stable transcript row per run.
 *
 * The row is `role: 'tool'` with no `tool_call_id`, so `ChatThread` renders it via
 * the orphan-tool path and `toRunMessages` skips it. The JSON body is identical
 * for live updates and reloads: `{plan, goal, steps, status, done, total, runId}`.
 */
export function upsertPlanMessage(
  messages: readonly ChatMessage[],
  plan: PlanRowInput,
  conversationId: string,
): ChatMessage[] {
  const steps = stringList(plan.steps);
  const rawStatus = stringList(plan.status);
  // Keep status aligned with steps: a first proposal may omit it, in which case
  // every step starts pending.
  const status = steps.map((_step, index) => rawStatus[index] ?? 'pending');
  const done =
    typeof plan.done === 'number' && Number.isFinite(plan.done)
      ? plan.done
      : status.filter((item) => item === 'done').length;
  const total =
    typeof plan.total === 'number' && Number.isFinite(plan.total) ? plan.total : steps.length;
  const id = `agent-plan-${plan.runId}`;
  const content = JSON.stringify({
    plan: true,
    goal: typeof plan.goal === 'string' ? plan.goal : '',
    steps,
    status,
    done,
    total,
    runId: plan.runId,
  });
  const row: ChatMessage = {
    id,
    conversation_id: conversationId,
    role: 'tool',
    content,
    reasoning: '',
    tool_call_id: null,
    stats: {},
    created_at: typeof plan.updatedAt === 'number' ? plan.updatedAt : Date.now(),
    attachments: [],
  };
  const index = messages.findIndex((message) => message.id === id);
  if (index === -1) return [...messages, row];
  return messages.map((message, current) => (current === index ? row : message));
}

/**
 * Reconcile a finished run's optimistic live echo rows against the persisted
 * conversation detail returned by `GET /api/chats/{id}`.
 *
 * Returns `null` (keep the live list) when the persisted read does not yet contain
 * every assistant turn this run echoed — e.g. a test double returning a static
 * detail, or a read that raced the worker's final commit. Once every local echo
 * assistant matches a persisted assistant row (by content and `tool_calls` ids),
 * the persisted list is authoritative: it carries real DB ids and `stats` usage
 * tokens, and replacing the echo rows prevents duplicate bubbles and zero-token
 * stats. Synthetic `agent-plan-*` rows (UI-only) and any non-echo local rows not in
 * the persisted read are preserved.
 */
export function reconcileSettledRunMessages(
  current: readonly ChatMessage[],
  persisted: readonly ChatMessage[],
  localEchoIds: ReadonlySet<string>,
): ChatMessage[] | null {
  const localAssistants = current.filter(
    (row) => row.role === 'assistant' && localEchoIds.has(String(row.id)),
  );
  const persistedAssistants = persisted.filter((row) => row.role === 'assistant');
  if (persistedAssistants.length < localAssistants.length) return null;

  const used = new Set<number>();
  for (const local of localAssistants) {
    const localCalls = readToolCalls(local.stats?.tool_calls);
    const localIds = localCalls.map((call) => call.id).sort().join(',');
    const localContent = typeof local.content === 'string' ? local.content : '';
    const matchIndex = persistedAssistants.findIndex((candidate, index) => {
      if (used.has(index)) return false;
      const candidateIds = readToolCalls(candidate.stats?.tool_calls)
        .map((call) => call.id)
        .sort()
        .join(',');
      const candidateContent = typeof candidate.content === 'string' ? candidate.content : '';
      return candidateIds === localIds && candidateContent === localContent;
    });
    if (matchIndex === -1) return null;
    used.add(matchIndex);
  }

  const persistedIds = new Set(persisted.map((row) => row.id));
  const persistedToolCallIds = new Set(
    persisted
      .filter((row) => row.role === 'tool' && row.tool_call_id)
      .map((row) => row.tool_call_id),
  );
  // A user row echoed optimistically by the page (the backend may not have
  // returned its stored row to an older client) is the same message once the
  // persisted transcript contains a matching user turn: drop the echo, do not
  // show the question twice.
  const userRowKey = (row: ChatMessage) =>
    `${typeof row.content === 'string' ? row.content : ''}\u0000${JSON.stringify(
      (Array.isArray(row.attachments) ? row.attachments : []).map((item) => [
        String(item?.name ?? ''),
        String(item?.content ?? ''),
      ]),
    )}`;
  const persistedUserKeys = new Set(
    persisted.filter((row) => row.role === 'user').map(userRowKey),
  );
  const extras: ChatMessage[] = [];
  for (const row of current) {
    if (persistedIds.has(row.id)) continue;
    if (row.role === 'user' && persistedUserKeys.has(userRowKey(row))) continue;
    if (localEchoIds.has(String(row.id)) && row.role === 'assistant') continue;
    if (row.role === 'tool' && row.tool_call_id && persistedToolCallIds.has(row.tool_call_id)) continue;
    extras.push(row);
  }
  return [...persisted, ...extras];
}

/**
 * The newest run when it is a resumable failed run.
 *
 * Only the latest run can be resumed: a newer done/cancelled/running run means
 * the conversation moved on. A failed run that already has a successor
 * (`restarted_from === candidate.id`) is history, not an offer — resuming it
 * again would duplicate the work. The backend still validates every rule; this
 * only decides whether the UI offers the button.
 */
export interface ResumableRunLike {
  id: string;
  status: string;
  started_at?: number;
  restarted_from?: string | null;
  /**
   * Backend's own verdict: failed + a valid resume boundary (durable
   * transcript, no unanswered/truncated tool call) + no successor. A `false`
   * here is authoritative even when `last_message_id` is a number — `/resume`
   * would answer 409 in that case.
   */
  resumable?: boolean;
  /** Id of the last persisted message (null before any durable transcript). */
  last_message_id?: number | null;
}

function latestRun<T extends ResumableRunLike>(runs: readonly T[]): T | null {
  if (runs.length === 0) return null;
  let latest = runs[0]!;
  for (const run of runs) {
    const at = typeof run.started_at === 'number' && Number.isFinite(run.started_at)
      ? run.started_at
      : 0;
    const latestAt = typeof latest.started_at === 'number' && Number.isFinite(latest.started_at)
      ? latest.started_at
      : 0;
    if (at > latestAt) latest = run;
  }
  return latest;
}

/** A failed run the backend can actually resume (`resumable` or a durable boundary). */
function isResumable(latest: ResumableRunLike): boolean {
  if (latest.status !== 'failed') return false;
  if (latest.resumable === true) return true;
  if (latest.resumable === false) return false;
  // Backward-compatible conservative fallback for a backend that has not sent
  // `resumable` yet: `/resume` needs a persisted message id (409 otherwise).
  return typeof latest.last_message_id === 'number' && Number.isInteger(latest.last_message_id);
}

export function findResumableRun<T extends ResumableRunLike>(
  runs: readonly T[],
): T | null {
  const latest = latestRun(runs);
  if (!latest) return null;
  if (latest.status !== 'failed') return null;
  if (runs.some((run) => run.id !== latest.id && run.restarted_from === latest.id)) {
    return null;
  }
  if (!isResumable(latest)) return null;
  return latest;
}

/**
 * The newest failed run when it is **not** resumable and has no successor.
 *
 * The UI offers "Retry" instead of "Resume": it starts a fresh run with the
 * existing transcript (the backend adopts the trailing persisted user row), never
 * calling `/resume`, which used to answer 409 for every first-turn failure whose
 * `last_message_id` was null (audit D-02).
 */
export function findRetryableRun<T extends ResumableRunLike>(
  runs: readonly T[],
): T | null {
  const latest = latestRun(runs);
  if (!latest) return null;
  if (latest.status !== 'failed') return null;
  if (runs.some((run) => run.id !== latest.id && run.restarted_from === latest.id)) {
    return null;
  }
  if (isResumable(latest)) return null;
  return latest;
}
