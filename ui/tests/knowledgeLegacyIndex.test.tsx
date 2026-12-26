import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/lib/i18n';
import type { KnowledgeBase, KnowledgeDetail } from '@/lib/api/types';
import { KnowledgePage } from '@/features/knowledge/KnowledgePage';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  detail: vi.fn(),
  index: vi.fn(),
  create: vi.fn(),
  search: vi.fn(),
  cancel: vi.fn(),
  remove: vi.fn(),
  addDocuments: vi.fn(),
  removeDocument: vi.fn(),
  pickPath: vi.fn(),
}));

vi.mock('@/lib/api', () => ({
  knowledgeApi: {
    list: mocks.list,
    detail: mocks.detail,
    index: mocks.index,
    create: mocks.create,
    search: mocks.search,
    cancel: mocks.cancel,
    remove: mocks.remove,
    addDocuments: mocks.addDocuments,
    removeDocument: mocks.removeDocument,
  },
}));
vi.mock('@/lib/api/client', () => ({ pickPath: mocks.pickPath }));
vi.mock('@/features/knowledge/KnowledgeSettings', () => ({
  KnowledgeSettings: () => null,
  KnowledgeServices: () => null,
}));

const BASE: KnowledgeBase = {
  id: 'kb_legacy',
  name: '法规库',
  description: '',
  embedding_model: 'embed.gguf',
  embedding_dim: 768,
  ocr_model: '',
  ocr_mmproj: '',
  ocr_prompt: 'Text Recognition:',
  chunk_chars: 1200,
  chunk_overlap: 200,
  top_k: 6,
  min_score: 0,
  rerank_enabled: false,
  rerank_model: '',
  status: 'idle',
  progress: 100,
  error: '',
  created_at: 1,
  updated_at: 1,
  document_count: 1,
  chunk_count: 2,
  _fts: true,
};

let container: HTMLDivElement | null = null;
let root: Root | null = null;
let queryClient: QueryClient | null = null;

async function settle(rounds = 4): Promise<void> {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => {
      await Promise.resolve();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

async function until(predicate: () => boolean, description: string): Promise<void> {
  const deadline = Date.now() + 4000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await settle(1);
  }
  throw new Error(`timed out waiting for ${description}`);
}

function q(testId: string): HTMLElement | null {
  return container?.querySelector(`[data-testid="${testId}"]`) ?? null;
}

async function renderPage(base: KnowledgeBase, detail: KnowledgeDetail): Promise<void> {
  mocks.list.mockResolvedValue({ bases: [base] });
  mocks.detail.mockResolvedValue(detail);
  mocks.index.mockResolvedValue({ scheduled: true, force: true });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  queryClient = client;
  act(() => {
    root?.render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(KnowledgePage),
      ),
    );
  });
  await until(
    () => Boolean(container?.textContent?.includes(translate('knowledge.colFile'))),
    'the selected knowledge base to load',
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root?.unmount());
  queryClient?.clear();
  container?.remove();
  container = null;
  root = null;
  queryClient = null;
  vi.restoreAllMocks();
});

describe('KnowledgePage legacy article-label hint', () => {
  it('shows the non-destructive hint and rebuild entry, then calls force rebuild', async () => {
    const detail: KnowledgeDetail = {
      base: BASE,
      documents: [],
      legacy_article_chunks: 3,
    };
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    await renderPage(BASE, detail);

    await until(() => Boolean(q('kb-legacy-index-hint')), 'the legacy index hint');
    const hint = q('kb-legacy-index-hint');
    expect(hint?.textContent).toContain(translate('knowledge.legacyIndexTitle'));
    expect(hint?.textContent).toContain(
      translate('knowledge.legacyIndexHint', { count: 3 }),
    );
    expect(q('kb-legacy-rebuild')?.textContent).toContain(
      translate('knowledge.reindexForce'),
    );
    expect(q('kb-rebuild')).not.toBeNull();
    expect(q('kb-legacy-rebuild')).not.toBeNull();

    act(() => q('kb-legacy-rebuild')?.click());
    await until(() => mocks.index.mock.calls.length === 1, 'the force rebuild request');
    expect(confirm).toHaveBeenCalledWith(translate('knowledge.reindexConfirm'));
    expect(mocks.index).toHaveBeenCalledWith(BASE.id, true);
    expect(mocks.index).not.toHaveBeenCalledWith(BASE.id, false);
  });

  it('shows no hint for a labelled index and gates the rebuild on confirmation', async () => {
    const detail: KnowledgeDetail = {
      base: BASE,
      documents: [],
      legacy_article_chunks: 0,
    };
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await renderPage(BASE, detail);
    expect(q('kb-legacy-index-hint')).toBeNull();

    act(() => q('kb-rebuild')?.click());
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(mocks.index).not.toHaveBeenCalled();

    confirm.mockReturnValue(true);
    act(() => q('kb-rebuild')?.click());
    await until(() => mocks.index.mock.calls.length === 1, 'the confirmed rebuild');
    expect(mocks.index).toHaveBeenCalledWith(BASE.id, true);
  });

  it('does not show the hint while the base is indexing', async () => {
    const indexingBase: KnowledgeBase = {
      ...BASE,
      status: 'indexing',
      progress: 40,
    };
    const detail: KnowledgeDetail = {
      base: indexingBase,
      documents: [],
      legacy_article_chunks: 2,
    };
    await renderPage(indexingBase, detail);
    await settle(3);
    expect(q('kb-legacy-index-hint')).toBeNull();
    expect(container?.textContent).toContain(translate('knowledge.cancelIndex'));
  });
});
