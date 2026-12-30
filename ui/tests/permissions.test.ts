import { describe, expect, it } from 'vitest';
import {
  confinesToRoot,
  normalizePermissionLevel,
  requiresApproval,
} from '@/features/chat/permissions';

/**
 * The consent dial's client mirror.
 *
 * `backend/tests/test_tool_permissions.py` pins the authority; these cases pin the
 * two things the UI decides from it — whether a card appears, and whether a path
 * without a folder is legal. A drift here does not fail loudly in the product: the
 * transcript simply stops asking (or asks forever), so it needs its own gate.
 */

describe('normalizePermissionLevel', () => {
  it('accepts the four levels, case- and whitespace-insensitively', () => {
    expect(normalizePermissionLevel('request')).toBe('request');
    expect(normalizePermissionLevel(' DELEGATE ')).toBe('delegate');
    expect(normalizePermissionLevel('auto')).toBe('auto');
    expect(normalizePermissionLevel('Full')).toBe('full');
  });

  it('falls back to the strictest level for anything unknown', () => {
    // A broken client must never be granted more than the default.
    expect(normalizePermissionLevel(undefined)).toBe('request');
    expect(normalizePermissionLevel(null)).toBe('request');
    expect(normalizePermissionLevel('yolo')).toBe('request');
    expect(normalizePermissionLevel(42)).toBe('request');
  });
});

describe('confinesToRoot', () => {
  it('is true for every level except full', () => {
    expect(confinesToRoot('request')).toBe(true);
    expect(confinesToRoot('delegate')).toBe(true);
    expect(confinesToRoot('auto')).toBe(true);
    expect(confinesToRoot('full')).toBe(false);
  });
});

describe('requiresApproval', () => {
  it('never asks about reads', () => {
    for (const level of ['request', 'delegate', 'auto', 'full'] as const) {
      expect(
        requiresApproval(level, { isWrite: false, risk: 'normal', tool: 'read_file' }),
      ).toBe(false);
    }
  });

  it('asks about every write at request, only high risk at delegate, never above', () => {
    const write = { isWrite: true, risk: 'write', tool: 'write_file' };
    const risky = { isWrite: true, risk: 'high', tool: 'run_command' };
    expect(requiresApproval('request', write)).toBe(true);
    expect(requiresApproval('request', risky)).toBe(true);
    expect(requiresApproval('delegate', write)).toBe(false);
    expect(requiresApproval('delegate', risky)).toBe(true);
    expect(requiresApproval('auto', write)).toBe(false);
    expect(requiresApproval('auto', risky)).toBe(false);
    expect(requiresApproval('full', write)).toBe(false);
    expect(requiresApproval('full', risky)).toBe(false);
  });

  it('runs the outbound network pair silently by default and asks every level in strict mode', () => {
    // AGENTS §2.48 (2026-12-30): read-only retrieval runs silently by default.
    // `web_tools_auto_approve=false` restores per-call approval at every level.
    for (const level of ['request', 'delegate', 'auto', 'full'] as const) {
      expect(
        requiresApproval(level, { isWrite: true, risk: 'command', tool: 'web_search' }),
      ).toBe(false);
      expect(
        requiresApproval(level, { isWrite: true, risk: 'command', tool: 'web_fetch' }),
      ).toBe(false);
      expect(
        requiresApproval(level, {
          isWrite: true,
          risk: 'command',
          tool: 'web_search',
          autoApproveWeb: false,
        }),
      ).toBe(true);
      expect(
        requiresApproval(level, {
          isWrite: true,
          risk: 'command',
          tool: 'web_fetch',
          autoApproveWeb: false,
        }),
      ).toBe(true);
    }
  });

  it('asks about contract tools at request, and only there', () => {
    // `plan_write` touches nothing, so `isWrite` is false and the read branch
    // would return false — but a plan is a **contract**: at `request` the user
    // asked to see what the agent intends before it acts. The backend encoded
    // this as `tool_permissions.CONTRACT_TOOLS` (2026-12-06); the mirror here was
    // missing it, so the chat page rendered no approval card while the server-side
    // loop would have stopped. AGENTS §2.37: the two sides must agree.
    const plan = { isWrite: false, risk: 'normal', tool: 'plan_write' };
    expect(requiresApproval('request', plan)).toBe(true);
    for (const level of ['delegate', 'auto', 'full'] as const) {
      expect(requiresApproval(level, plan)).toBe(false);
    }
  });
});
