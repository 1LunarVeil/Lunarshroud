import { TextEncoder } from 'node:util';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiDelete: vi.fn(),
  apiGetText: vi.fn(),
  ensureBackendSession: vi.fn(),
}));

vi.mock('@/lib/api/client', () => ({
  apiGet: api.apiGet,
  apiPost: api.apiPost,
  apiDelete: api.apiDelete,
  apiGetText: api.apiGetText,
  ensureBackendSession: api.ensureBackendSession,
}));

import { agentApi, followRun, type AgentEvent, type StartRunInput } from '@/lib/agent/client';

const READ_CALL = {
  id: 'call_1',
  type: 'function' as const,
  function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
};

function sse(frames: readonly unknown[], status = 200): Response {
  const text = frames.map((frame) => `data: ${JSON.stringify(frame)}\n\n`).join('');
  return new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(text));
        controller.close();
      },
    }),
    { status, headers: { 'Content-Type': 'text/event-stream' } },
  );
}

beforeEach(() => {
  api.apiGet.mockReset();
  api.apiPost.mockReset();
  api.apiDelete.mockReset();
  api.apiGetText.mockReset();
  api.ensureBackendSession.mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('agentApi.start request body (P4 0A/0B)', () => {
  it('sends chat-sourced top-level fields, tool history, and no client-built allow-list', async () => {
    api.apiPost.mockResolvedValue({ run_id: 'run_1', status: 'running' });
    const input: StartRunInput = {
      conversationId: 'conv_1',
      instanceId: 'inst_1',
      root: 'D:/project',
      messages: [
        { role: 'user', content: 'read a.txt' },
        { role: 'assistant', content: '', tool_calls: [READ_CALL] },
        { role: 'tool', content: 'file body', tool_call_id: 'call_1' },
        { role: 'user', content: 'summarize' },
      ],
      params: { temperature: 0.2 },
      systemPrompt: 'be brief',
      knowledgeBaseIds: ['kb_1', 'kb_2'],
      memory: true,
      memoryScope: 'project:proj_1',
      skillId: 'skill_fixed',
      thinking: 'off',
      permissionLevel: 'request',
      mcpServerIds: ['mcp_1'],
    };

    await expect(agentApi.start(input)).resolves.toEqual({ run_id: 'run_1', status: 'running' });

    expect(api.apiPost).toHaveBeenCalledTimes(1);
    const [url, body] = api.apiPost.mock.calls[0] as [string, Record<string, unknown>];
    expect(url).toBe('/api/agent/runs');
    expect(body).toMatchObject({
      conversation_id: 'conv_1',
      instance_id: 'inst_1',
      root: 'D:/project',
      params: { temperature: 0.2 },
      system_prompt: 'be brief',
      knowledge_base_ids: ['kb_1', 'kb_2'],
      memory: true,
      memory_scope: 'project:proj_1',
      skill_id: 'skill_fixed',
      thinking: 'off',
      permission_level: 'request',
      mcp_server_ids: ['mcp_1'],
      messages: input.messages,
    });
    expect(body).not.toHaveProperty('allowed_tools');
    expect(body).not.toHaveProperty('enabled_tools');
  });

  it('sends empty/false/auto option values when the conversation selected none', async () => {
    api.apiPost.mockResolvedValue({ run_id: 'run_2', status: 'running' });
    await agentApi.start({
      conversationId: 'conv_2',
      instanceId: 'inst_1',
      root: 'D:/project',
      messages: [{ role: 'user', content: 'hi' }],
      knowledgeBaseIds: [],
      memory: false,
      thinking: 'auto',
    });

    const [, body] = api.apiPost.mock.calls[0] as [string, Record<string, unknown>];
    expect(body).toMatchObject({ knowledge_base_ids: [], memory: false, thinking: 'auto' });
    expect(body).not.toHaveProperty('memory_scope');
    expect(body).not.toHaveProperty('skill_id');
  });
});

describe('agentApi.latestPlan', () => {
  it('reads the conversation latest plan endpoint', async () => {
    api.apiGet.mockResolvedValue({ plan: null });
    await expect(agentApi.latestPlan('conv 1')).resolves.toEqual({ plan: null });
    expect(api.apiGet).toHaveBeenCalledWith('/api/agent/conversations/conv%201/plan');
  });
});

describe('agentApi.start explicit model binding (P4 Phase 6)', () => {
  it('omits instance_id and sends model/model_key when only the conversation binding is available', async () => {
    api.apiPost.mockResolvedValue({ run_id: 'run_bound', status: 'running' });
    await agentApi.start({
      conversationId: 'conv_bound',
      model: 'D:/models/bound.gguf',
      modelKey: 'bound-key',
      root: 'D:/project',
      messages: [{ role: 'user', content: 'hi' }],
    });

    const [, body] = api.apiPost.mock.calls[0] as [string, Record<string, unknown>];
    expect(body).toMatchObject({ model: 'D:/models/bound.gguf', model_key: 'bound-key' });
    expect(body).not.toHaveProperty('instance_id');
  });

  it('does not send empty model fields and keeps the legacy instance_id shape', async () => {
    api.apiPost.mockResolvedValue({ run_id: 'run_inst', status: 'running' });
    await agentApi.start({
      conversationId: 'conv_inst',
      instanceId: 'inst_1',
      model: '   ',
      modelKey: null,
      root: 'D:/project',
      messages: [{ role: 'user', content: 'hi' }],
    });

    const [, body] = api.apiPost.mock.calls[0] as [string, Record<string, unknown>];
    expect(body.instance_id).toBe('inst_1');
    expect(body).not.toHaveProperty('model');
    expect(body).not.toHaveProperty('model_key');
  });
});

describe('agentApi notifications, cache, artifacts and resume (P4 Phase 2–6)', () => {
  it('builds the notifications query only from provided parameters', async () => {
    api.apiGet.mockResolvedValue({
      notifications: [],
      pending_approvals: [],
      unread_count: 0,
      cursor: 0,
    });
    await agentApi.notifications();
    await agentApi.notifications({ after: 5, limit: 20 });
    await agentApi.notifications({
      limit: 200,
      unreadOnly: true,
      conversationId: 'conv/1',
    });
    expect(api.apiGet).toHaveBeenNthCalledWith(1, '/api/agent/notifications');
    expect(api.apiGet).toHaveBeenNthCalledWith(2, '/api/agent/notifications?after=5&limit=20');
    expect(api.apiGet).toHaveBeenNthCalledWith(
      3,
      '/api/agent/notifications?limit=200&unread_only=true&conversation_id=conv%2F1',
    );
  });

  it('sends ids and/or conversation_id in the read-notifications body', async () => {
    api.apiPost.mockResolvedValue({ marked: 1 });
    await agentApi.readNotifications({ conversationId: 'conv_1' });
    await agentApi.readNotifications({ ids: [3, 4] });
    expect(api.apiPost).toHaveBeenNthCalledWith(1, '/api/agent/notifications/read', {
      conversation_id: 'conv_1',
    });
    expect(api.apiPost).toHaveBeenNthCalledWith(2, '/api/agent/notifications/read', {
      ids: [3, 4],
    });
  });

  it('reads cache status, clears the cache with an optional conversation scope, and fetches artifact text', async () => {
    const status = {
      root: 'D:/data/agent-cache',
      used_bytes: 10,
      quota_bytes: 20,
      warn_bytes: 15,
      warning: false,
      artifact_count: 1,
      remaining_bytes: 10,
      max_artifact_bytes: 8,
    };
    api.apiGet.mockResolvedValue(status);
    await expect(agentApi.cacheStatus()).resolves.toEqual(status);
    expect(api.apiGet).toHaveBeenCalledWith('/api/agent/cache/status');

    api.apiDelete.mockResolvedValue({ deleted: 1, freed_bytes: 10 });
    await expect(agentApi.clearCache()).resolves.toEqual({ deleted: 1, freed_bytes: 10 });
    await agentApi.clearCache('conv/1');
    expect(api.apiDelete).toHaveBeenNthCalledWith(1, '/api/agent/cache');
    expect(api.apiDelete).toHaveBeenNthCalledWith(2, '/api/agent/cache?conversation_id=conv%2F1');

    api.apiGetText.mockResolvedValue('full output');
    await expect(agentApi.artifact('art_0123456789abcdef0123456789abcdef')).resolves.toBe('full output');
    expect(api.apiGetText).toHaveBeenCalledWith(
      '/api/agent/artifacts/art_0123456789abcdef0123456789abcdef',
    );
  });

  it('posts resume with an empty body to the encoded run route', async () => {
    api.apiPost.mockResolvedValue({ run_id: 'run_new', status: 'running', restarted_from: 'run 1' });
    await expect(agentApi.resume('run 1')).resolves.toEqual({
      run_id: 'run_new',
      status: 'running',
      restarted_from: 'run 1',
    });
    expect(api.apiPost).toHaveBeenCalledWith('/api/agent/runs/run%201/resume', {});
  });
});

describe('followRun over SSE (P4 0C)', () => {
  it('passes gap frames to onEvent without advancing the cursor and still dispatches later events', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        sse([
          {
            seq: 5,
            at: 1,
            type: 'assistant_message',
            content: 'old',
            reasoning: '',
            tool_calls: [],
          },
          { type: 'gap', requested_after: 2, earliest_seq: 6, trimmed_before: 6, last_seq: 9 },
        ]),
      )
      .mockResolvedValueOnce(
        sse([
          {
            seq: 8,
            at: 2,
            type: 'approval_requested',
            approval_id: 'apr_8',
            tool: 'write_file',
            preview: { summary: 'Write a.txt', risk: 'write' },
          },
          { seq: 9, at: 3, type: 'plan_proposed', goal: 'g', steps: ['a'] },
          { type: 'end', status: 'done' },
        ]),
      );
    vi.stubGlobal('fetch', fetchMock);

    const events: AgentEvent[] = [];
    const errors: string[] = [];
    const ends: string[] = [];
    followRun(
      'run_gap',
      {
        onEvent: (event) => events.push(event),
        onEnd: (status) => ends.push(status),
        onTransportError: (message) => errors.push(message),
      },
      { baseUrl: 'http://backend.test', token: 'token', after: 2 },
    );

    await vi.waitFor(() => expect(ends).toEqual(['done']), { timeout: 3000 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const firstUrl = String(fetchMock.mock.calls[0]?.[0]);
    const secondUrl = String(fetchMock.mock.calls[1]?.[0]);
    expect(firstUrl).toBe('http://backend.test/api/agent/runs/run_gap/events?after=2');
    // The gap frame has no seq: reconnecting must resume from the last real event.
    expect(secondUrl).toBe('http://backend.test/api/agent/runs/run_gap/events?after=5');
    expect(events.map((event) => event.type)).toEqual([
      'assistant_message',
      'gap',
      'approval_requested',
      'plan_proposed',
    ]);
    expect(events[1]?.seq).toBeUndefined();
    expect(errors).toEqual([]);
  });

  it('calls onTransportError with a readable message when retries are exhausted', async () => {
    vi.useFakeTimers();
    // Four consecutive failures with **no** events received: the initial attempt
    // plus three retries, then the transport error. A connection that delivered
    // events resets this budget (next test).
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(new Response('unavailable', { status: 500 })),
    );
    vi.stubGlobal('fetch', fetchMock);
    const errors: string[] = [];
    followRun(
      'run_stuck',
      { onEvent: () => {}, onTransportError: (message) => errors.push(message) },
      { baseUrl: 'http://backend.test', token: 'token' },
    );

    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchMock).toHaveBeenCalledTimes(4); // initial attempt + three retries
    expect(errors).toHaveLength(1);
    expect(errors[0]).toMatch(/stream/i);
    expect(errors[0]).not.toBe('');
  });

  it('resets the retry budget after each connection that delivered events', async () => {
    vi.useFakeTimers();
    // Six healthy connections drop without an `end` after delivering a delta; the
    // seventh delivers the end frame. The old lifetime counter gave up on the 4th
    // connection and never saw the end (audit D9-1).
    let call = 0;
    const fetchMock = vi.fn().mockImplementation(() => {
      call += 1;
      if (call >= 7) {
        return Promise.resolve(
          sse([
            { seq: call, at: call, type: 'assistant_delta', kind: 'content', text: `d${call}` },
            { type: 'end', status: 'done' },
          ]),
        );
      }
      return Promise.resolve(
        sse([{ seq: call, at: call, type: 'assistant_delta', kind: 'content', text: `d${call}` }]),
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    const events: AgentEvent[] = [];
    const errors: string[] = [];
    const ends: string[] = [];
    followRun(
      'run_flaky',
      {
        onEvent: (event) => events.push(event),
        onEnd: (status) => ends.push(status),
        onTransportError: (message) => errors.push(message),
      },
      { baseUrl: 'http://backend.test', token: 'token' },
    );

    await vi.advanceTimersByTimeAsync(10_000);
    expect(ends).toEqual(['done']);
    expect(errors).toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(7);
    expect(events).toHaveLength(7);
    expect(events.map((event) => event.seq)).toEqual([1, 2, 3, 4, 5, 6, 7]);
  });

  it('reports a 4xx response immediately as a transport error without retrying', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('not found', { status: 404 }));
    vi.stubGlobal('fetch', fetchMock);
    const errors: string[] = [];
    followRun(
      'run_missing',
      { onEvent: () => {}, onTransportError: (message) => errors.push(message) },
      { baseUrl: 'http://backend.test', token: 'token' },
    );
    await vi.waitFor(() => expect(errors).toHaveLength(1));
    expect(errors[0]).toContain('404');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('treats a successful end frame as completion, not an error', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        sse([
          {
            seq: 1,
            at: 1,
            type: 'assistant_message',
            content: 'hi',
            reasoning: '',
            tool_calls: [],
          },
          { type: 'end', status: 'done' },
        ]),
      ),
    );
    const events: AgentEvent[] = [];
    const ends: string[] = [];
    const errors: string[] = [];
    followRun(
      'run_ok',
      {
        onEvent: (event) => events.push(event),
        onEnd: (status) => ends.push(status),
        onTransportError: (message) => errors.push(message),
      },
      { baseUrl: 'http://backend.test', token: 'token' },
    );
    await vi.waitFor(() => expect(ends).toEqual(['done']));
    expect(events.map((event) => event.type)).toEqual(['assistant_message']);
    expect(errors).toEqual([]);
  });

  it('does not report a transport error when the caller aborts', async () => {
    const controller = new AbortController();
    const fetchMock = vi.fn().mockImplementation(
      (_url: string, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () =>
            reject(Object.assign(new Error('aborted'), { name: 'AbortError' })),
          );
        }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const errors: string[] = [];
    followRun(
      'run_abort',
      { onEvent: () => {}, onTransportError: (message) => errors.push(message) },
      { baseUrl: 'http://backend.test', token: 'token', signal: controller.signal },
    );
    controller.abort();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(errors).toEqual([]);
  });
});
