/**
 * Agent workbench client.
 *
 * The run is a server-side state machine: this module starts it, follows its event
 * stream, and answers approvals. It deliberately holds no loop of its own — a client
 * that reimplemented the turn/tool cycle would diverge from the server's, and the
 * approval gate only exists on the server.
 */

import { apiDelete, apiGet, apiGetText, apiPost, ensureBackendSession } from '@/lib/api/client';
import type { AgentArtifactMetadata, ChatMessage, ChatToolCall } from '@/lib/api/types';

/** Event types the workbench renders. Mirrors `core/agent_state.py::EVENT_TYPES`. */
export type AgentEventType =
  | 'turn_started'
  | 'assistant_delta'
  | 'assistant_message'
  | 'plan_proposed'
  | 'plan_updated'
  | 'turn_retry'
  | 'tool_call'
  | 'approval_requested'
  | 'tool_started'
  | 'tool_result'
  | 'tool_denied'
  | 'model_loading'
  | 'model_loaded'
  | 'error'
  | 'done'
  | 'cancelled'
  /** Synthetic reconnect frame: replay from the cursor lost events. Carries no seq. */
  | 'gap';

export interface AgentToolPreview {
  tool: string;
  ok: boolean;
  risk: 'normal' | 'write' | 'command' | 'high' | string;
  summary: string;
  reason?: string;
  path?: string;
  argv?: string[];
  cwd?: string | null;
  bytes?: number;
  /** First ~400 characters of a `write_file` body, elided with a marker when longer. */
  content?: string;
  content_chars?: number;
  replace_all?: boolean;
  preview?: { old: string; new: string };
}

export interface AgentEvent {
  /** Monotonic sequence number; absent on the synthetic `gap` frame. */
  seq?: number;
  at?: number;
  type: AgentEventType | 'end';
  /** `model_loading` / `model_loaded`: the bound model being acquired. */
  model?: string;
  /** `model_loaded`: the instance acquired by residency. */
  instance_id?: string;
  /** `tool_result`: cached full-output metadata when the output was retained. */
  artifact?: AgentArtifactMetadata;
  [key: string]: unknown;
}

/** One server-side approval still waiting for a human decision. */
export interface RunPendingApproval {
  approval_id: string;
  run_id: string;
  tool: string;
  summary: string;
  arguments: Record<string, unknown>;
  risk: string;
  preview?: Record<string, unknown> | null;
  call_id?: string | null;
  created_at?: number;
}

export interface AgentRunSnapshot {
  id: string;
  conversation_id: string;
  status: 'running' | 'done' | 'failed' | 'cancelled';
  error: string | null;
  turns: number;
  tool_calls: number;
  started_at: number;
  last_seq?: number;
  /** In-flight assistant text streamed before this snapshot; empty between turns. */
  partial_content?: string;
  partial_reasoning?: string;
  restarted_from?: string | null;
  model_binding?: string | null;
  model_key?: string | null;
  last_message_id?: number | null;
  /** Whether `/resume` can actually continue this failed run. */
  resumable?: boolean;
  pending_approvals?: RunPendingApproval[];
  events: AgentEvent[];
}

/**
 * One run's identity and progress, **without** the event log.
 *
 * What the "which runs are live?" listing returns. `AgentRunSnapshot` carries up to
 * 400 events per run; listing with that shape would ship megabytes to answer a
 * question whose answer is a few lines each.
 */
export interface AgentRunSummary {
  id: string;
  conversation_id: string;
  status: 'running' | 'done' | 'failed' | 'cancelled';
  error: string | null;
  turns: number;
  tool_calls: number;
  started_at: number;
  /** The sequence number of the newest event, for resuming `followRun`. */
  last_seq: number;
  /** In-flight assistant text streamed before this summary; empty between turns. */
  partial_content?: string;
  partial_reasoning?: string;
  /** First sequence number still retained in memory. */
  earliest_seq: number;
  /** Frames with a sequence below this watermark were dropped and need a gap notice. */
  trimmed_before: number;
  restarted_from?: string | null;
  model_binding?: string | null;
  model_key?: string | null;
  last_message_id?: number | null;
  /** True only for a failed run with a durable transcript boundary and no successor. */
  resumable?: boolean;
  pending_approvals?: RunPendingApproval[];
  plan: {
    goal: string;
    steps: string[];
    status: string[];
    done: number;
    total: number;
  } | null;
}

export interface AgentToolInfo {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  risk: 'normal' | 'write' | 'command' | string;
  requires_approval: boolean;
}

/** One plan persisted for a conversation, returned by the latest-plan route. */
export interface AgentPlan {
  run_id: string;
  goal: string;
  steps: string[];
  status: string[];
  done: number;
  total: number;
  updated_at: number;
}

export type ApprovalDecision = 'allow_once' | 'allow_session' | 'deny';

export interface AgentApproveResult {
  resolved: boolean;
  decision: string;
  applied_decision?: ApprovalDecision | string;
  scope_remembered?: boolean;
  error?: string;
}

export interface AgentApproveBatchItemResult {
  approval_id: string;
  resolved: boolean;
  decision?: string;
  applied_decision?: ApprovalDecision | string;
  scope_remembered?: boolean;
  error?: string;
}

export interface AgentApproveBatchResult {
  results: AgentApproveBatchItemResult[];
}

/**
 * One model-facing transcript row for `POST /api/agent/runs`.
 *
 * Assistant turns keep their `tool_calls`, and a tool result carries the
 * `tool_call_id` that pairs it with the turn that requested it. The backend
 * rebuilds both into the next model request; UI-only rows (plans, orphans) are
 * never sent.
 */
export type RunMessage =
  | {
      role: 'user';
      content: string;
      attachments?: Array<{ name: string; content: string }>;
    }
  | { role: 'system'; content: string }
  | { role: 'assistant'; content: string; tool_calls?: ChatToolCall[] }
  | { role: 'tool'; content: string; tool_call_id: string };

export interface StartRunInput {
  conversationId: string;
  /**
   * A user message to persist **as part of starting this run**.
   *
   * The backend validates the whole request first, appends this row, and rolls it
   * back if the run cannot start — so the page no longer pre-writes a user row that
   * an orphaned failure would leave behind. Omit it for regenerate/edit/retry where
   * the trailing user message is already persisted (the backend adopts that row).
   */
  userMessage?: {
    content: string;
    attachments?: Array<{ name: string; content: string }>;
  };
  /**
   * The spawned llama-server instance this run talks to.
   *
   * **There is no second model source.** Until 2026-12-07 an optional `engineId`
   * let a run target a registered OpenAI-compatible server; that channel was
   * removed (AGENTS §2.38) and the route now refuses anything but `instance_id`.
   *
   * Optional together with `model`/`modelKey`: when the bound model is not
   * running, the server acquires it through the residency worker and the request
   * omits `instance_id` entirely. Never pass an `instanceId` whose model does not
   * match the conversation binding.
   */
  instanceId?: string | null;
  /** Explicit conversation model binding (`conversation.model`). */
  model?: string | null;
  /** Explicit model key (`conversation.model_key`), when one is recorded. */
  modelKey?: string | null;
  /**
   * Authorized working folder for the run, or `''` for a rootless chat run
   * (no filesystem root; only rootless/web/KB tools per policy are declared).
   */
  root: string;
  messages: RunMessage[];
  params?: Record<string, unknown>;
  systemPrompt?: string;
  /**
   * MCP servers bound to this run. **Omit** (not `[]`) to keep the request
   * identical to the pre-MCP shape — the backend treats absent and `[]` the same,
   * but "absent when unused" is the compatibility contract this interface
   * encodes.
   */
  mcpServerIds?: string[];
  /** Merge the enabled tool-directory packs into this run's declarations. */
  includeToolPacks?: boolean;
  /**
   * Per-run consent level. The backend validates it against the four-tier closed
   * set and refuses an unknown value rather than coercing, so a typo can never
   * grant more than the user asked for.
   *
   * Absent means "use the configured level". Sent by project-mode conversations so
   * the run inherits the page's current dial.
   */
  permissionLevel?: string;
  /**
   * Knowledge bases bound to this conversation, from the same source the chat
   * path sends (`settings.knowledgeBaseIds`). The server retrieves the context.
   */
  knowledgeBaseIds?: string[];
  /** Whether the server should merge this conversation's persistent memory notes. */
  memory?: boolean;
  /** Memory scope (`personal` or `project:<id>`) when the conversation opted in. */
  memoryScope?: string;
  /** Pinned skill id; the server resolves its instructions and tool allow-list. */
  skillId?: string | null;
  /** The conversation's three-state thinking switch, read by the server. */
  thinking?: 'on' | 'off' | 'auto';
}

export type AgentTerminalKind = 'done' | 'failed' | 'cancelled';

/** One durable terminal-run notification (`GET /api/agent/notifications`). */
export interface AgentNotification {
  id: number;
  run_id: string;
  conversation_id: string;
  kind: AgentTerminalKind;
  error: string | null;
  created_at: number;
  read_at: number | null;
}

/** A live approval waiting for a human answer; it disappears once resolved. */
export interface AgentPendingApproval {
  kind: 'approval_pending';
  approval_id: string;
  run_id: string;
  conversation_id: string;
  tool: string;
  summary: string;
  created_at: number;
}

export interface AgentNotificationsResponse {
  notifications: AgentNotification[];
  pending_approvals: AgentPendingApproval[];
  unread_count: number;
  cursor: number;
}

export type AgentReadNotificationsInput =
  | { ids: number[]; conversationId?: string }
  | { conversationId: string; ids?: number[] };

export interface AgentReadNotificationsResult {
  marked: number;
}

/** Quota and warning state of the agent artifact cache (never creates files). */
export interface AgentCacheStatus {
  root: string;
  used_bytes: number;
  quota_bytes: number;
  warn_bytes: number;
  warning: boolean;
  artifact_count: number;
  remaining_bytes: number;
  max_artifact_bytes: number;
}

export interface AgentCacheClearResult {
  deleted: number;
  freed_bytes: number;
}

export interface AgentResumeResult {
  run_id: string;
  status: string;
  restarted_from: string;
}

export const agentApi = {
  tools: () => apiGet<{ tools: AgentToolInfo[] }>('/api/agent/tools'),

  start: (input: StartRunInput) => {
    const body: Record<string, unknown> = {
      conversation_id: input.conversationId,
      root: input.root ?? '',
      messages: input.messages,
      params: input.params ?? {},
      system_prompt: input.systemPrompt ?? '',
    };
    const instanceId = typeof input.instanceId === 'string' ? input.instanceId.trim() : '';
    if (instanceId) body.instance_id = instanceId;
    const model = typeof input.model === 'string' ? input.model.trim() : '';
    if (model) body.model = model;
    const modelKey = typeof input.modelKey === 'string' ? input.modelKey.trim() : '';
    if (modelKey) body.model_key = modelKey;
    // Only a non-empty binding is sent; a stale `[]`/`false` would still be a
    // different request than the one the form's "no options" state promises.
    if (input.mcpServerIds && input.mcpServerIds.length > 0) {
      body.mcp_server_ids = input.mcpServerIds;
    }
    if (input.includeToolPacks === true) body.include_tool_packs = true;
    if (input.permissionLevel) body.permission_level = input.permissionLevel;
    // Project-mode context travels as top-level fields, the same names the chat
    // proxy reads. The client never sends `allowed_tools`: the server resolves the
    // authoritative allow-list from the conversation and skill.
    if (input.knowledgeBaseIds !== undefined) {
      body.knowledge_base_ids = input.knowledgeBaseIds;
    }
    if (input.memory !== undefined) body.memory = input.memory;
    if (input.memoryScope !== undefined) body.memory_scope = input.memoryScope;
    if (input.skillId) body.skill_id = input.skillId;
    if (input.thinking !== undefined) body.thinking = input.thinking;
    if (input.userMessage) {
      const attachments = Array.isArray(input.userMessage.attachments)
        ? input.userMessage.attachments.filter(
            (item) => item && typeof item.name === 'string' && typeof item.content === 'string',
          )
        : [];
      body.user_message = {
        content: input.userMessage.content,
        ...(attachments.length ? { attachments } : {}),
      };
    }
    return apiPost<{
      run_id: string;
      status: string;
      user_message_id?: number | null;
      user_message?: ChatMessage | null;
    }>('/api/agent/runs', body);
  },

  snapshot: (runId: string) => apiGet<AgentRunSnapshot>(`/api/agent/runs/${encodeURIComponent(runId)}`),

  /** Live run snapshot carrying `pending_approvals`, used to hydrate after reconnect/reload. */
  getRun: (runId: string) =>
    apiGet<AgentRunSnapshot>(`/api/agent/runs/${encodeURIComponent(runId)}`),

  /**
   * Which runs exist, so the page can re-attach after a reload.
   *
   * Without this, `activeRunId` lived only in React state: a refresh lost every trace
   * of a live run while the loop kept executing and spending its 900 s budget, with no
   * way to stop it. `activeOnly` defaults to true — the finished tail is diagnostic
   * history, not something a page attaches to.
   */
  list: (options: { conversationId?: string; activeOnly?: boolean } = {}) => {
    const query = new URLSearchParams();
    if (options.conversationId) query.set('conversation_id', options.conversationId);
    if (options.activeOnly === false) query.set('active_only', 'false');
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return apiGet<{ runs: AgentRunSummary[] }>(`/api/agent/runs${suffix}`);
  },

  /**
   * The conversation's latest persisted plan, or `{ plan: null }` when no run has
   * written one yet. `loadConversation` calls this after reading the transcript so
   * a reloaded page renders the same plan row a live run produced.
   */
  latestPlan: (conversationId: string) =>
    apiGet<{ plan: AgentPlan | null }>(
      `/api/agent/conversations/${encodeURIComponent(conversationId)}/plan`,
    ),

  approveBatch: (
    runId: string,
    decisions: Array<{ approval_id: string; decision: ApprovalDecision }>,
  ) =>
    apiPost<AgentApproveBatchResult>(
      `/api/agent/runs/${encodeURIComponent(runId)}/approve-batch`,
      { decisions },
    ),

  cancel: (runId: string) =>
    apiPost<{ cancelled: boolean }>(`/api/agent/runs/${encodeURIComponent(runId)}/cancel`, {}),

  /**
   * Unread terminal notifications plus live pending approvals.
   *
   * `after` is the notification id cursor; callers that only need the current
   * unread badges omit it and filter `read_at === null` themselves.
   */
  notifications: (
    params: {
      after?: number;
      limit?: number;
      unreadOnly?: boolean;
      conversationId?: string;
    } = {},
  ) => {
    const query = new URLSearchParams();
    if (params.after !== undefined) query.set('after', String(params.after));
    if (params.limit !== undefined) query.set('limit', String(params.limit));
    if (params.unreadOnly === true) query.set('unread_only', 'true');
    if (params.conversationId) query.set('conversation_id', params.conversationId);
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return apiGet<AgentNotificationsResponse>(`/api/agent/notifications${suffix}`);
  },

  /** Mark terminal notifications read by id list and/or conversation. */
  readNotifications: (input: AgentReadNotificationsInput) => {
    const body: Record<string, unknown> = {};
    if (input.ids !== undefined) body.ids = input.ids;
    if (input.conversationId !== undefined) body.conversation_id = input.conversationId;
    return apiPost<AgentReadNotificationsResult>('/api/agent/notifications/read', body);
  },

  /** Agent artifact cache quota/warning state. */
  cacheStatus: () => apiGet<AgentCacheStatus>('/api/agent/cache/status'),

  /**
   * Manually clear cached tool-output artifacts (all, or one conversation).
   * Only the explicit user action calls this; conversation history is untouched.
   */
  clearCache: (conversationId?: string) => {
    const query = conversationId
      ? `?${new URLSearchParams({ conversation_id: conversationId }).toString()}`
      : '';
    return apiDelete<AgentCacheClearResult>(`/api/agent/cache${query}`);
  },

  /**
   * Fetch one cached artifact's full text on demand.
   *
   * Authenticated with the same session header as every API call; the token is
   * never placed in the URL.
   */
  artifact: (id: string) =>
    apiGetText(`/api/agent/artifacts/${encodeURIComponent(id)}`),

  /** Resume a failed run as a new run with a fresh budget. */
  resume: (runId: string) =>
    apiPost<AgentResumeResult>(
      `/api/agent/runs/${encodeURIComponent(runId)}/resume`,
      {},
    ),
};


/*
  `piApi` was removed on 2026-12-07 together with the pi surface.

  Its only consumer was `PiSessionPanel`, which stopped being mounted when the
  product settled on one Agent runtime. Leaving the client behind would fail the
  "every client method has a caller or a written reason" gate — and rightly so: a
  method with no caller is a maintenance cost with no user.

  The backend routes (`/api/agent/pi/*`) are deliberately still there; retiring
  them is a separate change (see `AGENTS.md` §4).
*/

/**
 * Follow an event stream.
 *
 * Cursor-based replay: `after` is the last sequence number seen, so a dropped
 * connection resumes with no gap and no duplicate. The server ends the stream with
 * `{type:'end'}`.
 *
 * **Base URL.** The default is the resolved backend session, not `''`. In the
 * packaged build the page origin is `tauri.localhost` while the backend listens on
 * loopback, so a relative URL silently addressed the wrong server — the stream only
 * worked in the same-origin source-run channel (audit L6). The session is the same
 * one `apiGet`/`apiPost` use, including the token, so this path gets identical
 * authentication and no hardcoded port.
 *
 * **Reconnect.** A transport failure used to return the error and stop, leaving
 * `after` replay unreachable — the docstring promised resume and the code had none.
 * It now retries a bounded number of times with backoff, resuming from `cursor`.
 * Retry exhaustion is reported through `onTransportError`; a successful `end` and
 * a caller-initiated abort are not errors.
 *
 * Both the native run stream and the pi session stream use this one reader, so
 * the two cannot drift on reconnect or terminal-frame semantics.
 */
function followEventStream(
  eventsPath: string,
  handlers: {
    onEvent: (event: AgentEvent) => void;
    onEnd?: (status: string) => void;
    onTransportError?: (message: string) => void;
    /** Fired before a reconnect attempt, after backoff, so callers can re-hydrate state. */
    onReconnect?: () => void;
  },
  options: { after?: number; signal?: AbortSignal; baseUrl?: string; token?: string } = {},
): () => void {
  const controller = new AbortController();
  const signal = controller.signal;
  const callerSignal = options.signal;
  const onCallerAbort = () => controller.abort();
  if (callerSignal) {
    if (callerSignal.aborted) controller.abort();
    else callerSignal.addEventListener('abort', onCallerAbort, { once: true });
  }
  let cursor = options.after ?? 0;
  let finished = false;

  const RETRY_DELAYS_MS = [300, 900, 2000] as const;
  const describeError = (error: unknown) =>
    error instanceof Error && error.message ? error.message : 'event stream failed';

  type ReadResult = { outcome: 'retry' | 'stop'; error?: string; received?: boolean };

  const readStream = async (base: string, token: string): Promise<ReadResult> => {
    // Events received on THIS connection. A connection that delivered real frames
    // before dropping is healthy; the retry budget applies to *consecutive*
    // failures, so delivering an event resets it in the loop below. Without this
    // a long run that survived four separate network blips lost its stream
    // forever even though every earlier connection worked.
    let received = false;
    let response: Response;
    try {
      const path = `${eventsPath}?after=${cursor}`;
      response = await fetch(`${base}${path}`, {
        headers: {
          Accept: 'text/event-stream',
          ...(token ? { 'X-LunarShroud-Token': token } : {}),
        },
        signal,
      });
    } catch (error) {
      if (signal.aborted) return { outcome: 'stop' };
      return { outcome: 'retry', error: `event stream request failed: ${describeError(error)}` };
    }
    if (!response.ok) {
      // 4xx means this run will never stream (wrong id, expired); retrying loops.
      return {
        outcome: response.status >= 500 ? 'retry' : 'stop',
        error: `event stream failed: HTTP ${response.status}`,
      };
    }
    const reader = response.body?.getReader();
    if (!reader) {
      return { outcome: 'stop', error: 'event stream response has no body' };
    }
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try {
        chunk = await reader.read();
      } catch (error) {
        if (signal.aborted) return { outcome: 'stop' };
        return {
          outcome: 'retry',
          error: `event stream interrupted: ${describeError(error)}`,
        };
      }
      const { done, value } = chunk;
      // A stream that ends **without** an `end` event is a dropped connection, not
      // a finished run: the server always terminates with `{type:'end'}`. Treating
      // EOF as success is how a reconnect never happens even though the code looks
      // like it has one (caught by `tests/agentClient.test.ts`).
      if (done) {
        return finished
          ? { outcome: 'stop' }
          : { outcome: 'retry', error: 'event stream ended before the run finished', received };
      }
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n?/g, '\n');
      let index = buffer.indexOf('\n\n');
      while (index !== -1) {
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        for (const line of block.split('\n')) {
          if (!line.startsWith('data:')) continue;
          const payload = line.slice(5).trim();
          if (!payload) continue;
          try {
            const event = JSON.parse(payload) as AgentEvent;
            if (event.type === 'end') {
              finished = true;
              handlers.onEnd?.(String((event as unknown as { status?: string }).status ?? 'done'));
              return { outcome: 'stop' };
            }
            received = true;
            // Gap frames are synthetic and carry no `seq`: advancing the cursor to
            // `undefined` would reconnect with `after=undefined`. Only sequenced
            // frames move the cursor, and they do so before dispatch: if the handler
            // throws, replaying this event would be a duplicate on the next connection.
            if (
              event.type !== 'gap' &&
              typeof event.seq === 'number' &&
              Number.isFinite(event.seq)
            ) {
              cursor = event.seq;
            }
            handlers.onEvent(event);
          } catch {
            // A malformed frame must not kill the stream; the next event recovers.
          }
        }
        index = buffer.indexOf('\n\n');
      }
    }
  };

  const run = async () => {
    let base = options.baseUrl;
    let token = options.token;
    if (base === undefined) {
      try {
        const session = await ensureBackendSession();
        base = session.url;
        token = token ?? session.token;
      } catch (error) {
        if (signal.aborted) return;
        handlers.onTransportError?.(`event stream unavailable: ${describeError(error)}`);
        return;
      }
    }
    // `attempt` counts **consecutive** failed connections. A connection that
    // delivered at least one valid event resets it; only a run of failures with
    // no frames at all exhausts the three retries.
    let attempt = 0;
    for (;;) {
      const result = await readStream(base, token ?? '');
      if (signal.aborted || finished) return;
      if (result.outcome === 'stop') {
        if (result.error) handlers.onTransportError?.(result.error);
        return;
      }
      if (result.received) attempt = 0;
      const delay = RETRY_DELAYS_MS[attempt];
      if (delay === undefined) {
        handlers.onTransportError?.(result.error ?? 'event stream disconnected');
        return;
      }
      attempt += 1;
      await new Promise((resolve) => setTimeout(resolve, delay));
      if (signal.aborted) return;
      handlers.onReconnect?.();
    }
  };

  void run().catch((error: unknown) => {
    if (signal.aborted) return;
    handlers.onTransportError?.(describeError(error));
  });

  return () => {
    callerSignal?.removeEventListener('abort', onCallerAbort);
    controller.abort();
  };
}

/** Follow one native agent run (unchanged public entry point). */
export function followRun(
  runId: string,
  handlers: {
    onEvent: (event: AgentEvent) => void;
    onEnd?: (status: string) => void;
    onTransportError?: (message: string) => void;
    onReconnect?: () => void;
  },
  options: { after?: number; signal?: AbortSignal; baseUrl?: string; token?: string } = {},
): () => void {
  return followEventStream(
    `/api/agent/runs/${encodeURIComponent(runId)}/events`,
    handlers,
    options,
  );
}
