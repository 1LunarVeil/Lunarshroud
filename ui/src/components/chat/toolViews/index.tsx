import { FileText, Globe, Search, Wrench } from 'lucide-react';
import type { ReactNode } from 'react';
import { cn } from '@/lib/utils';
import { KnowledgeSearchView } from './KnowledgeSearchView';
import { ReadFileView } from './ReadFileView';
import { WebSearchView } from './WebSearchView';
import { GenericView } from './GenericView';

/**
 * Choosing how one tool call is drawn.
 *
 * **Why a router instead of one generic card.** Every tool used to render the same
 * way: a header, a pretty-printed `JSON.stringify(arguments, null, 2)`, then the raw
 * result text. That is the correct *fallback* and a bad primary view — a `kb_search`
 * result is a list of documents with pages, not a JSON blob from a schema the user
 * has never seen. Measured 2026-12-09: one question produced six `kb_search` cards
 * and ~140 lines of JSON, with the answer pushed off screen.
 *
 * **This layer is presentation only.** It does not decide whether a call is
 * allowed, what its risk is, or whether it needs approval — those come from
 * `agent_preview.describe` on the server, the one implementation shared with the
 * executor (AGENTS §2.54). A view can only choose how to *show* something the gate
 * already permits.
 *
 * **`run_command` deliberately has no dedicated view.** Showing a program and its
 * arguments laid out like a command line invites two mistakes at once: reading it as
 * a shell string (the executor never uses one — AGENTS §2.37 is `shell=False` with
 * an argument list), and copying it back into a terminal where quoting differs.
 * Generic rendering keeps the arguments visibly structured, which is the honest
 * representation of an argv list.
 *
 * A parse failure or an unexpected result shape falls back to `GenericView`, never
 * to an error: rendering is not a security boundary, and a tool whose output this
 * build did not anticipate must still be readable.
 */
export interface ToolViewProps {
  name: string;
  /** Parsed arguments, or `null` when the model emitted invalid JSON. */
  args: Record<string, unknown> | null;
  /** Raw result text, when a result exists. */
  content?: string;
  /** `undefined` = the outcome was never recorded (see `ToolResultBlock`). */
  status?: 'ok' | 'error' | 'unknown';
}

export type ToolViewKind = 'knowledge' | 'file' | 'web' | 'generic';

/** Tools whose results are passages with document names and pages. */
const KNOWLEDGE_TOOLS = new Set(['kb_search', 'kb_manage', 'knowledge_search']);
/** Tools that read a file or list a directory. */
const FILE_TOOLS = new Set([
  'read_file',
  'list_directory',
  'write_file',
  'edit_file',
  'create_directory',
  'move_path',
  'delete_path',
  'search_files',
]);
/** Tools that reach the network for a URL or a query. */
const WEB_TOOLS = new Set(['web_search', 'web_fetch']);

export function toolViewKind(name: string): ToolViewKind {
  if (KNOWLEDGE_TOOLS.has(name)) return 'knowledge';
  if (FILE_TOOLS.has(name)) return 'file';
  if (WEB_TOOLS.has(name)) return 'web';
  return 'generic';
}

export function ToolView({ name, args, content, status }: ToolViewProps) {
  switch (toolViewKind(name)) {
    case 'knowledge':
      return <KnowledgeSearchView name={name} args={args} content={content} status={status} />;
    case 'file':
      return <ReadFileView name={name} args={args} content={content} status={status} />;
    case 'web':
      return <WebSearchView name={name} args={args} content={content} status={status} />;
    default:
      return <GenericView name={name} args={args} content={content} status={status} />;
  }
}

/**
 * A one-line description of what the call asked for, for the collapsed row.
 *
 * A folded run must still say what happened: `kb_search · 12月5日 事件` is readable
 * at a glance, where a bare tool name is not.
 */
export function summaryOf(name: string, args: Record<string, unknown> | null): string {
  if (!args) return '';
  const firstString = (...keys: string[]): string => {
    for (const key of keys) {
      const value = args[key];
      if (typeof value === 'string' && value.trim()) return value.trim();
    }
    return '';
  };
  switch (toolViewKind(name)) {
    case 'knowledge':
      return firstString('query', 'q');
    case 'file':
      return firstString('path', 'file', 'directory', 'dir', 'pattern', 'query');
    case 'web':
      return firstString('url', 'query', 'q');
    default:
      return firstString('query', 'path', 'url', 'name', 'scope');
  }
}

/** A small leading glyph per view kind, so a folded run is scannable. */
export function ToolGlyph({ name }: { name: string }): ReactNode {
  const kind = toolViewKind(name);
  const Icon = kind === 'knowledge' ? Search : kind === 'file' ? FileText : kind === 'web' ? Globe : Wrench;
  return (
    <Icon
      size={11}
      aria-hidden="true"
      className={cn('shrink-0', kind === 'generic' && 'opacity-70')}
    />
  );
}

export { GenericView, KnowledgeSearchView, ReadFileView, WebSearchView };
