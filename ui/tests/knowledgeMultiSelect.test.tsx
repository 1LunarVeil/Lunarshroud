import { act } from 'react';
import { createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { KnowledgeMultiSelect } from '@/features/chat/KnowledgeMultiSelect';
import {
  MAX_KNOWLEDGE_BASES,
  knowledgeRequestFields,
  normalizeKnowledgeIds,
  primaryKnowledgeBaseId,
  toggledKnowledgeBases,
} from '@/features/chat/knowledgeSelection';
import { Citations } from '@/components/chat/ToolBlocks';
import { MessageRow } from '@/components/chat/MessageRow';

/**
 * Multi-knowledge-base selection: the pure rules and the one shared component.
 *
 * Three properties carry the feature, and each is asserted where it can actually
 * break:
 *
 * 1. **Order is the primary-base order.** `knowledge_base_id` is mirrored from
 *    `ids[0]`, so a dedupe implemented with a `Set` round-trip (which preserves
 *    insertion order only by accident of construction) or a "catalog order"
 *    normalisation would silently change which base a single-base reader queries.
 * 2. **The cap is enforced client-side, visibly.** The 9th check must be refused
 *    *and* produce a hint; a checkbox that silently does nothing reads as broken.
 * 3. **Both consumers render the same state for the same props.** This is AGENTS
 *    §2.27 in test form: the pill and the inspector must not be two hand-written
 *    lists that drift.
 */

// React's act() requires the flag outside react-dom/test-utils.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const BASES = Array.from({ length: 10 }, (_, index) => ({
  id: `kb_${index + 1}`,
  name: `Base ${index + 1}`,
}));

describe('normalizeKnowledgeIds', () => {
  it('returns [] for anything that is not an array', () => {
    expect(normalizeKnowledgeIds(null)).toEqual([]);
    expect(normalizeKnowledgeIds(undefined)).toEqual([]);
    expect(normalizeKnowledgeIds('kb_1')).toEqual([]);
    expect(normalizeKnowledgeIds({ 0: 'kb_1' })).toEqual([]);
  });

  it('preserves selection order instead of re-sorting', () => {
    expect(normalizeKnowledgeIds(['kb_3', 'kb_1', 'kb_2'])).toEqual(['kb_3', 'kb_1', 'kb_2']);
  });

  it('collapses duplicates by first occurrence', () => {
    expect(normalizeKnowledgeIds(['kb_2', 'kb_1', 'kb_2'])).toEqual(['kb_2', 'kb_1']);
  });

  it('drops ids the backend pattern would reject', () => {
    // Sending one malformed id would make the whole PATCH a 400.
    expect(normalizeKnowledgeIds(['kb ok', 'kb_ok', '', 'kb_' + 'a'.repeat(70), 42])).toEqual([
      'kb_ok',
    ]);
  });

  it('stops at the cap rather than truncating silently later', () => {
    const ids = Array.from({ length: 12 }, (_, index) => `kb_${index}`);
    expect(normalizeKnowledgeIds(ids)).toHaveLength(MAX_KNOWLEDGE_BASES);
    expect(normalizeKnowledgeIds(ids)[0]).toBe('kb_0');
  });
});

describe('toggledKnowledgeBases', () => {
  it('appends in click order', () => {
    const first = toggledKnowledgeBases([], 'kb_2', true);
    expect(first).toEqual({ ok: true, ids: ['kb_2'] });
    const second = toggledKnowledgeBases(first.ok ? first.ids : [], 'kb_1', true);
    expect(second).toEqual({ ok: true, ids: ['kb_2', 'kb_1'] });
  });

  it('removes an id without disturbing the order of the rest', () => {
    expect(toggledKnowledgeBases(['kb_2', 'kb_1', 'kb_3'], 'kb_1', false)).toEqual({
      ok: true,
      ids: ['kb_2', 'kb_3'],
    });
  });

  it('refuses the ninth check and leaves the selection untouched', () => {
    const eight = BASES.slice(0, MAX_KNOWLEDGE_BASES).map((base) => base.id);
    const result = toggledKnowledgeBases(eight, 'kb_9', true);
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.reason).toBe('cap');
    expect(result.ids).toEqual(eight);
    // Still removable at the cap — that is how a swap happens.
    expect(toggledKnowledgeBases(eight, 'kb_1', false)).toEqual({
      ok: true,
      ids: eight.slice(1),
    });
  });

  it('treats checking an already-checked id as a successful no-op', () => {
    expect(toggledKnowledgeBases(['kb_1'], 'kb_1', true)).toEqual({ ok: true, ids: ['kb_1'] });
  });

  it('refuses a malformed id with its own reason', () => {
    const result = toggledKnowledgeBases(['kb_1'], 'not a valid id', true);
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.reason).toBe('invalid');
    expect(result.ids).toEqual(['kb_1']);
  });
});

describe('primaryKnowledgeBaseId', () => {
  it('is the first selected base, or null when nothing is bound', () => {
    expect(primaryKnowledgeBaseId(['kb_2', 'kb_1'])).toBe('kb_2');
    expect(primaryKnowledgeBaseId([])).toBeNull();
  });
});

describe('knowledgeRequestFields', () => {
  it('omits everything when nothing is bound (omit-untouched discipline)', () => {
    expect(knowledgeRequestFields([], 'question', 'zh-CN')).toEqual({});
    expect(knowledgeRequestFields(null, 'question', 'zh-CN')).toEqual({});
    expect(knowledgeRequestFields(undefined, 'question', 'zh-CN')).toEqual({});
  });

  it('sends the array, the query and the locale together', () => {
    expect(knowledgeRequestFields(['kb_1', 'kb_2'], ' 请问合同期限 ', 'zh-CN')).toEqual({
      knowledge_base_ids: ['kb_1', 'kb_2'],
      knowledge_query: '请问合同期限',
      locale: 'zh-CN',
    });
  });

  it('caps the query at the backend budget without sending an empty one', () => {
    const long = 'a'.repeat(3000);
    const fields = knowledgeRequestFields(['kb_1'], long, 'en-US');
    expect(String(fields.knowledge_query)).toHaveLength(2000);
    expect(knowledgeRequestFields(['kb_1'], '   ', 'en-US')).not.toHaveProperty(
      'knowledge_query',
    );
  });
});

describe('KnowledgeMultiSelect', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => {
      root?.unmount();
    });
    container?.remove();
    container = null;
    root = null;
  });

  function render(props: {
    value: string[];
    onChange?: (ids: string[]) => void;
    testIdPrefix?: string;
    disabled?: boolean;
    bases?: Array<{ id: string; name: string }>;
  }) {
    const onChange = props.onChange ?? vi.fn();
    act(() => {
      root?.render(
        createElement(KnowledgeMultiSelect, {
          bases: props.bases ?? BASES,
          value: props.value,
          onChange,
          disabled: props.disabled,
          testIdPrefix: props.testIdPrefix ?? 'kms',
        }),
      );
    });
    return onChange;
  }

  function checkbox(prefix: string, id: string): HTMLInputElement {
    const node = document.querySelector(`[data-testid="${prefix}-${id}"]`);
    expect(node, `checkbox ${prefix}-${id} did not render`).not.toBeNull();
    return node as HTMLInputElement;
  }

  function click(node: HTMLInputElement) {
    act(() => {
      node.click();
    });
  }

  it('renders one checkbox per base, checked from `value` alone', () => {
    render({ value: ['kb_2', 'kb_4'] });
    expect(checkbox('kms', 'kb_1').checked).toBe(false);
    expect(checkbox('kms', 'kb_2').checked).toBe(true);
    expect(checkbox('kms', 'kb_4').checked).toBe(true);
  });

  it('reports the next array (order preserved) on a check', () => {
    const onChange = render({ value: ['kb_2'] });
    click(checkbox('kms', 'kb_5'));
    expect(onChange).toHaveBeenCalledWith(['kb_2', 'kb_5']);
  });

  it('reports the shortened array on an uncheck', () => {
    const onChange = render({ value: ['kb_2', 'kb_5', 'kb_1'] });
    click(checkbox('kms', 'kb_5'));
    expect(onChange).toHaveBeenCalledWith(['kb_2', 'kb_1']);
  });

  it('disables unchecked rows at the cap and shows the hint', () => {
    const eight = BASES.slice(0, MAX_KNOWLEDGE_BASES).map((base) => base.id);
    const onChange = render({ value: eight });

    expect(checkbox('kms', 'kb_9').disabled).toBe(true);
    // A checked row must stay clickable so the user can swap.
    expect(checkbox('kms', 'kb_1').disabled).toBe(false);
    expect(document.querySelector('[data-testid="kms-cap-hint"]')).not.toBeNull();

    // A programmatic `.click()` on a disabled input fires no change event, which
    // is itself the enforcement: no write escapes, and the count stays at the cap.
    click(checkbox('kms', 'kb_9'));
    expect(onChange).not.toHaveBeenCalled();
    expect(document.querySelector('[data-testid="kms-count"]')?.textContent).toContain('8/8');
  });

  it('refuses an over-cap check in the pure layer even if a caller bypasses the disabled input', () => {
    // The component's disabled rows are the UX; `toggledKnowledgeBases` is the rule.
    const eight = BASES.slice(0, MAX_KNOWLEDGE_BASES).map((base) => base.id);
    const result = toggledKnowledgeBases(eight, 'kb_9', true);
    expect(result.ok).toBe(false);
  });

  it('the clear action reports an empty array', () => {
    const onChange = render({ value: ['kb_1', 'kb_2'] });
    const clear = document.querySelector('[data-testid="kms-clear"]') as HTMLButtonElement;
    expect(clear.disabled).toBe(false);
    act(() => {
      clear.click();
    });
    expect(onChange).toHaveBeenCalledWith([]);
  });

  it('disables clear when nothing is bound', () => {
    render({ value: [] });
    const clear = document.querySelector('[data-testid="kms-clear"]') as HTMLButtonElement;
    expect(clear.disabled).toBe(true);
  });

  it('states the passage-budget truth, not "8 bases = 8x context"', () => {
    render({ value: [] });
    const note = document.querySelector('[data-testid="kms-budget-note"]');
    expect(note).not.toBeNull();
    expect((note?.textContent ?? '').trim().length).toBeGreaterThan(10);
  });

  it('shows the empty-bases guidance instead of an empty list', () => {
    render({ value: [], bases: [] });
    expect(document.querySelector('[data-testid="kms-list"]')?.textContent).not.toBe('');
  });

  it('the pill and the inspector render identical state from identical props', () => {
    // Same component, two prefixes: this is the assertion that they cannot be
    // two hand-written lists that drift (AGENTS §2.27).
    const value = ['kb_3', 'kb_1'];
    const onChange = vi.fn();
    act(() => {
      root?.render(
        createElement('div', null, [
          createElement(KnowledgeMultiSelect, {
            key: 'pill',
            bases: BASES,
            value,
            onChange,
            testIdPrefix: 'pill-knowledge',
          }),
          createElement(KnowledgeMultiSelect, {
            key: 'inspector',
            bases: BASES,
            value,
            onChange,
            testIdPrefix: 'inspector-knowledge',
          }),
        ]),
      );
    });
    for (const base of BASES) {
      expect(checkbox('pill-knowledge', base.id).checked).toBe(
        checkbox('inspector-knowledge', base.id).checked,
      );
    }
    expect(checkbox('pill-knowledge', 'kb_3').checked).toBe(true);
    expect(checkbox('pill-knowledge', 'kb_1').checked).toBe(true);
    expect(checkbox('inspector-knowledge', 'kb_2').checked).toBe(false);

    // A click in either surface reports the same shape to the same writer.
    click(checkbox('inspector-knowledge', 'kb_2'));
    click(checkbox('pill-knowledge', 'kb_2'));
    expect(onChange).toHaveBeenNthCalledWith(1, ['kb_3', 'kb_1', 'kb_2']);
    expect(onChange).toHaveBeenNthCalledWith(2, ['kb_3', 'kb_1', 'kb_2']);
  });
});

/**
 * The two surfaces that *consume* attribution and notes, rendered through the
 * real components (SSR) so the assertion is about produced markup, not about an
 * intermediate value — the 1.0 lesson that "the data was there" proves nothing.
 */
describe('citation attribution rendering', () => {
  function renderCitations(
    sources: Parameters<typeof Citations>[0]['sources'],
  ): string {
    return renderToStaticMarkup(createElement(Citations, { sources }));
  }

  it('groups by base when base_name is present', () => {
    const html = renderCitations([
      { index: 1, title: 'a.pdf', snippet: 's1', base_id: 'kb_a', base_name: '甲库' },
      { index: 2, title: 'b.pdf', snippet: 's2', base_id: 'kb_b', base_name: '乙库' },
      { index: 3, title: 'c.pdf', snippet: 's3', base_id: 'kb_a', base_name: '甲库' },
    ]);
    expect(html).toContain('data-testid="citation-group"');
    expect(html).toContain('data-base-id="kb_a"');
    expect(html).toContain('data-base-id="kb_b"');
    expect(html.match(/data-testid="citation-group-name"/g)).toHaveLength(2);
  });

  it('renders a legacy list with no group container and no empty heading', () => {
    const html = renderCitations([
      { index: 1, title: 'old.pdf', snippet: 'text' },
    ]);
    expect(html).not.toContain('citation-group');
    expect(html).toContain('old.pdf');
  });

  it('keeps an unattributed entry inside a grouped list instead of dropping it', () => {
    const html = renderCitations([
      { index: 1, title: 'new.pdf', snippet: 's', base_id: 'kb_a', base_name: '甲库' },
      { index: 2, title: 'old.pdf', snippet: 's' },
    ]);
    expect(html).toContain('new.pdf');
    expect(html).toContain('old.pdf');
    expect(html.match(/data-testid="citation-group-name"/g)).toHaveLength(1);
  });
});

describe('knowledge notes rendering', () => {
  function renderRow(stats: Record<string, unknown>): string {
    return renderToStaticMarkup(
      createElement(MessageRow, {
        message: {
          id: 'm1',
          conversation_id: 'c1',
          role: 'assistant' as const,
          content: 'answer',
          reasoning: '',
          tool_call_id: null,
          stats,
          created_at: 1,
          attachments: [],
        },
      }),
    );
  }

  it('renders one line per skipped base, verbatim', () => {
    const html = renderRow({
      knowledge_notes: [
        'knowledge base has no indexed content: kb_empty',
        'knowledge retrieval failed for kb_broken: connection refused',
      ],
    });
    expect(html).toContain('data-testid="knowledge-notes"');
    expect(html).toContain('kb_empty');
    expect(html).toContain('connection refused');
  });

  it('renders nothing when the header was absent (no empty container)', () => {
    const html = renderRow({ total_tokens: 12 });
    expect(html).not.toContain('knowledge-notes');
  });

  it('ignores a notes value that is not a string list', () => {
    const html = renderRow({ knowledge_notes: 'one note' });
    expect(html).not.toContain('knowledge-notes');
  });
});
