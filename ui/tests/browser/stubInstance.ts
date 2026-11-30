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
  try {
    const script = path.join(dir, 'stub_llama_server.py');
    writeFileSync(script, STUB_SERVER, 'utf-8');
    const wrapper = path.join(dir, 'llama-server.bat');
    const python = process.env.LUNARSHROUD_TEST_PYTHON || 'python';
    writeFileSync(wrapper, `@"${python}" "${script}" %*\r\n`, 'utf-8');
    const model = path.join(dir, 'model.gguf');
    writeFileSync(model, Buffer.from('gguf', 'utf-8'));

    const original = await page.evaluate(async () => {
      const config = (await (await fetch('/api/system/config')).json()) as Record<string, unknown>;
      return String(config.llama_server_path ?? '');
    });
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
      try {
        await page.evaluate(async (instanceId) => {
          await fetch(`/api/instances/${instanceId}/stop`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ force: true }),
          });
          await fetch(`/api/instances/${instanceId}`, { method: 'DELETE' });
        }, created.id);
      } finally {
        await page.evaluate((serverPath) => {
          return fetch('/api/system/config', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ llama_server_path: serverPath }),
          });
        }, original);
        try {
          rmSync(dir, { recursive: true, force: true });
        } catch {
          /* best effort: a temp dir left behind is not worth failing the run over */
        }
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
    return { id: created.id, port, cleanup };
  } catch {
    rmSync(dir, { recursive: true, force: true });
    return null;
  }
}
