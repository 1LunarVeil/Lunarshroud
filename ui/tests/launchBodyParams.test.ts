import { describe, expect, it } from 'vitest';
import {
  LAUNCHER_OWNED_KEYS,
  withoutLauncherOwnedKeys,
} from '@/features/params/dependencies';

/**
 * The launch body must not name a port (bug report 2026-12-03).
 *
 * Reported as "锁定 8080 端口，实际端口修改无法生效" — the user had set
 * `instance_port_start: 8081` in `config.json`, the parameter editor's command
 * preview still said `--port 8080`, and there was no field to change it: `port`
 * is `scope: service`, so the editor never renders it.
 *
 * The chain that produced it:
 *
 *   GET /api/params/defaults  →  {port: 8080, host: '127.0.0.1', …}
 *   the editor seeds `values` from that dict
 *   launch() sent `{...values}` as the body  ← the bug
 *   start_instance: `port != 0` means "the caller named a port"
 *                   → `find_available_port()` is never called
 *                   → `instance_port_start` is never read
 *
 * These tests pin the contract at the seam: whatever the editor holds, the body
 * it submits must be free of the launcher-owned keys.
 */
describe('the launch body never carries launcher-owned parameters', () => {
  // Mirrors `get_default_params()` closely enough to be a hostile input: the
  // real dict has 92 keys and includes all of these.
  const DEFAULT_LIKE_VALUES: Record<string, unknown> = {
    port: 8080,
    host: '127.0.0.1',
    model: '',
    model_dir: '',
    api_key: '',
    cors_origins: 'localhost',
    path: '',
    log_file: '',
    extra_args: '',
    // The keys that genuinely belong in a launch request:
    ctx_size: 8192,
    n_gpu_layers: -1,
    flash_attn: 'auto',
    jinja: true,
  };

  it('drops port, host and the rest of the listener identity', () => {
    const body = withoutLauncherOwnedKeys(DEFAULT_LIKE_VALUES);

    for (const key of LAUNCHER_OWNED_KEYS) {
      expect(body, `${key} must not reach the launch request`).not.toHaveProperty(key);
    }
    // Specifically the one that caused the report.
    expect(body).not.toHaveProperty('port');
  });

  it('keeps the parameters the editor is actually for', () => {
    const body = withoutLauncherOwnedKeys(DEFAULT_LIKE_VALUES);

    expect(body.ctx_size).toBe(8192);
    expect(body.n_gpu_layers).toBe(-1);
    expect(body.flash_attn).toBe('auto');
    expect(body.jinja).toBe(true);
  });

  it('removing port leaves the backend on its auto-allocate path', () => {
    /*
      The contract the backend actually keys on: `ProcessManager.start_instance`
      does `port = int(params.get("port", 0) or 0)` and only calls
      `find_available_port()` when that is 0. So "absent" is what makes
      `instance_port_start` matter — this asserts the property rather than the
      implementation, and fails if someone "helpfully" substitutes 8080 back in.
    */
    const body = withoutLauncherOwnedKeys({ ...DEFAULT_LIKE_VALUES, port: 8081 });
    const resolvedPort = Number(body.port ?? 0);
    expect(resolvedPort).toBe(0);
  });

  it('is a no-op for a body that never contained them', () => {
    const clean = { ctx_size: 4096, temperature: 0.8 };
    expect(withoutLauncherOwnedKeys(clean)).toEqual(clean);
  });

  it('scrubs a stored per-model file written before the fix', () => {
    /*
      Old `model-defaults/md_*.json` files may contain `port`, because the save
      path was fixed before the launch path. `ModelsPage` runs the stored params
      through the same filter, so such a file cannot pin the port again.
    */
    const staleStored = { port: 8080, ctx_size: 16384, host: '127.0.0.1' };
    const body = withoutLauncherOwnedKeys(staleStored);
    expect(body).toEqual({ ctx_size: 16384 });
  });
});

/**
 * The advanced single-launch port override.
 *
 * Default behaviour stays "no port in the request" (covered above). When the user
 * types a port, exactly that one key survives — `host`, `api_key`, `log_file` and
 * the rest of the listener identity must still be stripped, otherwise "override
 * the port" quietly becomes "let the form move the listener".
 */
describe('the advanced port override keeps only `port`', () => {
  const VALUES: Record<string, unknown> = {
    port: 8080,
    host: '127.0.0.1',
    api_key: 'secret',
    cors_origins: 'localhost',
    log_file: 'server.log',
    ctx_size: 4096,
  };

  it('keeps the explicit port and drops every other launcher-owned key', () => {
    const body = withoutLauncherOwnedKeys(VALUES, { keep: ['port'] });

    expect(body.port).toBe(8080);
    for (const key of ['host', 'api_key', 'cors_origins', 'log_file']) {
      expect(body, `${key} must stay out of the request`).not.toHaveProperty(key);
    }
    expect(body.ctx_size).toBe(4096);
  });

  it('leaves the launcher on auto-allocate when no override is passed', () => {
    const body = withoutLauncherOwnedKeys(VALUES, undefined);
    expect(Number(body.port ?? 0)).toBe(0);
  });
});
