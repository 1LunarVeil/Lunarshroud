import { useQueryClient, useQuery } from '@tanstack/react-query';
import { createContext, useContext, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { systemApi } from '@/lib/api';
import { translate, localizeBackendError } from '@/lib/i18n';
import { Button } from '@/components/ui/Button';
import { LoadingState } from '@/components/ui/Feedback';
import type { AppConfig } from '@/lib/api/types';

/**
 * Shared config-form plumbing for every settings tab.
 *
 * **Draft-until-save** is deliberate: each tab edits a local copy and only one
 * button writes. Two lessons are encoded here:
 *
 * - `dirty` compares the draft against the seeded server baseline key by key —
 *   seeding a draft copy on load is NOT an edit, so an untouched tab keeps
 *   `Save settings` disabled (audit P2-7).
 * - Unsaved drafts survive switching settings sub-tabs: each tab keys its draft
 *   in a cache provided by `SettingsSheet` for the lifetime of one settings open
 *   session (with a module-level fallback cache when a tab is rendered standalone
 *   in tests). A save that fails **keeps the draft**.
 * - `save()` sends **only the changed keys** (`Partial<AppConfig>`), never the
 *   whole mount-time snapshot that would overwrite settings changed elsewhere in
 *   the meantime.
 */

export interface CachedConfigDraft {
  draft: AppConfig;
  baseline: AppConfig;
}

export type ConfigDraftCache = Map<string, CachedConfigDraft>;

export const ConfigDraftCacheContext = createContext<ConfigDraftCache | null>(null);

const fallbackDraftCache: ConfigDraftCache = new Map();

function valuesEqual(left: unknown, right: unknown): boolean {
  if (Object.is(left, right)) return true;
  if (Array.isArray(left) && Array.isArray(right) && left.length === right.length) {
    return left.every((item, index) => Object.is(item, right[index]));
  }
  return false;
}

export function isConfigDraftDirty(draft: AppConfig | null, baseline: AppConfig | null): boolean {
  if (!draft || !baseline) return false;
  const keys = new Set([...Object.keys(draft), ...Object.keys(baseline)]);
  for (const key of keys) {
    if (!valuesEqual(draft[key as keyof AppConfig], baseline[key as keyof AppConfig])) {
      return true;
    }
  }
  return false;
}

export function changedConfigKeys(draft: AppConfig, baseline: AppConfig): Partial<AppConfig> {
  const changes: Record<string, unknown> = {};
  for (const key of Object.keys(draft)) {
    const k = key as keyof AppConfig;
    if (!valuesEqual(draft[k], baseline[k])) changes[key] = draft[k];
  }
  return changes as Partial<AppConfig>;
}

export function useConfigForm(scopeKey = 'default') {
  const client = useQueryClient();
  const config = useQuery({ queryKey: ['system', 'config'], queryFn: systemApi.getConfig });
  const contextCache = useContext(ConfigDraftCacheContext);
  const cache = contextCache ?? fallbackDraftCache;
  const seeded = cache.get(scopeKey);
  const [draft, setDraft] = useState<AppConfig | null>(() => seeded?.draft ?? null);
  const baselineRef = useRef<AppConfig | null>(seeded?.baseline ?? null);
  const [saving, setSaving] = useState(false);
  const draftRef = useRef<AppConfig | null>(draft);

  if (config.data && draft === null) {
    // Seeding during render (not in an effect) avoids a frame where the tab
    // renders with a stale draft from a previous open.
    const next = { ...config.data };
    baselineRef.current = next;
    draftRef.current = next;
    setDraft(next);
  } else {
    draftRef.current = draft;
  }

  useEffect(() => {
    if (draft) cache.set(scopeKey, { draft, baseline: baselineRef.current ?? draft });
  }, [cache, scopeKey, draft]);

  useEffect(() => {
    return () => {
      if (draftRef.current && baselineRef.current) {
        cache.set(scopeKey, { draft: draftRef.current, baseline: baselineRef.current });
      }
    };
  }, [cache, scopeKey]);

  const patch = (changes: Partial<AppConfig>) => {
    setDraft((current) => (current ? { ...current, ...changes } : current));
  };

  const savingRef = useRef(false);
  const save = async () => {
    if (savingRef.current || !draft || !baselineRef.current) return false;
    const snapshotDraft = draft;
    const snapshotBaseline = baselineRef.current;
    const changes = changedConfigKeys(snapshotDraft, snapshotBaseline);
    if (Object.keys(changes).length === 0) return true;
    savingRef.current = true;
    setSaving(true);
    try {
      const saved = await systemApi.updateConfig(changes);
      await client.invalidateQueries({ queryKey: ['system', 'config'] });
      await client.invalidateQueries({ queryKey: ['api-server'] });
      await client.invalidateQueries({ queryKey: ['system', 'paths'] });
      /*
        **The runtimes list and its preferences must be refreshed too.**

        Saving `llama_server_path` now registers that build in the runtime registry
        (`sync_config_path_to_default_preference`, `probe=False`). Without these two
        invalidations the Runtimes screen keeps rendering the list it cached before
        the save, so the user saves a path, opens "System & engines", still sees
        "no runtimes registered yet" — and enters the same path a second time.
        That is exactly the duplicate-registration report this fix addresses.
      */
      await client.invalidateQueries({ queryKey: ['runtimes'] });
      await client.invalidateQueries({ queryKey: ['runtimes', 'preferences'] });
      toast.success(translate('settings.saved'));
      // The path is registered but not probed (saving must not spawn `--help`).
      // Say so, and say where the probe lives — otherwise "未探测" reads as a bug.
      const mirrored = (saved as { runtime_default_synced?: string }).runtime_default_synced;
      if (mirrored) {
        toast.info(translate('settings.systemRuntimeRegistered'));
      }
      // Rebase onto the fresh server baseline WITHOUT clearing the draft: clearing
      // it (`setDraft(null)`) unmounted controls and silently wiped any edit the
      // user made while the save/refetch was still in flight. Keys the user touched
      // after this save started keep their newer value and stay dirty.
      const fresh = client.getQueryData<AppConfig>(['system', 'config']) ?? {
        ...snapshotBaseline,
        ...changes,
      };
      const current = draftRef.current ?? snapshotDraft;
      const nextDraft = { ...fresh };
      const targetRecord = nextDraft as Record<string, unknown>;
      for (const key of Object.keys(current)) {
        if (!valuesEqual(current[key as keyof AppConfig], snapshotDraft[key as keyof AppConfig])) {
          targetRecord[key] = current[key as keyof AppConfig];
        }
      }
      baselineRef.current = { ...fresh };
      draftRef.current = nextDraft;
      cache.set(scopeKey, { draft: nextDraft, baseline: { ...fresh } });
      setDraft(nextDraft);
      return true;
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      return false;
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  return {
    config,
    draft,
    patch,
    setDraft,
    save,
    saving,
    dirty: isConfigDraftDirty(draft, baselineRef.current),
  };
}

/** The save button every config tab ends with. */
export function SaveRow({
  onSave,
  saving,
  dirty,
}: {
  onSave: () => void;
  saving: boolean;
  dirty: boolean;
}) {
  return (
    <div className="flex justify-end gap-2 border-t border-[var(--border)] pt-4">
      <Button variant="primary" onClick={onSave} loading={saving} disabled={!dirty}>
        {translate('settings.save')}
      </Button>
    </div>
  );
}

/** Loading gate shared by the config tabs. */
export function ConfigLoading({ pending }: { pending: boolean }) {
  if (!pending) return null;
  return <LoadingState label={translate('settings.loading')} />;
}
