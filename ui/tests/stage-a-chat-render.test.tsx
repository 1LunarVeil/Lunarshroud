import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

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
        declared_tools: ['read_file', 'write_file'],
        runtime_label: 'llama.cpp',
      },
    ] as Array<Record<string, unknown>>,
  },
  streamStub: {
    streaming: false,
    live: { content: '', reasoning: '', toolCalls: [] as unknown[] },
    liveConversationId: null as string | null,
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
vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    chatsApi: mocks.chatsApi,
    chatApi: { ...actual.chatApi, ...mocks.chatApi },
    systemApi: mocks.systemApi,
  };
});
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
vi.mock('@/components/chat/ComposerPills', () => ({ ComposerPills: () => null }));
vi.mock('@/features/chat/useChatStream', () => ({
  useChatStream: () => mocks.streamStub,
}));
vi.mock('@/features/chat/queries', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/chat/queries')>();
  return { ...actual, useChatInstances: () => mocks.instances };
});

import { ChatPage } from '@/features/chat/ChatPage';
import { RunApprovalPanel } from '@/components/chat/RunApprovalPanel';
import { MessageRow } from '@/components/chat/MessageRow';
import type { ChatMessage, ChatToolCall } from '@/lib/api/types';
import type { RunApprovalItem } from '@/features/chat/projectRun';

function toolCall(id: string, name: string, args: Record<string, unknown> = {}): ChatToolCall {
  return { id, type: 'function', function: { name, arguments: JSON.stringify(args) } };
}

function dbRow(partial: Partial<ChatMessage> & Pick<ChatMessage, 'role'>): ChatMessage {
  return {
    id: `row_${Math.random().toString(36).slice(2, 9)}`,
    conversation_id: 'conv_light',
    content: '',
    reasoning: '',
    tool_call_id: null,
    stats: {},
    created_at: 1,
    attachments: [],
    ...partial,
  };
}

function makeDetail(overrides: Record<string, unknown> = {}) {
  return {
    id: 'conv_light',
    title: 'Light chat',
    instance_id: 'inst_1',
    model: 'D:/models/test.gguf',
    model_key: 'test-key',
    params: { temperature: 0.5, thinking: 'off' },
    knowledge_base_id: null,
    knowledge_base_ids: [],
    pinned: false,
    tool_root: 'D:/work',
    project_id: null,
    created_at: 1,
    updated_at: 2,
    message_count: 0,
    messages: [],
    ...overrides,
  };
}

/* -------------------------------------------------------------------------- */
/* Part 1: RunApprovalPanel & MessageRow rendering                            */
/* -------------------------------------------------------------------------- */

describe('RunApprovalPanel rendering and batch decisions', () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;

  afterEach(async () => {
    if (root) await act(async () => root?.unmount());
    root = null;
    container?.remove();
    container = null;
  });

  async function mountPanel(props: Parameters<typeof RunApprovalPanel>[0]) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root!.render(createElement(RunApprovalPanel, props));
    });
    return container;
  }

  const items: RunApprovalItem[] = [
    {
      approvalId: 'ap_w',
      runId: 'run_1',
      tool: 'write_file',
      summary: 'Write notes.txt',
      arguments: { path: 'notes.txt', content: 'hello world secret detail' },
      risk: 'write',
    },
    {
      approvalId: 'ap_cmd',
      runId: 'run_1',
      tool: 'run_command',
      summary: 'Run script',
      arguments: { command: 'pytest -q' },
      risk: 'command',
      preview: { ok: false, reason: 'outside folder refused detail' },
    },
  ];

  it('renders count, key argument summary, collapsible JSON, refusal reason and cancel/deny exits', async () => {
    const onCancelRun = vi.fn();
    const el = await mountPanel({ items, onDecide: vi.fn(), onCancelRun });
    expect(el.querySelector('[data-testid="run-approval-panel"]')).toBeTruthy();
    expect(el.querySelectorAll('[data-testid="run-approval-item"]')).toHaveLength(2);
    expect(el.textContent).toContain('notes.txt');
    // Full JSON lives inside a <details> element (collapsed by default).
    const details = el.querySelectorAll('li details');
    expect(details.length).toBe(2);
    expect((details[0] as HTMLDetailsElement | undefined)?.open).toBe(false);
    expect(details[0]?.querySelector('pre')?.textContent).toContain('hello world secret detail');
    // preview.ok === false reason rendered.
    expect(el.querySelector('[data-testid="run-approval-item-reason"]')?.textContent).toContain(
      'outside folder refused detail',
    );
    expect(el.querySelector('[data-testid="run-approval-cancel-run"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="run-approval-deny-all"]')).toBeTruthy();
  });

  it('approve-all sends allow_once for all items and prevents double submission while busy', async () => {
    let resolveDecide: () => void = () => {};
    const onDecide = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveDecide = resolve;
        }),
    );
    const el = await mountPanel({ items, onDecide });
    const approveAll = el.querySelector('[data-testid="run-approval-approve-all"]') as HTMLButtonElement;
    await act(async () => {
      approveAll.click();
      approveAll.click();
      approveAll.click();
    });
    expect(onDecide).toHaveBeenCalledTimes(1);
    expect(onDecide).toHaveBeenCalledWith([
      { approval_id: 'ap_w', decision: 'allow_once' },
      { approval_id: 'ap_cmd', decision: 'allow_once' },
    ]);
    const itemAllow = el.querySelector('[data-testid="run-approval-item-allow"]') as HTMLButtonElement;
    expect(itemAllow.disabled).toBe(true);
    await act(async () => resolveDecide());
  });

  it('session-writes trust grants allow_session ONLY to routine writes, others allow_once', async () => {
    const onDecide = vi.fn();
    const el = await mountPanel({ items, onDecide });
    const btn = el.querySelector('[data-testid="run-approval-allow-session-writes"]') as HTMLButtonElement;
    expect(btn).toBeTruthy();
    await act(async () => {
      btn.click();
    });
    expect(onDecide).toHaveBeenCalledWith([
      { approval_id: 'ap_w', decision: 'allow_session' },
      { approval_id: 'ap_cmd', decision: 'allow_once' },
    ]);
  });

  it('prop busy disables all decision buttons', async () => {
    const onDecide = vi.fn();
    const el = await mountPanel({ items, onDecide, busy: true });
    for (const button of Array.from(el.querySelectorAll('button'))) {
      expect(button.disabled).toBe(true);
    }
  });
});

describe('MessageRow order, error/stopped traces and serverRunManaged cards', () => {
  async function mountRow(props: Record<string, unknown>) {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(createElement(MessageRow, props as unknown as Parameters<typeof MessageRow>[0]));
    });
    return { container, root };
  }

  async function cleanup(row: { container: HTMLDivElement; root: Root }) {
    await act(async () => row.root.unmount());
    row.container.remove();
  }

  it('renders assistant prose BEFORE tool call cards (not after them)', async () => {
    const call = toolCall('call_order', 'read_file', { path: 'a.txt' });
    const row = await mountRow({
      message: dbRow({
        role: 'assistant',
        content: 'PROSE_BEFORE_TOOL_MARKER',
        stats: { tool_calls: [call] },
      }),
      toolPreviews: { call_order: { ok: true, summary: 'Read a.txt', risk: 'normal' } },
      serverRunManaged: false,
    });
    const proseNode = Array.from(row.container.querySelectorAll('p, div, span')).find(
      (node) => node.textContent === 'PROSE_BEFORE_TOOL_MARKER',
    );
    const toolNode = row.container.querySelector('[data-tool="read_file"]');
    expect(proseNode).toBeTruthy();
    expect(toolNode).toBeTruthy();
    expect(
      proseNode!.compareDocumentPosition(toolNode!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    await cleanup(row);
  });

  it('renders stats.error card with retry button and stats.stopped badge', async () => {
    const onRegenerate = vi.fn();
    const row = await mountRow({
      message: dbRow({
        role: 'assistant',
        content: 'partial text',
        stats: { error: 'HTTP 500 model crashed', stopped: true, partial: true },
      }),
      onRegenerate,
    });
    const card = row.container.querySelector('[data-testid="message-error-card"]');
    expect(card?.textContent).toContain('HTTP 500');
    expect(row.container.querySelector('[data-testid="message-stopped-badge"]')).toBeTruthy();
    const retry = row.container.querySelector('[data-testid="message-error-retry"]') as HTMLButtonElement;
    await act(async () => retry.click());
    expect(onRegenerate).toHaveBeenCalledTimes(1);
    await cleanup(row);
  });

  it('serverRunManaged hides local Allow/Deny buttons on pending calls; plan.ok=false still offers Deny in lightweight mode', async () => {
    const call = toolCall('call_srv', 'write_file', { path: 'a.txt' });
    const managed = await mountRow({
      message: dbRow({ role: 'assistant', content: '', stats: { tool_calls: [call] } }),
      serverRunManaged: true,
      onApproveTool: vi.fn(),
      onDenyTool: vi.fn(),
    });
    expect(managed.container.querySelector('[data-testid="tool-allow-once"]')).toBeNull();
    expect(managed.container.querySelector('[data-testid="tool-deny-refused"]')).toBeNull();
    await cleanup(managed);

    const refused = await mountRow({
      message: dbRow({ role: 'assistant', content: '', stats: { tool_calls: [call] } }),
      serverRunManaged: false,
      toolPreviews: { call_srv: { ok: false, summary: '', reason: 'no authorized folder', risk: 'high' } },
      onApproveTool: vi.fn(),
      onDenyTool: vi.fn(),
    });
    expect(refused.container.querySelector('[data-testid="tool-status-refused"]')).toBeTruthy();
    expect(refused.container.querySelector('[data-testid="tool-deny-refused"]')).toBeTruthy();
    await cleanup(refused);
  });
});

/* -------------------------------------------------------------------------- */
/* Part 2: ChatPage state-machine integration                                 */
/* -------------------------------------------------------------------------- */

interface CapturedThreadProps {
  messages: ChatMessage[];
  runApprovalItems: RunApprovalItem[];
  runApprovalBusy: boolean;
  serverRunManaged: boolean;
  inlineError: string | null;
  streaming: boolean;
  onSend: (attachments: never[]) => Promise<void>;
  onStop: () => void;
  onDraftChange: (text: string) => void;
  onApproveTool: (call: ChatToolCall) => Promise<void>;
  onDenyTool: (call: ChatToolCall) => Promise<void>;
  onRunApprovalDecide: (decisions: Array<{ approval_id: string; decision: 'allow_once' | 'allow_session' | 'deny' }>) => void;
  onDismissInlineError: () => void;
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

function threadProps(): CapturedThreadProps {
  return mocks.capture.thread as unknown as CapturedThreadProps;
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

describe('ChatPage lightweight state machine, approvals and isolation (Stage A)', () => {
  let detailsById: Record<string, Record<string, unknown>>;

  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn();
    for (const fn of Object.values(mocks.chatsApi)) fn.mockReset();
    for (const fn of Object.values(mocks.chatApi)) fn.mockReset();
    mocks.apiGet.mockReset();
    mocks.apiPost.mockReset();
    mocks.followRun.mockReset();
    mocks.streamStub.run.mockReset();
    mocks.streamStub.stop.mockReset();
    mocks.streamStub.executeTool.mockReset();
    mocks.streamStub.liveConversationId = null;
    mocks.capture.thread = null;
    mocks.capture.sidebar = null;
    mocks.toast.error.mockReset();
    mocks.toast.info.mockReset();
    mocks.toast.warning.mockReset();
    mocks.toast.success.mockReset();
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
        declared_tools: ['read_file', 'write_file'],
        runtime_label: 'llama.cpp',
      },
    ];
    mocks.systemApi.getConfig.mockReset();
    mocks.systemApi.getConfig.mockResolvedValue({
      agent_tool_permission: 'request',
      web_search_enabled: false,
      onboarding_dismissed: true,
      chat_queue_mode: 'queue',
    });

    detailsById = {
      conv_light: makeDetail(),
      conv_other: makeDetail({ id: 'conv_other', title: 'Other chat' }),
      conv_proj: makeDetail({ id: 'conv_proj', project_id: 'proj_1', tool_root: 'D:/proj' }),
    };

    mocks.chatsApi.detail.mockImplementation(async (id: string) => detailsById[id] ?? makeDetail({ id }));
    mocks.chatsApi.appendMessage.mockImplementation(async (convId: string, body: Record<string, unknown>) => {
      rowSeq += 1;
      return dbRow({
        id: `saved_${rowSeq}`,
        conversation_id: convId,
        role: body.role as ChatMessage['role'],
        content: String(body.content ?? ''),
        tool_call_id: (body.tool_call_id as string | null) ?? null,
        stats: (body.stats as Record<string, unknown>) ?? {},
      });
    });

    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url.startsWith('/api/agent/runs?') || url === '/api/agent/runs') return { runs: [] };
      if (url.endsWith('/plan')) return { plan: null };
      if (url.includes('/notifications')) return { notifications: [], items: [], unread_count: 0 };
      return {};
    });
    mocks.apiPost.mockImplementation(async () => ({}));
    mocks.followRun.mockImplementation(() => () => {});

    mocks.chatApi.previewTool.mockImplementation(async (body: { name: string }) => ({
      ok: true,
      summary: `${body.name} preview`,
      risk: body.name === 'read_file' ? 'normal' : 'write',
    }));
    mocks.streamStub.executeTool.mockResolvedValue({ ok: true, content: 'tool output text' });
  });

  afterEach(async () => {
    if (pageRoot) await act(async () => pageRoot?.unmount());
    pageRoot = null;
    pageContainer?.remove();
    sidebarHost?.remove();
    queryClient?.clear();
    pageContainer = null;
    sidebarHost = null;
    queryClient = null;
  });

  it('blocks lightweight send BEFORE persisting user message when instance is not running (status starting)', async () => {
    mocks.instances.data[0]!.status = 'starting';
    await renderPage();
    await openConv('conv_light');

    await act(async () => {
      threadProps().onDraftChange('hello when starting');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });

    const userAppends = mocks.chatsApi.appendMessage.mock.calls.filter(
      (call) => (call[1] as { role: string }).role === 'user',
    );
    expect(userAppends).toHaveLength(0);
    expect(mocks.streamStub.run).not.toHaveBeenCalled();
    await waitFor(() => expect(threadProps().inlineError).toBeTruthy());
    expect(mocks.toast.error).toHaveBeenCalled();
    // Jump entry to launch the model instance is offered on the banner.
    expect((mocks.capture.thread as Record<string, unknown>).inlineErrorActionLabel).toBeTruthy();
    expect(typeof (mocks.capture.thread as Record<string, unknown>).onInlineErrorAction).toBe('function');
  });

  it('Stage B: thread tool callbacks never execute tools locally or persist local tool rows', async () => {
    const call = toolCall('call_srv_only', 'write_file', { path: 'a.txt', content: 'x' });
    await renderPage();
    await openConv('conv_light');

    expect(threadProps().serverRunManaged).toBe(true);
    await act(async () => {
      await threadProps().onApproveTool(call);
      await threadProps().onDenyTool(call);
    });
    expect(mocks.chatApi.executeTool).not.toHaveBeenCalled();
    expect(mocks.streamStub.executeTool).not.toHaveBeenCalled();
    expect(mocks.streamStub.run).not.toHaveBeenCalled();
    expect(mocks.chatsApi.appendMessage).not.toHaveBeenCalled();
  });

  it('Stage B: multi-tool assistant_message from a server run never triggers local auto-execution or recursion', async () => {
    let handlers: { onEvent: (e: unknown) => void } | null = null;
    mocks.followRun.mockImplementation((_id: string, h: { onEvent: (e: unknown) => void }) => {
      handlers = h;
      return () => {};
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs') return { run_id: 'run_multi', status: 'running' };
      return {};
    });
    const readC = toolCall('call_auto_r', 'read_file', { path: 'a.txt' });
    const writeC = toolCall('call_man_w', 'write_file', { path: 'b.txt', content: 'b' });

    await renderPage();
    await openConv('conv_light');
    await act(async () => {
      threadProps().onDraftChange('read and write');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(handlers).toBeTruthy());

    await act(async () => {
      handlers!.onEvent({ type: 'turn_started', turn: 1 });
      handlers!.onEvent({
        type: 'assistant_message',
        content: '',
        reasoning: '',
        tool_calls: [readC, writeC],
      });
      handlers!.onEvent({
        type: 'tool_result',
        call_id: 'call_auto_r',
        tool: 'read_file',
        ok: true,
        output: 'server executed content',
      });
    });
    await flush(30);

    // Server emitted tool_result for read_file; write_file stays for server batch or model follow-up.
    // Frontend executed nothing itself and started no second run.
    expect(mocks.streamStub.executeTool).not.toHaveBeenCalled();
    expect(mocks.chatApi.executeTool).not.toHaveBeenCalled();
    expect(mocks.streamStub.run).not.toHaveBeenCalled();
    expect(
      mocks.apiPost.mock.calls.filter((c) => c[0] === '/api/agent/runs'),
    ).toHaveLength(1);
    expect(
      mocks.chatsApi.appendMessage.mock.calls.filter((c) => (c[1] as { role: string }).role === 'tool'),
    ).toHaveLength(0);
    expect(
      threadProps().messages.some(
        (m) => m.role === 'tool' && m.tool_call_id === 'call_auto_r' && m.content === 'server executed content',
      ),
    ).toBe(true);
  });

  it('Stage B: server run error event surfaces inline banner without fabricating local assistant rows', async () => {
    let handlers: { onEvent: (e: unknown) => void; onEnd?: (s: string) => void } | null = null;
    mocks.followRun.mockImplementation((_id: string, h: { onEvent: (e: unknown) => void }) => {
      handlers = h as { onEvent: (e: unknown) => void };
      return () => {};
    });
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs') return { run_id: 'run_fail', status: 'running' };
      return {};
    });
    await renderPage();
    await openConv('conv_light');
    await act(async () => {
      threadProps().onDraftChange('go');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(handlers).toBeTruthy());

    await act(async () => {
      handlers!.onEvent({ type: 'error', message: 'model exploded mid-stream' });
      handlers!.onEvent({ type: 'failed' });
      handlers!.onEnd?.('failed');
    });
    await waitFor(() => expect(threadProps().inlineError).toContain('model exploded mid-stream'));
    expect(mocks.chatsApi.appendMessage.mock.calls.some((c) => (c[1] as { role: string }).role === 'assistant')).toBe(false);
    expect(threadProps().streaming).toBe(false);
  });

  it('server-run approvals live in RunApprovalPanel props, never messages, and decide via approveBatch only', async () => {
    let capturedHandlers: Record<string, unknown> | null = null;
    const detach = vi.fn();
    mocks.followRun.mockImplementation((_runId: string, handlers: Record<string, unknown>) => {
      capturedHandlers = handlers as Record<string, unknown>;
      return detach;
    });
    let pendingServer = [
      {
        approval_id: 'ap_srv_1',
        run_id: 'run_srv_1',
        tool: 'write_file',
        summary: 'Write srv.txt',
        arguments: { path: 'srv.txt', content: 'body' },
        risk: 'write',
      },
    ];
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs/run_srv_1') {
        return { id: 'run_srv_1', status: 'running', pending_approvals: pendingServer };
      }
      if (url.startsWith('/api/agent/runs')) {
        return { runs: [] };
      }
      if (url.endsWith('/plan')) return { plan: null };
      return {};
    });
    const batchResponses: unknown[] = [
      {
        results: [
          { approval_id: 'ap_srv_1', resolved: true, applied_decision: 'allow_once', scope_remembered: false },
        ],
      },
    ];
    mocks.apiPost.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/agent/runs/run_srv_1/approve-batch') {
        void body;
        pendingServer = [];
        return batchResponses.shift();
      }
      if (url === '/api/agent/runs') return { run_id: 'run_srv_1', status: 'running' };
      return {};
    });

    await renderPage();
    await openConv('conv_proj');
    await act(async () => {
      threadProps().onDraftChange('write srv.txt');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(capturedHandlers).toBeTruthy());

    await act(async () => {
      (capturedHandlers as unknown as { onEvent: (e: unknown) => void }).onEvent({
        type: 'approval_requested',
        seq: 5,
        approval_id: 'ap_srv_1',
        call_id: 'call_srv_1',
        tool: 'write_file',
        arguments: { path: 'srv.txt', content: 'body' },
        preview: { summary: 'Write srv.txt', risk: 'write', arguments: { path: 'WRONG' } },
      });
    });

    expect(threadProps().serverRunManaged).toBe(true);
    expect(threadProps().messages.some((m) => String(m.id).startsWith('agent-approval-'))).toBe(false);
    expect(threadProps().runApprovalItems.map((i) => i.approvalId)).toContain('ap_srv_1');
    const item = threadProps().runApprovalItems.find((i) => i.approvalId === 'ap_srv_1');
    expect(item?.arguments).toEqual({ path: 'srv.txt', content: 'body' });

    await act(async () => {
      threadProps().onRunApprovalDecide([{ approval_id: 'ap_srv_1', decision: 'allow_session' }]);
    });
    await waitFor(() => expect(threadProps().runApprovalItems).toHaveLength(0));

    const batchCall = mocks.apiPost.mock.calls.find(
      (c) => c[0] === '/api/agent/runs/run_srv_1/approve-batch',
    );
    expect(batchCall).toBeTruthy();
    expect(batchCall?.[1]).toEqual({
      decisions: [{ approval_id: 'ap_srv_1', decision: 'allow_session' }],
    });
    expect(mocks.toast.info).toHaveBeenCalled();
    expect(mocks.streamStub.executeTool).not.toHaveBeenCalled();
  });

  it('Stage B: ChatThread is not given legacy local session-allow or auto-budget handlers', async () => {
    await renderPage();
    await openConv('conv_light');
    const raw = mocks.capture.thread as Record<string, unknown>;
    expect(raw.serverRunManaged).toBe(true);
    expect(raw.onSessionAllowTool).toBeUndefined();
    expect(raw.sessionAllowedTools).toBeUndefined();
  });

  it('queued item carries conversationId and drains back to its OWN conversation after user switches away', async () => {
    let firstHandlers: { onEvent: (e: unknown) => void; onEnd?: (s: string) => void } | null = null;
    let runSeq = 0;
    mocks.apiPost.mockImplementation(async (url: string) => {
      if (url === '/api/agent/runs') {
        runSeq += 1;
        return { run_id: `run_q_${runSeq}`, status: 'running' };
      }
      return {};
    });
    mocks.followRun.mockImplementation((_id: string, h: { onEvent: (e: unknown) => void }) => {
      if (!firstHandlers) firstHandlers = h as { onEvent: (e: unknown) => void };
      return () => {};
    });

    await renderPage();
    await openConv('conv_light');
    await act(async () => {
      threadProps().onDraftChange('first slow message');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    await waitFor(() => expect(runSeq).toBe(1));
    await waitFor(() => expect(threadProps().streaming).toBe(true));

    await act(async () => {
      threadProps().onDraftChange('queued while busy');
    });
    await act(async () => {
      await threadProps().onSend([]);
    });
    // While busy with a server run, queued user message is NOT persisted immediately.
    expect(
      mocks.chatsApi.appendMessage.mock.calls.some((c) => (c[1] as { content: string }).content === 'queued while busy'),
    ).toBe(false);

    // Switch to a different conversation BEFORE the first server run finishes.
    await act(async () => {
      mocks.capture.sidebar!.onSelect('conv_other');
    });
    await waitFor(() => expect(threadProps().messages).toEqual([]));

    // Finish run_q_1 on the server stream while viewing conv_other.
    await act(async () => {
      firstHandlers!.onEvent({ type: 'done' });
      firstHandlers!.onEnd?.('done');
    });

    await waitFor(() => {
      expect(
        mocks.chatsApi.appendMessage.mock.calls.some(
          (c) =>
            c[0] === 'conv_light' &&
            (c[1] as { role: string; content: string }).role === 'user' &&
            (c[1] as { content: string }).content === 'queued while busy',
        ),
      ).toBe(true);
    });
    await waitFor(() => expect(runSeq).toBe(2));
    const secondStart = mocks.apiPost.mock.calls.filter((c) => c[0] === '/api/agent/runs')[1]?.[1] as {
      conversation_id: string;
    };
    expect(secondStart.conversation_id).toBe('conv_light');
    // It was NEVER appended to conv_other.
    expect(
      mocks.chatsApi.appendMessage.mock.calls.some(
        (c) => c[0] === 'conv_other' && (c[1] as { content: string }).content === 'queued while busy',
      ),
    ).toBe(false);
  });

  it('switching conversations detaches SSE view without cancelling the server run; Stop only cancels active conversation', async () => {
    const detach = vi.fn();
    mocks.followRun.mockImplementation(() => detach);
    mocks.apiGet.mockImplementation(async (url: string) => {
      if (url.startsWith('/api/agent/runs?conversation_id=conv_proj') || url.includes('conv_proj')) {
        if (url.includes('/plan')) return { plan: null };
        return {
          runs: [
            { id: 'run_live_proj', status: 'running', last_seq: 7, pending_approvals: [] },
          ],
        };
      }
      if (url.endsWith('/plan')) return { plan: null };
      return {};
    });
    await renderPage();
    await openConv('conv_proj');
    await waitFor(() => expect(mocks.followRun).toHaveBeenCalled());

    // Switch to an unrelated lightweight conversation: must NOT POST /cancel.
    await act(async () => {
      mocks.capture.sidebar!.onSelect('conv_other');
    });
    await waitFor(() => expect(mocks.chatsApi.detail).toHaveBeenCalledWith('conv_other'));
    const cancelCalls = mocks.apiPost.mock.calls.filter((c) => String(c[0]).endsWith('/cancel'));
    expect(cancelCalls).toHaveLength(0);

    // Stop on conv_other (no run on conv_other) must not cancel run_live_proj.
    await act(async () => {
      threadProps().onStop();
    });
    expect(
      mocks.apiPost.mock.calls.filter((c) => c[0] === '/api/agent/runs/run_live_proj/cancel'),
    ).toHaveLength(0);
  });
});
