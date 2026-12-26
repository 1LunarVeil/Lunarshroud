import { beforeEach, describe, expect, it, vi } from 'vitest';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const http = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiDelete: vi.fn(),
  apiGetText: vi.fn(),
  ensureBackendSession: vi.fn(),
}));

vi.mock('@/lib/api/client', () => ({
  apiGet: http.apiGet,
  apiPost: http.apiPost,
  apiDelete: http.apiDelete,
  apiGetText: http.apiGetText,
  ensureBackendSession: http.ensureBackendSession,
  pickPath: vi.fn(),
}));



import {
  agentApi,
  type AgentApproveBatchResult,
  type RunPendingApproval,
} from '@/lib/agent/client';
import { chatApi } from '@/lib/api';
import type { ChatMessage, ChatToolCall } from '@/lib/api/types';
import {
  appendUniqueMessage,
  canSessionAllowToolName,
  findToolResultMessage,
  sanitizeOutboundMessages,
  unansweredToolCallIds,
} from '@/features/chat/settings';
import {
  clearRunApprovalItems,
  dispatchRunEvent,
  removeRunApprovals,
  replaceRunApprovalItems,
  upsertRunApprovalItem,
  type RunApprovalItem,
} from '@/features/chat/projectRun';
import { canSessionAllowToolName as canSessionAllowNameAlias } from '@/features/chat/settings';
import { isRunningInstance, selectRunningChatInstance } from '@/features/chat/instanceSelection';
import { canBatchSessionAllow } from '@/components/chat/RunApprovalPanel';

/* -------------------------------------------------------------------------- */
/* §2.41 / §2.46 hand-written API contract reconciliation (types, no index sig) */
/* -------------------------------------------------------------------------- */

type HasIndexSignature<T> = string extends keyof T ? true : false;
type AssertFalse<T extends false> = T;

export type RunPendingHasNoIndexSignature = AssertFalse<HasIndexSignature<RunPendingApproval>>;
export type BatchItemHasNoIndexSignature = AssertFalse<
  HasIndexSignature<NonNullable<AgentApproveBatchResult['results']>[number]>
>;

// Contract §1.1 keys must all be present on RunPendingApproval.
type _PendingRequiredContractKeys =
  Pick<RunPendingApproval, 'approval_id' | 'run_id' | 'tool' | 'summary' | 'arguments' | 'risk'> extends {
    approval_id: string;
    run_id: string;
    tool: string;
    summary: string;
    arguments: Record<string, unknown>;
    risk: string;
  }
    ? true
    : never;

const contractKeyCheck: _PendingRequiredContractKeys = true;

function bodyTypeCheck() {
  // Compile-time proof that chatApi.executeTool accepts the gate context fields.
  const sample: Parameters<typeof chatApi.executeTool>[0] = {
    name: 'write_file',
    arguments: { path: 'a.txt' },
    root: 'D:/work',
    conversation_id: 'conv_1',
    enabled_tools: [],
    enabled_mcp_servers: [],
    permission_level: 'request',
  };
  return sample;
}

/* -------------------------------------------------------------------------- */
/* Fixtures                                                                    */
/* -------------------------------------------------------------------------- */

let seq = 0;
function row(partial: Partial<ChatMessage> & Pick<ChatMessage, 'role'>): ChatMessage {
  seq += 1;
  return {
    id: `m_${seq}`,
    conversation_id: 'conv_1',
    content: '',
    reasoning: '',
    tool_call_id: null,
    stats: {},
    created_at: seq,
    attachments: [],
    ...partial,
  };
}

function call(id: string, name = 'read_file', args = '{"path":"a.txt"}'): ChatToolCall {
  return { id, type: 'function', function: { name, arguments: args } };
}

describe('lightweight tool pairing & outbound hygiene', () => {
  it('unansweredToolCallIds finds only unpaired calls of the last tool-calling assistant', () => {
    const a1 = row({ role: 'assistant', stats: { tool_calls: [call('old_1')] } });
    const t1 = row({ role: 'tool', tool_call_id: 'old_1', content: 'ok' });
    const a2 = row({
      role: 'assistant',
      stats: { tool_calls: [call('c1'), call('c2'), call('c3')] },
    });
    const t2 = row({ role: 'tool', tool_call_id: 'c2', content: 'res2' });
    const orphanBefore = row({ role: 'tool', tool_call_id: 'other_conv', content: 'x' });
    const messages = [a1, t1, a2, orphanBefore, t2];
    expect(unansweredToolCallIds(messages)).toEqual(['c1', 'c3']);
    expect(unansweredToolCallIds([...messages, row({ role: 'tool', tool_call_id: 'c1', content: 'r1' })])).toEqual([
      'c3',
    ]);
    // Explicit target assistant overrides last-tool-assistant selection.
    expect(unansweredToolCallIds(messages, a1)).toEqual([]);
  });

  it('findToolResultMessage and appendUniqueMessage make tool rows idempotent by call id', () => {
    const existing = row({ role: 'tool', tool_call_id: 'c1', content: 'first' });
    expect(findToolResultMessage([existing], 'c1')).toBe(existing);
    expect(findToolResultMessage([existing], '')).toBeUndefined();
    const appended = appendUniqueMessage([existing], row({ role: 'tool', tool_call_id: 'c1', content: 'second' }));
    expect(appended).toHaveLength(1);
    expect(appended[0]?.content).toBe('first');
  });

  it('sanitizeOutboundMessages drops approvalPreview rows, orphan/duplicate tool rows and unanswered calls', () => {
    const fakeApproval = row({
      role: 'assistant',
      stats: { approvalPreview: true },
    });
    const orphanTool = row({ role: 'tool', tool_call_id: 'orphan', content: 'orphan' });
    const assistant = row({
      role: 'assistant',
      content: 'Reading now',
      reasoning: 'think',
      stats: { tool_calls: [call('c1'), call('c2')] },
    });
    const result1 = row({ role: 'tool', tool_call_id: 'c1', content: 'r1' });
    const dupResult1 = row({ role: 'tool', tool_call_id: 'c1', content: 'dup' });
    const unansweredOnly = row({
      role: 'assistant',
      content: '',
      stats: { tool_calls: [call('never_done')] },
    });
    const textOnlyAfterDrop = row({
      role: 'assistant',
      content: 'Partial preamble',
      stats: { tool_calls: [call('never2')] },
    });
    const trailingOrphan = row({ role: 'tool', tool_call_id: 'never_done', content: 'late' });

    const out = sanitizeOutboundMessages([
      row({ role: 'user', content: 'hi' }),
      fakeApproval,
      orphanTool,
      assistant,
      result1,
      dupResult1,
      unansweredOnly,
      textOnlyAfterDrop,
      trailingOrphan,
    ]);

    expect(out).toEqual([
      { role: 'user', content: 'hi' },
      {
        role: 'assistant',
        content: 'Reading now',
        reasoning: 'think',
        tool_calls: [call('c1')],
      },
      { role: 'tool', content: 'r1', tool_call_id: 'c1' },
      { role: 'assistant', content: 'Partial preamble' },
    ]);
    // Every emitted tool row follows an assistant declaring that exact tool_call id.
    for (let i = 0; i < out.length; i += 1) {
      if (out[i]?.role !== 'tool') continue;
      const prev = out[i - 1] as { tool_calls?: ChatToolCall[]; role: string } | undefined;
      const pairedInGroup =
        prev?.role === 'assistant' &&
        prev.tool_calls?.some((tc) => tc.id === out[i]?.tool_call_id);
      const followsToolRow = prev?.role === 'tool';
      expect(pairedInGroup || followsToolRow).toBe(true);
    }
  });
});

describe('canSessionAllowToolName and instance readiness gates', () => {
  it('limits session trust to routine directory writes with a non-blank toolRoot', () => {
    for (const tool of ['write_file', 'edit_file', 'create_directory']) {
      expect(canSessionAllowToolName(tool, 'D:/root')).toBe(true);
      expect(canSessionAllowToolName(tool, null)).toBe(false);
      expect(canSessionAllowToolName(tool, '   ')).toBe(false);
    }
    for (const tool of ['run_command', 'read_file', 'web_search', 'web_fetch', 'mcp__srv__write']) {
      expect(canSessionAllowToolName(tool, 'D:/root')).toBe(false);
    }
    expect(canSessionAllowNameAlias).toBe(canSessionAllowToolName);
  });

  it('only status === running counts as ready; starting is not ready', () => {
    const starting = { id: 's1', status: 'starting' };
    const running = { id: 'r1', status: 'running' };
    expect(isRunningInstance(starting)).toBe(false);
    expect(isRunningInstance(running)).toBe(true);
    expect(selectRunningChatInstance({ instances: [starting] })).toBeNull();
    expect(selectRunningChatInstance({ instances: [running], conversationInstanceId: 'r1' })?.id).toBe('r1');
  });
});

describe('server run approval items and events', () => {
  it('maps terminal events to onEnd and never treats approvals as transcript text', () => {
    const ends: string[] = [];
    for (const type of ['done', 'failed', 'cancelled']) {
      dispatchRunEvent({ type }, { onEnd: (status) => ends.push(status) });
    }
    expect(ends).toEqual(['done', 'failed', 'cancelled']);
  });

  it('keeps per-run approval buckets isolated and supports hydration replacement', () => {
    const item = (id: string, runId: string): RunApprovalItem => ({
      approvalId: id,
      runId,
      tool: 'write_file',
      summary: id,
      arguments: { path: `${id}.txt` },
      risk: 'write',
    });
    let map = upsertRunApprovalItem({}, item('a', 'r1'));
    map = upsertRunApprovalItem(map, item('b', 'r2'));
    const replaced = replaceRunApprovalItems(map, 'r1', [
      {
        approval_id: 'c',
        run_id: 'r1',
        tool: 'run_command',
        summary: 'cmd',
        arguments: { command: 'echo hi' },
        risk: 'command',
      },
    ]);
    expect(Object.keys(replaced.r1 ?? {})).toEqual(['c']);
    expect(replaced.r2?.b?.approvalId).toBe('b');
    const removed = removeRunApprovals(replaced, 'r2', () => true);
    expect(removed.r2).toEqual({});
    expect(removed.r1).toBeDefined();
    expect(clearRunApprovalItems(removed, 'r1').r1).toBeUndefined();
  });

  it('canBatchSessionAllow only grants routine non-high-risk directory writes', () => {
    const base = { approvalId: 'a', runId: 'r', summary: '', arguments: {} };
    expect(canBatchSessionAllow({ ...base, tool: 'write_file', risk: 'write' })).toBe(true);
    expect(canBatchSessionAllow({ ...base, tool: 'edit_file', risk: 'normal' })).toBe(true);
    expect(canBatchSessionAllow({ ...base, tool: 'write_file', risk: 'high' })).toBe(false);
    expect(canBatchSessionAllow({ ...base, tool: 'run_command', risk: 'command' })).toBe(false);
  });
});

describe('agentApi run hydration and approval endpoints', () => {
  beforeEach(() => {
    http.apiGet.mockReset();
    http.apiPost.mockReset();
  });

  it('getRun reads GET /api/agent/runs/{id} and exposes pending_approvals', async () => {
    const snapshot = {
      id: 'run_42',
      status: 'running',
      pending_approvals: [
        {
          approval_id: 'ap1',
          run_id: 'run_42',
          tool: 'write_file',
          summary: 'Write a.txt',
          arguments: { path: 'a.txt' },
          risk: 'write',
        },
      ],
    };
    http.apiGet.mockResolvedValue(snapshot);
    const got = await agentApi.getRun('run_42');
    expect(http.apiGet).toHaveBeenCalledWith('/api/agent/runs/run_42');
    expect(got.pending_approvals?.[0]?.approval_id).toBe('ap1');
  });

  it('approveBatch posts decisions to approve-batch and returns results verbatim', async () => {
    const response: AgentApproveBatchResult = {
      results: [
        { approval_id: 'ap1', resolved: true, applied_decision: 'allow_once', scope_remembered: false },
        { approval_id: 'ap2', resolved: false, error: 'already resolved' },
      ],
    };
    http.apiPost.mockResolvedValue(response);
    const decisions = [
      { approval_id: 'ap1', decision: 'allow_session' as const },
      { approval_id: 'ap2', decision: 'deny' as const },
    ];
    const got = await agentApi.approveBatch('run_42', decisions);
    expect(http.apiPost).toHaveBeenCalledWith('/api/agent/runs/run_42/approve-batch', { decisions });
    expect(got.results?.[0]?.applied_decision).toBe('allow_once');
  });

  it('chatApi.executeTool type and source contract carry conversation_id and enabled_tools', async () => {
    expect(contractKeyCheck).toBe(true);
    expect(bodyTypeCheck().enabled_tools).toEqual([]);
    const { readFileSync } = await import('node:fs');
    const { resolve } = await import('node:path');
    const source = readFileSync(resolve(process.cwd(), 'src/lib/api/index.ts'), 'utf-8');
    const execStart = source.indexOf('executeTool:');
    expect(execStart).toBeGreaterThan(0);
    const slice = source.slice(execStart, execStart + 700);
    expect(slice).toContain('conversation_id?: string;');
    expect(slice).toContain('enabled_tools?: string[];');
    expect(slice).toContain('enabled_mcp_servers?: string[];');
  });
});
