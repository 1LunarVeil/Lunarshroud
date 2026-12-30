import { FolderOpen } from 'lucide-react';
import type { Project } from '@/lib/api';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';

/**
 * Which project / working folder the conversation on screen belongs to.
 *
 * The 2026-12-29 live report: a chat created from the ordinary "New chat" path
 * had no project and no tool root, so the model truthfully answered that it had
 * no filesystem access — while the user believed they were working in their
 * project. The sidebar grouping alone is not enough: the transcript must say
 * which workspace the next run will use, every time, including for a plain chat
 * (which says so explicitly instead of showing a fake project).
 *
 * This is a fixed strip above the thread, not part of the scrolling transcript,
 * and not inside the composer dock where `RagServicesNotice` / approvals live.
 */
export function ChatWorkspaceBanner({
  project,
  projectId,
  workspace,
  pending = false,
  onLocateProject,
  onUsePlain,
}: {
  project: Project | null;
  projectId: string | null;
  workspace: string | null;
  /** True while a brand-new conversation is waiting for its first message. */
  pending?: boolean;
  onLocateProject?: () => void;
  onUsePlain?: () => void;
}) {
  const path = workspace?.trim() ?? '';
  const isProject = Boolean(project || projectId);
  let label: string;
  if (project) {
    if (pending) {
      label = path
        ? `${translate('chat.workspacePendingProject', { name: project.name })} · ${path}`
        : translate('chat.workspacePendingProject', { name: project.name });
    } else {
      label = path
        ? translate('chat.workspaceProject', { name: project.name, path })
        : translate('chat.workspaceProjectNoFolder', { name: project.name });
    }
  } else if (projectId) {
    label = `${translate('chat.workspaceProjectUnavailable')}${path ? ` · ${path}` : ''}`;
  } else {
    label = path
      ? translate('chat.workspacePlainWithRoot', { path })
      : translate('chat.workspacePlain');
  }

  return (
    <div
      data-testid="chat-workspace-banner"
      data-context={isProject ? 'project' : 'plain'}
      data-project-id={project?.id ?? projectId ?? ''}
      data-workspace={path}
      data-pending={pending ? 'true' : undefined}
      role="status"
      aria-label={label}
      className={cn(
        'flex shrink-0 flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-[var(--border)]',
        'bg-[var(--surface-sunken)] px-3 py-1 text-[length:var(--text-2xs)] text-[var(--text-secondary)]',
      )}
    >
      <FolderOpen
        size={12}
        aria-hidden="true"
        className={cn(
          'shrink-0',
          isProject ? 'text-[var(--accent-text)]' : 'text-[var(--text-tertiary)]',
        )}
      />
      <span className="min-w-0 break-anywhere" title={path || undefined}>
        {label}
      </span>
      {project && onLocateProject ? (
        <button
          type="button"
          data-testid="chat-workspace-locate"
          onClick={onLocateProject}
          title={translate('chat.workspaceLocate')}
          aria-label={translate('chat.workspaceLocate')}
          className="inline-flex shrink-0 items-center rounded-[var(--radius-xs)] px-1 py-0.5 text-[var(--accent-text)] hover:bg-[var(--surface)] focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-[var(--border-focus)]"
        >
          {translate('chat.workspaceLocate')}
        </button>
      ) : null}
      {pending && onUsePlain ? (
        <button
          type="button"
          data-testid="chat-workspace-use-plain"
          onClick={onUsePlain}
          className="ms-auto shrink-0 rounded-[var(--radius-xs)] border border-[var(--border-control)] bg-[var(--surface)] px-1.5 py-0.5 text-[var(--text-secondary)] hover:text-[var(--text)] focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-[var(--border-focus)]"
        >
          {translate('chat.workspaceUsePlain')}
        </button>
      ) : null}
    </div>
  );
}
