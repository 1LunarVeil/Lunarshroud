import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatMessage, ChatToolCall } from '@/lib/api/types';
import type { Preset } from '@/lib/api/types';
import type {
  AgentCacheStatus,
  AgentNotificationsResponse,
} from '@/lib/agent/client';
import { localizeBackendError, translate } from '@/lib/i18n';
import { useChatPresetHandoff } from '@/lib/stores/chatPreset';

/**
 * ChatPage → agentApi.start / followRun integration for P4 Phase 0A–0C.
 *
 * There is no React Testing Library in this repo, so the page is rendered with
 * `react-dom/client` + `act` and its heavy children are light stubs that capture
 * props. That still exercises the real ChatPage call sites: `loadConversation`'s
 * latest-plan fetch, `send` → `startProjectRun` → `agentApi.start`'s real request
 * body builder, the `followRun` subscription with its cursor, and the event
 * handlers that mutate the transcript.
 */

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface ThreadProps {
  messages: ChatMessage[];
  draft: string;
  onDraftChange: (value: string) => void;
  onSend: (attachments: never[]) => void | Promise<void>;
  modelReady?: boolean;
  boundModelLabel?: string | null;
  streaming?: boolean;
  instance?: unknown;
  runApprovalItems?: Array<{ approvalId: string; tool: string }>;
  live?: { content: string; reasoning: string; toolCalls: unknown[] };
}

interface SidebarProps {
  onSelect: (id: string) => void;
  unreadByConversation?: Record<string, { unread: number; pending: number }>;
}

interface FollowRunHandlers {
  onEvent: (event: Record<string, unknown>) => void;
  onEnd?: (status: string) => void;
  onTransportError?: (message: string) => void;
}

const PREV_CALL: ChatToolCall = {
  id: 'call_prev',
  type: 'function',
  function: { name: 'read_file', arguments: '{"path":"notes.txt"}' },
};
const LIVE_CALL: ChatToolCall = {
  id: 'call_live',
  type: 'function',
  function: { name: 'read_file', arguments: '{"path":"live.txt"}' },
};
const LIVE_ARTIFACT = {
  id: 'art_0123456789abcdef0123456789abcdef',
  run_id: 'run_1',
  conversation_id: 'conv_project',
  call_id: 'call_live',
  tool: 'run_command',
  sha256: 'c'.repeat(64),
  bytes: 5000,
  lines: 100,
  truncated: false,
  created_at: '2026-12-16T00:00:00Z',
};

const GIB = 1024 ** 3;
const EMPTY_CACHE: AgentCacheStatus = {
  root: 'D:/data/agent-cache',
  used_bytes: 0,
  quota_bytes: 3 * GIB,
  warn_bytes: 2.5 * GIB,
  warning: false,
  artifact_count: 0,
  remaining_bytes: 3 * GIB,
  max_artifact_bytes: 64 * 1024 * 1024,
};

const LATEST_PLAN = {
  run_id: 'run_prev',
  goal: 'Ship it',
  steps: ['Read', 'Write'],
  status: ['done', 'pending'],
  done: 1,
  total: 2,
  updated_at: 1700000000,
};

const mocks = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiDelete: vi.fn(),
  apiGetText: vi.fn(),
  ensureBackendSession: vi.fn(),
  followRun: vi.fn(),
  toast: { error: vi.fn(), info: vi.fn(), warning: vi.fn(), success: vi.fn() },
  chatsApi: {
    detail: vi.fn(),
    appendMessage: vi.fn(),
    update: vi.fn(),
    updateMessage: vi.fn(),
    create: vi.fn(),
    branch: vi.fn(),
    deleteMessage: vi.fn(),
  },
  systemApi: { getConfig: vi.fn(), updateConfig: vi.fn() },
  modelsApi: { scan: vi.fn() },
  pickPath: vi.fn(),
  capture: {
    thread: null as unknown,
    sidebar: null as unknown,
    pills: null as unknown,
    inspector: null as unknown,
  },
  uiState: {
    inspectorOpen: false,
    inspectorWidth: 320,
    locale: 'en-US',
    setInspectorOpen: vi.fn(),
    navigate: vi.fn(),
    setChatInConversation: vi.fn(),
  },
  handoffState: {
    chatInstance: null as unknown,
    newChat: false,
    takeChatInstance: vi.fn(),
    takeNewChat: vi.fn(),
  },
  instances: {
    data: [
      {
        id: 'inst_1',
        name: 'Test model',
        model_path: 'D:/models/test.gguf',
        status: 'running',
        serves_chat: true,
        port: 9931,
        host: '127.0.0.1',
        context_size: 8192,
        supports_vision: false,
        declared_tools: [],
        runtime_label: 'llama.cpp',
      },
    ],
  },
  streamStub: {
    streaming: false,
    live: { content: '', reasoning: '', toolCalls: [] as unknown[] },
    elapsed: 0,
    run: vi.fn(),
    stop: vi.fn(),
    executeTool: vi.fn(),
  },
}));

vi.mock('sonner', () => ({ toast: mocks.toast }));
vi.mock('@/lib/stores/ui', () => ({
  useUiStore: Object.assign(
    (selector: (state: typeof mocks.uiState) => unknown) => selector(mocks.uiState),
    { getState: () => mocks.uiState },
  ),
}));
vi.mock('@/lib/stores/handoff', () => ({
  useHandoffStore: (selector: (state: typeof mocks.handoffState) => unknown) =>
    selector(mocks.handoffState),
}));
vi.mock('@/lib/api', () => ({
  chatsApi: mocks.chatsApi,
  systemApi: mocks.systemApi,
  modelsApi: mocks.modelsApi,
}));
vi.mock('@/lib/api/client', () => ({
  apiGet: mocks.apiGet,
  apiPost: mocks.apiPost,
  apiDelete: mocks.apiDelete,
  apiGetText: mocks.apiGetText,
  ensureBackendSession: mocks.ensureBackendSession,
  pickPath: mocks.pickPath,
}));
vi.mock('@/lib/agent/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/agent/client')>();
  return { ...actual, followRun: mocks.followRun };
});
vi.mock('@/features/chat/ChatThread', () => ({
  ChatThread: (props: unknown) => {
    mocks.capture.thread = props;
    return null;
  },
}));
vi.mock('@/features/chat/ChatSidebarList', () => ({
  ChatSidebarList: (props: unknown) => {
    mocks.capture.sidebar = props;
    return null;
  },
}));
vi.mock('@/features/chat/ChatInspector', () => ({
  ChatInspector: (props: unknown) => {
    mocks.capture.inspector = props;
    return null;
  },
}));
vi.mock('@/components/chat/ComposerPills', () => ({
  ComposerPills: (props: unknown) => {
    mocks.capture.pills = props;
    return null;
  },
}));
vi.mock('@/features/chat/useChatStream', () => ({
  useChatStream: () => mocks.streamStub,
}));
vi.mock('@/features/chat/queries', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/chat/queries')>();
  return { ...actual, useChatInstances: () => mocks.instances };
});

import { ChatPage } from '@/features/chat/ChatPage';

function dbRow(partial: Partial<ChatMessage> & Pick<ChatMessage, 'role'>): ChatMessage {
  return {
    id: 'row',
    conversation_id: 'conv_project',
    content: '',
    reasoning: '',
    tool_call_id: null,
    stats: {},
    created_at: 0,
    attachments: [],
    ...partial,
  };
}

const DETAIL = {
  id: 'conv_project',
  title: 'Project chat',
  instance_id: 'inst_1',
  model: 'D:/models/test.gguf',
  model_key: 'test-key',
  params: {
    temperature: 0.5,
    memory: true,
    memory_scope: 'project:proj_1',
    skill_id: 'skill_fixed',
    thinking: 'off',
    enabled_mcp_servers: ['mcp_1'],
  },
  knowledge_base_id: 'kb_1',
  knowledge_base_ids: ['kb_1', 'kb_2'],
  pinned: false,
  tool_root: 'D:/work/project',
  project_id: 'proj_1',
  created_at: 1,
  updated_at: 2,
  message_count: 3,
  messages: [
    dbRow({ id: 1, role: 'user', content: 'read notes.txt' }),
    dbRow({ id: 2, role: 'assistant', content: '', stats: { tool_calls: [PREV_CALL] } }),
    dbRow({
      id: 3,
      role: 'tool',
      content: 'previous file body',
      tool_call_id: 'call_prev',
      stats: { ok: true },
    }),
  ],
};

let root: Root | null = null;
let container: HTMLDivElement | null = null;
let sidebarHost: HTMLDivElement | null = null;
let queryClient: QueryClient | null = null;
const initialInstances = mocks.instances.data;

async function flush(ms = 0): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

async function waitFor(check: () => void, timeoutMs = 2000): Promise<void> {
  const startedAt = Date.now();
  for (;;) {
    try {
      check();
      return;
    } catch (error) {
      if (Date.now() - startedAt > timeoutMs) throw error;
      await flush(10);
    }
  }
}

function threadProps(): ThreadProps {
  return mocks.capture.thread as ThreadProps;
}
function sidebarProps(): SidebarProps {
  return mocks.capture.sidebar as SidebarProps;
}

async function renderPage(): Promise<void> {
  sidebarHost = document.createElement('div');
  sidebarHost.id = 'sidebar-list-slot';
  document.body.appendChild(sidebarHost);
  container = document.createElement('div');
  document.body.appendChild(container);
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  root = createRoot(container);
  await act(async () => {
    root!.render(
      createElement(
        QueryClientProvider,
        { client: queryClient! },
        createElement(ChatPage),
      ),
    );
  });
}

async function openProjectConversation(): Promise<void> {
  await waitFor(() => expect(sidebarProps()).toBeTruthy());
  await act(async () => {
    sidebarProps().onSelect('conv_project');
  });
}

beforeEach(() => {
  mocks.apiGet.mockReset();
  mocks.apiPost.mockReset();
  mocks.apiDelete.mockReset();
  mocks.apiGetText.mockReset();
  mocks.followRun.mockReset();
  mocks.toast.error.mockReset();
  mocks.toast.info.mockReset();
  mocks.toast.warning.mockReset();
  mocks.toast.success.mockReset();
  Object.values(mocks.chatsApi).forEach((fn) => fn.mockReset());
  mocks.systemApi.getConfig.mockReset();
  mocks.systemApi.updateConfig.mockReset();
  mocks.modelsApi.scan.mockReset();
  mocks.modelsApi.scan.mockResolvedValue({ directory: '', models: [] });
  mocks.capture.thread = null;
  mocks.capture.sidebar = null;
  mocks.capture.pills = null;
  mocks.capture.inspector = null;
  mocks.uiState.inspectorOpen = false;
  mocks.streamStub.run.mockReset();
  mocks.streamStub.stop.mockReset();
  mocks.instances.data = initialInstances;
  useChatPresetHandoff.setState({ pendingPreset: null });

  mocks.systemApi.getConfig.mockResolvedValue({
    agent_tool_permission: 'request',
    web_search_enabled: false,
    onboarding_dismissed: true,
  });
  mocks.chatsApi.detail.mockResolvedValue(DETAIL);
});

afterEach(async () => {
  if (root) {
    await act(async () => {
      root!.unmount();
    });
    root = null;
  }
  container?.remove();
  container = null;
  sidebarHost?.remove();
  sidebarHost = null;
  queryClient?.clear();
  queryClient = null;
});

describe('ChatPage project runs (P4)', () => {
  it('loads the latest plan at the tail and sends chat-sourced options + live tool history to the next run', async () => {
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: LATEST_PLAN };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url !== '/api/agent/runs') throw new Error(`unexpected POST ${url}`);
      startBodies.push(body as Record<string, unknown>);
      return { run_id: `run_${startBodies.length}`, status: 'running' };
    });
    let userTurn = 0;
    mocks.chatsApi.appendMessage.mockImplementation(
      async (_conversationId: string, body: Record<string, unknown>) => {
        userTurn += 1;
        return dbRow({
          id: `user_new_${userTurn}`,
          role: 'user',
          content: String(body.content ?? ''),
        });
      },
    );

    await renderPage();
    await openProjectConversation();

    // Latest plan was fetched after the transcript and appended as the stable row.
    await waitFor(() => expect(threadProps().messages).toHaveLength(4));
    expect(mocks.apiGet).toHaveBeenCalledWith('/api/agent/conversations/conv_project/plan');
    const loaded = threadProps().messages;
    expect(loaded.slice(0, 3).map((message) => message.id)).toEqual([1, 2, 3]);
    expect(loaded[3]).toMatchObject({
      id: 'agent-plan-run_prev',
      role: 'tool',
      tool_call_id: null,
    });
    expect(JSON.parse(loaded[3]!.content)).toEqual({
      plan: true,
      goal: 'Ship it',
      steps: ['Read', 'Write'],
      status: ['done', 'pending'],
      done: 1,
      total: 2,
      runId: 'run_prev',
    });

    // First send: the persisted tool history goes back to the model, and the plan
    // row (UI-only) does not.
    await act(async () => {
      threadProps().onDraftChange('hello');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(startBodies).toHaveLength(1);
    const first = startBodies[0]!;
    expect(first).toMatchObject({
      conversation_id: 'conv_project',
      instance_id: 'inst_1',
      root: 'D:/work/project',
      knowledge_base_ids: ['kb_1', 'kb_2'],
      memory: true,
      memory_scope: 'project:proj_1',
      skill_id: 'skill_fixed',
      thinking: 'off',
    });
    expect(first).not.toHaveProperty('allowed_tools');
    expect(first.messages).toEqual([
      { role: 'user', content: 'read notes.txt' },
      { role: 'assistant', content: '', tool_calls: [PREV_CALL] },
      { role: 'tool', content: 'previous file body', tool_call_id: 'call_prev' },
      { role: 'user', content: 'hello' },
    ]);

    // The subscription started at cursor 0 for a brand-new run.
    expect(mocks.followRun).toHaveBeenCalledTimes(1);
    const [, runHandlers, runOptions] = mocks.followRun.mock.calls[0] as [
      string,
      FollowRunHandlers,
      { after?: number },
    ];
    expect(runOptions.after).toBe(0);

    // Live plan events upsert one stable row for this run: `plan_proposed` then
    // `plan_updated` must leave exactly one `agent-plan-run_1` row with progress.
    await act(async () => {
      runHandlers.onEvent({
        type: 'plan_proposed',
        seq: 1,
        at: 1,
        goal: 'Live goal',
        steps: ['One', 'Two'],
      });
    });
    await act(async () => {
      runHandlers.onEvent({
        type: 'plan_updated',
        seq: 2,
        at: 2,
        goal: 'Live goal',
        steps: ['One', 'Two'],
        status: ['done', 'pending'],
        done: 1,
        total: 2,
      });
    });
    const livePlanRows = threadProps().messages.filter(
      (message) => message.id === 'agent-plan-run_1',
    );
    expect(livePlanRows).toHaveLength(1);
    expect(JSON.parse(livePlanRows[0]!.content)).toEqual({
      plan: true,
      goal: 'Live goal',
      steps: ['One', 'Two'],
      status: ['done', 'pending'],
      done: 1,
      total: 2,
      runId: 'run_1',
    });

    // Live events: a tool-only assistant turn lands with stats.tool_calls and its
    // result is appended as the paired role:tool row (no reload required).
    await act(async () => {
      runHandlers.onEvent({
        type: 'assistant_message',
        seq: 3,
        at: 1,
        content: '',
        reasoning: '',
        tool_calls: [LIVE_CALL],
      });
    });
    const afterAssistant = threadProps().messages;
    expect(
      afterAssistant.some(
        (message) =>
          message.role === 'assistant' &&
          Array.isArray(message.stats.tool_calls) &&
          (message.stats.tool_calls as ChatToolCall[])[0]?.id === 'call_live',
      ),
    ).toBe(true);

    await act(async () => {
      runHandlers.onEvent({
        type: 'tool_result',
        seq: 5,
        at: 2,
        call_id: 'call_live',
        tool: 'read_file',
        ok: true,
        output: 'live file body',
        artifact: LIVE_ARTIFACT,
      });
    });
    const liveToolRow = threadProps().messages.find(
      (message) => message.role === 'tool' && message.tool_call_id === 'call_live',
    );
    expect(liveToolRow).toMatchObject({
      role: 'tool',
      tool_call_id: 'call_live',
      content: 'live file body',
      stats: { ok: true, artifact: LIVE_ARTIFACT },
    });

    // A gap frame shows a visible localized error but the approval after it is
    // still rendered (the stream handler was not aborted).
    await act(async () => {
      runHandlers.onEvent({
        type: 'gap',
        requested_after: 0,
        earliest_seq: 10,
        trimmed_before: 10,
        last_seq: 20,
      });
      runHandlers.onEvent({
        type: 'approval_requested',
        seq: 21,
        at: 3,
        approval_id: 'apr_live',
        tool: 'write_file',
        preview: { summary: 'Write live.txt', risk: 'write', arguments: { path: 'live.txt' } },
      });
    });
    expect(mocks.toast.error).toHaveBeenCalledWith(translate('chat.agentEventsGap'));
    // Stage A P0: server-run approvals live in runApprovalItems (panel), never as fake transcript rows.
    expect(threadProps().messages.some((message) => message.id === 'agent-approval-apr_live')).toBe(
      false,
    );
    expect(threadProps().runApprovalItems?.some((item) => item.approvalId === 'apr_live')).toBe(true);

    // Finish the run, then send a second turn: the previous live tool call and its
    // result are now model-facing history, exactly like a reloaded DB transcript.
    await act(async () => {
      runHandlers.onEnd?.('done');
    });
    await act(async () => {
      threadProps().onDraftChange('again');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(startBodies).toHaveLength(2);
    const second = startBodies[1]!;
    expect(second.messages).toEqual([
      { role: 'user', content: 'read notes.txt' },
      { role: 'assistant', content: '', tool_calls: [PREV_CALL] },
      { role: 'tool', content: 'previous file body', tool_call_id: 'call_prev' },
      { role: 'user', content: 'hello' },
      { role: 'assistant', content: '', tool_calls: [LIVE_CALL] },
      { role: 'tool', content: 'live file body', tool_call_id: 'call_live' },
      { role: 'user', content: 'again' },
    ]);
  });

  it('re-attaches to a running run from summary.last_seq instead of replaying from 0', async () => {
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) {
        return {
          runs: [
            {
              id: 'run_live',
              conversation_id: 'conv_project',
              status: 'running',
              error: null,
              turns: 1,
              tool_calls: 0,
              started_at: 1,
              last_seq: 17,
              earliest_seq: 9,
              trimmed_before: 9,
              partial_content: '已写一半',
              partial_reasoning: '已有思考',
              plan: null,
            },
          ],
        };
      }
      throw new Error(`unexpected GET ${url}`);
    });

    await renderPage();
    await openProjectConversation();

    await waitFor(() => expect(mocks.followRun).toHaveBeenCalledTimes(1));
    const [runId, , options] = mocks.followRun.mock.calls[0] as [
      string,
      FollowRunHandlers,
      { after?: number },
    ];
    expect(runId).toBe('run_live');
    expect(options.after).toBe(17);
    // The transcript came from the conversation read; no plan row was appended.
    expect(threadProps().messages.map((message) => message.id)).toEqual([1, 2, 3]);
    // Audit D9-4: the prefix streamed before the refresh is restored even though
    // the stream resumes after last_seq, and the next delta appends to it.
    expect(threadProps().live).toMatchObject({
      content: '已写一半',
      reasoning: '已有思考',
    });
    const [, handlers] = mocks.followRun.mock.calls[0] as [
      string,
      FollowRunHandlers,
      { after?: number },
    ];
    await act(async () => {
      handlers.onEvent({ type: 'assistant_delta', seq: 18, kind: 'content', text: '后一半' });
    });
    expect(threadProps().live?.content).toBe('已写一半后一半');
    expect(threadProps().live?.reasoning).toBe('已有思考');
  });

  it('pairs a denied project tool call with a failed role:tool row live', async () => {
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url !== '/api/agent/runs') throw new Error(`unexpected POST ${url}`);
      startBodies.push({});
      return { run_id: 'run_denied', status: 'running' };
    });
    mocks.chatsApi.appendMessage.mockImplementation(
      async (_conversationId: string, body: Record<string, unknown>) =>
        dbRow({ id: 'user_denied', role: 'user', content: String(body.content ?? '') }),
    );

    await renderPage();
    await openProjectConversation();
    await waitFor(() => expect(threadProps()).toBeTruthy());

    await act(async () => {
      threadProps().onDraftChange('write it');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(startBodies).toHaveLength(1);

    const [, runHandlers] = mocks.followRun.mock.calls[0] as [string, FollowRunHandlers];
    const deniedCall: ChatToolCall = {
      id: 'call_denied',
      type: 'function',
      function: { name: 'write_file', arguments: '{"path":"x.txt"}' },
    };
    await act(async () => {
      runHandlers.onEvent({
        type: 'assistant_message',
        content: '',
        reasoning: '',
        tool_calls: [deniedCall],
      });
      runHandlers.onEvent({
        type: 'tool_denied',
        call_id: 'call_denied',
        tool: 'write_file',
      });
    });

    const deniedRow = threadProps().messages.find(
      (message) => message.role === 'tool' && message.tool_call_id === 'call_denied',
    );
    expect(deniedRow).toMatchObject({
      role: 'tool',
      tool_call_id: 'call_denied',
      stats: { ok: false },
    });
    expect(deniedRow?.content.length ?? 0).toBeGreaterThan(0);
  });

  it('starts a project run from the bound model alone when no instance is running', async () => {
    mocks.instances.data = [];
    mocks.chatsApi.detail.mockResolvedValue({
      ...DETAIL,
      instance_id: null,
      model: 'D:/models/bound.gguf',
      model_key: 'bound-key',
    });
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url !== '/api/agent/runs') throw new Error(`unexpected POST ${url}`);
      startBodies.push(body as Record<string, unknown>);
      return { run_id: 'run_bound', status: 'running' };
    });
    mocks.chatsApi.appendMessage.mockImplementation(
      async (_conversationId: string, body: Record<string, unknown>) =>
        dbRow({ id: 'user_bound', role: 'user', content: String(body.content ?? '') }),
    );

    await renderPage();
    await openProjectConversation();
    await waitFor(() => expect(threadProps()).toBeTruthy());
    expect(threadProps().modelReady).toBe(true);
    expect(threadProps().boundModelLabel).toBe('D:/models/bound.gguf');
    expect(document.querySelector('[data-testid="agent-model-binding-note"]')).not.toBeNull();

    await act(async () => {
      threadProps().onDraftChange('use the bound model');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(startBodies).toHaveLength(1);
    expect(startBodies[0]).toMatchObject({
      model: 'D:/models/bound.gguf',
      model_key: 'bound-key',
    });
    expect(startBodies[0]).not.toHaveProperty('instance_id');
    expect(mocks.followRun).toHaveBeenCalledTimes(1);
  });

  it('never sends a mismatched instance_id; the bound model travels alone', async () => {
    mocks.chatsApi.detail.mockResolvedValue({
      ...DETAIL,
      instance_id: 'inst_1',
      model: 'D:/models/other.gguf',
      model_key: 'other-key',
    });
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url !== '/api/agent/runs') throw new Error(`unexpected POST ${url}`);
      startBodies.push(body as Record<string, unknown>);
      return { run_id: 'run_other', status: 'running' };
    });
    mocks.chatsApi.appendMessage.mockImplementation(
      async (_conversationId: string, body: Record<string, unknown>) =>
        dbRow({ id: 'user_other', role: 'user', content: String(body.content ?? '') }),
    );

    await renderPage();
    await openProjectConversation();
    await waitFor(() => expect(threadProps()).toBeTruthy());
    await act(async () => {
      threadProps().onDraftChange('use the bound model');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(startBodies).toHaveLength(1);
    expect(startBodies[0]).toMatchObject({
      model: 'D:/models/other.gguf',
      model_key: 'other-key',
    });
    expect(startBodies[0]).not.toHaveProperty('instance_id');
  });

  it('gives a readable error and sends nothing when neither an instance nor a bound model exists', async () => {
    mocks.instances.data = [];
    mocks.chatsApi.detail.mockResolvedValue({
      ...DETAIL,
      instance_id: null,
      model: null,
      model_key: null,
    });
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      throw new Error(`unexpected POST ${url}`);
    });

    await renderPage();
    await openProjectConversation();
    await waitFor(() => expect(threadProps()).toBeTruthy());
    expect(threadProps().modelReady).toBe(false);
    expect(document.querySelector('[data-testid="agent-model-binding-note"]')).toBeNull();
    await act(async () => {
      threadProps().onDraftChange('nobody can answer this');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(
      (mocks.apiPost.mock.calls as unknown[][]).some((call) => call[0] === '/api/agent/runs'),
    ).toBe(false);
    expect(mocks.chatsApi.appendMessage).not.toHaveBeenCalled();
    expect(mocks.toast.error).toHaveBeenCalledWith(translate('chat.agentNeedsModel'));
  });

  it('loads notifications on mount, exposes unread/pending counts, and marks an opened conversation read', async () => {
    const payload: AgentNotificationsResponse = {
      notifications: [
        {
          id: 11,
          run_id: 'run_11',
          conversation_id: 'conv_other',
          kind: 'done',
          error: null,
          created_at: 11,
          read_at: null,
        },
        {
          id: 12,
          run_id: 'run_12',
          conversation_id: 'conv_other',
          kind: 'failed',
          error: 'boom',
          created_at: 12,
          read_at: null,
        },
        {
          id: 13,
          run_id: 'run_13',
          conversation_id: 'conv_other',
          kind: 'done',
          error: null,
          created_at: 13,
          read_at: 100,
        },
        {
          id: 14,
          run_id: 'run_14',
          conversation_id: 'conv_project',
          kind: 'done',
          error: null,
          created_at: 14,
          read_at: null,
        },
      ],
      pending_approvals: [
        {
          kind: 'approval_pending',
          approval_id: 'apr_other',
          run_id: 'run_20',
          conversation_id: 'conv_other',
          tool: 'run_command',
          summary: 'run tests',
          created_at: 20,
        },
        {
          kind: 'approval_pending',
          approval_id: 'apr_project',
          run_id: 'run_21',
          conversation_id: 'conv_project',
          tool: 'write_file',
          summary: 'write notes',
          created_at: 21,
        },
      ],
      unread_count: 5,
      cursor: 21,
    };
    const readBodies: Array<Record<string, unknown>> = [];
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      // Fresh JSON object per response, like the real HTTP transport (in-place
      // mutation would keep the same reference and defeat React's memoization).
      if (url.startsWith('/api/agent/notifications')) return JSON.parse(JSON.stringify(payload));
      if (url === '/api/agent/cache/status') return EMPTY_CACHE;
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/notifications/read') {
        const input = body as Record<string, unknown>;
        readBodies.push(input);
        for (const notification of payload.notifications) {
          if (notification.conversation_id === input.conversation_id && notification.read_at === null) {
            notification.read_at = 999;
          }
        }
        return { marked: 1 };
      }
      throw new Error(`unexpected POST ${url}`);
    });

    await renderPage();
    await waitFor(() =>
      expect(sidebarProps().unreadByConversation).toEqual({
        conv_other: { unread: 2, pending: 1 },
        conv_project: { unread: 1, pending: 1 },
      }),
    );
    expect(
      (mocks.apiGet.mock.calls as unknown[][]).some(
        (call) => typeof call[0] === 'string' && call[0].startsWith('/api/agent/notifications?limit='),
      ),
    ).toBe(true);

    await openProjectConversation();
    await waitFor(() =>
      expect(readBodies).toContainEqual({ conversation_id: 'conv_project' }),
    );
    // The query refreshes after the read: the terminal unread clears, the live
    // pending approval remains on the conversation.
    await waitFor(() =>
      expect(sidebarProps().unreadByConversation).toEqual({
        conv_other: { unread: 2, pending: 1 },
        conv_project: { unread: 0, pending: 1 },
      }),
    );
    expect(mocks.toast.error).not.toHaveBeenCalled();
  });

  it('ignores notification/cache polling failures without toasting or breaking the chat', async () => {
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      if (url === '/api/agent/cache/status') throw new Error('HTTP 502');
      if (url.startsWith('/api/agent/notifications')) throw new Error('HTTP 502');
      throw new Error(`unexpected GET ${url}`);
    });
    const recoverable = vi.fn(async () => {
      throw new Error('HTTP 502');
    });
    mocks.apiPost.mockImplementation(recoverable);

    await renderPage();
    await openProjectConversation();
    await waitFor(() => expect(threadProps()).toBeTruthy());
    expect(threadProps().messages).toHaveLength(3);
    expect(mocks.toast.error).not.toHaveBeenCalled();
  });

  it('shows the persistent cache warning and clears it only after confirmation and a status refresh', async () => {
    let cleared = false;
    const warnStatus: AgentCacheStatus = {
      ...EMPTY_CACHE,
      used_bytes: Math.round(2.7 * GIB),
      warning: true,
      artifact_count: 3,
      remaining_bytes: Math.round(0.3 * GIB),
    };
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      if (url.startsWith('/api/agent/notifications')) {
        return { notifications: [], pending_approvals: [], unread_count: 0, cursor: 0 };
      }
      if (url === '/api/agent/cache/status') return cleared ? EMPTY_CACHE : warnStatus;
      throw new Error(`unexpected GET ${url}`);
    });
    const deleteCalls: string[] = [];
    mocks.apiDelete.mockImplementation(async (url: string) => {
      deleteCalls.push(url);
      cleared = true;
      return { deleted: 3, freed_bytes: Math.round(2.7 * GIB) };
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/notifications/read') return { marked: 0 };
      throw new Error(`unexpected POST ${url}`);
    });

    await renderPage();
    await waitFor(() =>
      expect(document.querySelector('[data-testid="agent-cache-warning"]')).not.toBeNull(),
    );
    await openProjectConversation();
    await waitFor(() => expect(threadProps()).toBeTruthy());
    // Still visible after opening a conversation: it is a persistent banner.
    expect(document.querySelector('[data-testid="agent-cache-warning"]')).not.toBeNull();
    expect(deleteCalls).toEqual([]);

    await act(async () => {
      (document.querySelector('[data-testid="agent-cache-clear"]') as HTMLButtonElement).click();
    });
    expect(deleteCalls).toEqual([]);
    await act(async () => {
      const confirm = document.querySelector(
        '[data-testid="agent-cache-clear-confirm"]',
      ) as HTMLButtonElement;
      confirm.click();
      confirm.click();
      await Promise.resolve();
    });
    await waitFor(() => expect(deleteCalls).toEqual(['/api/agent/cache']));
    await waitFor(() =>
      expect(document.querySelector('[data-testid="agent-cache-warning"]')).toBeNull(),
    );
    expect(mocks.toast.success).toHaveBeenCalledWith(
      translate('chat.agentCacheCleared', { count: 3, freed: '2.7' }),
    );
  });

  it('resumes the latest failed run through agentApi.resume and attaches through followRun', async () => {
    let resumed = false;
    const failedRun = {
      id: 'run_failed',
      conversation_id: 'conv_project',
      status: 'failed' as const,
      error: 'budget exhausted',
      turns: 3,
      tool_calls: 1,
      started_at: 20,
      last_seq: 0,
      earliest_seq: 1,
      trimmed_before: 0,
      restarted_from: null,
      model_binding: 'D:/models/test.gguf',
      model_key: 'test-key',
      last_message_id: 3,
      resumable: true,
      plan: null,
    };
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url === '/api/agent/cache/status') return EMPTY_CACHE;
      if (url.startsWith('/api/agent/notifications')) {
        return { notifications: [], pending_approvals: [], unread_count: 0, cursor: 0 };
      }
      if (url.startsWith('/api/agent/runs')) {
        if (url.includes('active_only=true')) return { runs: [] };
        return {
          runs: resumed
            ? [
                {
                  ...failedRun,
                  id: 'run_resumed',
                  status: 'running',
                  error: null,
                  started_at: 21,
                  restarted_from: 'run_failed',
                },
                failedRun,
              ]
            : [failedRun, { ...failedRun, id: 'run_old', status: 'done', started_at: 1 }],
        };
      }
      throw new Error(`unexpected GET ${url}`);
    });
    const resumeCalls: Array<[string, unknown]> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/notifications/read') return { marked: 0 };
      if (url === '/api/agent/runs/run_failed/resume') {
        resumeCalls.push([url, body]);
        resumed = true;
        return { run_id: 'run_resumed', status: 'running', restarted_from: 'run_failed' };
      }
      throw new Error(`unexpected POST ${url}`);
    });

    await renderPage();
    await openProjectConversation();
    await waitFor(() =>
      expect(document.querySelector('[data-testid="agent-resume-button"]')).not.toBeNull(),
    );
    const oldMessages = threadProps().messages.map((message) => message.id);

    await act(async () => {
      (document.querySelector('[data-testid="agent-resume-button"]') as HTMLButtonElement).click();
    });
    await waitFor(() => expect(resumeCalls).toEqual([['/api/agent/runs/run_failed/resume', {}]]));
    await waitFor(() =>
      expect(mocks.followRun).toHaveBeenCalledWith(
        'run_resumed',
        expect.any(Object),
        expect.objectContaining({ after: 0 }),
      ),
    );
    await waitFor(() =>
      expect(document.querySelector('[data-testid="agent-resume-banner"]')).toBeNull(),
    );
    // Old transcript rows are untouched; the resumed run streams into the same page.
    expect(threadProps().messages.map((message) => message.id)).toEqual(oldMessages);
    expect(threadProps().streaming).toBe(true);

    const handlers = mocks.followRun.mock.calls[0]?.[1] as FollowRunHandlers;
    await act(async () => {
      handlers.onEvent({ type: 'model_loading', seq: 1, model: 'D:/models/test.gguf' });
    });
    expect(document.querySelector('[data-testid="agent-model-loading"]')?.textContent).toBe(
      translate('chat.agentModelLoading'),
    );
    await act(async () => {
      handlers.onEvent({
        type: 'model_loaded',
        seq: 2,
        instance_id: 'inst_resident',
        model: 'D:/models/test.gguf',
      });
    });
    expect(document.querySelector('[data-testid="agent-model-loading"]')).toBeNull();
  });

  it('shows a localized error and does not fake a new run when resume is rejected', async () => {
    const failedRun = {
      id: 'run_failed',
      conversation_id: 'conv_project',
      status: 'failed' as const,
      error: 'budget exhausted',
      turns: 3,
      tool_calls: 1,
      started_at: 20,
      last_seq: 0,
      earliest_seq: 1,
      trimmed_before: 0,
      restarted_from: null,
      last_message_id: 3,
      resumable: true,
      plan: null,
    };
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url === '/api/agent/cache/status') return EMPTY_CACHE;
      if (url.startsWith('/api/agent/notifications')) {
        return { notifications: [], pending_approvals: [], unread_count: 0, cursor: 0 };
      }
      if (url.startsWith('/api/agent/runs')) {
        if (url.includes('active_only=true')) return { runs: [] };
        return { runs: [failedRun] };
      }
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/notifications/read') return { marked: 0 };
      if (url === '/api/agent/runs/run_failed/resume') {
        throw new Error('this run was already resumed by another run');
      }
      throw new Error(`unexpected POST ${url}`);
    });

    await renderPage();
    await openProjectConversation();
    await waitFor(() =>
      expect(document.querySelector('[data-testid="agent-resume-button"]')).not.toBeNull(),
    );
    await act(async () => {
      (document.querySelector('[data-testid="agent-resume-button"]') as HTMLButtonElement).click();
    });
    await waitFor(() =>
      expect(mocks.toast.error).toHaveBeenCalledWith(translate('err.runAlreadyResumed')),
    );
    expect(mocks.followRun).not.toHaveBeenCalled();
    expect(threadProps().streaming).toBe(false);
    expect(document.querySelector('[data-testid="agent-resume-button"]')).not.toBeNull();
  });
});

describe('ChatPage pill writes and new-chat creation (audit D4-1/D4-3/D4-6)', () => {
  const PRESET_PARAMS = {
    temperature: 0.15,
    top_p: 0.9,
    top_k: 40,
    min_p: 0.11,
    repeat_penalty: 1.1,
    max_tokens: 16384,
    thinking: 'on' as const,
    seed: 42,
    system: 'CODER_DEFAULT_SYSTEM',
  };
  const PRESET: Preset = {
    id: 'preset_coder',
    name: 'Coder',
    description: '',
    system: 'CODER_DEFAULT_SYSTEM',
    params: {
      temperature: 0.15,
      top_p: 0.9,
      top_k: 40,
      min_p: 0.11,
      repeat_penalty: 1.1,
      max_tokens: 16384,
      thinking: 'on',
      seed: 42,
    },
    created_at: 1,
    updated_at: 1,
  };

  const pills = () =>
    (
      threadProps() as unknown as {
        composerPills: {
          props: {
            params: Record<string, unknown>;
            onPatchParams: (changes: Record<string, unknown>) => Promise<void>;
          };
        };
      }
    ).composerPills.props;
  const inspector = () =>
    mocks.capture.inspector as {
      conversation: { params: Record<string, unknown> } | null;
    };

  it('keeps the injected default preset params when a pill is clicked before the first message', async () => {
    mocks.uiState.inspectorOpen = true;
    const created = {
      ...DETAIL,
      id: 'conv_new',
      title: '',
      params: { ...PRESET_PARAMS },
      messages: [],
      tool_root: null,
      project_id: null,
      knowledge_base_id: null,
      knowledge_base_ids: [],
    };
    let dbParams: Record<string, unknown> = { ...PRESET_PARAMS };
    mocks.chatsApi.create.mockImplementation(async () => ({ ...created, params: { ...dbParams } }));
    mocks.chatsApi.update.mockImplementation(
      async (_id: string, body: { params: Record<string, unknown> }) => {
        dbParams = { ...(body.params ?? {}) };
        return { ...created, params: { ...dbParams } };
      },
    );
    mocks.chatsApi.detail.mockImplementation(async (id: string) =>
      id === 'conv_new' ? { ...created, params: { ...dbParams } } : DETAIL,
    );
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs') {
        startBodies.push(body as Record<string, unknown>);
        return {
          run_id: 'run_1',
          status: 'running',
          user_message_id: 1,
          user_message: dbRow({ id: 1, role: 'user', content: 'hello' }),
        };
      }
      return {};
    });

    await renderPage();
    await waitFor(() => expect(threadProps()).toBeTruthy());
    await act(async () => {
      await pills().onPatchParams({ web_search: true });
    });

    // The conversation was created WITHOUT explicit params (the backend injects
    // the default preset); the pill PATCH must merge onto those injected params.
    expect(mocks.chatsApi.create).toHaveBeenCalledTimes(1);
    expect(mocks.chatsApi.create.mock.calls[0]![0]).not.toHaveProperty('params');
    expect(mocks.chatsApi.update).toHaveBeenCalledTimes(1);
    const [patchId, patchBody] = mocks.chatsApi.update.mock.calls[0] as [
      string,
      { params: Record<string, unknown> },
    ];
    expect(patchId).toBe('conv_new');
    expect(patchBody.params).toMatchObject({ ...PRESET_PARAMS, web_search: true });
    // DB, UI pills and the inspector all agree.
    expect(dbParams).toMatchObject({ ...PRESET_PARAMS, web_search: true });
    // `settings.params` carries generation/capability keys; system and thinking
    // are their own fields on the resolved settings (and the PATCH body).
    expect(pills().params).toMatchObject({
      temperature: 0.15,
      top_p: 0.9,
      top_k: 40,
      min_p: 0.11,
      repeat_penalty: 1.1,
      max_tokens: 16384,
      seed: 42,
      web_search: true,
    });
    await waitFor(() => expect(mocks.capture.inspector).toBeTruthy());
    expect(inspector().conversation?.params).toMatchObject({
      ...PRESET_PARAMS,
      web_search: true,
    });

    // The first message uses the same latest params/system prompt.
    await act(async () => {
      threadProps().onDraftChange('hello');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(startBodies).toHaveLength(1);
    expect(startBodies[0]).toMatchObject({ system_prompt: 'CODER_DEFAULT_SYSTEM' });
    expect(startBodies[0]!).toMatchObject({ thinking: 'on' });
    expect(startBodies[0]!.params).toMatchObject({
      temperature: 0.15,
      max_tokens: 16384,
      seed: 42,
      min_p: 0.11,
      web_search: true,
    });
  });

  it('shares one in-flight create between a preset new-chat request and a pill click', async () => {
    useChatPresetHandoff.getState().requestPreset(PRESET);
    let resolveCreate: (() => void) | null = null;
    mocks.chatsApi.create.mockImplementation(
      (body: Record<string, unknown>) =>
        new Promise((resolve) => {
          resolveCreate = () =>
            resolve({
              ...DETAIL,
              id: 'conv_preset',
              title: '',
              params: body.params,
              messages: [],
              tool_root: null,
              project_id: null,
            });
        }),
    );
    mocks.chatsApi.update.mockResolvedValue({});
    mocks.apiPost.mockResolvedValue({});
    await renderPage();
    await waitFor(() => expect(threadProps()).toBeTruthy());
    await waitFor(() => expect(sidebarProps()).toBeTruthy());

    let createPromise: Promise<unknown> = Promise.resolve();
    await act(async () => {
      createPromise = (
        sidebarProps() as unknown as { onNew: () => Promise<unknown> }
      ).onNew();
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    let pillPromise: Promise<void> = Promise.resolve();
    await act(async () => {
      pillPromise = pills().onPatchParams({ web_search: true });
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
    expect(mocks.chatsApi.create).toHaveBeenCalledTimes(1);
    await act(async () => {
      resolveCreate?.();
      await createPromise;
      await pillPromise;
      await new Promise((resolve) => setTimeout(resolve, 10));
    });

    expect(mocks.chatsApi.create).toHaveBeenCalledTimes(1);
    const createBody = mocks.chatsApi.create.mock.calls[0]![0] as Record<string, unknown>;
    expect(createBody.params).toMatchObject({
      system: 'CODER_DEFAULT_SYSTEM',
      temperature: 0.15,
      max_tokens: 16384,
      seed: 42,
    });
    expect(mocks.chatsApi.update).toHaveBeenCalledTimes(1);
    const [patchId, patchBody] = mocks.chatsApi.update.mock.calls[0] as [
      string,
      { params: Record<string, unknown> },
    ];
    expect(patchId).toBe('conv_preset');
    expect(patchBody.params).toMatchObject({
      system: 'CODER_DEFAULT_SYSTEM',
      temperature: 0.15,
      max_tokens: 16384,
      seed: 42,
      web_search: true,
    });
  });

  it('does not re-queue a failed preset handoff for the next unrelated create', async () => {
    useChatPresetHandoff.getState().requestPreset(PRESET);
    mocks.chatsApi.create
      .mockRejectedValueOnce(new Error('create failed'))
      .mockImplementationOnce(async () => ({
        ...DETAIL,
        id: 'conv_after',
        params: {},
        messages: [],
        tool_root: null,
        project_id: null,
      }));
    mocks.chatsApi.update.mockResolvedValue({});
    mocks.apiPost.mockResolvedValue({});
    await renderPage();
    await waitFor(() => expect(threadProps()).toBeTruthy());

    await act(async () => {
      await pills().onPatchParams({ web_search: true });
    });
    expect(mocks.chatsApi.create).toHaveBeenCalledTimes(1);
    expect(mocks.toast.error).toHaveBeenCalled();
    // The failed handoff is gone, not parked for the next action.
    expect(useChatPresetHandoff.getState().pendingPreset).toBeNull();

    await act(async () => {
      await pills().onPatchParams({ web_search: true });
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(mocks.chatsApi.create).toHaveBeenCalledTimes(2);
    const secondBody = mocks.chatsApi.create.mock.calls[1]![0] as Record<string, unknown>;
    expect(secondBody).not.toHaveProperty('params');
  });
});

describe('ChatPage failed-run recovery and chat-capable instance filter', () => {
  const failedRun = {
    id: 'run_first_turn_failed',
    conversation_id: 'conv_project',
    status: 'failed' as const,
    error: 'model returned 400',
    turns: 0,
    tool_calls: 0,
    started_at: 20,
    last_seq: 0,
    earliest_seq: 1,
    trimmed_before: 0,
    restarted_from: null,
    last_message_id: null as number | null,
    resumable: false,
    plan: null,
  };

  it('offers Retry (not Resume) for a failed run without a durable transcript and starts a new run', async () => {
    const retryDetail = {
      ...DETAIL,
      messages: [
        dbRow({ id: 1, role: 'user', content: 'first question' }),
        dbRow({ id: 2, role: 'assistant', content: 'partial answer' }),
        dbRow({ id: 3, role: 'user', content: 'retry me' }),
      ],
    };
    mocks.chatsApi.detail.mockResolvedValue(retryDetail);
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url === '/api/agent/cache/status') return EMPTY_CACHE;
      if (url.startsWith('/api/agent/notifications')) {
        return { notifications: [], pending_approvals: [], unread_count: 0, cursor: 0 };
      }
      if (url.startsWith('/api/agent/runs')) {
        if (url.includes('active_only=true')) return { runs: [] };
        return { runs: [failedRun] };
      }
      throw new Error(`unexpected GET ${url}`);
    });
    const startBodies: Array<Record<string, unknown>> = [];
    const postUrls: string[] = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      postUrls.push(url);
      if (url === '/api/agent/runs') {
        startBodies.push(body as Record<string, unknown>);
        return { run_id: 'run_retry', status: 'running' };
      }
      return {};
    });

    await renderPage();
    await openProjectConversation();
    await waitFor(() =>
      expect(document.querySelector('[data-testid="agent-retry-button"]')).not.toBeNull(),
    );
    // The old Resume button would have called /resume and answered 409.
    expect(document.querySelector('[data-testid="agent-resume-button"]')).toBeNull();
    expect(document.querySelector('[data-testid="agent-resume-banner"]')).toBeNull();

    await act(async () => {
      (document.querySelector('[data-testid="agent-retry-button"]') as HTMLButtonElement).click();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    await waitFor(() => expect(startBodies).toHaveLength(1));
    expect(postUrls.some((url) => url.includes('/resume'))).toBe(false);
    const body = startBodies[0]!;
    // A fresh run on the existing transcript; the backend adopts the trailing
    // persisted user message, so no new `user_message` is sent.
    expect(body).not.toHaveProperty('user_message');
    expect(body.messages).toEqual([
      { role: 'user', content: 'first question' },
      { role: 'assistant', content: 'partial answer' },
      { role: 'user', content: 'retry me' },
    ]);
    expect(threadProps().streaming).toBe(true);
  });

  it('still offers Resume for a failed run with a durable transcript', async () => {
    const resumableRun = {
      ...failedRun,
      last_message_id: 3,
      resumable: true,
    };
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url === '/api/agent/cache/status') return EMPTY_CACHE;
      if (url.startsWith('/api/agent/notifications')) {
        return { notifications: [], pending_approvals: [], unread_count: 0, cursor: 0 };
      }
      if (url.startsWith('/api/agent/runs')) {
        if (url.includes('active_only=true')) return { runs: [] };
        return { runs: [resumableRun] };
      }
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockResolvedValue({});
    await renderPage();
    await openProjectConversation();
    await waitFor(() =>
      expect(document.querySelector('[data-testid="agent-resume-button"]')).not.toBeNull(),
    );
    expect(document.querySelector('[data-testid="agent-retry-button"]')).toBeNull();
  });

  it('omits non-chat (embedding/rerank) instances from the running model choices', async () => {
    const embedding = {
      ...mocks.instances.data[0]!,
      id: 'inst_embed',
      name: 'Embedding worker',
      model_path: 'D:/models/embed.gguf',
      serves_chat: false,
    };
    mocks.instances.data = [embedding, ...initialInstances];
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      if (url === '/api/agent/cache/status') return EMPTY_CACHE;
      if (url.startsWith('/api/agent/notifications')) {
        return { notifications: [], pending_approvals: [], unread_count: 0, cursor: 0 };
      }
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockResolvedValue({});
    await renderPage();
    await openProjectConversation();
    await waitFor(() =>
      expect(document.querySelector('[data-testid="conversation-model-select"]')).not.toBeNull(),
    );
    const select = document.querySelector<HTMLSelectElement>(
      '[data-testid="conversation-model-select"]',
    )!;
    const optionValues = Array.from(select.options).map((option) => option.value);
    expect(optionValues).toContain('instance:inst_1');
    expect(optionValues).not.toContain('instance:inst_embed');
  });

  it('re-subscribes from the last cursor after a transport error while the run is still running', async () => {
    const handlers: FollowRunHandlers[] = [];
    mocks.followRun.mockImplementation((_id: string, h: FollowRunHandlers) => {
      handlers.push(h);
      return () => {};
    });
    const snapshot = {
      id: 'run_live',
      conversation_id: 'conv_project',
      status: 'running',
      error: null,
      turns: 1,
      tool_calls: 0,
      started_at: 1,
      last_seq: 5,
      resumable: false,
      pending_approvals: [
        {
          approval_id: 'apr_snap',
          run_id: 'run_live',
          tool: 'write_file',
          summary: 'Write a.txt',
          arguments: { path: 'a.txt' },
          risk: 'write',
        },
      ],
    };
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs/run_live') return snapshot;
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url === '/api/agent/cache/status') return EMPTY_CACHE;
      if (url.startsWith('/api/agent/notifications')) {
        return { notifications: [], pending_approvals: [], unread_count: 0, cursor: 0 };
      }
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs') return { run_id: 'run_live', status: 'running' };
      return {};
    });

    await renderPage();
    await openProjectConversation();
    await act(async () => {
      threadProps().onDraftChange('hello');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(handlers).toHaveLength(1));
    await act(async () => {
      handlers[0]!.onEvent({ type: 'assistant_delta', kind: 'content', text: 'hi', seq: 5 });
    });
    await act(async () => {
      handlers[0]!.onTransportError?.('event stream failed: HTTP 500');
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    // The run is still running: its pending approval is hydrated and the page
    // keeps the run alive ("reconnecting" notice) instead of leaving a dead
    // subscription in the map.
    await waitFor(() =>
      expect(threadProps().runApprovalItems?.some((item) => item.approvalId === 'apr_snap')).toBe(
        true,
      ),
    );
    await waitFor(() => {
      expect(mocks.followRun).toHaveBeenCalledTimes(2);
      const options = mocks.followRun.mock.calls[1]?.[2] as { after?: number };
      expect(options.after).toBe(5);
    }, 4000);
    // Events on the fresh subscription reach the page (approval cards work again).
    await act(async () => {
      handlers[1]!.onEvent({
        type: 'approval_requested',
        seq: 6,
        approval_id: 'apr_live_again',
        tool: 'read_file',
        preview: { summary: 'Read b.txt', risk: 'normal', arguments: { path: 'b.txt' } },
      });
    });
    await waitFor(() =>
      expect(
        threadProps().runApprovalItems?.some((item) => item.approvalId === 'apr_live_again'),
      ).toBe(true),
    );
    expect(threadProps().streaming).toBe(true);
  });
});

describe('ChatPage per-conversation model switch', () => {
  const MIMO = {
    id: 'inst_2',
    name: 'MiMo',
    model_path: 'D:/models/mimo.gguf',
    model_key: 'mimo-key',
    status: 'running',
    serves_chat: true,
    port: 9932,
    host: '127.0.0.1',
    context_size: 8192,
    supports_vision: false,
    declared_tools: [],
    runtime_label: 'llama.cpp',
  };
  const OTHER_MODEL = {
    filename: 'other.gguf',
    path: 'D:/models/other.gguf',
    size_bytes: 1,
    size_human: '1 B',
    quant: 'Q4_K_M',
    modified: null,
    capabilities: {},
    manifest: { found: true, model_key: 'other-key' },
  };
  const TEST_MODEL = {
    filename: 'test.gguf',
    path: 'D:/models/test.gguf',
    size_bytes: 1,
    size_human: '1 B',
    quant: 'Q4_K_M',
    modified: null,
    capabilities: {},
    manifest: { found: true, model_key: 'test-key' },
  };

  function barSelect(): HTMLSelectElement | null {
    return document.querySelector('[data-testid="conversation-model-select"]');
  }

  function chooseBarValue(value: string) {
    const node = barSelect();
    if (!node) throw new Error('model switcher is not rendered');
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set;
      setter?.call(node, value);
      node.dispatchEvent(new Event('change', { bubbles: true }));
    });
  }

  function wirePlanAndRuns() {
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
  }

  function wireStartRun(runId: string): Array<Record<string, unknown>> {
    const bodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url !== '/api/agent/runs') throw new Error(`unexpected POST ${url}`);
      bodies.push(body as Record<string, unknown>);
      return { run_id: runId, status: 'running' };
    });
    mocks.chatsApi.appendMessage.mockImplementation(
      async (_conversationId: string, body: Record<string, unknown>) =>
        dbRow({ id: 'user_switch', role: 'user', content: String(body.content ?? '') }),
    );
    return bodies;
  }

  async function openAndWaitForSwitcher(bound: unknown = DETAIL) {
    let current = bound;
    mocks.chatsApi.detail.mockImplementation(async () => current);
    await renderPage();
    await openProjectConversation();
    await waitFor(() => expect(barSelect()).not.toBeNull());
    return {
      setBound(next: unknown) {
        current = next;
      },
    };
  }

  it('binds another running instance, persists it, and the next run names that instance', async () => {
    mocks.instances.data = [...initialInstances, MIMO];
    const switched = {
      ...DETAIL,
      instance_id: 'inst_2',
      model: 'D:/models/mimo.gguf',
      model_key: 'mimo-key',
    };
    let resolveUpdate: ((value: unknown) => void) | null = null;
    const updateGate = new Promise((resolve) => {
      resolveUpdate = resolve;
    });
    mocks.chatsApi.update.mockImplementation(async () => {
      await updateGate;
      return switched;
    });
    const bodies = wireStartRun('run_mimo');
    wirePlanAndRuns();
    const { setBound } = await openAndWaitForSwitcher(DETAIL);

    // The bound instance is selected and its source is named.
    expect(barSelect()!.value).toBe('instance:inst_1');
    expect(
      document.querySelector('[data-testid="conversation-model-source"]')?.textContent,
    ).toMatch(/Test model|运行实例|Running instance/);

    chooseBarValue('instance:inst_2');
    await flush();
    expect(mocks.chatsApi.update).toHaveBeenCalledWith('conv_project', {
      instance_id: 'inst_2',
      model: 'D:/models/mimo.gguf',
      model_key: 'mimo-key',
    });
    // The page stays on the old binding until the PATCH succeeds.
    expect(barSelect()!.value).toBe('instance:inst_1');

    setBound(switched);
    await act(async () => {
      resolveUpdate?.(switched);
      await flush(5);
    });
    await waitFor(() => expect(barSelect()!.value).toBe('instance:inst_2'));
    expect(
      document.querySelector('[data-testid="conversation-model-source"]')?.textContent,
    ).toMatch(/MiMo|运行实例|Running instance/);
    expect(mocks.toast.success).toHaveBeenCalled();

    await act(async () => {
      threadProps().onDraftChange('use mimo');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(bodies).toHaveLength(1);
    expect(bodies[0]).toMatchObject({
      instance_id: 'inst_2',
      model: 'D:/models/mimo.gguf',
      model_key: 'mimo-key',
    });
  });

  it('binds a non-running library model, clears instance_id, and sends only the binding (residency)', async () => {
    mocks.modelsApi.scan.mockResolvedValue({ directory: 'D:/models', models: [TEST_MODEL, OTHER_MODEL] });
    const switched = {
      ...DETAIL,
      instance_id: null,
      model: 'D:/models/other.gguf',
      model_key: 'other-key',
    };
    mocks.chatsApi.update.mockResolvedValue(switched);
    const bodies = wireStartRun('run_other');
    wirePlanAndRuns();
    const { setBound } = await openAndWaitForSwitcher(DETAIL);
    await waitFor(() =>
      expect(
        Array.from(barSelect()?.querySelectorAll('option') ?? []).some(
          (option) => option.value === 'model:D:/models/other.gguf',
        ),
      ).toBe(true),
    );

    chooseBarValue('model:D:/models/other.gguf');
    setBound(switched);
    await flush();
    expect(mocks.chatsApi.update).toHaveBeenCalledWith('conv_project', {
      instance_id: null,
      model: 'D:/models/other.gguf',
      model_key: 'other-key',
    });
    await waitFor(() => expect(barSelect()!.value).toBe('model:D:/models/other.gguf'));
    expect(
      document.querySelector('[data-testid="conversation-model-source"]')?.textContent,
    ).toMatch(/on demand|按需加载/i);
    // The old running instance is not named, so the backend loads the new model
    // through residency (or returns its readable on-demand error).
    expect(document.querySelector('[data-testid="agent-model-binding-note"]')).not.toBeNull();

    await act(async () => {
      threadProps().onDraftChange('use other');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(bodies).toHaveLength(1);
    expect(bodies[0]).toMatchObject({
      conversation_id: 'conv_project',
      model: 'D:/models/other.gguf',
      model_key: 'other-key',
    });
    expect(bodies[0]).not.toHaveProperty('instance_id');
  });

  it('shows a readable hint when on-demand loading is off', async () => {
    mocks.systemApi.getConfig.mockResolvedValue({
      agent_tool_permission: 'request',
      web_search_enabled: false,
      onboarding_dismissed: true,
      resident_max: 0,
    });
    wirePlanAndRuns();
    await openAndWaitForSwitcher(DETAIL);
    await waitFor(() =>
      expect(document.querySelector('[data-testid="conversation-model-residency-off"]')).not.toBeNull(),
    );
  });

  it('keeps the old binding and reports the real error when the PATCH fails', async () => {
    mocks.instances.data = [...initialInstances, MIMO];
    mocks.chatsApi.update.mockRejectedValue(new Error('conversation not found'));
    wirePlanAndRuns();
    await openAndWaitForSwitcher(DETAIL);
    chooseBarValue('instance:inst_2');
    await waitFor(() =>
      expect(mocks.toast.error).toHaveBeenCalledWith(
        localizeBackendError('conversation not found'),
      ),
    );
    expect(barSelect()!.value).toBe('instance:inst_1');
    expect(mocks.toast.success).not.toHaveBeenCalled();
  });

  it('disables switching while a run is active and ignores manual change events', async () => {
    mocks.instances.data = [...initialInstances, MIMO];
    wireStartRun('run_busy');
    wirePlanAndRuns();
    await openAndWaitForSwitcher(DETAIL);
    await act(async () => {
      threadProps().onDraftChange('busy');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(barSelect()!.disabled).toBe(true));
    expect(
      document.querySelector('[data-testid="conversation-model-switch-blocked"]'),
    ).not.toBeNull();
    chooseBarValue('instance:inst_2');
    await flush();
    expect(mocks.chatsApi.update).not.toHaveBeenCalled();
  });

  it('waits for an in-flight binding PATCH before sending the next message', async () => {
    mocks.instances.data = [...initialInstances, MIMO];
    const switched = {
      ...DETAIL,
      instance_id: 'inst_2',
      model: 'D:/models/mimo.gguf',
      model_key: 'mimo-key',
    };
    let releaseUpdate: (() => void) | null = null;
    const updateGate = new Promise<void>((resolve) => {
      releaseUpdate = resolve;
    });
    let current = DETAIL;
    mocks.chatsApi.update.mockImplementation(async () => {
      await updateGate;
      current = switched;
      return switched;
    });
    const bodies = wireStartRun('run_race');
    mocks.chatsApi.detail.mockImplementation(async () => current);
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/conversations/conv_project/plan') return { plan: null };
      if (url.startsWith('/api/agent/runs')) return { runs: [] };
      throw new Error(`unexpected GET ${url}`);
    });
    await renderPage();
    await openProjectConversation();
    await waitFor(() => expect(barSelect()).not.toBeNull());
    await act(async () => {
      threadProps().onDraftChange('switched then sent');
    });
    chooseBarValue('instance:inst_2');
    let sending: Promise<void> = Promise.resolve();
    await act(async () => {
      sending = Promise.resolve(threadProps().onSend([]));
      await flush(20);
    });
    // While the PATCH is pending the message is neither persisted nor sent.
    expect(mocks.chatsApi.appendMessage).not.toHaveBeenCalled();
    expect(bodies).toHaveLength(0);
    await act(async () => {
      releaseUpdate?.();
      await sending;
      await flush(5);
    });
    expect(bodies).toHaveLength(1);
    expect(bodies[0]).toMatchObject({
      instance_id: 'inst_2',
      model: 'D:/models/mimo.gguf',
      model_key: 'mimo-key',
    });
  });
});
