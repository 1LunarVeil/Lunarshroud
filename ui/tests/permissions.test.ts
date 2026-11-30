import { describe, expect, it } from 'vitest';
import {
  confinesToRoot,
  normalizePermissionLevel,
  requiresApproval,
} from '@/features/chat/permissions';
import { chatToolDeclarations } from '@/lib/ported/chatTools';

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

  it('always asks about the outbound network pair, at every level', () => {
    // AGENTS §2.48: search/fetch are the product's only egress. A standing grant
    // would make "where did my query go" unanswerable, so this is not a dial.
    for (const level of ['request', 'delegate', 'auto', 'full'] as const) {
      expect(
        requiresApproval(level, { isWrite: true, risk: 'command', tool: 'web_search' }),
      ).toBe(true);
      expect(
        requiresApproval(level, { isWrite: true, risk: 'command', tool: 'web_fetch' }),
      ).toBe(true);
    }
  });
});

describe('chatToolDeclarations without a folder', () => {
  it('still declares the rootless set when web search is on', () => {
    // Before this, a chat with no folder got an empty declaration set — which
    // silently disabled search, memory and thinking while the search pill still
    // looked usable.
    const declarations = chatToolDeclarations({
      toolRoot: '',
      webSearchEnabled: true,
      webSearchConfigured: true,
    });
    const names = declarations.map((item) => item.function.name);
    expect(names).toContain('web_search');
    expect(names).toContain('memory_read_notes');
    expect(names).toContain('sequential_thinking');
    // The filesystem/command tools still require the folder.
    expect(names).not.toContain('write_file');
    expect(names).not.toContain('run_command');
  });

  it('declares nothing without a folder when the network gate is closed', () => {
    const declarations = chatToolDeclarations({
      toolRoot: '',
      webSearchEnabled: false,
      webSearchConfigured: true,
    });
    expect(declarations).toEqual([]);
  });

  it('declares everything when a folder is set', () => {
    const declarations = chatToolDeclarations({
      toolRoot: 'D:/work',
      webSearchEnabled: true,
      webSearchConfigured: true,
    });
    const names = declarations.map((item) => item.function.name);
    expect(names).toContain('write_file');
    expect(names).toContain('run_command');
    expect(names).toContain('read_file');
  });
});
