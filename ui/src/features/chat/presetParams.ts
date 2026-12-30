import type { Preset, PresetParams } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { CHAT_PARAM_DEFAULTS, type ThinkingMode } from '@/features/chat/settings';

/**
 * The generation-parameter surface shared by the inspector and the preset
 * manager.
 *
 * One table drives the number inputs, the validation and the payload builders,
 * so the inspector's draft and a saved preset can never disagree about what a
 * field is called or which range it accepts. The ranges mirror the backend's
 * `chat_presets` validator (400 responses use the same numbers).
 */
export type PresetNumericKey =
  | 'temperature'
  | 'top_p'
  | 'top_k'
  | 'min_p'
  | 'repeat_penalty'
  | 'max_tokens';

export interface PresetParamField {
  key: PresetNumericKey;
  labelKey: string;
  min: number;
  max: number;
  step: number;
  integer: boolean;
  /** Fallback used only when a stored draft has no value at all. */
  fallback: number;
}

export const PRESET_PARAM_FIELDS: readonly PresetParamField[] = [
  {
    key: 'temperature',
    labelKey: 'inspector.temperature',
    min: 0,
    max: 5,
    step: 0.05,
    integer: false,
    fallback: Number(CHAT_PARAM_DEFAULTS.temperature),
  },
  {
    key: 'top_p',
    labelKey: 'inspector.topP',
    min: 0,
    max: 1,
    step: 0.05,
    integer: false,
    fallback: Number(CHAT_PARAM_DEFAULTS.top_p),
  },
  {
    key: 'top_k',
    labelKey: 'inspector.topK',
    min: 0,
    max: 1000,
    step: 1,
    integer: true,
    fallback: Number(CHAT_PARAM_DEFAULTS.top_k),
  },
  {
    key: 'min_p',
    labelKey: 'inspector.minP',
    min: 0,
    max: 1,
    step: 0.01,
    integer: false,
    fallback: Number(CHAT_PARAM_DEFAULTS.min_p),
  },
  {
    key: 'repeat_penalty',
    labelKey: 'inspector.repeatPenalty',
    min: 0.1,
    max: 5,
    step: 0.05,
    integer: false,
    fallback: Number(CHAT_PARAM_DEFAULTS.repeat_penalty),
  },
  {
    key: 'max_tokens',
    labelKey: 'inspector.maxTokens',
    min: 1,
    max: 1048576,
    step: 1024,
    integer: true,
    fallback: Number(CHAT_PARAM_DEFAULTS.max_tokens),
  },
];

/** Thinking choices, in the order the segmented control renders them. */
export const PRESET_THINKING_OPTIONS: ReadonlyArray<readonly [ThinkingMode, string]> = [
  ['off', 'chat.thinkingOff'],
  ['on', 'chat.thinkingOn'],
  ['auto', 'chat.thinkingAuto'],
];

const NUMERIC_KEYS = new Set<string>(PRESET_PARAM_FIELDS.map((field) => field.key));
const PARAM_KEYS = new Set<string>([...NUMERIC_KEYS, 'thinking', 'seed']);

/**
 * `seed` crosses the wire as a JSON number. The backend accepts `-1` (random)
 * through `2^53 - 1`; anything above `Number.MAX_SAFE_INTEGER` cannot survive a
 * JS parse/stringify round trip, so the UI rejects it instead of exporting a
 * file that no longer contains the user's number (audit D4-7).
 */
export const PRESET_SEED_MIN = -1;
export const PRESET_SEED_MAX = Number.MAX_SAFE_INTEGER;

/** Whether a raw value is a valid optional seed (`undefined` = not set). */
export function isValidSeed(seed: unknown): seed is number {
  return (
    typeof seed === 'number' &&
    Number.isSafeInteger(seed) &&
    seed >= PRESET_SEED_MIN &&
    seed <= PRESET_SEED_MAX
  );
}

/**
 * Parse the editor's seed text. Empty means "not set" (the key is omitted);
 * a non-integer string becomes `NaN` so validation reports it rather than the
 * editor silently dropping the user's input.
 */
export function seedFromInput(text: string): number | undefined {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  if (!/^[+-]?\d+$/.test(trimmed)) return Number.NaN;
  return Number(trimmed);
}

/** Render an optional seed into the editor's text field (empty when unset). */
export function formatSeedInput(seed: number | null | undefined): string {
  return typeof seed === 'number' && Number.isFinite(seed) ? String(seed) : '';
}

/**
 * Seeds that mean "no fixed seed": absent and `-1` (random) are equivalent, so
 * matching a preset must not report a difference between them.
 */
export function effectiveSeed(seed: unknown): number | undefined {
  if (typeof seed !== 'number' || !Number.isFinite(seed)) return undefined;
  return seed === -1 ? undefined : seed;
}

function numberOr(value: unknown, fallback: number): number {
  if (value === undefined || value === null) return fallback;
  return typeof value === 'number' ? value : Number(value);
}

function defaultParams(): PresetParams {
  return {
    temperature: Number(CHAT_PARAM_DEFAULTS.temperature),
    top_p: Number(CHAT_PARAM_DEFAULTS.top_p),
    top_k: Number(CHAT_PARAM_DEFAULTS.top_k),
    min_p: Number(CHAT_PARAM_DEFAULTS.min_p),
    repeat_penalty: Number(CHAT_PARAM_DEFAULTS.repeat_penalty),
    max_tokens: Number(CHAT_PARAM_DEFAULTS.max_tokens),
    thinking: 'auto',
  };
}

/** A complete default parameter set (same values as a fresh conversation). */
export function defaultPresetParams(thinking: ThinkingMode = 'auto'): PresetParams {
  return { ...defaultParams(), thinking };
}

/**
 * Turn the inspector draft's loose params record into the complete wire shape.
 *
 * Missing fields fall back to `CHAT_PARAM_DEFAULTS`; a present but non-numeric
 * value stays non-numeric so validation can report it instead of silently
 * replacing it with a default. `0` is a legal temperature / top_k and is kept.
 */
export function presetParamsFromDraft(
  params: Record<string, unknown>,
  thinking: ThinkingMode,
): PresetParams {
  const out = defaultParams();
  for (const field of PRESET_PARAM_FIELDS) {
    out[field.key] = numberOr(params[field.key], field.fallback);
  }
  out.thinking = thinking;
  const seed = params.seed;
  if (seed !== undefined && seed !== null) {
    out.seed = numberOr(seed, 0);
  } else {
    delete out.seed;
  }
  return out;
}

export interface PresetParamIssue {
  key: string;
  message: string;
}

/** Readable validation messages; an empty array means the params are sendable. */
export function validatePresetParams(params: PresetParams): PresetParamIssue[] {
  const issues: PresetParamIssue[] = [];
  for (const field of PRESET_PARAM_FIELDS) {
    const value = params[field.key];
    const valid =
      typeof value === 'number' &&
      Number.isFinite(value) &&
      value >= field.min &&
      value <= field.max &&
      (!field.integer || Number.isInteger(value));
    if (!valid) {
      issues.push({
        key: field.key,
        message: translate('chat.presetFieldInvalid', {
          field: translate(field.labelKey),
          min: field.min,
          max: field.max,
        }),
      });
    }
  }
  if (params.thinking !== 'on' && params.thinking !== 'off' && params.thinking !== 'auto') {
    issues.push({ key: 'thinking', message: translate('chat.presetThinkingInvalid') });
  }
  if (params.seed !== undefined) {
    if (!isValidSeed(params.seed)) {
      issues.push({ key: 'seed', message: translate('chat.presetSeedInvalid') });
    }
  }
  return issues;
}

export function formatPresetIssues(issues: readonly PresetParamIssue[]): string {
  return issues.map((issue) => issue.message).join('; ');
}

/**
 * The params a new conversation should be created with when the user picked a
 * preset in the sidebar. Deliberately **only** generation keys, thinking and the
 * system prompt: per-conversation capability params (tools, memory, knowledge)
 * keep their own defaults and are never baked into a preset.
 */
export function applyPresetToConversationParams(
  existing: Record<string, unknown>,
  preset: Pick<Preset, 'system' | 'params'>,
): Record<string, unknown> {
  const next = applyPresetToDraftParams(existing, preset);
  next.thinking = preset.params.thinking;
  if (preset.system.trim()) next.system = preset.system;
  else delete next.system;
  return next;
}

/**
 * The same merge for an inspector draft: only the sampling fields and seed
 * change. `system` and `thinking` live in their own draft fields there, so this
 * helper must not write them into `params`.
 */
export function applyPresetToDraftParams(
  existing: Record<string, unknown>,
  preset: Pick<Preset, 'params'>,
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...existing };
  for (const field of PRESET_PARAM_FIELDS) {
    next[field.key] = preset.params[field.key];
  }
  if (preset.params.seed !== undefined) next.seed = preset.params.seed;
  else delete next.seed;
  return next;
}

/** Whether a stored conversation's params equal a preset's system + sampling. */
export function presetMatchesConversation(
  preset: Pick<Preset, 'system' | 'params'>,
  params: Record<string, unknown>,
): boolean {
  const systemPrompt = typeof params.system === 'string' ? params.system : '';
  const thinking: ThinkingMode =
    params.thinking === 'on' || params.thinking === 'off' ? params.thinking : 'auto';
  return presetMatchesDraft(preset, { systemPrompt, thinking, params });
}

/** Whether a draft's system prompt, thinking and sampling all equal a preset. */
export function presetMatchesDraft(
  preset: Pick<Preset, 'system' | 'params'>,
  draft: { systemPrompt: string; thinking: ThinkingMode; params: Record<string, unknown> },
): boolean {
  if (preset.system !== draft.systemPrompt) return false;
  if (preset.params.thinking !== draft.thinking) return false;
  for (const field of PRESET_PARAM_FIELDS) {
    if (Number(draft.params[field.key]) !== preset.params[field.key]) return false;
  }
  // `undefined` and `-1` both mean "no fixed seed"; compare the effective seed
  // symmetrically so a random-seeded draft still matches a preset without seed.
  if (effectiveSeed(preset.params.seed) !== effectiveSeed(draft.params.seed)) return false;
  return true;
}

export interface PresetExportShape {
  format: 'lunarshroud-preset';
  version: 1;
  name: string;
  description: string;
  system: string;
  params: PresetParams;
}

/** The on-disk JSON shape used by "导出预设". */
export function presetExportPayload(
  preset: Pick<Preset, 'name' | 'description' | 'system' | 'params'>,
): PresetExportShape {
  return {
    format: 'lunarshroud-preset',
    version: 1,
    name: preset.name,
    description: preset.description ?? '',
    system: preset.system ?? '',
    params: preset.params,
  };
}

export type PresetImportResult =
  | {
      ok: true;
      preset: { name: string; description: string; system: string; params: PresetParams };
    }
  | { ok: false; error: string };

/**
 * Validate an imported preset file before it is POSTed.
 *
 * Both the bare `{name, description, system, params}` object and the exported
 * envelope are accepted. Unknown keys inside `params` are rejected with the
 * same wording the backend uses, and missing parameters are filled from the
 * defaults so an older/smaller file still produces a complete preset.
 */
export function parsePresetImport(text: string): PresetImportResult {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, error: translate('chat.presetInvalid') };
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { ok: false, error: translate('chat.presetInvalid') };
  }
  const root = parsed as Record<string, unknown>;
  const source =
    root.preset && typeof root.preset === 'object' && !Array.isArray(root.preset)
      ? (root.preset as Record<string, unknown>)
      : root;

  const rawName = source.name;
  const name = typeof rawName === 'string' ? rawName.trim() : '';
  if (!name) return { ok: false, error: translate('chat.presetNameRequired') };
  if (name.length > 80) {
    return {
      ok: false,
      error: translate('chat.presetNameTooLong', { max: 80 }),
    };
  }
  const description =
    source.description === undefined
      ? ''
      : typeof source.description === 'string'
        ? source.description
        : null;
  if (description === null) return { ok: false, error: translate('chat.presetInvalid') };
  if (description.length > 2000) {
    return { ok: false, error: translate('chat.presetDescriptionTooLong', { max: 2000 }) };
  }
  const system =
    source.system === undefined ? '' : typeof source.system === 'string' ? source.system : null;
  if (system === null) return { ok: false, error: translate('chat.presetInvalid') };
  if (system.length > 20000) {
    return { ok: false, error: translate('chat.presetSystemTooLong', { max: 20000 }) };
  }

  const params = defaultParams();
  const rawParams = source.params;
  if (rawParams !== undefined && rawParams !== null) {
    if (typeof rawParams !== 'object' || Array.isArray(rawParams)) {
      return { ok: false, error: translate('chat.presetInvalid') };
    }
    for (const [key, value] of Object.entries(rawParams as Record<string, unknown>)) {
      if (!PARAM_KEYS.has(key)) {
        return {
          ok: false,
          error: translate('chat.presetUnknownParam', { key }),
        };
      }
      if (key === 'thinking') {
        if (value !== 'on' && value !== 'off' && value !== 'auto') {
          return { ok: false, error: translate('chat.presetThinkingInvalid') };
        }
        params.thinking = value;
      } else if (key === 'seed') {
        if (!isValidSeed(value)) {
          return { ok: false, error: translate('chat.presetSeedInvalid') };
        }
        params.seed = value;
      } else {
        (params as unknown as Record<string, unknown>)[key] = value;
      }
    }
  }
  const issues = validatePresetParams(params);
  if (issues.length) return { ok: false, error: formatPresetIssues(issues) };
  return { ok: true, preset: { name, description, system, params } };
}
