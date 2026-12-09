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

/**
 * Parameters the launcher owns, which no launch request may carry.
 *
 * `model` comes from the model picker rather than the schema defaults;
 * `model_dir` is a scan setting. The rest are the listener's identity — host,
 * port, key, CORS origins, mount path, log destination — and a model-scoped value
 * must not be able to move the listener or widen its security boundary.
 *
 * **Why this exists at all** (bug report 2026-12-03, "锁定 8080 端口，实际端口
 * 修改无法生效"): `GET /api/params/defaults` returns *every* parameter's default,
 * including `port: 8080`. The editor seeds its form from that dict and used to
 * submit the whole thing as the launch body. `ProcessManager.start_instance`
 * reads `port != 0` as "the caller named a port" and **skips automatic
 * allocation**, so `instance_port_start` in `config.json` was never consulted —
 * a user who set it to 8081 still got `--port 8080`. And because `port` is
 * `scope: service`, the editor never rendered a field for it either: there was no
 * way to change it from the UI at all.
 *
 * Stripping the key makes it absent, which the backend reads as `0` →
 * auto-allocate from the configured range.
 *
 * The same list gates the per-model memory write (`PUT /api/models/defaults`
 * refuses these with a 400), so it lives here once and both call sites import it.
 */
export const LAUNCHER_OWNED_KEYS: ReadonlySet<string> = new Set([
  'model',
  'model_dir',
  'host',
  'port',
  'api_key',
  'cors_origins',
  'path',
  'log_file',
  'extra_args',
]);

/**
 * Drop the launcher-owned keys, except an explicit one-shot override.
 *
 * Used for the launch body **and** for what gets remembered per model. A stored
 * file written before the launch path was fixed may still contain `port`; passing
 * it back through this function on the way out keeps such a file from pinning the
 * port again.
 *
 * `options.keep` exists for the advanced editor's **single-launch port override**:
 * the user typed a port for this launch only, so it must survive this filter while
 * every other owned key (`host`, `api_key`, …) still cannot. It is deliberately an
 * allow-list rather than "keep all", and the contract gate requires the only value
 * passed here to be `'port'`. Remembered per-model defaults never pass `keep`.
 */
export function withoutLauncherOwnedKeys(
  values: Record<string, unknown>,
  options?: { keep?: readonly string[] },
): Record<string, unknown> {
  const keep = new Set(options?.keep ?? []);
  return Object.fromEntries(
    Object.entries(values).filter(([key]) => keep.has(key) || !LAUNCHER_OWNED_KEYS.has(key)),
  );
}
