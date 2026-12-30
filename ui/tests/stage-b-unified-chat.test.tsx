import { readFileSync } from 'node:fs';
import path from 'node:path';
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatMessage, ChatToolCall } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import type { RunApprovalItem } from '@/features/chat/projectRun';
import { RunApprovalPanel } from '@/components/chat/RunApprovalPanel';
import {
  ComposerPills,
  FILE_CORE_PRESET_TOOLS,
  activeToolPreset,
} from '@/components/chat/ComposerPills';
import { builtinCheckedState } from '@/features/chat/toolSelection';
import { useChatPresetHandoff } from '@/lib/stores/chatPreset';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
Element.prototype.scrollIntoView = vi.fn();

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
  chatApi: {
    previewTool: vi.fn(),
    executeTool: vi.fn(),
  },
  systemApi: { getConfig: vi.fn(), updateConfig: vi.fn() },
  toolsApi: { catalog: vi.fn() },
  pickPath: vi.fn(),
  capture: {
    thread: null as Record<string, unknown> | null,
    sidebar: null as { onSelect: (id: string) => void } | null,
  },
  uiState: {
    inspectorOpen: false,
    inspectorWidth: 320,
    locale: 'zh-CN',
    setInspectorOpen: vi.fn(),
    navigate: vi.fn(),
    openSettings: vi.fn(),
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
        name: 'Running model',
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
    ] as Array<Record<string, unknown>>,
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
vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    chatsApi: mocks.chatsApi,
    chatApi: { ...actual.chatApi, ...mocks.chatApi },
    systemApi: mocks.systemApi,
    toolsApi: mocks.toolsApi,
  };
});
vi.mock('@/features/chat/KnowledgeMultiSelect', () => ({ KnowledgeMultiSelect: () => null }));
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
  ChatThread: (props: Record<string, unknown>) => {
    mocks.capture.thread = props;
    return null;
  },
}));
vi.mock('@/features/chat/ChatSidebarList', () => ({
  ChatSidebarList: (props: Record<string, unknown>) => {
    mocks.capture.sidebar = props as { onSelect: (id: string) => void };
    return null;
  },
}));
vi.mock('@/features/chat/ChatInspector', () => ({ ChatInspector: () => null }));
vi.mock('@/features/chat/queries', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/chat/queries')>();
  return { ...actual, useChatInstances: () => mocks.instances };
});

import { ChatPage } from '@/features/chat/ChatPage';

interface FollowHandlers {
  onEvent: (event: Record<string, unknown>) => void;
  onEnd?: (status: string) => void;
  onTransportError?: (message: string) => void;
}

function toolCall(id: string, name: string, args: Record<string, unknown> = {}): ChatToolCall {
  return { id, type: 'function', function: { name, arguments: JSON.stringify(args) } };
}

function dbRow(partial: Partial<ChatMessage> & Pick<ChatMessage, 'role'>): ChatMessage {
  return {
    id: `row_${Math.random().toString(36).slice(2, 9)}`,
    conversation_id: 'conv_plain',
    content: '',
    reasoning: '',
    tool_call_id: null,
    stats: {},
    created_at: 1,
    attachments: [],
    ...partial,
  };
}

function makeDetail(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    title: id,
    instance_id: 'inst_1',
    model: 'D:/models/test.gguf',
    model_key: 'test-key',
    params: {
      temperature: 0.5,
      enabled_tools: [],
      web_search: true,
      enabled_mcp_servers: ['mcp_9'],
      memory: true,
      memory_scope: 'project:proj_x',
      skill_id: 'skill_b3',
      thinking: 'off',
    },
    knowledge_base_id: 'kb_1',
    knowledge_base_ids: ['kb_1', 'kb_2'],
    pinned: false,
    tool_root: null,
    project_id: null,
    created_at: 1,
    updated_at: 2,
    message_count: 0,
    messages: [],
    ...overrides,
  };
}

interface CapturedThread {
  messages: ChatMessage[];
  live: { content: string; reasoning: string };
  streaming: boolean;
  instance: unknown;
  modelReady?: boolean;
  serverRunManaged: boolean;
  inlineError: string | null;
  inlineErrorActionLabel?: string;
  runApprovalItems: RunApprovalItem[];
  onSend: (attachments: never[]) => Promise<void>;
  onStop: () => void;
  onDraftChange: (text: string) => void;
  onRunApprovalDecide: (
    decisions: Array<{ approval_id: string; decision: 'allow_once' | 'allow_session' | 'deny' }>,
  ) => void;
  onRegenerateMessage: () => Promise<void>;
  onEditMessage: (message: ChatMessage, content: string) => Promise<void>;
}

let pageRoot: Root | null = null;
let pageContainer: HTMLDivElement | null = null;
let sidebarHost: HTMLDivElement | null = null;
let queryClient: QueryClient | null = null;
let rowSeq = 100;

async function flush(ms = 0): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

async function waitFor(check: () => void, timeoutMs = 2000): Promise<void> {
  const start = Date.now();
  for (;;) {
    try {
      check();
      return;
    } catch (error) {
      if (Date.now() - start > timeoutMs) throw error;
      await flush(15);
    }
  }
}

function threadProps(): CapturedThread {
  return mocks.capture.thread as unknown as CapturedThread;
}

async function renderPage(): Promise<void> {
  sidebarHost = document.createElement('div');
  sidebarHost.id = 'sidebar-list-slot';
  document.body.appendChild(sidebarHost);
  pageContainer = document.createElement('div');
  document.body.appendChild(pageContainer);
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  pageRoot = createRoot(pageContainer);
  await act(async () => {
    pageRoot!.render(
      createElement(QueryClientProvider, { client: queryClient!, ...{ children: createElement(ChatPage) } } as never),
    );
  });
}

async function openConv(id: string): Promise<void> {
  await waitFor(() => expect(mocks.capture.sidebar).toBeTruthy());
  await act(async () => {
    mocks.capture.sidebar!.onSelect(id);
  });
}

async function cleanupPage(): Promise<void> {
  if (pageRoot) {
    const r = pageRoot;
    pageRoot = null;
    // Await `act` as its own statement: React's act returns a thenable, and
    // chaining `.then(cleanup)` off it can let the hook finish before the
    // cleanup callback runs, which removes the *next* test's container.
    await act(async () => r.unmount());
    pageContainer?.remove();
    pageContainer = null;
    sidebarHost?.remove();
    sidebarHost = null;
    queryClient?.clear();
    queryClient = null;
  }
}

describe('Stage B source contract: unified server-run engine and no local tool loop', () => {
  const pageSource = readFileSync(
    path.resolve(__dirname, '..', 'src', 'features', 'chat', 'ChatPage.tsx'),
    'utf-8',
  );
  const projectRunSource = readFileSync(
    path.resolve(__dirname, '..', 'src', 'features', 'chat', 'projectRun.ts'),
    'utf-8',
  );

  it('has no runsAsAgent split, streamTurn recursion or local tool execution in ChatPage', () => {
    expect(projectRunSource).not.toContain('export function runsAsAgent');
    expect(pageSource).not.toContain('runsAsAgent(');
    expect(pageSource).not.toContain('streamTurn');
    expect(pageSource).not.toContain("from '@/features/chat/useChatStream'");
    expect(pageSource).not.toContain('MAX_AUTO_TOOL_EXECUTIONS');
    expect(pageSource).not.toContain('executeAndPersistToolCall');
    expect(pageSource).not.toContain('maybeContinueTurn');
    expect(pageSource).not.toContain('chatApi.executeTool');
    expect(pageSource).not.toContain('chatToolDeclarations(');
    expect(pageSource).not.toContain('selectToolDeclarations(');
    expect(pageSource).not.toContain('serverRunManaged={false}');
    expect(pageSource).toContain('serverRunManaged={true}');
    expect(pageSource).toContain('agentApi.approveBatch');
    expect(pageSource).not.toContain('agentApi.approve(');
  });
});

describe('Stage B ChatPage unified server-run loop', () => {
  let detailsById: Record<string, Record<string, unknown>>;

  beforeEach(() => {
    for (const fn of Object.values(mocks.chatsApi)) fn.mockReset();
    for (const fn of Object.values(mocks.chatApi)) fn.mockReset();
    mocks.apiGet.mockReset();
    mocks.apiPost.mockReset();
    mocks.apiDelete.mockReset();
    mocks.followRun.mockReset();
    for (const fn of Object.values(mocks.toast)) fn.mockReset();
    mocks.capture.thread = null;
    mocks.capture.sidebar = null;
    useChatPresetHandoff.setState({ pendingPreset: null });
    rowSeq = 100;
    mocks.instances.data = [
      {
        id: 'inst_1',
        name: 'Running model',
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
    ];
    mocks.systemApi.getConfig.mockReset();
    mocks.systemApi.getConfig.mockResolvedValue({
      agent_tool_permission: 'request',
      web_search_enabled: true,
      web_search_available: true,
      onboarding_dismissed: true,
      chat_queue_mode: 'queue',
    });
    mocks.chatsApi.update.mockResolvedValue({});

    detailsById = {
      conv_plain: makeDetail('conv_plain'),
      conv_proj: makeDetail('conv_proj', { tool_root: 'D:/work/proj', project_id: 'proj_1', project_tool_root: 'D:/work/proj' }),
      conv_other: makeDetail('conv_other'),
    };
    mocks.chatsApi.detail.mockImplementation(async (id: string) =>
      JSON.parse(JSON.stringify(detailsById[id] ?? makeDetail(id))),
    );
    mocks.chatsApi.appendMessage.mockImplementation(async (convId: string, body: Record<string, unknown>) => {
      rowSeq += 1;
      return dbRow({
        id: `saved_${rowSeq}`,
        conversation_id: convId,
        role: body.role as ChatMessage['role'],
        content: String(body.content ?? ''),
        stats: (body.stats as Record<string, unknown>) ?? {},
      });
    });
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url.startsWith('/api/agent/runs')) return { runs: [], pending_approvals: [] };
      if (url.endsWith('/plan')) return { plan: null };
      if (url.includes('/notifications')) return { notifications: [], unread_count: 0, cursor: 0 };
      if (url.includes('/cache/status')) return { warning: false };
      return {};
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs') return { run_id: 'run_default', status: 'running' };
      if (url.includes('/approve-batch')) return { results: [] };
      return {};
    });
    mocks.followRun.mockImplementation(() => () => {});
    mocks.toolsApi.catalog.mockResolvedValue({
      builtins: FILE_CORE_PRESET_TOOLS.map((name) => ({
        name,
        available: true,
        risk: name === 'write_file' || name === 'edit_file' ? 'write' : 'normal',
      })),
      mcp_enabled: true,
      mcp_servers: [],
    });
  });

  afterEach(async () => {
    await cleanupPage();
  });

  it('runs a rootless ordinary chat through /api/agent/runs with root "" and full context params', async () => {
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs') {
        startBodies.push(body as Record<string, unknown>);
        return { run_id: `run_plain_${startBodies.length}`, status: 'running' };
      }
      return {};
    });

    await renderPage();
    await openConv('conv_plain');
    await waitFor(() => expect(detailsById.conv_plain).toBeTruthy());
    await waitFor(() => expect(threadProps().modelReady).toBe(true));
    expect(threadProps().serverRunManaged).toBe(true);

    await act(async () => {
      threadProps().onDraftChange('hello rootless');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(startBodies).toHaveLength(1));

    const body = startBodies[0]!;
    expect(body.conversation_id).toBe('conv_plain');
    expect(body.root).toBe('');
    expect(body.permission_level).toBe('request');
    expect(body.knowledge_base_ids).toEqual(['kb_1', 'kb_2']);
    expect(body.memory).toBe(true);
    expect(body.memory_scope).toBe('project:proj_x');
    expect(body.skill_id).toBe('skill_b3');
    expect(body.thinking).toBe('off');
    expect(body.mcp_server_ids).toEqual(['mcp_9']);
    expect(body.params).toMatchObject({ enabled_tools: [], web_search: true });
    expect(body.messages).toEqual([{ role: 'user', content: 'hello rootless' }]);
    expect(body).not.toHaveProperty('allowed_tools');
    expect(
      mocks.chatsApi.appendMessage.mock.calls.some((c) => (c[1] as { role: string }).role === 'assistant'),
    ).toBe(false);
  });

  it('still inherits project tool_root and runs edit/regenerate through server runs only', async () => {
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs') {
        startBodies.push(body as Record<string, unknown>);
        return { run_id: `run_proj_${startBodies.length}`, status: 'running' };
      }
      return {};
    });
    const u1 = dbRow({ id: 'db_u1', conversation_id: 'conv_proj', role: 'user', content: 'original' });
    const a1 = dbRow({ id: 'db_a1', conversation_id: 'conv_proj', role: 'assistant', content: 'old answer' });
    detailsById.conv_proj!.messages = [u1, a1];

    await renderPage();
    await openConv('conv_proj');
    await waitFor(() => expect(threadProps().messages.length).toBeGreaterThanOrEqual(2));

    await act(async () => {
      threadProps().onDraftChange('proj turn');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(startBodies).toHaveLength(1));
    expect(startBodies[0]!.root).toBe('D:/work/proj');

    // Regenerate truncates via updateMessage and starts a fresh server run.
    detailsById.conv_proj!.messages = [u1, a1];
    await act(async () => {
      await threadProps().onRegenerateMessage();
    });
    await waitFor(() => expect(startBodies).toHaveLength(2));
    expect(startBodies[1]!.root).toBe('D:/work/proj');
    expect(mocks.chatsApi.updateMessage).toHaveBeenCalledWith(
      'conv_proj',
      'db_u1',
      expect.objectContaining({ truncate_after: true }),
    );

    // Edit + resend also uses startProjectRun (never a local stream loop).
    detailsById.conv_proj!.messages = [dbRow({ id: 'db_u1', conversation_id: 'conv_proj', role: 'user', content: 'edited' })];
    await act(async () => {
      await threadProps().onEditMessage(u1, 'edited');
    });
    await waitFor(() => expect(startBodies).toHaveLength(3));
    expect(startBodies[2]!.root).toBe('D:/work/proj');
  });

  it('multi-turn deltas + assistant_message + tool events stay ordered, deduped, and refresh token stats after done', async () => {
    let handlers: FollowHandlers | null = null;
    mocks.followRun.mockImplementation((_runId: string, h: FollowHandlers) => {
      handlers = h;
      return () => {};
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs') return { run_id: 'run_turns', status: 'running' };
      return {};
    });
    const call1 = toolCall('call_turn_1', 'read_file', { path: 'a.txt' });
    const persistedMessages = [
      dbRow({ id: 'db_u1', role: 'user', content: 'go' }),
      dbRow({
        id: 'db_a1',
        role: 'assistant',
        content: 'Hello world',
        stats: { tool_calls: [call1], usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 } },
      }),
      dbRow({ id: 'db_t1', role: 'tool', content: 'file body', tool_call_id: 'call_turn_1', stats: { ok: true } }),
      dbRow({
        id: 'db_a2',
        role: 'assistant',
        content: 'Final answer',
        stats: { usage: { prompt_tokens: 30, completion_tokens: 12, total_tokens: 42 } },
      }),
    ];
    let runSettled = false;
    mocks.chatsApi.detail.mockImplementation(async (id: string) => {
      const base = makeDetail(id);
      if (runSettled && id === 'conv_plain') {
        return { ...base, messages: persistedMessages };
      }
      return base;
    });

    mocks.chatsApi.appendMessage.mockResolvedValueOnce(
      dbRow({ id: 'db_u1', role: 'user', content: 'go' }),
    );
    await renderPage();
    await openConv('conv_plain');
    await act(async () => {
      threadProps().onDraftChange('go');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(handlers).toBeTruthy());

    const emit = async (events: Array<Record<string, unknown>>) => {
      await act(async () => {
        for (const ev of events) handlers!.onEvent(ev);
      });
    };

    // Turn 1: deltas accumulate into live bubble, assistant_message commits once.
    await emit([
      { type: 'turn_started', turn: 1 },
      { type: 'assistant_delta', kind: 'content', text: 'Hello ' },
      { type: 'assistant_delta', kind: 'content', text: 'world' },
    ]);
    expect(threadProps().live.content).toBe('Hello world');
    await emit([
      { type: 'assistant_message', content: 'Hello world', reasoning: '', tool_calls: [call1] },
      // Duplicate delivery of the same assistant_message must not double the bubble.
      { type: 'assistant_message', content: 'Hello world', reasoning: '', tool_calls: [call1] },
      { type: 'tool_result', call_id: 'call_turn_1', tool: 'read_file', ok: true, output: 'file body' },
    ]);

    // Turn 2: buffer was reset; deltas do NOT concatenate onto turn 1.
    await emit([
      { type: 'turn_started', turn: 2 },
      { type: 'assistant_delta', kind: 'content', text: 'Final ' },
    ]);
    expect(threadProps().live.content).toBe('Final ');
    await emit([
      { type: 'assistant_delta', kind: 'content', text: 'answer' },
      { type: 'assistant_message', content: 'Final answer', reasoning: '', tool_calls: [] },
    ]);

    const liveAssistants = threadProps().messages.filter((m) => m.role === 'assistant');
    expect(liveAssistants.map((m) => m.content)).toEqual(['Hello world', 'Final answer']);
    const liveOrder = threadProps().messages.map((m) => `${m.role}:${m.content}`);
    expect(liveOrder).toEqual([
      'user:go',
      'assistant:Hello world',
      'tool:file body',
      'assistant:Final answer',
    ]);

    // Terminal frame settles the run and re-reads GET /api/chats/{id} for real stats.
    runSettled = true;
    await emit([{ type: 'done' }]);
    await act(async () => {
      handlers!.onEnd?.('done');
    });
    await waitFor(() =>
      expect(threadProps().messages.map((m) => m.id)).toEqual(['db_u1', 'db_a1', 'db_t1', 'db_a2']),
    );
    const finalAssistants = threadProps().messages.filter((m) => m.role === 'assistant');
    expect(finalAssistants[0]?.stats?.usage).toMatchObject({ total_tokens: 15 });
    expect(finalAssistants[1]?.stats?.usage).toMatchObject({ total_tokens: 42 });
    expect(threadProps().streaming).toBe(false);
    expect(mocks.chatApi.executeTool).not.toHaveBeenCalled();
  });

  it('handles tool_denied live without local blue-card execution and only renders server approvals', async () => {
    let handlers: FollowHandlers | null = null;
    mocks.followRun.mockImplementation((_runId: string, h: FollowHandlers) => {
      handlers = h;
      return () => {};
    });
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs') return { run_id: 'run_den', status: 'running' };
      if (url === '/api/agent/runs/run_den/approve-batch') {
        const b = body as { decisions: Array<{ approval_id: string; decision: string }> };
        return {
          results: b.decisions.map((d) => ({
            approval_id: d.approval_id,
            resolved: true,
            applied_decision: d.decision === 'allow_session' ? 'allow_once' : d.decision,
            scope_remembered: false,
          })),
        };
      }
      return {};
    });
    await renderPage();
    await openConv('conv_plain');
    await act(async () => {
      threadProps().onDraftChange('deny test');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(handlers).toBeTruthy());

    await act(async () => {
      handlers!.onEvent({
        type: 'approval_requested',
        approval_id: 'ap_den_1',
        run_id: 'run_den',
        call_id: 'call_den_1',
        tool: 'write_file',
        arguments: { path: 'x.txt' },
        preview: { summary: 'Write x.txt', risk: 'write', arguments: { path: 'x.txt' } },
      });
    });
    expect(threadProps().runApprovalItems.map((i) => i.approvalId)).toEqual(['ap_den_1']);
    expect(threadProps().messages.some((m) => String(m.id).startsWith('agent-approval-'))).toBe(false);

    await act(async () => {
      threadProps().onRunApprovalDecide([{ approval_id: 'ap_den_1', decision: 'deny' }]);
    });
    await waitFor(() => expect(threadProps().runApprovalItems).toHaveLength(0));
    const batchCalls = mocks.apiPost.mock.calls.filter(
      (c) => c[0] === '/api/agent/runs/run_den/approve-batch',
    );
    expect(batchCalls).toHaveLength(1);
    expect(batchCalls[0]?.[1]).toEqual({
      decisions: [{ approval_id: 'ap_den_1', decision: 'deny' }],
    });
    expect(mocks.apiPost.mock.calls.some((c) => String(c[0]).endsWith('/approve'))).toBe(false);

    await act(async () => {
      handlers!.onEvent({
        type: 'assistant_message',
        content: '',
        reasoning: '',
        tool_calls: [toolCall('call_den_1', 'write_file', { path: 'x.txt' })],
      });
      handlers!.onEvent({ type: 'tool_denied', call_id: 'call_den_1', tool: 'write_file' });
      handlers!.onEvent({ type: 'turn_started', turn: 2 });
      handlers!.onEvent({
        type: 'assistant_message',
        content: 'I did not write it because you denied the call.',
        reasoning: '',
        tool_calls: [],
      });
    });
    const deniedTool = threadProps().messages.find(
      (m) => m.role === 'tool' && m.tool_call_id === 'call_den_1',
    );
    expect(deniedTool?.stats?.ok).toBe(false);
    expect(
      threadProps().messages.some((m) => m.role === 'assistant' && m.content.includes('denied the call')),
    ).toBe(true);
    expect(mocks.chatApi.executeTool).not.toHaveBeenCalled();
  });

  it('keeps A3 guards: non-running instance blocks before DB write, switching detaches without cancel', async () => {
    mocks.instances.data[0]!.status = 'starting';
    await renderPage();
    await openConv('conv_plain');
    await act(async () => {
      threadProps().onDraftChange('should not persist');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    expect(mocks.chatsApi.appendMessage).not.toHaveBeenCalled();
    expect(mocks.apiPost.mock.calls.some((c) => c[0] === '/api/agent/runs')).toBe(false);
    expect(threadProps().inlineError).toBeTruthy();
    expect(threadProps().inlineErrorActionLabel).toBeTruthy();

    // Switching while an active run exists on another conversation must not POST cancel.
    mocks.instances.data[0]!.status = 'running';
    await act(async () => {
      mocks.capture.sidebar!.onSelect('conv_other');
    });
    await act(async () => {
      threadProps().onDraftChange('run on other');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(mocks.followRun).toHaveBeenCalled());
    await act(async () => {
      mocks.capture.sidebar!.onSelect('conv_plain');
    });
    expect(mocks.apiPost.mock.calls.some((c) => String(c[0]).endsWith('/cancel'))).toBe(false);
  });

  it('shows a loading-model banner and keeps the composer disabled while the bound instance is starting', async () => {
    // A local root/container: the shared `renderPage` helper's async cleanup can
    // land mid-test when this spec runs after others, detaching its container.
    const slot = document.createElement('div');
    slot.id = 'sidebar-list-slot';
    const host = document.createElement('div');
    document.body.appendChild(slot);
    document.body.appendChild(host);
    const localRoot = createRoot(host);
    const localClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    mocks.instances.data = [
      {
        id: 'inst_starting',
        name: 'Loading model',
        model_path: 'D:/models/loading.gguf',
        status: 'starting',
        serves_chat: true,
        port: 9932,
        host: '127.0.0.1',
        context_size: 8192,
        supports_vision: false,
        declared_tools: [],
        runtime_label: 'llama.cpp',
      },
    ];
    try {
      await act(async () => {
        localRoot.render(
          createElement(
            QueryClientProvider,
            { client: localClient, ...{ children: createElement(ChatPage) } } as never,
          ),
        );
      });
      // The launch target is not dropped while starting, and the page says it is
      // loading instead of presenting an empty "no instance" state.
      await waitFor(() => {
        expect(host.querySelector('[data-testid="chat-model-starting"]')?.textContent).toBe(
          translate('dash.launching'),
        );
      });
      expect(host.querySelector('[data-testid="chat-surface"]')).not.toBeNull();
      expect(threadProps().instance).toBeNull();
      expect(threadProps().modelReady).toBe(false);
    } finally {
      await act(async () => {
        localRoot.unmount();
      });
      localClient.clear();
      slot.remove();
      host.remove();
    }
  });

  it('resolves tool_root from the conversation row when sending right after selecting a project chat', async () => {
    /*
      Regression for the 2026-12-29 live report: sending while the view's
      `loadConversation` was still in flight used the page-state `toolRoot` (the
      previous chat's, or null), so a project run started with `root: ""` and the
      model reported no filesystem access. The run must read the persisted row.
    */
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs') {
        startBodies.push(body as Record<string, unknown>);
        return { run_id: `run_fast_${startBodies.length}`, status: 'running' };
      }
      return {};
    });
    let detailCalls = 0;
    let releaseViewLoad: () => void = () => {};
    mocks.chatsApi.detail.mockImplementation(async (id: string) => {
      detailCalls += 1;
      // The view load is still pending when the user sends; the send path's own
      // read resolves immediately, so the run must get the row's real tool_root.
      if (id === 'conv_proj' && detailCalls === 1) {
        await new Promise<void>((resolve) => {
          releaseViewLoad = resolve;
        });
      }
      return JSON.parse(JSON.stringify(detailsById[id] ?? makeDetail(id)));
    });

    await renderPage();
    await waitFor(() => expect(mocks.capture.sidebar).toBeTruthy());
    await act(async () => {
      mocks.capture.sidebar!.onSelect('conv_proj');
    });
    await waitFor(() => expect(mocks.capture.thread).toBeTruthy());

    await act(async () => {
      threadProps().onDraftChange('read note.txt');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(startBodies).toHaveLength(1));
    expect(startBodies[0]!.conversation_id).toBe('conv_proj');
    expect(startBodies[0]!.root).toBe('D:/work/proj');
    // Let the delayed view load settle before teardown so no promise outlives the test.
    releaseViewLoad();
    await flush(10);
  });

  it('shows the project + workspace banner and keeps the project on "New chat"', async () => {
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/projects') {
        return {
          projects: [
            {
              id: 'proj_1',
              name: 'aimisi',
              description: '',
              knowledge_base_id: null,
              working_folder: 'D:/work/proj',
              memory_scope: 'project:proj_1',
              conversation_count: 1,
              created_at: 1,
              updated_at: 1,
            },
          ],
        };
      }
      if (url.startsWith('/api/agent/runs')) return { runs: [], pending_approvals: [] };
      if (url.endsWith('/plan')) return { plan: null };
      if (url.includes('/notifications')) return { notifications: [], unread_count: 0 };
      if (url.includes('/cache/status')) return { warning: false };
      return {};
    });
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs') {
        startBodies.push(body as Record<string, unknown>);
        return { run_id: `run_new_${startBodies.length}`, status: 'running' };
      }
      return {};
    });

    await renderPage();
    await waitFor(() => expect(mocks.capture.sidebar).toBeTruthy());
    await openConv('conv_proj');
    await waitFor(() => {
      const el = document.querySelector('[data-testid="chat-workspace-banner"]');
      if (!el)
        throw new Error(
          `no banner; container=${pageContainer?.dataset.debug} html=${pageContainer?.innerHTML.slice(0, 200)} body=${document.body.innerHTML.slice(0, 400)}`,
        );
      expect(el.textContent).toContain('aimisi');
    });
    const banner = () =>
      document.querySelector('[data-testid="chat-workspace-banner"]') as HTMLElement;
    expect(banner().getAttribute('data-context')).toBe('project');
    expect(banner().getAttribute('data-project-id')).toBe('proj_1');
    expect(banner().getAttribute('data-workspace')).toBe('D:/work/proj');
    expect(banner().textContent).toContain(translate('chat.workspaceProject', { name: 'aimisi', path: 'D:/work/proj' }));
    expect(document.querySelector('[data-testid="chat-workspace-locate"]')).not.toBeNull();

    // The sidebar "New chat" handoff keeps the project the user was reading.
    mocks.handoffState.takeNewChat.mockImplementation(() => {
      mocks.handoffState.newChat = false;
    });
    mocks.handoffState.newChat = true;
    await act(async () => {
      threadProps().onDraftChange('pending draft');
    });
    await waitFor(() => expect(banner().getAttribute('data-pending')).toBe('true'));
    expect(banner().textContent).toContain(
      translate('chat.workspacePendingProject', { name: 'aimisi' }),
    );
    expect(document.querySelector('[data-testid="chat-workspace-use-plain"]')).not.toBeNull();

    // Sending the first message creates the chat inside the project with its root.
    detailsById.conv_new = makeDetail('conv_new', {
      project_id: 'proj_1',
      tool_root: 'D:/work/proj',
    });
    mocks.chatsApi.create.mockResolvedValue(detailsById.conv_new);
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(startBodies).toHaveLength(1));
    expect(mocks.chatsApi.create).toHaveBeenCalledWith(
      expect.objectContaining({ project_id: 'proj_1' }),
    );
    expect(startBodies[0]!.root).toBe('D:/work/proj');

    // And "use a plain chat" is an explicit way out of the inherited context.
    mocks.handoffState.newChat = true;
    await act(async () => {
      threadProps().onDraftChange('another draft');
    });
    await waitFor(() => expect(banner().getAttribute('data-pending')).toBe('true'));
    await act(async () => {
      (document.querySelector('[data-testid="chat-workspace-use-plain"]') as HTMLButtonElement).click();
    });
    await waitFor(() => expect(banner().getAttribute('data-pending')).toBeNull());
    expect(banner().getAttribute('data-context')).toBe('plain');
  });

  it('creates a chat inside the project from the project "+" and sends its tool_root', async () => {
    const startBodies: Array<Record<string, unknown>> = [];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs') {
        startBodies.push(body as Record<string, unknown>);
        return { run_id: `run_btn_${startBodies.length}`, status: 'running' };
      }
      return {};
    });
    detailsById.conv_btn = makeDetail('conv_btn', {
      project_id: 'proj_1',
      tool_root: 'D:/btn/workspace',
    });
    mocks.chatsApi.create.mockResolvedValue(detailsById.conv_btn);

    await renderPage();
    await waitFor(() => expect(mocks.capture.sidebar).toBeTruthy());
    const sidebar = mocks.capture.sidebar as unknown as {
      onNewInProject: (projectId: string) => void;
    };
    await act(async () => {
      sidebar.onNewInProject('proj_1');
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    await waitFor(() =>
      expect(mocks.chatsApi.create).toHaveBeenCalledWith(
        expect.objectContaining({ project_id: 'proj_1' }),
      ),
    );
    await waitFor(() => expect(mocks.capture.thread).toBeTruthy());
    await act(async () => {
      threadProps().onDraftChange('hello project');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(startBodies).toHaveLength(1));
    expect(startBodies[0]!.conversation_id).toBe('conv_btn');
    expect(startBodies[0]!.root).toBe('D:/btn/workspace');
  });

  it('sends a sidebar-parked preset with a new chat, and omits params otherwise', async () => {
    const preset = {
      id: 'preset_a',
      name: 'Whale',
      description: '',
      system: 'You are a whale.',
      params: {
        temperature: 0.3,
        top_p: 0.8,
        top_k: 20,
        min_p: 0.01,
        repeat_penalty: 1.2,
        max_tokens: 4096,
        thinking: 'on' as const,
      },
      created_at: 1,
      updated_at: 1,
    };
    useChatPresetHandoff.getState().requestPreset(preset);
    detailsById.conv_preset = makeDetail('conv_preset', {
      params: { ...preset.params, system: preset.system },
    });
    mocks.chatsApi.create.mockResolvedValue(detailsById.conv_preset);

    await renderPage();
    await waitFor(() => expect(mocks.capture.sidebar).toBeTruthy());
    const sidebar = mocks.capture.sidebar as unknown as { onNew: () => void };
    await act(async () => {
      sidebar.onNew();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    await waitFor(() => expect(mocks.chatsApi.create).toHaveBeenCalledTimes(1));
    const [body] = mocks.chatsApi.create.mock.calls[0] as [Record<string, unknown>];
    expect(body.params).toEqual({
      temperature: 0.3,
      top_p: 0.8,
      top_k: 20,
      min_p: 0.01,
      repeat_penalty: 1.2,
      max_tokens: 4096,
      thinking: 'on',
      system: 'You are a whale.',
    });
    expect(useChatPresetHandoff.getState().pendingPreset).toBeNull();

    // A normal "new chat" must not send params: the backend inherits the default
    // preset / global defaults only when the create body omits `params`.
    mocks.chatsApi.create.mockClear();
    await act(async () => {
      sidebar.onNew();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    await waitFor(() => expect(mocks.chatsApi.create).toHaveBeenCalledTimes(1));
    const [plainBody] = mocks.chatsApi.create.mock.calls[0] as [Record<string, unknown>];
    expect(plainBody).not.toHaveProperty('params');
  });

  it('shows a plain-chat banner with no fake project for a rootless conversation', async () => {
    await renderPage();
    await waitFor(() => expect(mocks.capture.sidebar).toBeTruthy());
    await openConv('conv_plain');
    await waitFor(() =>
      expect(document.querySelector('[data-testid="chat-workspace-banner"]')).not.toBeNull(),
    );
    const banner = document.querySelector('[data-testid="chat-workspace-banner"]') as HTMLElement;
    expect(banner.getAttribute('data-context')).toBe('plain');
    expect(banner.getAttribute('data-project-id')).toBe('');
    expect(banner.getAttribute('data-workspace')).toBe('');
    expect(banner.textContent).toContain(translate('chat.workspacePlain'));
    expect(banner.textContent).not.toContain(translate('chat.projects'));
    expect(document.querySelector('[data-testid="chat-workspace-locate"]')).toBeNull();
  });

});

describe('RunApprovalPanel Stage B batch UX', () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;

  afterEach(async () => {
    if (root) await act(async () => root?.unmount());
    root = null;
    container?.remove();
    container = null;
  });

  const items: RunApprovalItem[] = [
    {
      approvalId: 'ap_write',
      runId: 'run_p',
      tool: 'write_file',
      summary: 'Write config file',
      arguments: { path: 'src/config.ts', content: 'SECRET_CONTENT' },
      risk: 'write',
    },
    {
      approvalId: 'ap_cmd',
      runId: 'run_p',
      tool: 'run_command',
      summary: 'Run unit tests',
      arguments: { argv: ['python', '-c', 'SECRET_ARGV'] },
      risk: 'command',
    },
    {
      approvalId: 'ap_web',
      runId: 'run_p',
      tool: 'web_search',
      summary: 'Search weather',
      arguments: { query: 'hangzhou weather' },
      risk: 'high',
    },
  ];

  async function mount(itemsToRender = items, onDecide = vi.fn()) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root!.render(createElement(RunApprovalPanel, { items: itemsToRender, onDecide }));
    });
    return { container: container!, onDecide };
  }

  it('renders ONE panel with count, localized names, risk badges, collapsed params and no fake shell line', async () => {
    const { container: el } = await mount();
    expect(el.querySelectorAll('[data-testid="run-approval-panel"]')).toHaveLength(1);
    expect(el.querySelectorAll('[data-testid="run-approval-item"]')).toHaveLength(3);
    expect(el.querySelectorAll('[data-testid="run-approval-item-risk"]')).toHaveLength(3);
    // Count appears in the panel header text.
    expect(el.querySelector('[data-testid="run-approval-panel"]')?.textContent).toContain('3');

    const lis = Array.from(el.querySelectorAll('li'));
    for (const li of lis) {
      const details = li.querySelector('details');
      expect(details).toBeTruthy();
      expect((details as HTMLDetailsElement).open).toBe(false);
    }
    // run_command never renders a pseudo shell command line outside <details>.
    const cmdLi = lis.find((li) => li.getAttribute('data-tool') === 'run_command')!;
    const clone = cmdLi.cloneNode(true) as HTMLElement;
    clone.querySelectorAll('details').forEach((d) => d.remove());
    expect(clone.textContent).not.toContain('SECRET_ARGV');
    expect(clone.textContent).not.toContain('python -c');
    expect(cmdLi.querySelector('details pre')?.textContent).toContain('SECRET_ARGV');

    const writeClone = lis[0]!.cloneNode(true) as HTMLElement;
    writeClone.querySelectorAll('details').forEach((d) => d.remove());
    expect(writeClone.textContent).toContain('src/config.ts');
    expect(writeClone.textContent).not.toContain('SECRET_CONTENT');
  });

  it('all batch buttons and single-item buttons submit one approve-batch decision list each', async () => {
    const onDecide = vi.fn().mockResolvedValue(undefined);
    const { container: el } = await mount(items, onDecide);

    await act(async () => {
      (el.querySelector('[data-testid="run-approval-approve-all"]') as HTMLButtonElement).click();
    });
    expect(onDecide).toHaveBeenNthCalledWith(1, [
      { approval_id: 'ap_write', decision: 'allow_once' },
      { approval_id: 'ap_cmd', decision: 'allow_once' },
      { approval_id: 'ap_web', decision: 'allow_once' },
    ]);

    await act(async () => {
      (el.querySelector('[data-testid="run-approval-allow-session-writes"]') as HTMLButtonElement).click();
    });
    // Routine write gets allow_session; command and web_search get allow_once (§2.48).
    expect(onDecide).toHaveBeenNthCalledWith(2, [
      { approval_id: 'ap_write', decision: 'allow_session' },
      { approval_id: 'ap_cmd', decision: 'allow_once' },
      { approval_id: 'ap_web', decision: 'allow_once' },
    ]);

    await act(async () => {
      (el.querySelector('[data-testid="run-approval-deny-all"]') as HTMLButtonElement).click();
    });
    expect(onDecide).toHaveBeenNthCalledWith(3, [
      { approval_id: 'ap_write', decision: 'deny' },
      { approval_id: 'ap_cmd', decision: 'deny' },
      { approval_id: 'ap_web', decision: 'deny' },
    ]);

    const cmdLi = Array.from(el.querySelectorAll('li')).find(
      (li) => li.getAttribute('data-tool') === 'run_command',
    )!;
    // Command item has no session-allow button; routine write does.
    expect(cmdLi.querySelector('[data-testid="run-approval-item-allow-session"]')).toBeNull();
    await act(async () => {
      (cmdLi.querySelector('[data-testid="run-approval-item-allow"]') as HTMLButtonElement).click();
    });
    expect(onDecide).toHaveBeenNthCalledWith(4, [{ approval_id: 'ap_cmd', decision: 'allow_once' }]);

    const writeLi = el.querySelector('li[data-tool="write_file"]')!;
    await act(async () => {
      (writeLi.querySelector('[data-testid="run-approval-item-deny"]') as HTMLButtonElement).click();
    });
    expect(onDecide).toHaveBeenNthCalledWith(5, [{ approval_id: 'ap_write', decision: 'deny' }]);
    expect(onDecide).toHaveBeenCalledTimes(5);
  });

});

describe('ComposerPills Stage B scenario presets', () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;

  afterEach(async () => {
    if (root) await act(async () => root?.unmount());
    root = null;
    container?.remove();
    container = null;
  });

  it('smart/chat-only/file-core presets write null, [] and the 7 core tools while keeping master & row testids', async () => {
    const onPatchParams = vi.fn();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);

    const renderWithParams = async (params: Record<string, unknown>) => {
      await act(async () => {
        root!.render(
          createElement(QueryClientProvider, {
            client: qc,
            children: createElement(ComposerPills, {
              disabled: false,
              params,
              knowledgeBaseIds: [],
              onPatchParams,
              onSetKnowledgeBases: vi.fn(),
              toolRoot: 'D:/work',
              onChooseToolRoot: vi.fn(),
              onClearToolRoot: vi.fn(),
              webSearchAvailable: true,
              webSearchUnavailableReason: null,
              permissionLevel: 'request',
              onSetPermissionLevel: vi.fn(),
            }),
          }),
        );
      });
    };
    await renderWithParams({ enabled_tools: null });
    await act(async () => {
      (container!.querySelector('[data-testid="pill-tools"]') as HTMLButtonElement).click();
    });
    await waitFor(() => expect(document.querySelector('[data-testid="pill-tool-presets"]')).toBeTruthy());

    const q = (testId: string) =>
      document.querySelector(`[data-testid="${testId}"]`) as HTMLElement;

    expect(q('pill-tools-all')).toBeTruthy();
    expect(q('pill-tool-preset-desc').textContent!.length).toBeGreaterThan(0);
    expect(activeToolPreset({})).toBe('smart');
    expect(builtinCheckedState({ enabled_tools: [] }, ['read_file', 'write_file'])).toMatchObject({
      allChecked: false,
    });

    await act(async () => q('pill-tool-preset-chat-only').click());
    expect(onPatchParams).toHaveBeenLastCalledWith({ enabled_tools: [] });
    expect(activeToolPreset({ enabled_tools: [] })).toBe('chat-only');

    await renderWithParams({ enabled_tools: [] });
    await act(async () => q('pill-tool-preset-file-core').click());
    expect(onPatchParams).toHaveBeenLastCalledWith({ enabled_tools: [...FILE_CORE_PRESET_TOOLS] });
    expect(FILE_CORE_PRESET_TOOLS).toHaveLength(7);
    expect(activeToolPreset({ enabled_tools: [...FILE_CORE_PRESET_TOOLS] })).toBe('file-core');

    await renderWithParams({ enabled_tools: [...FILE_CORE_PRESET_TOOLS] });
    await act(async () => q('pill-tool-preset-smart').click());
    expect(onPatchParams).toHaveBeenLastCalledWith({ enabled_tools: null });
    expect(activeToolPreset({ enabled_tools: null })).toBe('smart');
  });
});
