import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Search } from 'lucide-react';
import { modelsApi } from '@/lib/api';
import type { ModelEntry } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { formatBytes } from '@/lib/utils';
import { Badge } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';

/**
 * Model picker (Ctrl+L).
 *
 * 1.0 had this and 2.0 dropped it: nine `picker.*` keys were ported into both
 * dictionaries and read by nothing, and the only way to choose a model was to
 * navigate to the library, click a row, then click "use in editor". Ctrl+L is the
 * shortcut people already use for this in LM Studio, and the toolbar's model
 * capsule now opens the same dialog.
 *
 * Behaviour kept from 1.0, each because it is a real ergonomic difference:
 *
 * - **Arrow keys move the highlight without re-rendering the list.** Typing then
 *   pressing Enter is the whole interaction; if the list re-ordered on highlight,
 *   the row under the cursor would move as you browse.
 * - **The first row is always selected**, so Ctrl+L → Enter works with no typing.
 * - **Selection commits immediately on click.** There is no "confirm" step, which
 *   makes the picker one action instead of two.
 */
const MAX_ROWS = 300;

export function ModelPickerDialog({
  open,
  onClose,
  onPick,
}: {
  open: boolean;
  onClose: () => void;
  /** Receives the chosen model's absolute path. */
  onPick: (path: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState(0);

  const scan = useQuery({
    queryKey: ['models', 'scan', 'picker'],
    queryFn: () => modelsApi.scan(undefined, true),
    enabled: open,
    staleTime: 60_000,
  });

  /*
    Only loadable models. A mmproj or an assistant head is a companion file, not a
    thing you can start, so offering it here would produce a launch that fails one
    step later with a message about the wrong file.
  */
  const all = useMemo<ModelEntry[]>(
    () =>
      (scan.data?.models ?? []).filter(
        (model) => !model.capabilities?.is_mmproj && !model.capabilities?.is_draft,
      ),
    [scan.data],
  );

  /*
    `filtered` is the match set and `rows` is the capped display list. They are
    separate because the footer must be able to say "showing 300 of 512" — a single
    sliced array cannot distinguish "this is everything" from "this is the cap".
  */
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return all;
    return all.filter((model) => {
      const haystack = [
        model.filename,
        model.path,
        String(model.capabilities?.architecture ?? ''),
        String(model.capabilities?.file_type_name ?? model.quant ?? ''),
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(needle);
    });
  }, [all, query]);

  const rows = useMemo(() => filtered.slice(0, MAX_ROWS), [filtered]);

  /*
    Keep the highlight inside the list as it shrinks. Without this, typing a
    narrower query can leave `selected` past the end and Enter selects nothing —
    the row is simply not rendered, so there is no visible cue either.
  */
  useEffect(() => {
    if (selected > rows.length - 1) setSelected(0);
  }, [rows.length, selected]);

  useEffect(() => {
    if (!open) {
      setQuery('');
      setSelected(0);
    }
  }, [open]);

  if (!open) return null;

  const commit = (path: string) => {
    onPick(path);
    onClose();
  };

  return (
    <div
      className="fixed inset-0 z-[var(--z-modal)] flex items-start justify-center bg-[var(--overlay-scrim)] pt-[12vh]"
      role="dialog"
      aria-modal="true"
      aria-label={translate('picker.title')}
      data-testid="model-picker"
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <div className="flex max-h-[70vh] w-[min(46rem,calc(100vw-2rem))] flex-col rounded-[var(--radius-xl)] border border-[var(--border)] bg-[var(--surface)] shadow-[var(--shadow-pop)]">
        <div className="border-b border-[var(--border)] p-3">
          <Input
            autoFocus
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'ArrowDown') {
                event.preventDefault();
                setSelected((index) => Math.min(index + 1, rows.length - 1));
              } else if (event.key === 'ArrowUp') {
                event.preventDefault();
                setSelected((index) => Math.max(index - 1, 0));
              } else if (event.key === 'Enter') {
                event.preventDefault();
                const row = rows[selected];
                if (row) commit(row.path);
              }
            }}
            placeholder={translate('picker.searchHint')}
            aria-label={translate('picker.searchHint')}
            data-testid="model-picker-search"
            leading={<Search size={13} aria-hidden="true" />}
          />
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-1.5">
          {scan.isPending ? (
            <p className="px-2 py-3 text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
              {translate('picker.loading')}
            </p>
          ) : all.length === 0 ? (
            <p className="px-2 py-3 text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
              {translate('picker.empty')}
            </p>
          ) : rows.length === 0 ? (
            <p className="px-2 py-3 text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
              {translate('picker.noMatch')}
            </p>
          ) : (
            <ul role="listbox" aria-label={translate('picker.title')} className="flex flex-col">
              {rows.map((model, index) => {
                const ctx = Number(model.capabilities?.context_length ?? 0);
                return (
                  <li key={model.path} role="option" aria-selected={index === selected}>
                    <button
                      type="button"
                      data-testid="model-picker-row"
                      onMouseEnter={() => setSelected(index)}
                      onClick={() => commit(model.path)}
                      className={`flex w-full items-center gap-2 rounded-[var(--radius-md)] px-2 py-1.5 text-start ${
                        index === selected ? 'bg-[var(--selected)]' : 'hover:bg-[var(--hover)]'
                      }`}
                    >
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[length:var(--text-sm)]">
                          {model.filename}
                        </span>
                        <span className="mt-0.5 block truncate text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                          {[
                            model.quant,
                            ctx ? `${Math.round(ctx / 1024)}K ctx` : null,
                            formatBytes(model.size_bytes),
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </span>
                      </span>
                      {model.capabilities?.has_vision_encoder ? (
                        <Badge tone="accent">{translate('models.badgeVision')}</Badge>
                      ) : null}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <footer className="flex items-center justify-between gap-2 border-t border-[var(--border)] px-3 py-2">
          <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('picker.kbdHint')}
          </span>
          <span className="flex items-center gap-2">
            <span
              className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
              data-testid="picker-foot"
            >
              {/*
                The list is capped at `MAX_ROWS`. Without this branch the footer said
                "共 N 个可加载模型" where N was the *shown* count, so a library of 500
                looked like a library of 300 and the missing rows were
                indistinguishable from models that do not exist. `picker.footTruncated`
                was ported from 1.0 and never rendered.
              */}
              {rows.length < filtered.length
                ? translate('picker.footTruncated', {
                    shown: rows.length,
                    total: filtered.length,
                  })
                : translate('picker.foot', { count: rows.length })}
            </span>
            <Button variant="secondary" size="sm" onClick={onClose}>
              {translate('app.cancel')}
            </Button>
          </span>
        </footer>
      </div>
    </div>
  );
}
