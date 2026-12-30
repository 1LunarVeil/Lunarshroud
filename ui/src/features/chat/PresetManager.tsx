import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Copy, Download, Plus, Save, Star, Trash2, Upload } from 'lucide-react';
import { chatPresetsApi } from '@/lib/api';
import { saveTextAsFile } from '@/lib/api/client';
import type { ChatPresetState, Preset, PresetParams } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/Button';
import { Dialog, DialogContent, DialogFooter } from '@/components/ui/Dialog';
import { Field, Input } from '@/components/ui/Input';
import {
  PRESET_PARAM_FIELDS,
  PRESET_THINKING_OPTIONS,
  defaultPresetParams,
  formatSeedInput,
  formatPresetIssues,
  parsePresetImport,
  presetExportPayload,
  seedFromInput,
  validatePresetParams,
  type PresetNumericKey,
} from '@/features/chat/presetParams';
import { ParamNumberRow } from '@/features/chat/ParamNumberRow';
import type { ThinkingMode } from '@/features/chat/settings';

/** The query key shared by the inspector, the sidebar and this manager. */
export const CHAT_PRESETS_QUERY_KEY = ['chat', 'presets'] as const;

type NumericValues = Record<PresetNumericKey, number>;

function valuesFromParams(params: PresetParams): NumericValues {
  const out = {} as NumericValues;
  for (const field of PRESET_PARAM_FIELDS) out[field.key] = params[field.key];
  return out;
}

/**
 * The LM Studio-style preset manager.
 *
 * Left: the saved presets (with the default one starred). Right: the editor.
 * Every mutation writes the returned state straight into the shared
 * `['chat', 'presets']` cache and then invalidates it, so the inspector's
 * preset selector and the sidebar's default indicator follow along without a
 * reload. Backend validation failures are shown verbatim (localized through
 * `localizeBackendError`); parameter ranges are also checked here so an invalid
 * number never reaches the server.
 */
export function PresetManager({
  open,
  onClose,
  onApply,
}: {
  open: boolean;
  onClose: () => void;
  /** Fill the inspector draft / apply to the current conversation. */
  onApply: (preset: Preset) => void | Promise<void>;
}) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: CHAT_PRESETS_QUERY_KEY,
    queryFn: chatPresetsApi.list,
    staleTime: 30_000,
    refetchOnWindowFocus: false,
    enabled: open,
  });
  const state = query.data;
  const presets = useMemo(() => state?.presets ?? [], [state]);
  const defaultPresetId = state?.default_preset_id ?? null;

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [system, setSystem] = useState('');
  const [thinking, setThinking] = useState<ThinkingMode>('auto');
  const [values, setValues] = useState<NumericValues>(() => valuesFromParams(defaultPresetParams()));
  // Raw text so "empty" (no seed key) and "0" stay distinguishable; validation
  // turns non-integers into a readable issue instead of dropping the input.
  const [seedText, setSeedText] = useState('');
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);
  /**
   * `${id}:${updated_at}` of the preset currently loaded into the editor.
   *
   * The reload effect keys on this rather than on object identity: a
   * `setDefault` response replaces the state (new object) without changing the
   * preset's `updated_at`, and reloading there would silently discard unsaved
   * edits. A real save changes `updated_at`, and selecting/new/duplicate resets
   * the key so the editor always reloads when it should.
   */
  const loadedKeyRef = useRef<string | null>(null);

  const selected = useMemo(
    () => presets.find((preset) => preset.id === selectedId) ?? null,
    [presets, selectedId],
  );

  // Pick a selection when the dialog opens or after the current one disappears.
  useEffect(() => {
    if (!open || creating) return;
    if (selectedId && presets.some((preset) => preset.id === selectedId)) return;
    const nextId =
      defaultPresetId && presets.some((preset) => preset.id === defaultPresetId)
        ? defaultPresetId
        : (presets[0]?.id ?? null);
    if (nextId !== selectedId) setSelectedId(nextId);
  }, [open, creating, selectedId, presets, defaultPresetId]);

  // Load the selected preset into the editor whenever the selection (or its
  // server version) changes. Typing only flips `dirty`, not `selected`, so an
  // unsaved edit is never overwritten by a background refetch.
  useEffect(() => {
    if (!open || creating || !selected) return;
    const key = `${selected.id}:${selected.updated_at}`;
    if (loadedKeyRef.current === key) return;
    loadedKeyRef.current = key;
    setName(selected.name);
    setDescription(selected.description ?? '');
    setSystem(selected.system ?? '');
    setThinking(selected.params.thinking);
    setValues(valuesFromParams(selected.params));
    setSeedText(formatSeedInput(selected.params.seed));
    setDirty(false);
    setConfirmDelete(false);
  }, [open, creating, selected]);

  // The delete confirmation is a two-click arming state; it disarms itself.
  useEffect(() => {
    if (!confirmDelete) return;
    const timer = window.setTimeout(() => setConfirmDelete(false), 4000);
    return () => window.clearTimeout(timer);
  }, [confirmDelete]);

  const applyState = (next: ChatPresetState) => {
    queryClient.setQueryData(CHAT_PRESETS_QUERY_KEY, next);
  };

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: CHAT_PRESETS_QUERY_KEY });
  };

  const currentParams = (): PresetParams => {
    const seed = seedFromInput(seedText);
    return {
      ...values,
      thinking,
      ...(seed !== undefined ? { seed } : {}),
    };
  };

  const selectPreset = (id: string) => {
    loadedKeyRef.current = null;
    setSelectedId(id);
    setCreating(false);
    setConfirmDelete(false);
  };

  const startNew = () => {
    loadedKeyRef.current = null;
    setCreating(true);
    setSelectedId(null);
    setName('');
    setDescription('');
    setSystem('');
    const defaults = state?.defaults.params ?? defaultPresetParams();
    setThinking(defaults.thinking);
    setValues(valuesFromParams(defaults));
    // A new preset must not inherit a fixed seed from the global defaults.
    setSeedText('');
    setDirty(false);
    setConfirmDelete(false);
  };

  const duplicate = () => {
    if (!selected) return;
    loadedKeyRef.current = null;
    setCreating(true);
    setSelectedId(null);
    setName(`${selected.name} ${translate('chat.presetCopySuffix')}`);
    setDescription(selected.description ?? '');
    setSystem(selected.system ?? '');
    setThinking(selected.params.thinking);
    setValues(valuesFromParams(selected.params));
    setSeedText(formatSeedInput(selected.params.seed));
    setDirty(false);
    setConfirmDelete(false);
  };

  const validateEditor = (): PresetParams | null => {
    const trimmed = name.trim();
    if (!trimmed) {
      toast.error(translate('chat.presetNameRequired'));
      return null;
    }
    if (trimmed.length > 80) {
      toast.error(translate('chat.presetNameTooLong', { max: 80 }));
      return null;
    }
    if (description.length > 2000) {
      toast.error(translate('chat.presetDescriptionTooLong', { max: 2000 }));
      return null;
    }
    if (system.length > 20000) {
      toast.error(translate('chat.presetSystemTooLong', { max: 20000 }));
      return null;
    }
    const params = currentParams();
    const issues = validatePresetParams(params);
    if (issues.length) {
      toast.error(formatPresetIssues(issues));
      return null;
    }
    return params;
  };

  const save = async () => {
    const params = validateEditor();
    if (!params) return;
    const body = {
      name: name.trim(),
      description,
      system,
      params,
    };
    setBusy(true);
    try {
      if (creating || !selectedId) {
        const result = await chatPresetsApi.create(body);
        applyState(result.state);
        setCreating(false);
        setSelectedId(result.preset.id);
        toast.success(translate('chat.presetCreated'));
      } else {
        const result = await chatPresetsApi.update(selectedId, body);
        applyState(result.state);
        setSelectedId(result.preset.id);
        toast.success(translate('chat.presetSaved'));
      }
      setDirty(false);
      refresh();
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!selectedId || creating) return;
    if (!confirmDelete) {
      setConfirmDelete(true);
      return;
    }
    setBusy(true);
    try {
      const next = await chatPresetsApi.remove(selectedId);
      applyState(next);
      const remaining = next.presets ?? [];
      const fallback =
        (next.default_preset_id
          ? remaining.find((preset) => preset.id === next.default_preset_id)
          : undefined) ??
        remaining[0] ??
        null;
      setSelectedId(fallback?.id ?? null);
      setCreating(false);
      setConfirmDelete(false);
      toast.success(translate('chat.presetDeleted'));
      refresh();
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  const toggleDefault = async () => {
    if (!selectedId || creating) return;
    const clearing = defaultPresetId === selectedId;
    setBusy(true);
    try {
      const next = await chatPresetsApi.setDefault(clearing ? null : selectedId);
      applyState(next);
      toast.success(
        translate(clearing ? 'chat.presetDefaultCleared' : 'chat.presetDefaultSet'),
      );
      refresh();
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  const apply = async () => {
    const params = currentParams();
    const issues = validatePresetParams(params);
    if (issues.length) {
      toast.error(formatPresetIssues(issues));
      return;
    }
    const preset: Preset = {
      id: selectedId ?? 'draft',
      name: name.trim() || translate('chat.presetUntitled'),
      description,
      system,
      params,
      created_at: selected?.created_at ?? 0,
      updated_at: selected?.updated_at ?? 0,
    };
    setBusy(true);
    try {
      await onApply(preset);
      onClose();
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  const exportPreset = async () => {
    // Export must produce a file the importer (and the backend) accepts: run the
    // very same editor checks as Save before writing anything.
    const params = validateEditor();
    if (!params) return;
    const trimmed = name.trim();
    const payload = presetExportPayload({
      name: trimmed,
      description,
      system,
      params,
    });
    const safeName = trimmed.replace(/[\\/:*?"<>|]+/g, '_').trim() || 'preset';
    setBusy(true);
    try {
      const result = await saveTextAsFile(
        `${safeName}.lunarshroud-preset.json`,
        JSON.stringify(payload, null, 2),
        { mimeType: 'application/json', filters: [{ name: 'JSON', extensions: ['json'] }] },
      );
      if (result.saved) {
        toast.success(
          result.path
            ? translate('chat.exportedTo', { path: result.path })
            : translate('chat.presetExported'),
        );
      }
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  const importFile = async (file: File | undefined) => {
    if (!file) return;
    let text: string;
    try {
      text = await file.text();
    } catch {
      toast.error(translate('chat.presetInvalid'));
      return;
    }
    const parsed = parsePresetImport(text);
    if (!parsed.ok) {
      toast.error(parsed.error);
      return;
    }
    setBusy(true);
    try {
      const result = await chatPresetsApi.create(parsed.preset);
      applyState(result.state);
      setCreating(false);
      setSelectedId(result.preset.id);
      toast.success(translate('chat.presetImported', { name: result.preset.name }));
      refresh();
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  const issues = validatePresetParams(currentParams());
  const hasEditor = creating || Boolean(selected);
  const isDefault = Boolean(selectedId && defaultPresetId === selectedId && !creating);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent
        title={translate('chat.presetManagerTitle')}
        description={translate('chat.presetManagerDesc')}
        size="lg"
      >
        <div className="flex h-[min(600px,74vh)] flex-col" data-testid="preset-manager">
          <div className="flex min-h-0 flex-1">
            <aside className="flex w-48 shrink-0 flex-col gap-2 border-e border-[var(--border)] p-3">
              <Button
                variant="secondary"
                size="sm"
                data-testid="preset-new"
                onClick={startNew}
                disabled={busy}
              >
                <Plus size={12} aria-hidden="true" />
                {translate('chat.presetNew')}
              </Button>
              <ul
                aria-label={translate('chat.presetListLabel')}
                className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto"
              >
                {presets.map((preset) => {
                  const active = !creating && preset.id === selectedId;
                  return (
                    <li key={preset.id}>
                      <button
                        type="button"
                        data-testid={`preset-item-${preset.id}`}
                        aria-current={active ? 'true' : undefined}
                        onClick={() => selectPreset(preset.id)}
                        className={cn(
                          'flex w-full items-center gap-1 rounded-[var(--radius-sm)] px-2 py-1.5 text-start text-[length:var(--text-xs)]',
                          active
                            ? 'bg-[var(--selected)] font-medium text-[var(--text)]'
                            : 'text-[var(--text-secondary)] hover:bg-[var(--hover)]',
                        )}
                      >
                        <span className="min-w-0 flex-1 truncate">{preset.name}</span>
                        {preset.id === defaultPresetId ? (
                          <Star
                            size={11}
                            aria-label={translate('chat.presetDefaultBadge')}
                            className="shrink-0 fill-current text-[var(--accent)]"
                          />
                        ) : null}
                      </button>
                    </li>
                  );
                })}
              </ul>
              {!presets.length && !creating ? (
                <p
                  data-testid="preset-empty"
                  className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                >
                  {translate('chat.presetEmpty')}
                </p>
              ) : null}
            </aside>

            <section className="flex min-w-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
              {!hasEditor ? (
                <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                  {translate('chat.presetEmpty')}
                </p>
              ) : (
                <>
                  <Field label={translate('chat.presetName')} htmlFor="preset-name">
                    <Input
                      id="preset-name"
                      data-testid="preset-name"
                      value={name}
                      maxLength={80}
                      onChange={(event) => {
                        setName(event.target.value);
                        setDirty(true);
                      }}
                      placeholder={translate('chat.presetName')}
                    />
                  </Field>
                  <Field label={translate('chat.presetDescription')} htmlFor="preset-description">
                    <Input
                      id="preset-description"
                      data-testid="preset-description"
                      value={description}
                      maxLength={2000}
                      onChange={(event) => {
                        setDescription(event.target.value);
                        setDirty(true);
                      }}
                      placeholder={translate('chat.presetDescription')}
                    />
                  </Field>
                  <Field label={translate('chat.systemPrompt')} htmlFor="preset-system">
                    <textarea
                      id="preset-system"
                      data-testid="preset-system"
                      value={system}
                      maxLength={20000}
                      rows={6}
                      onChange={(event) => {
                        setSystem(event.target.value);
                        setDirty(true);
                      }}
                      className="w-full resize-y rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 py-1.5 text-[length:var(--text-xs)] leading-[var(--leading-relaxed)]"
                    />
                  </Field>
                  <fieldset className="flex flex-col gap-1.5">
                    <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
                      {translate('chat.thinkingMode')}
                    </legend>
                    <div className="flex gap-1" role="group" aria-label={translate('chat.thinkingMode')}>
                      {PRESET_THINKING_OPTIONS.map(([value, key]) => {
                        const active = thinking === value;
                        return (
                          <button
                            key={value}
                            type="button"
                            data-testid={`preset-thinking-${value}`}
                            aria-pressed={active}
                            onClick={() => {
                              setThinking(value);
                              setDirty(true);
                            }}
                            className={cn(
                              'min-h-[var(--control-h-sm)] flex-1 rounded-[var(--radius-sm)] border px-2 text-[length:var(--text-2xs)]',
                              active
                                ? 'border-[var(--accent)] bg-[var(--accent-subtle)] text-[var(--accent-text)]'
                                : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
                            )}
                          >
                            {translate(key)}
                          </button>
                        );
                      })}
                    </div>
                  </fieldset>
                  <fieldset className="flex flex-col gap-2">
                    <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
                      {translate('chat.sampling')}
                    </legend>
                    {PRESET_PARAM_FIELDS.map((field) => (
                      <ParamNumberRow
                        key={field.key}
                        field={field}
                        label={translate(field.labelKey)}
                        value={values[field.key]}
                        testId={`preset-${field.key.replace(/_/g, '-')}`}
                        describedBy={issues.length ? 'preset-params-error' : undefined}
                        onChange={(value) => {
                          setValues((current) => ({ ...current, [field.key]: value }));
                          setDirty(true);
                        }}
                      />
                    ))}
                    <Field label={translate('chat.presetSeedLabel')} htmlFor="preset-seed">
                      <Input
                        id="preset-seed"
                        data-testid="preset-seed"
                        value={seedText}
                        inputMode="numeric"
                        placeholder={translate('chat.presetSeedPlaceholder')}
                        onChange={(event) => {
                          setSeedText(event.target.value);
                          setDirty(true);
                        }}
                      />
                    </Field>
                    <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                      {translate('chat.presetSeedHelp')}
                    </p>
                    {issues.length ? (
                      <p
                        id="preset-params-error"
                        role="alert"
                        data-testid="preset-params-error"
                        className="text-[length:var(--text-2xs)] text-[var(--danger)]"
                      >
                        {formatPresetIssues(issues)}
                      </p>
                    ) : null}
                  </fieldset>
                  {dirty ? (
                    <p
                      data-testid="preset-dirty"
                      className="text-[length:var(--text-2xs)] text-[var(--warning)]"
                    >
                      {translate('chat.presetUnsaved')}
                    </p>
                  ) : null}
                </>
              )}
            </section>
          </div>

          <DialogFooter className="flex-wrap">
            <input
              ref={fileRef}
              type="file"
              accept="application/json,.json"
              data-testid="preset-import-input"
              aria-label={translate('chat.presetImport')}
              className="sr-only"
              onChange={(event) => {
                const file = event.target.files?.[0];
                // Allow picking the same file again after fixing it.
                event.target.value = '';
                void importFile(file);
              }}
            />
            <div className="me-auto flex flex-wrap items-center gap-1.5">
              <Button
                variant="ghost"
                size="sm"
                data-testid="preset-import"
                onClick={() => fileRef.current?.click()}
                disabled={busy}
              >
                <Upload size={12} aria-hidden="true" />
                {translate('chat.presetImport')}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                data-testid="preset-export"
                onClick={() => void exportPreset()}
                disabled={busy || !hasEditor}
              >
                <Download size={12} aria-hidden="true" />
                {translate('chat.presetExport')}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                data-testid="preset-duplicate"
                onClick={duplicate}
                disabled={busy || !selected || creating}
              >
                <Copy size={12} aria-hidden="true" />
                {translate('chat.presetDuplicate')}
              </Button>
              <Button
                variant={confirmDelete ? 'danger' : 'dangerGhost'}
                size="sm"
                data-testid="preset-delete"
                onClick={() => void remove()}
                disabled={busy || !selected || creating}
              >
                <Trash2 size={12} aria-hidden="true" />
                {translate(confirmDelete ? 'chat.presetDeleteConfirm' : 'chat.presetDelete')}
              </Button>
            </div>
            <Button
              variant="secondary"
              size="sm"
              data-testid="preset-apply"
              onClick={() => void apply()}
              disabled={busy || !hasEditor}
            >
              {translate('chat.presetApplyCurrent')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              data-testid="preset-set-default"
              onClick={() => void toggleDefault()}
              disabled={busy || !selected || creating}
              aria-pressed={isDefault}
            >
              <Star size={12} aria-hidden="true" className={isDefault ? 'fill-current' : undefined} />
              {translate(isDefault ? 'chat.presetUnsetDefault' : 'chat.presetSetDefault')}
            </Button>
            <Button
              variant="primary"
              size="sm"
              data-testid="preset-save"
              loading={busy}
              onClick={() => void save()}
              disabled={!hasEditor}
            >
              <Save size={12} aria-hidden="true" />
              {translate('chat.presetSave')}
            </Button>
          </DialogFooter>
        </div>
      </DialogContent>
    </Dialog>
  );
}
