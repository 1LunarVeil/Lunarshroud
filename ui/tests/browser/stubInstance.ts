import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import net from 'node:net';
import path from 'node:path';
import type { Page } from '@playwright/test';

/**
 * A running chat instance backed by a stub "llama-server".
 *
 * Copy of the helper inside `composer-pills.spec.ts`, extracted because a second
 * spec now needs the same thing: the composer pills are honestly disabled unless a
 * chat-serving instance is running (`ComposerPills`'s `inert`), so any interaction
 * test of a pill has to build one. The stub answers `/health` and the launcher's
 * probe flips the instance to RUNNING — no model weights, no GPU, no network.
 */

const STUB_SERVER = `"""Stub llama-server: serves 200 on every GET so the launcher's
health probe reaches RUNNING. Written by the browser specs."""
import sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

args = sys.argv[1:]
port = 0
for i, arg in enumerate(args):
    if arg == "--port" and i + 1 < len(args):
        port = int(args[i + 1])

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass

server = None
for _ in range(40):
    try:
        server = HTTPServer(("127.0.0.1", port), Handler)
        break
    except OSError:
        time.sleep(0.05)
if server is None:
    raise SystemExit("stub could not bind")
print("stub llama-server listening on", port, flush=True)
server.serve_forever()
`;

async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.listen(0, '127.0.0.1', () => {
      const address = server.address();
      const port = typeof address === 'object' && address ? address.port : 0;
      server.close(() => (port ? resolve(port) : reject(new Error('no free port'))));
    });
    server.on('error', reject);
  });
}

export interface RunningInstance {
  id: string;
  port: number;
  cleanup: () => Promise<void>;
}

/**
 * Create a running chat instance from a stub server binary.
 *
 * Returns `null` (instead of failing) when the environment cannot run the stub —
 * the calling spec then skips with the honest reason rather than reporting a
 * product defect that is really a missing Python.
 */
export async function ensureRunningInstance(
  page: Page,
  name = 'knowledge-multi-spec stub',
): Promise<RunningInstance | null> {
  const dir = mkdtempSync(path.join(tmpdir(), 'lunarshroud-kb-spec-'));
  const port = await freePort();
  // Hoisted so the failure path below can clean up what the happy path created.
  // `PUT /api/system/config` registers a runtime profile before the instance is
  // even created, so there is always something to undo.
  let origin = '';
  let originalPath = '';
  let wrapperPath = '';
  try {
    const script = path.join(dir, 'stub_llama_server.py');
    writeFileSync(script, STUB_SERVER, 'utf-8');
    const wrapper = path.join(dir, 'llama-server.bat');
    wrapperPath = wrapper;
    const python = process.env.LUNARSHROUD_TEST_PYTHON || 'python';
    writeFileSync(wrapper, `@"${python}" "${script}" %*\r\n`, 'utf-8');
    const model = path.join(dir, 'model.gguf');
    writeFileSync(model, Buffer.from('gguf', 'utf-8'));

    /*
      Capture the backend origin **now**, while the page is alive and on the app.
      Reading `page.url()` inside `cleanup` was wrong: by then the test may have
      navigated (or the page may be closed), so the origin came out empty and every
      cleanup request was skipped — the temp directory was deleted while its runtime
      profile stayed registered, which is exactly the leak being fixed.
    */
    origin = (() => {
      try {
        return new URL(page.url()).origin;
      } catch {
        return '';
      }
    })();

    const original = await page.evaluate(async () => {
      const config = (await (await fetch('/api/system/config')).json()) as Record<string, unknown>;
      return String(config.llama_server_path ?? '');
    });
    originalPath = original;
    await page.evaluate((serverPath) => {
      return fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ llama_server_path: serverPath }),
      });
    }, wrapper);

    const created = await page.evaluate(async (body) => {
      const response = await fetch('/api/instances', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!response.ok) throw new Error(`instance create failed: HTTP ${response.status}`);
      return (await response.json()) as { id: string };
    }, {
      name,
      params: { model, host: '127.0.0.1', port, startup_timeout: 20 },
    });

    const cleanup = async () => {
      /*
        **Plain Node `fetch`, not `page` or Playwright's `request`.** Measured
        2026-12-10, twice: a `page.evaluate` cleanup is a silent no-op once the page
        is closed, and the `request` fixture is already released by the time a
        spec's `finally` runs. Both failed silently — the temp directory was deleted
        while the runtime profile it registered survived, and `/api/params/schema`
        then answered 400 for every later spec. Node's `fetch` has no such lifetime.
      */
      if (origin) {
        try {
          await fetch(`${origin}/api/instances/${created.id}/stop`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ force: true }),
          });
        } catch {
          /* the instance may already be gone */
        }
        try {
          await fetch(`${origin}/api/instances/${created.id}`, { method: 'DELETE' });
        } catch {
          /* best effort */
        }
        try {
          await fetch(`${origin}/api/system/config`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ llama_server_path: original }),
          });
        } catch {
          /* best effort */
        }
        /*
          **Delete the runtime registration.** Saving `llama_server_path` registers
          that executable as a runtime profile; restoring the setting does not remove
          it, so it keeps pointing at `<tmp>/llama-server.bat` after `rmSync` deletes
          the directory. The backend then answers
          `GET /api/params/schema?runtime_id=…` with **400** ("runtime probe failed: …
          re-probe it or re-locate the llama-server executable"), the parameter editor
          renders its schema-failure notice instead of any controls, and every later
          spec that opens the editor fails.

          Measured 2026-12-10: the browser gate went green → 4 reds purely from this
          leak, and each run left another dead profile behind.
        */
        const base = origin;
        const authHeaders = { 'Content-Type': 'application/json' };
        try {
          const response = await fetch(`${base}/api/runtimes`, { headers: authHeaders });
          if (response.ok) {
            const body = (await response.json()) as {
              runtimes?: Array<{ id?: string; executable_path?: string }>;
            };
            for (const item of body.runtimes ?? []) {
              // `executable_path` is the field the live route returns (read off it,
              // not guessed): matching on a wrong key silently cleaned nothing.
              const target = item.executable_path ?? '';
              const stale =
                target === wrapper ||
                target.includes('lunarshroud-kb-spec-') ||
                target.includes('lunarshroud-pill-spec-');
              if (stale && item.id) {
                await fetch(`${base}/api/runtimes/${encodeURIComponent(item.id)}`, {
                  method: 'DELETE',
                  headers: authHeaders,
                });
              }
            }
          }
        } catch {
          /* best effort: a failed cleanup must not mask the test result */
        }
      }
      try {
        rmSync(dir, { recursive: true, force: true });
      } catch {
        /* best effort: a temp dir left behind is not worth failing the run over */
      }
    };

    let running = false;
    for (let attempt = 0; attempt < 60; attempt += 1) {
      const status = await page.evaluate(async (instanceId) => {
        const response = await fetch(`/api/instances/${instanceId}`);
        if (!response.ok) return 'missing';
        return ((await response.json()) as { status: string }).status;
      }, created.id);
      if (status === 'running') {
        running = true;
        break;
      }
      if (status === 'failed' || status === 'missing') break;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    if (!running) {
      await cleanup();
      return null;
    }
    /*
      **The caller owns the cleanup, and must call it.** Returning `{ cleanup }` and
      trusting every spec to `await` it did not work: measured 2026-12-10, neither
      caller ever called it, so the temp directory's runtime profile survived every
      run, `/api/params/schema?runtime_id=…` started answering 400, and the next
      four specs that open the parameter editor failed.

      Registering `test.afterEach` *here* is not an option either — Playwright only
      accepts it at a spec file's top level, so calling it inside a helper throws
      ("test.afterEach() can only be called in a test file"). Both callers therefore
      use `try { … } finally { await instance.cleanup() }`, and `cleanup` is written
      to be idempotent and to work through the `request` context so it still runs
      after the page is gone.
    */
    return { id: created.id, port, cleanup };
  } catch {
    /*
      **The failure path leaked too, and it is the path that actually ran.**
      `PUT /api/system/config` happens *before* the instance is created, and saving
      that path registers the executable as a runtime profile. If anything after it
      throws — the instance POST, the readiness loop, a closed page — this `catch`
      ran, deleted the temp directory, and left the profile registered against a
      path that no longer exists. Measured 2026-12-10: the stub could not start in
      this environment, the spec reported itself skipped, and each run still added
      one dead profile — which is what made the parameter editor 400 for four other
      specs.
    */
    if (origin) {
      try {
        const response = await fetch(`${origin}/api/runtimes`, {
          headers: { 'Content-Type': 'application/json' },
        });
        if (response.ok) {
          const body = (await response.json()) as {
            runtimes?: Array<{ id?: string; executable_path?: string }>;
          };
          for (const item of body.runtimes ?? []) {
            const target = item.executable_path ?? '';
            if (
              item.id &&
              (target === wrapperPath ||
                target.includes('lunarshroud-kb-spec-') ||
                target.includes('lunarshroud-pill-spec-'))
            ) {
              await fetch(`${origin}/api/runtimes/${encodeURIComponent(item.id)}`, {
                method: 'DELETE',
              });
            }
          }
        }
      } catch {
        /* best effort */
      }
      try {
        await fetch(`${origin}/api/system/config`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ llama_server_path: originalPath }),
        });
      } catch {
        /* best effort */
      }
    }
    rmSync(dir, { recursive: true, force: true });
    return null;
  }
}
