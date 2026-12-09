import { useEffect, useState } from 'react';
import { chatApi } from '@/lib/api';
import type { ChatToolCall } from '@/lib/api/types';
import { normalizePermissionLevel } from '@/features/chat/permissions';
import { describeToolExecution, parseToolCallArguments } from '@/lib/ported/chatTools';

/** The fields the approval card needs from `agent_preview.describe`. */
export interface ToolPreview {
  ok: boolean;
  summary: string;
  reason?: string;
  risk?: string;
  argv?: string[];
}

/**
 * Server-resolved previews for a set of tool calls, keyed by call id.
 *
 * **One implementation, because the risk field is a security input.** The client's
 * `describeToolExecution` is only the first frame: it renders instantly and stands in
 * if the request fails, so an approval card never disappears. The server verdict
 * replaces it when it arrives, and `agent_preview.describe` is the same function the
 * executor consults, so the card and the gate cannot disagree about what a call
 * touches. `risk` has no client-side equivalent — a call site that guessed it once
 * let a high-risk command run unapproved (AGENTS §2.54).
 *
 * Extracted from `ToolCallBlock` when turns began rendering in segments: the approval
 * card now appears inside `ThinkingRun`, and a second copy of this request loop would
 * have been a second source of truth for the field that must have exactly one.
 *
 * `root` empty is legal only at `full` — that is the one level where a call without
 * an authorized folder is allowed, and previewing it as "no root" would contradict
 * the executor.
 */
export function useToolPreviews(
  calls: readonly ChatToolCall[],
  root: string | null,
  permissionLevel: string,
): { previews: Record<string, ToolPreview>; planFor: (call: ChatToolCall) => {
  ok: boolean;
  summary: string;
  reason?: string;
  risk?: string;
} } {
  const level = normalizePermissionLevel(permissionLevel);
  const [previews, setPreviews] = useState<Record<string, ToolPreview>>({});

  useEffect(() => {
    if (!root && level !== 'full') return;
    let cancelled = false;
    for (const call of calls) {
      const id = call.id;
      if (!id || previews[id]) continue;
      const args = parseToolCallArguments(call.function.arguments) ?? {};
      void chatApi
        .previewTool({
          name: call.function.name,
          arguments: args,
          root: root ?? '',
          permission_level: level,
        })
        .then((result) => {
          if (cancelled) return;
          setPreviews((current) =>
            current[id]
              ? current
              : {
                  ...current,
                  [id]: {
                    ok: Boolean(result.ok),
                    summary: String(result.summary ?? result.target ?? ''),
                    risk: result.risk,
                    argv: result.argv,
                  },
                },
          );
        })
        .catch(() => {
          // Keep the client-side verdict: a failed preview must not erase the
          // card, because the user still needs to be able to deny.
        });
    }
    return () => {
      cancelled = true;
    };
    // `previews` is the write target, not an input; depending on it would re-run
    // the loop on its own result.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [calls, root, level]);

  /**
   * The verdict for one call, server-first.
   *
   * The client plan is recomputed here (it is cheap and pure) rather than cached,
   * so a call whose arguments changed mid-stream cannot keep a stale summary.
   */
  const planFor = (call: ChatToolCall) => {
    const client = describeToolExecution(call.function.name, call.function.arguments, root ?? '');
    const server = call.id ? previews[call.id] : undefined;
    if (!server) return client;
    return {
      ...client,
      ok: server.ok,
      summary: server.summary || client.summary,
      risk: server.risk,
    };
  };

  return { previews, planFor };
}
