import { describe, expect, it } from 'vitest';
import {
  chatToolDeclarations,
  needsApproval,
  TOOL_DECLARATIONS,
  TOOL_RISK,
} from '@/lib/ported/chatTools';

/**
 * Phase 6: built-in tools are **on by default**.
 *
 * The knowledge tools live in the launcher's own store (`DATA_DIR/knowledge.db`),
 * not in the authorized folder, so a plain chat with no tool root must still be
 * offered them. `kb_manage` is the one mutating tool and carries the write risk
 * class, so the chat asks before running it.
 */
describe('knowledge built-ins', () => {
  it('declares the kb tools from the shared catalogue', () => {
    const names = TOOL_DECLARATIONS.map((item) => item.function.name);
    for (const name of ['kb_list', 'kb_search', 'kb_read', 'kb_manage']) {
      expect(names).toContain(name);
    }
  });

  it('offers the rootless tools even with no authorized folder', () => {
    const names = chatToolDeclarations({ toolRoot: null }).map((item) => item.function.name);
    expect(names).toEqual(
      expect.arrayContaining(['kb_list', 'kb_search', 'kb_read']),
    );
    // kb_manage ingests caller-supplied absolute paths, so it requires a folder
    // just like read_file (backend ROOTLESS_TOOLS excludes it for the same reason).
    expect(names).not.toContain('kb_manage');
    expect(names).not.toContain('read_file');
    expect(names).not.toContain('write_file');
    expect(names).not.toContain('run_command');
  });

  it('gates kb_manage as a write while the reads stay free', () => {
    expect(TOOL_RISK.kb_list).toBe('normal');
    expect(TOOL_RISK.kb_search).toBe('normal');
    expect(TOOL_RISK.kb_read).toBe('normal');
    expect(TOOL_RISK.kb_manage).toBe('write');
    expect(needsApproval('kb_manage')).toBe(true);
    expect(needsApproval('kb_search')).toBe(false);
  });

  it('lets enabled_tools narrow the knowledge set like any other tool', () => {
    const names = chatToolDeclarations({
      toolRoot: null,
      enabledTools: ['kb_search'],
    }).map((item) => item.function.name);
    expect(names).toEqual(['kb_search']);
  });
});
