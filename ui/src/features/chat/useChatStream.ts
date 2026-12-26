import { useCallback, useEffect, useRef, useState } from 'react';
import type { Citation, ChatToolCall } from '@/lib/api/types';
import { streamChatCompletion } from '@/lib/api';
import {
  accumulateToolCalls,
  buildChatStats,
  createSseParser,
  extractChunk,
  parseToolArguments,
  type NormalizedChunk,
} from '@/lib/ported/chatStream';
import { buildMessagePayloadContent, type AttachmentKind } from '@/lib/ported/attachments';
import { CHAT_TOOLS_NEEDING_ROOT, chatToolDeclarations } from '@/lib/ported/chatTools';
import { thinkingTemplateArgs } from '@/features/chat/settings';
import { decodeContextNotes, decodeKnowledgeNotes, decodeSources } from '@/features/chat/streamHeaders';
import { knowledgeRequestFields } from '@/features/chat/knowledgeSelection';
import { chatApi } from '@/lib/api';

/**
 * Streaming orchestration for one conversation.
 *
 * This is the imperative seam between React state and a long-lived SSE response.
 * It is a hook rather than a store because a stream belongs to exactly one mounted
 * conversation: navigating away must abort it, and a store would outlive the page.
 *
 * Why the accumulated text is kept in a ref *and* mirrored into state: React must
 * re-render to show progress, but reading the buffer from state inside the read
 * loop would see a stale closure value on every chunk. The ref is the source of
 * truth during the stream; state is a rendering mirror, throttled to one update
 * per animation frame so a fast token stream does not schedule hundreds of renders
 * per second.
 */

export interface StreamStats {
  elapsedMs: number;
  promptTokens?: number;
  completionTokens?: number;
  totalTokens?: number;
  predictedPerSecond?: number;
}

export interface StreamOutcome {
  content: string;
  reasoning: string;
  toolCalls: ChatToolCall[];
  stats: Record<string, unknown>;
  citations: Citation[];
  /**
   * Bases the backend skipped for this turn (`X-LunarShroud-Knowledge-Notes`).
   * Empty when every bound base answered — the caller renders nothing then.
   */
  knowledgeNotes: string[];
  knowledge: 'hit' | 'miss' | null;
  droppedTurns: number;
  /** Why the sent history was trimmed (`X-LunarShroud-Context-Note`); `[]` usually. */
  contextNotes: string[];
  stopped: boolean;
  error: string | null;
  /** True when reasoning consumed the whole completion budget and content is empty. */
  thinkingExhausted: boolean;
}

export interface StreamRequest {
  conversationId: string;
  instanceId: string;
  messages: Array<{
    role: string;
    content: string | unknown;
    reasoning?: string;
    tool_call_id?: string;
    tool_calls?: ChatToolCall[];
    stats?: Record<string, unknown>;
  }>;
  /**
   * What the request needs from an attachment — **not** `PendingAttachment`.
   *
   * The composer's type carries `id` and `size`, which exist only in the UI: the
   * database stores name + content and nothing else, and the backend recomputes
   * `size` from the UTF-8 bytes precisely so a client-declared value cannot lie.
   * Requiring `PendingAttachment[]` here forced every caller to fabricate those two
   * fields, and the caller that would not fabricate them passed `[]` — which is how
   * vision chat came to send no images at all.
   */
  attachments: Array<{ name: string; content: string; kind: AttachmentKind }>;
  params: Record<string, unknown>;
  systemPrompt?: string;
  /**
   * Every knowledge base this conversation may retrieve from, in selection order.
   *
   * The scalar `knowledgeBaseId` is gone: sending it would make the backend
   * retrieve from one base while the UI showed several checked. An empty list
   * sends **nothing** (see `knowledgeRequestFields`), matching how
   * `enabled_tools` treats "untouched".
   */
  knowledgeBaseIds?: string[];
  toolRoot?: string | null;
  declaredTools: string[];
  supportsVision: boolean;
  thinking: 'on' | 'off' | 'auto';
  locale: string;
  /** Offer write/command tools for this turn (conversation-level opt-in). */
  /** Offer `web_search` / `web_fetch`. Requires the backend setting as well. */
  webSearchEnabled?: boolean;
  /**
   * 后端报告的联网搜索可用性（`/api/system/config` 的 `web_search_available`）。
   * 判定来自 `core.web_fetch.gate_reason()`；本模块不自行推断端点。
   */
  webSearchAvailable?: boolean;
  /**
   * The conversation's tool allow-list (`params.enabled_tools`).
   * `null`/absent = no restriction; `[]` = declare no tools at all.
   */
  enabledTools?: string[] | null;
  /** Inject this conversation's saved memory into the system prompt. */
  memory?: boolean;
  /** Which memory scope to read (`personal` or `project:<id>`). */
  memoryScope?: string;
  /** Pinned skill id. The backend resolves it and narrows the tool set. */
  skillId?: string | null;
}

interface LiveStream {
  content: string;
  reasoning: string;
  toolCalls: ChatToolCall[];
  usage: Record<string, number> | null;
  timings: Record<string, number> | null;
  finishReason: string | null;
}

export function useChatStream() {
  const [streaming, setStreaming] = useState(false);
  const [live, setLive] = useState<LiveStream>({
    content: '',
    reasoning: '',
    toolCalls: [],
    usage: null,
    timings: null,
    finishReason: null,
  });
  const [elapsed, setElapsed] = useState(0);
  const [liveConversationId, setLiveConversationId] = useState<string | null>(null);
  interface ActiveController {
    controller: AbortController;
    stopRequested: boolean;
    seq: number;
  }
  const controllersRef = useRef<Map<string, ActiveController>>(new Map());
  const seqCounterRef = useRef(0);
  const latestLiveSeqRef = useRef(0);

  /*
    **A stream belongs to the page that started it.** Unmounting aborts every
    controller this hook started; individual `stop(conversationId)` aborts only
    that conversation's fetch so stopping B never cancels A's stream.
  */
  useEffect(() => {
    const controllers = controllersRef.current;
    return () => {
      for (const entry of controllers.values()) {
        entry.stopRequested = true;
        entry.controller.abort();
      }
      controllers.clear();
    };
  }, []);

  const stop = useCallback((targetConversationId?: string) => {
    const map = controllersRef.current;
    if (targetConversationId !== undefined) {
      const entry = map.get(targetConversationId);
      if (entry) {
        entry.stopRequested = true;
        entry.controller.abort();
        map.delete(targetConversationId);
      }
      setStreaming(map.size > 0);
      return;
    }
    for (const entry of map.values()) {
      entry.stopRequested = true;
      entry.controller.abort();
    }
    map.clear();
    setStreaming(false);
  }, []);

  const reset = useCallback(() => {
    setLive({ content: '', reasoning: '', toolCalls: [], usage: null, timings: null, finishReason: null });
    setElapsed(0);
  }, []);

  const run = useCallback(
    async (request: StreamRequest): Promise<StreamOutcome> => {
      reset();
      setStreaming(true);
      setLiveConversationId(request.conversationId);

      // A newer lightweight stream on the SAME conversation supersedes the old one;
      // streams on other conversations keep their own controllers.
      const previous = controllersRef.current.get(request.conversationId);
      if (previous) {
        previous.stopRequested = true;
        previous.controller.abort();
      }
      const controller = new AbortController();
      const entry = {
        controller,
        stopRequested: false,
        seq: ++seqCounterRef.current,
      };
      controllersRef.current.set(request.conversationId, entry);
      latestLiveSeqRef.current = entry.seq;
      const startedAt = performance.now();

      // Build the request body. Only the last message carries attachments; earlier
      // turns keep their text so the model sees a consistent transcript.
      const messages = request.messages.map((message, index) => {
        const isLast = index === request.messages.length - 1;
        if (isLast && request.attachments.length && message.role === 'user') {
          return {
            ...message,
            content: buildMessagePayloadContent({
              content: message.content as string,
              attachments: request.attachments.map((attachment) => ({
                name: attachment.name,
                content: attachment.content,
                kind: attachment.kind,
              })),
            }),
          };
        }
        return message;
      });

      const declarations = chatToolDeclarations({
        declaredTools: request.declaredTools,
        toolRoot: request.toolRoot,
        webSearchEnabled: request.webSearchEnabled,
        webSearchAvailable: request.webSearchAvailable,
        enabledTools: request.enabledTools ?? null,
      });
      const body: Record<string, unknown> = {
        ...request.params,
        messages: request.systemPrompt
          ? [{ role: 'system', content: request.systemPrompt }, ...messages]
          : messages,
        stream: true,
        stream_options: { include_usage: true },
      };
      // The three-state thinking control has to become `chat_template_kwargs`;
      // llama-server does not accept a bare `thinking` field (the chat proxy's
      // allow-list drops it). `thinkingTemplateArgs` was written and unit-tested
      // in 2.0 but had **no caller**, so choosing "关闭思考" in the inspector
      // changed nothing on the wire — the model kept thinking.
      const templateArgs = thinkingTemplateArgs(request.thinking);
      if (Object.keys(templateArgs).length) {
        body.chat_template_kwargs = {
          ...(typeof request.params.chat_template_kwargs === 'object' && request.params.chat_template_kwargs
            ? (request.params.chat_template_kwargs as Record<string, unknown>)
            : {}),
          ...(templateArgs.chat_template_kwargs as Record<string, unknown>),
        };
      }
      if (declarations.length) {
        body.tools = declarations;
        body.tool_choice = 'auto';
      }
      if (request.knowledgeBaseIds?.length) {
        const lastUser = [...messages].reverse().find((message) => message.role === 'user');
        const query = lastUser && typeof lastUser.content === 'string' ? lastUser.content : '';
        // `knowledge_base_ids` is the array the backend merges; the scalar is
        // deliberately NOT sent alongside it. Two fields meaning the same binding
        // would let a future refactor read the stale one and retrieve from one base
        // while the UI shows several checked.
        Object.assign(body, knowledgeRequestFields(request.knowledgeBaseIds, query, request.locale));
      }
      if (request.memory) {
        // Opt-in per conversation. The backend merges the notes into the single
        // leading system message, so no second system turn is created here.
        body.memory = true;
        if (request.memoryScope) body.memory_scope = request.memoryScope;
      }
      if (request.skillId) {
        // The backend resolves the skill, injects its instructions and narrows the
        // tool set. Passing the id (not the instructions) keeps the text in one
        // place: a client that assembled the prompt itself could disagree with the
        // executor about which tools the skill allows.
        body.skill_id = request.skillId;
      }

      let content = '';
      let reasoning = '';
      const toolCalls: ChatToolCall[] = [];
      let usage: Record<string, number> | null = null;
      let timings: Record<string, number> | null = null;
      let finishReason: string | null = null;
      let errorMessage: string | null = null;
      let citations: Citation[] = [];
      let knowledgeNotes: string[] = [];
      let knowledge: 'hit' | 'miss' | null = null;
      let droppedTurns = 0;
      let contextNotes: string[] = [];

      // One render per frame instead of one per token.
      let frame: number | null = null;
      const scheduleRender = () => {
        if (frame !== null) return;
        frame = requestAnimationFrame(() => {
          frame = null;
          if (entry.seq !== latestLiveSeqRef.current) return;
          setLive({
            content,
            reasoning,
            toolCalls: [...toolCalls],
            usage,
            timings,
            finishReason,
          });
          setElapsed(performance.now() - startedAt);
        });
      };

      try {
        const response = await streamChatCompletion(
          request.instanceId,
          body,
          {
            signal: controller.signal,
          },
        );

        citations = decodeSources(response.headers.get('x-lunarshroud-sources'));
        /*
          `X-LunarShroud-Knowledge-Notes` names the bound bases the backend skipped
          (not found / empty / retrieval failed). It is a notice attached to a turn
          that still ran, so it is carried on the outcome rather than thrown: the
          caller renders the answer plus the caveat. Absent header ⇒ `[]` ⇒ nothing
          rendered, which is the state of every turn where all bases answered.
        */
        knowledgeNotes = decodeKnowledgeNotes(
          response.headers.get('x-lunarshroud-knowledge-notes'),
        );
        const knowledgeHeader = response.headers.get('x-lunarshroud-knowledge');
        knowledge = knowledgeHeader === 'hit' || knowledgeHeader === 'miss' ? knowledgeHeader : null;
        const dropped = Number(response.headers.get('x-lunarshroud-dropped-turns') ?? 0);
        droppedTurns = Number.isFinite(dropped) ? dropped : 0;
        contextNotes = decodeContextNotes(
          response.headers.get('x-lunarshroud-context-note'),
        );

        const reader = response.body?.getReader();
        if (!reader) throw new Error('response has no body');
        const decoder = new TextDecoder();
        const parser = createSseParser();

        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          const text = decoder.decode(value, { stream: true });
          for (const event of parser.push(text)) {
            if ('done' in event) continue;
            if ('raw' in event) continue;
            const chunk: NormalizedChunk | null = extractChunk(event.data);
            if (!chunk) continue;
            if (chunk.error) errorMessage = chunk.error;
            if (chunk.content) content += chunk.content;
            if (chunk.reasoning) reasoning += chunk.reasoning;
            if (chunk.toolCalls.length) accumulateToolCalls(toolCalls, chunk.toolCalls);
            if (chunk.usage) usage = chunk.usage;
            if (chunk.timings) timings = chunk.timings;
            if (chunk.finishReason) finishReason = chunk.finishReason;
            scheduleRender();
          }
        }
        // Anything left in the buffer that lacked a trailing blank line.
        for (const event of parser.flush()) {
          if ('data' in event) {
            const chunk = extractChunk(event.data);
            if (chunk?.content) content += chunk.content;
            if (chunk?.reasoning) reasoning += chunk.reasoning;
            if (chunk?.usage) usage = chunk.usage;
          }
        }
      } catch (error) {
        if (!entry.stopRequested) {
          errorMessage =
            error instanceof Error ? error.message : 'The stream ended unexpectedly';
        }
      } finally {
        if (frame !== null) cancelAnimationFrame(frame);
        if (controllersRef.current.get(request.conversationId) === entry) {
          controllersRef.current.delete(request.conversationId);
        }
        setStreaming(controllersRef.current.size > 0);
      }

      const elapsedMs = performance.now() - startedAt;
      const stats = buildChatStats({
        usage,
        timings,
        elapsedMs,
        content,
        reasoningChars: reasoning.length,
      });

      // Reasoning consumed the entire budget: the answer is empty and
      // finish_reason says "length". Surface it rather than showing a blank reply.
      const thinkingExhausted =
        Boolean(reasoning) && !content.trim() && finishReason === 'length';

      return {
        content,
        reasoning,
        toolCalls,
        stats: {
          ...stats,
          ...(toolCalls.length ? { tool_calls: toolCalls } : {}),
          ...(citations.length ? { sources: citations } : {}),
          /*
            Persisted so the caveat survives a reload: a turn whose answer came from
            3 of 5 bound bases must keep saying so in the history, not only in the
            toast that happened to be on screen at the time. Bounded by the decoder
            (16 × 300 chars), which is well inside `stats_json`'s 16 KiB budget.
          */
          ...(knowledgeNotes.length ? { knowledge_notes: knowledgeNotes } : {}),
        },
        citations,
        knowledgeNotes,
        knowledge,
        droppedTurns,
        contextNotes,
        stopped: entry.stopRequested,
        error: errorMessage,
        thinkingExhausted,
      };
    },
    [reset],
  );

  const executeTool = useCallback(
    async (
      call: ChatToolCall,
      root: string,
      /**
       * `permissionLevel` is the consent dial this run started with (see
       * `tool_permissions.py`). It travels to the backend because the executor is
       * what enforces path confinement — a client that only *displayed* the level
       * would leave `full` unable to reach outside the folder.
       */
      options: {
        enabledMcpServers?: string[] | null;
        permissionLevel?: string;
        conversationId?: string;
        enabledTools?: string[] | null;
      } = {},
    ) => {
      // Client-side pre-flight. It is *not* the security boundary (the backend
      // resolves paths again), but it turns an obvious escape into an immediate
      // readable sentence instead of a round trip that ends in a 400.
      const args = parseToolArguments(call.function.arguments) ?? {};
      const name = call.function.name;
      // The filesystem tools need a root; web/memory/thinking tools do not touch
      // it and are dispatched with whatever root is set (the backend scopes them
      // by the conversation, not the folder). `CHAT_TOOLS_NEEDING_ROOT` is the
      // shared table — the approval flow's gate answers the same question.
      // `full` is the one level that does not need the folder: it is "anywhere the
      // account can reach", and the backend accepts a call without a root there.
      const level = options.permissionLevel ?? 'request';
      if (CHAT_TOOLS_NEEDING_ROOT.has(name) && !root.trim() && level !== 'full') {
        return { ok: false as const, content: 'no authorized folder is set for this conversation' };
      }
      try {
        const result = await chatApi.executeTool({
          name,
          arguments: args,
          root,
          permission_level: level,
          // Stage-A execute gate context: real conversation id, explicit tool
          // whitelist (`[]` means all tools disabled, never omitted) and MCP
          // server binding (`[]` likewise a real binding, not "unrestricted").
          ...(options.conversationId
            ? { conversation_id: options.conversationId }
            : {}),
          ...(Array.isArray(options.enabledTools)
            ? { enabled_tools: options.enabledTools }
            : {}),
          ...(Array.isArray(options.enabledMcpServers)
            ? { enabled_mcp_servers: options.enabledMcpServers }
            : {}),
        });
        const raw = result.result ?? result.error ?? '';
        // Structured results are JSON-serialised, not `String()`-ed: the latter
        // produced the literal "[object Object]" and handed the model nothing
        // usable. The backend caps the serialised text at `tool_output_max_chars`,
        // so this is also the bounded value that goes back into the transcript.
        return {
          ok: result.ok,
          content: typeof raw === 'string' ? raw : JSON.stringify(raw),
        };
      } catch (error) {
        return {
          ok: false as const,
          content: error instanceof Error ? error.message : 'tool execution failed',
        };
      }
    },
    [],
  );

  return { streaming, live, liveConversationId, elapsed, run, stop, reset, executeTool };
}

export { chatToolDeclarations };
