import { describe, expect, it } from 'vitest';
import {
  CHAT_TOOLS_NEEDING_ROOT,
  needsApproval,
  TOOL_RISK,
} from '@/lib/ported/chatTools';

/**
 * Knowledge tool risk/root mirror. Tool *declarations* come only from the backend
 * (`agent_declarations.py`); the UI keeps only the risk table used for rendering.
 */
describe('knowledge built-ins', () => {
  it('gates kb_manage as a write while the reads stay free', () => {
    expect(TOOL_RISK.kb_list).toBe('normal');
    expect(TOOL_RISK.kb_search).toBe('normal');
    expect(TOOL_RISK.kb_read).toBe('normal');
    expect(TOOL_RISK.kb_manage).toBe('write');
    expect(needsApproval('kb_manage')).toBe(true);
    expect(needsApproval('kb_search')).toBe(false);
  });

  it('keeps knowledge reads rootless in the UI mirror', () => {
    for (const name of ['kb_list', 'kb_search', 'kb_read']) {
      expect(CHAT_TOOLS_NEEDING_ROOT.has(name)).toBe(false);
    }
  });
});
