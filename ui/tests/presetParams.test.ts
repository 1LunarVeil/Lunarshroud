import { describe, expect, it } from 'vitest';
import type { PresetParams } from '@/lib/api/types';
import {
  PRESET_SEED_MAX,
  defaultPresetParams,
  formatSeedInput,
  isValidSeed,
  parsePresetImport,
  presetExportPayload,
  presetMatchesDraft,
  seedFromInput,
  validatePresetParams,
} from '@/features/chat/presetParams';

/**
 * Preset parameter validation shared by the manager, the inspector and import.
 *
 * These pin the cross-language number contract: `seed` is a JSON number that
 * must survive a round trip, so it is limited to safe integers `-1..2^53-1`
 * (audit D4-7). The export/import pair must accept exactly what the editor and
 * backend accept, including `seed: 0` (which is a real fixed seed, not "unset").
 */

const base = defaultPresetParams();

describe('seed validation', () => {
  it('accepts safe integers from -1 through 2^53-1 and rejects everything else', () => {
    expect(isValidSeed(0)).toBe(true);
    expect(isValidSeed(-1)).toBe(true);
    expect(isValidSeed(PRESET_SEED_MAX)).toBe(true);
    expect(isValidSeed(PRESET_SEED_MAX + 1)).toBe(false);
    expect(isValidSeed(1.5)).toBe(false);
    expect(isValidSeed(-2)).toBe(false);
    expect(isValidSeed(Number.NaN)).toBe(false);
    expect(isValidSeed('5')).toBe(false);
  });

  it('keeps empty, 0 and -1 distinct in the editor text', () => {
    expect(seedFromInput('')).toBeUndefined();
    expect(seedFromInput('0')).toBe(0);
    expect(seedFromInput('-1')).toBe(-1);
    expect(Number.isNaN(seedFromInput('1.5'))).toBe(true);
    expect(Number.isNaN(seedFromInput('abc'))).toBe(true);
    expect(formatSeedInput(0)).toBe('0');
    expect(formatSeedInput(undefined)).toBe('');
  });

  it('validates seed=0, the safe upper bound and rejects overflow/non-integers', () => {
    expect(validatePresetParams({ ...base, seed: 0 })).toEqual([]);
    expect(validatePresetParams({ ...base, seed: -1 })).toEqual([]);
    expect(validatePresetParams({ ...base, seed: PRESET_SEED_MAX })).toEqual([]);
    expect(validatePresetParams({ ...base, seed: PRESET_SEED_MAX + 1 }).map((i) => i.key)).toEqual([
      'seed',
    ]);
    expect(validatePresetParams({ ...base, seed: 1.5 }).map((i) => i.key)).toEqual(['seed']);
    expect(validatePresetParams({ ...base, seed: -2 }).map((i) => i.key)).toEqual(['seed']);
  });
});

describe('numeric ranges match the backend', () => {
  it.each([
    ['temperature', -0.1, true],
    ['temperature', 5, false],
    ['temperature', 5.1, true],
    ['top_p', 1, false],
    ['top_p', 1.1, true],
    ['top_k', 0, false],
    ['top_k', 1000, false],
    ['top_k', 1001, true],
    ['top_k', 2.5, true],
    ['min_p', -0.1, true],
    ['repeat_penalty', 0.09, true],
    ['repeat_penalty', 5, false],
    ['max_tokens', 0, true],
    ['max_tokens', -1, true],
    ['max_tokens', 1048576, false],
    ['max_tokens', 1048577, true],
  ] as const)('%s=%s invalid=%s', (key, value, invalid) => {
    const issues = validatePresetParams({ ...base, [key]: value });
    expect(issues.some((issue) => issue.key === key)).toBe(invalid);
  });
});

describe('import/export consistency', () => {
  const exportText = (params: PresetParams, overrides: Record<string, unknown> = {}) =>
    JSON.stringify({
      format: 'lunarshroud-preset',
      version: 1,
      name: 'Roundtrip',
      description: 'desc',
      system: 'prompt',
      params,
      ...overrides,
    });

  it('round-trips seed=0 through export and import', () => {
    const payload = presetExportPayload({
      name: 'Seeded',
      description: '',
      system: 'sys',
      params: { ...base, seed: 0 },
    });
    const parsed = parsePresetImport(JSON.stringify(payload));
    expect(parsed.ok).toBe(true);
    if (parsed.ok) expect(parsed.preset.params.seed).toBe(0);
  });

  it('rejects non-integer and out-of-safe-range seeds on import', () => {
    expect(parsePresetImport(exportText({ ...base, seed: 1.5 })).ok).toBe(false);
    expect(parsePresetImport(exportText({ ...base, seed: PRESET_SEED_MAX + 1 })).ok).toBe(false);
    expect(parsePresetImport(exportText({ ...base, seed: 1e30 })).ok).toBe(false);
    expect(parsePresetImport(exportText({ ...base, seed: -2 })).ok).toBe(false);
    expect(parsePresetImport(exportText({ ...base, seed: PRESET_SEED_MAX })).ok).toBe(true);
  });

  it('rejects descriptions over 2000 characters and systems over 20000 on import', () => {
    expect(parsePresetImport(exportText(base, { description: 'x'.repeat(2001) })).ok).toBe(false);
    expect(parsePresetImport(exportText(base, { description: 'x'.repeat(2000) })).ok).toBe(true);
    expect(parsePresetImport(exportText(base, { system: 'x'.repeat(20001) })).ok).toBe(false);
    expect(parsePresetImport(exportText(base, { system: 'x'.repeat(20000) })).ok).toBe(true);
  });
});

describe('presetMatchesDraft seed semantics', () => {
  const draft = (seed: number | undefined) => ({
    systemPrompt: 'sys',
    thinking: 'auto' as const,
    params: {
      ...base,
      ...(seed !== undefined ? { seed } : {}),
    },
  });
  const preset = (seed: number | undefined) => ({
    system: 'sys',
    params: { ...base, ...(seed !== undefined ? { seed } : {}) },
  });

  it('treats absent and -1 (random) as equivalent, symmetrically', () => {
    expect(presetMatchesDraft(preset(undefined), draft(-1))).toBe(true);
    expect(presetMatchesDraft(preset(-1), draft(undefined))).toBe(true);
    expect(presetMatchesDraft(preset(undefined), draft(undefined))).toBe(true);
  });

  it('distinguishes a fixed seed (including 0) from unset/random', () => {
    expect(presetMatchesDraft(preset(undefined), draft(0))).toBe(false);
    expect(presetMatchesDraft(preset(0), draft(undefined))).toBe(false);
    expect(presetMatchesDraft(preset(0), draft(0))).toBe(true);
    expect(presetMatchesDraft(preset(0), draft(-1))).toBe(false);
    expect(presetMatchesDraft(preset(7), draft(7))).toBe(true);
  });
});
