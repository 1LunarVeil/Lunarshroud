import type { ParamMeta } from '@/lib/api/types';

/**
 * Parameter dependency evaluation, mirroring `backend/core/param_builder.py`.
 *
 * The backend models `depends_on` / `depends_on_any` / `depends_on_nonempty` and
 * applies them when writing argv, but the editor rendered every dependent control
 * regardless. That produced the worst kind of form: fields that look editable,
 * accept input, and are then silently dropped from the launch command.
 *
 * The rules are copied rather than inferred, and `test_spec_decoding.py` keeps a
 * second copy of this logic so the two cannot drift apart without a red test.
 * Keep the three branches in the same order as `_is_param_active`.
 */

/** `_lookup`: the stored value, or `undefined` when the key is absent. */
function lookup(values: Record<string, unknown>, key: string): unknown {
  return values[key];
}

/** `_is_empty`: null / undefined / empty string / empty array. */
function isEmpty(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === 'string') return value.trim() === '';
  if (Array.isArray(value)) return value.length === 0;
  return false;
}

/**
 * `split_multi_value`: a list, or a comma-separated string, as trimmed strings.
 *
 * `--spec-type` is a comma-separated multi-value flag, so the stored shape may be
 * either. Normalising here means `depends_on_any` works for both without the
 * caller having to know which one it got.
 */
export function splitMultiValue(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.map((item) => String(item).trim()).filter(Boolean);
  }
  const text = value === null || value === undefined ? '' : String(value).trim();
  if (!text) return [];
  return text.split(',').map((item) => item.trim()).filter(Boolean);
}

/**
 * Whether a parameter is active under the current values.
 *
 * Inactive rows are **hidden** by the editor rather than shown disabled: a greyed
 * control still occupies a row, and the user's complaint was about how little fits
 * on screen. The count of hidden rows is surfaced at the end of the group.
 */
export function isParamActive(
  param: Pick<ParamMeta, 'depends_on' | 'depends_on_any' | 'depends_on_nonempty'>,
  values: Record<string, unknown>,
): boolean {
  if (param.depends_on) {
    for (const [key, expected] of Object.entries(param.depends_on)) {
      if (lookup(values, key) !== expected) return false;
    }
  }
  if (param.depends_on_any) {
    for (const [key, allowed] of Object.entries(param.depends_on_any)) {
      const selected = splitMultiValue(lookup(values, key));
      const wanted = new Set((allowed ?? []).map((item) => String(item)));
      if (!selected.some((item) => wanted.has(item))) return false;
    }
  }
  if (param.depends_on_nonempty) {
    const key = param.depends_on_nonempty;
    const value = lookup(values, key);
    // `rope_scaling = none` means "explicitly not scaling", so the scaling knobs
    // are as inactive as if it were unset. The backend carves out the same case.
    if (key === 'rope_scaling') {
      if (value === 'none' || isEmpty(value)) return false;
    } else if (isEmpty(value)) {
      return false;
    }
  }
  return true;
}

/**
 * The parameters the launch editor may show.
 *
 * `scope` comes from the backend (`GROUP_SCOPE`), not from a list of group keys
 * here — that is what keeps the classification from drifting when a group is
 * added. A missing scope is treated as `launch`, matching `param_scope()`'s
 * deliberate fold-to-visible default.
 */
export function paramsInScope(params: ParamMeta[], scope: string): ParamMeta[] {
  return params.filter((param) => (param.scope ?? 'launch') === scope);
}
