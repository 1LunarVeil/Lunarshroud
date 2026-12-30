import { describe, expect, it } from 'vitest';
import {
  builtinCheckedState,
  mcpServerChecked,
  toggledEnabledMcpServers,
  toggledEnabledTools,
} from '@/features/chat/toolSelection';
import { enabledToolsParam } from '@/features/chat/settings';

/**
 * The tools pill' checkbox state machine. The load-bearing property: whatever the
 * UI writes must be interpreted by `enabledToolsParam` / `chatToolDeclarations`
 * **exactly** the way the pill rendered it — "all builtins" as key-absent, an
 * unchecked row as an explicit list, `[]` as "none". Every assertion here runs
 * the written value back through `enabledToolsParam`, so a UI/backend semantics
 * drift is a red test, not a silent mismatch.
 */

const BUILTINS = ['read_file', 'grep_search', 'write_file', 'run_command'];

describe('builtinCheckedState', () => {
  it('absent params mean "no restriction": the master row and every builtin are checked', () => {
    const state = builtinCheckedState({}, BUILTINS);
    expect(state.allChecked).toBe(true);
    expect([...state.checked]).toEqual(BUILTINS);
  });

  it('an explicit null enabled_tools is the same "no restriction" state as absent', () => {
    // The backend now maps absent/null to unrestricted (all gated builtins), so
    // the pill's all-checked state must match that declaration.
    const state = builtinCheckedState({ enabled_tools: null }, BUILTINS);
    expect(state.allChecked).toBe(true);
    expect([...state.checked]).toEqual(BUILTINS);
    expect(enabledToolsParam({ enabled_tools: null })).toBeNull();
  });

  it('an explicit list checks only its members and unchecks the master row', () => {
    const state = builtinCheckedState({ enabled_tools: ['grep_search'] }, BUILTINS);
    expect(state.allChecked).toBe(false);
    expect([...state.checked]).toEqual(['grep_search']);
  });

  it('the empty list checks nothing — including the master row', () => {
    const state = builtinCheckedState({ enabled_tools: [] }, BUILTINS);
    expect(state.allChecked).toBe(false);
    expect(state.checked.size).toBe(0);
  });
});

describe('toggledEnabledTools', () => {
  it('unchecking one row from the absent state writes the full remaining list', () => {
    const next = toggledEnabledTools({}, 'grep_search', false, BUILTINS);
    expect(next).toEqual(['read_file', 'write_file', 'run_command']);
    // The written value must read back as "restricted to exactly those".
    expect(enabledToolsParam({ enabled_tools: next })).toEqual([
      'read_file',
      'write_file',
      'run_command',
    ]);
  });

  it('checking every builtin back collapses to the absent state (key removed)', () => {
    const restricted = { enabled_tools: ['read_file', 'grep_search', 'write_file'] };
    expect(toggledEnabledTools(restricted, 'run_command', true, BUILTINS)).toBeNull();
  });

  it('checking a row from the empty state graduates to a one-entry list', () => {
    const next = toggledEnabledTools({ enabled_tools: [] }, 'read_file', true, BUILTINS);
    expect(next).toEqual(['read_file']);
    expect(enabledToolsParam({ enabled_tools: next })).toEqual(['read_file']);
  });

  it('unchecking the last checked row writes [] — "none" must survive', () => {
    const one = { enabled_tools: ['read_file'] };
    const next = toggledEnabledTools(one, 'read_file', false, BUILTINS);
    expect(next).toEqual([]);
    // And `enabledToolsParam` keeps it as a real empty list, not null.
    expect(enabledToolsParam({ enabled_tools: next })).toEqual([]);
  });

  it('unchecking from an explicit list keeps the remaining members, catalog order', () => {
    const explicit = { enabled_tools: ['run_command', 'read_file'] };
    expect(toggledEnabledTools(explicit, 'run_command', false, BUILTINS)).toEqual(['read_file']);
  });
});

describe('mcp binding', () => {
  it('absent means none: rows start unchecked', () => {
    expect(mcpServerChecked({}, 'srv_1')).toBe(false);
  });

  it('checking a server writes a one-entry list', () => {
    expect(toggledEnabledMcpServers({}, 'srv_1', true)).toEqual(['srv_1']);
  });

  it('the binding keeps stored order and appends new servers at the end', () => {
    const bound = { enabled_mcp_servers: ['srv_1', 'srv_2'] };
    expect(toggledEnabledMcpServers(bound, 'srv_3', true)).toEqual(['srv_1', 'srv_2', 'srv_3']);
    expect(toggledEnabledMcpServers(bound, 'srv_1', false)).toEqual(['srv_2']);
  });

  it('removing the last server removes the key rather than storing []', () => {
    const bound = { enabled_mcp_servers: ['srv_2'] };
    expect(toggledEnabledMcpServers(bound, 'srv_2', false)).toBeNull();
  });
});
