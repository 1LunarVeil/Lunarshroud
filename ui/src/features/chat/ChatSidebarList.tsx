import { AlertTriangle, Download, FolderOpen, FolderPlus, MessageSquarePlus, MoreHorizontal, Pencil, Pin, Search, Trash2, Upload, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { toast } from 'sonner';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { chatsApi, projectsApi, type Project } from '@/lib/api';
import type { Conversation } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { sortConversations, parseConversationImport, buildConversationMarkdown } from '@/lib/ported/conversations';
import { useChatSearch, useConversations } from '@/features/chat/queries';
import { Skeleton } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Field, Input, PathInput } from '@/components/ui/Input';
import { Dialog, DialogContent, DialogFooter } from '@/components/ui/Dialog';
import type { ConversationUnread } from '@/features/chat/agentNotifications';

/**
 * Conversation list, rendered into the sidebar.
 *
 * Search is server-side (`GET /api/chats/search`) because it covers message bodies
 * and attachment text — a client-side filter over titles would silently miss the
 * case people actually search for ("which conversation was that in?").
 *
 * Deleting and pinning mutate the list optimistically in the cache and let the
 * server response settle it; a failed write rolls the list back on the next
 * refetch rather than leaving a phantom row.
 */
export function ChatSidebarList({
  activeId,
  onSelect,
  onNew,
  onNewInProject,
  unreadByConversation,
}: {
  activeId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  /** Create a chat *inside* a project so it inherits the project's folder. */
  onNewInProject: (projectId: string) => void;
  /** Unread terminal results and live pending approvals, keyed by conversation id. */
  unreadByConversation?: Readonly<Record<string, ConversationUnread>>;
}) {
  const conversations = useConversations();
  const [query, setQuery] = useState('');
  const search = useChatSearch(query);
  const client = useQueryClient();
  const [renaming, setRenaming] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [menuOpen, setMenuOpen] = useState(false);
  const [creatingProject, setCreatingProject] = useState(false);
  const [projectName, setProjectName] = useState('');
  /** Absolute directory new chats in this project inherit as their tool root. */
  const [projectFolder, setProjectFolder] = useState<string | null>(null);
  const [creatingProjectRequest, setCreatingProjectRequest] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);

  /**
   * Dismiss the list menu on outside click or Escape.
   *
   * It used to close on `onMouseLeave`, which is not a dismissal anyone using a
   * keyboard can perform, and which also closes the menu the moment the pointer
   * travels between the trigger and a menu item. Escape + outside-click is the
   * behaviour every other popup in the app has, and it is what makes the menu
   * reachable without a mouse at all.
   */
  useEffect(() => {
    if (!menuOpen) return;
    const onOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (menuRef.current?.contains(target)) return;
      if (menuButtonRef.current?.contains(target)) return;
      setMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMenuOpen(false);
        menuButtonRef.current?.focus();
      }
    };
    // `click` rather than `pointerdown`: a `pointerdown` handler that calls
    // setState makes React flush a re-render before the browser dispatches the
    // following `click`, which unmounts the menu item the user just pressed — the
    // item's own onClick then never runs (measured: the menu closed and nothing
    // happened). `click` fires after the item's handler, so dismissal cannot
    // swallow the action.
    document.addEventListener('click', onOutsideClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('click', onOutsideClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);
  /**
   * Projects are fetched here rather than at page level: the sidebar is the only
   * consumer, and a project list is tiny. Grouping the conversation list by
   * project is what makes the feature visible — a project nobody can see the
   * effect of is just a row in a database.
   */
  const projects = useQuery({ queryKey: ['projects'], queryFn: projectsApi.list });
  const projectList: Project[] = projects.data?.projects ?? [];

  const ordered = useMemo(
    () => sortConversations<Conversation>(conversations.data ?? []),
    [conversations.data],
  );

  /**
   * Keep untitled rows in sync with the backend's `_auto_title`.
   *
   * `chatsApi.create` starts a conversation with an empty title; the backend
   * derives one from the first user message (`chat_store._auto_title`) when that
   * message is appended. The sidebar owns its own `['chats', 'list']` query, so
   * without a refresh here a freshly-started chat keeps showing "New chat" until
   * the user navigates away and back. Polling is bounded per conversation id
   * (12 × 2.5 s = 30 s) and only runs while an untitled row exists, so an
   * abandoned empty draft cannot keep a timer alive forever.
   */
  const untitledKey = useMemo(
    () =>
      (conversations.data ?? [])
        .filter((item) => !item.title?.trim())
        .map((item) => item.id)
        .join(','),
    [conversations.data],
  );
  const titlePollCount = useRef<Record<string, number>>({});
  useEffect(() => {
    const ids = untitledKey ? untitledKey.split(',') : [];
    const counts = titlePollCount.current;
    for (const id of Object.keys(counts)) {
      if (!ids.includes(id)) delete counts[id];
    }
    for (const id of ids) counts[id] ??= 0;
    if (!ids.some((id) => (counts[id] ?? 0) < 12)) return;
    const timer = window.setInterval(() => {
      let active = false;
      for (const id of ids) {
        if ((counts[id] ?? 0) < 12) {
          counts[id] = (counts[id] ?? 0) + 1;
          active = true;
        }
      }
      if (active) void client.invalidateQueries({ queryKey: ['chats', 'list'] });
    }, 2500);
    return () => window.clearInterval(timer);
  }, [untitledKey, client]);

  const results = query.trim() ? (search.data?.results ?? []) : [];

  const togglePin = async (conversation: Conversation) => {
    try {
      await chatsApi.update(conversation.id, { pinned: !conversation.pinned });
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  const remove = async (conversation: Conversation) => {
    if (!window.confirm(translate('chat.deleteConfirm', { title: conversation.title || translate('chat.newChat') }))) {
      return;
    }
    try {
      await chatsApi.remove(conversation.id);
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  const commitRename = async (conversation: Conversation) => {
    const next = renameValue.trim();
    setRenaming(null);
    if (!next || next === conversation.title) return;
    try {
      await chatsApi.update(conversation.id, { title: next });
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  /**
   * Export one conversation as a JSON file.
   *
   * `chatsApi.export` returns the server's own document (format tag, version,
   * conversation, messages) — this writes it verbatim instead of re-assembling a
   * client-side shape, so an exported file is always something the importer and
   * the backend agree on.
   */
  /**
   * Export a conversation.
   *
   * Two formats, because they serve different readers and the module said so
   * before either existed here: **JSON** is the re-importable backup,
   * **Markdown** is what a person opens in an editor. 1.0 shipped both; 2.0 kept
   * JSON and the Markdown path was never ported, so an "export" only produced a
   * file most users cannot read.
   *
   * The format is chosen from the file menu rather than asked for in a dialog:
   * two items, one click each, and no modal between the user and their data.
   */
  const exportConversation = async (conversation: Conversation, format: 'json' | 'md' = 'json') => {
    try {
      const safeTitle = (conversation.title || 'chat').replace(/[\\/:*?"<>|]/g, '_').slice(0, 60);
      const payload = await chatsApi.export(conversation.id);
      const body =
        format === 'md'
          ? buildConversationMarkdown(
              payload.conversation as Parameters<typeof buildConversationMarkdown>[0],
              (payload.conversation as { messages?: unknown })?.messages as Parameters<
                typeof buildConversationMarkdown
              >[1],
            )
          : JSON.stringify(payload, null, 2);
      const blob = new Blob([body], {
        type: format === 'md' ? 'text/markdown;charset=utf-8' : 'application/json',
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download =
        format === 'md' ? `${safeTitle}.md` : `${safeTitle}.lunarshroud.json`;
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast.success(translate('chat.exported'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  /**
   * Import a conversation from a file the user picks.
   *
   * The file is validated **before** the POST: `parseConversationImport` mirrors
   * what `chat_store.import_conversation` accepts, so an unsupported document is
   * rejected with a readable reason instead of a half-written row.
   */
  const importConversation = async (file: File | undefined) => {
    if (!file) return;
    try {
      const text = await file.text();
      let raw: unknown;
      try {
        raw = JSON.parse(text);
      } catch {
        toast.error(translate('chat.importInvalidJson'));
        return;
      }
      // Validate locally first so an unsupported document gets a spoken reason
      // instead of a half-written row. `parseConversationImport` mirrors what
      // `chat_store.import_conversation` accepts.
      const parsed = parseConversationImport(raw);
      if (!parsed.ok) {
        const key = `chat.importReason_${parsed.reason}`;
        const localized = translate(key);
        toast.error(localized === key ? translate('chat.importInvalid') : localized);
        return;
      }
      // POST the **original document**: the backend re-validates and discards
      // ids/timestamps itself. Sending the parsed shape instead would create a
      // second, subtly different contract.
      await chatsApi.import(raw);
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
      toast.success(translate('chat.imported'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  /**
   * Project management lives on the Projects rows themselves — including empty
   * projects, which never appear in the per-project conversation groups below
   * (`audit` P2-9). Keeping one set of controls here also avoids duplicate
   * rename/delete buttons between the top row and the group heading.
   */
  const [renamingProject, setRenamingProject] = useState<string | null>(null);
  const [projectNameDraft, setProjectNameDraft] = useState('');
  const [projectBusy, setProjectBusy] = useState<string | null>(null);
  const [editingFolder, setEditingFolder] = useState<string | null>(null);
  const [folderDraft, setFolderDraft] = useState('');

  const saveProjectFolder = async (project: Project) => {
    setProjectBusy(project.id);
    try {
      await projectsApi.update(project.id, { working_folder: folderDraft.trim() || null });
      await client.invalidateQueries({ queryKey: ['projects'] });
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
      setEditingFolder(null);
      toast.success(translate('chat.projectFolderSaved'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setProjectBusy(null);
    }
  };

  const commitProjectRename = async (project: Project) => {
    const name = projectNameDraft.trim();
    setRenamingProject(null);
    if (!name || name === project.name) return;
    setProjectBusy(project.id);
    try {
      await projectsApi.update(project.id, { name });
      await client.invalidateQueries({ queryKey: ['projects'] });
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setProjectBusy(null);
    }
  };

  const removeProject = async (project: Project) => {
    if (!window.confirm(translate('chat.projectDeleteConfirm', { name: project.name }))) return;
    setProjectBusy(project.id);
    try {
      await projectsApi.remove(project.id);
      await client.invalidateQueries({ queryKey: ['projects'] });
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
      toast.success(translate('chat.projectDeleted'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setProjectBusy(null);
    }
  };

  /** Delete every conversation older than `days`, or all but the newest `keep`. */
  const purge = async (body: { older_than_days?: number; keep?: number }, label: string) => {
    if (!window.confirm(translate('chat.purgeConfirm', { scope: label }))) return;
    try {
      const result = await chatsApi.purge(body);
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
      toast.success(translate('chat.purgeDone', { count: result.deleted }));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  /**
   * Clear every conversation.
   *
   * A **separate route**, not `purge({keep: 0})`: `purge_conversations` never
   * deletes pinned rows, so asking it to keep zero silently left the pinned ones
   * behind while the label promised "clear all". `chatsApi.clear` had no caller
   * at all until this button used it.
   */
  const clearAll = async () => {
    if (!window.confirm(translate('chat.purgeConfirm', { scope: translate('chat.purgeAll') }))) {
      return;
    }
    try {
      const result = await chatsApi.clear();
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
      toast.success(translate('chat.purgeDone', { count: result.deleted }));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  /**
   * Create a project from an inline field, not `window.prompt`.
   *
   * WebView2 in a Tauri window does not implement the blocking `prompt()` (the
   * call returns null immediately), so a `window.prompt` here is dead code in the
   * packaged build — and in the browser suite it blocks the automation. A visible
   * input row works in both, is styleable, and cannot be dismissed into a null that
   * looks like "the user cancelled".
   */
  const createProject = async () => {
    const name = projectName.trim();
    if (!name) return;
    /*
      **The folder is required.** A project without one is a plain grouping, and
      creating one by accident was the default: the submit button enabled on a
      name alone, the dialog hint called the folder optional, and the resulting
      project granted nothing — which reads as "the Agent capability is broken".
      A grouping is still possible; it is just an explicit choice now, through
      "grouping only" which leaves the folder empty **and says so**.
    */
    if (!projectFolder) {
      toast.error(translate('chat.projectFolderRequired'));
      return;
    }
    setCreatingProjectRequest(true);
    try {
      /*
        The folder travels with the project, not with the chat: every chat created
        inside it inherits it as `tool_root` on the backend, so "this chat may
        touch files" follows from *where it was created* rather than from a mode
        switch the user has to remember to turn on.
      */
      await projectsApi.create({
        name,
        ...(projectFolder ? { working_folder: projectFolder } : {}),
      });
      await client.invalidateQueries({ queryKey: ['projects'] });
      setProjectName('');
      setProjectFolder(null);
      setCreatingProject(false);
      toast.success(translate('chat.projectCreated'));
      setMenuOpen(false);
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setCreatingProjectRequest(false);
    }
  };

  /**
   * Move one conversation into a project (or out of every project).
   *
   * `null` is "ungrouped" and is a first-class choice — most conversations have no
   * project, and the menu offers it explicitly rather than making the user create
   * a bucket called "misc".
   */
  const assignProject = async (conversation: Conversation, projectId: string | null) => {
    try {
      await chatsApi.update(conversation.id, { project_id: projectId });
      await client.invalidateQueries({ queryKey: ['chats', 'list'] });
      await client.invalidateQueries({ queryKey: ['projects'] });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col border-t border-[var(--border)]">
      {/*
        **Projects are a first-class section, above the conversation list.**

        Creating one used to live inside the `⋯` menu, between "import" and two
        purge actions — three levels down, next to destructive commands. The
        reference workbenches put projects at the top of the sidebar because a
        project is the thing a chat *belongs to*, not a maintenance action. The `+`
        is always visible; a grouping is now creatable without opening a menu.
      */}
      <div className="flex items-center justify-between px-3 pb-1 pt-2.5">
        <h2 className="text-[length:var(--text-2xs)] font-medium uppercase tracking-[var(--tracking-wide)] text-[var(--text-tertiary)]">
          {translate('chat.projects')}
        </h2>
        <button
          type="button"
          data-testid="project-create-open"
          onClick={() => setCreatingProject(true)}
          aria-label={translate('chat.projectCreate')}
          title={translate('chat.projectCreate')}
          className={cn(
            'flex h-5 items-center gap-1 rounded-[var(--radius-xs)] px-1.5 text-[length:var(--text-2xs)]',
            'text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          )}
        >
          <FolderPlus size={12} aria-hidden="true" />
          {translate('chat.projectCreate')}
        </button>
      </div>
      {/*
        The project rows themselves. `ConversationGroups` renders a section per
        project further down; this compact list is the navigation surface, so an
        empty project is visible the moment it is created (it used to be skipped
        entirely until it had a member).
      */}
      <div className="flex flex-col gap-[2px] px-2 pb-1.5">
        {projectList.length === 0 ? (
          <p className="px-2 py-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('chat.projectEmptyHint')}
          </p>
        ) : (
          projectList.map((project) => (
            <div key={project.id}>
              <div
                data-testid={`project-row-${project.id}`}
                className="group/projrow flex min-h-6 items-center gap-1 rounded-[var(--radius-sm)] px-2"
              >
                <FolderOpen
                  size={12}
                  aria-hidden="true"
                  className="shrink-0 text-[var(--text-tertiary)]"
                />
                {renamingProject === project.id ? (
                  <input
                    autoFocus
                    value={projectNameDraft}
                    onChange={(event) => setProjectNameDraft(event.target.value)}
                    onBlur={() => void commitProjectRename(project)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter') void commitProjectRename(project);
                      if (event.key === 'Escape') setRenamingProject(null);
                    }}
                    aria-label={translate('chat.projectRename')}
                    className="h-5 min-w-0 flex-1 rounded-[var(--radius-xs)] border border-[var(--border-focus)] bg-[var(--surface)] px-1 text-[length:var(--text-xs)] outline-none"
                  />
                ) : (
                  <span
                    className="min-w-0 flex-1 truncate text-[length:var(--text-xs)] text-[var(--text-secondary)]"
                    title={project.working_folder ?? project.name}
                  >
                    {project.name}
                  </span>
                )}
                <div className="flex shrink-0 items-center gap-0.5">
                  <button
                    type="button"
                    data-testid={`project-row-new-chat-${project.id}`}
                    aria-label={translate('chat.projectNewChat')}
                    title={translate('chat.projectNewChat')}
                    onClick={() => onNewInProject(project.id)}
                    className="grid size-5 place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                  >
                    <MessageSquarePlus size={11} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    data-testid={`project-folder-${project.id}`}
                    aria-label={translate('chat.projectFolderEdit')}
                    title={project.working_folder ?? translate('chat.projectFolderNone')}
                    disabled={projectBusy === project.id}
                    onClick={() => {
                      setEditingFolder(editingFolder === project.id ? null : project.id);
                      setFolderDraft(project.working_folder ?? '');
                    }}
                    className="grid size-5 place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] opacity-0 transition-opacity hover:bg-[var(--hover)] hover:text-[var(--text)] group-hover/projrow:opacity-100 group-focus-within/projrow:opacity-100"
                  >
                    <FolderOpen size={11} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    data-testid={`project-rename-${project.id}`}
                    aria-label={translate('chat.projectRename')}
                    title={translate('chat.projectRename')}
                    disabled={projectBusy === project.id}
                    onClick={() => {
                      setRenamingProject(project.id);
                      setProjectNameDraft(project.name);
                    }}
                    className="grid size-5 place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] opacity-0 transition-opacity hover:bg-[var(--hover)] hover:text-[var(--text)] group-hover/projrow:opacity-100 group-focus-within/projrow:opacity-100"
                  >
                    <Pencil size={11} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    data-testid={`project-delete-${project.id}`}
                    aria-label={translate('chat.projectDelete')}
                    title={translate('chat.projectDelete')}
                    disabled={projectBusy === project.id}
                    onClick={() => void removeProject(project)}
                    className="grid size-5 place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] opacity-0 transition-opacity hover:bg-[var(--danger-subtle)] hover:text-[var(--danger)] group-hover/projrow:opacity-100 group-focus-within/projrow:opacity-100"
                  >
                    <Trash2 size={11} aria-hidden="true" />
                  </button>
                </div>
              </div>
              {editingFolder === project.id ? (
                <div className="mb-1 flex items-center gap-1 px-2 py-0.5">
                  <PathInput
                    kind="dir"
                    value={folderDraft}
                    onValueChange={setFolderDraft}
                    placeholder={translate('chat.projectFolderNone')}
                    inputSize="sm"
                    className="min-w-0 flex-1"
                  />
                  <button
                    type="button"
                    data-testid={`project-folder-save-${project.id}`}
                    disabled={projectBusy === project.id}
                    onClick={() => void saveProjectFolder(project)}
                    className="h-[var(--control-h-sm)] shrink-0 rounded-[var(--radius-sm)] px-2 text-[length:var(--text-2xs)] text-[var(--accent-text)] hover:bg-[var(--hover)]"
                  >
                    {translate('common.save')}
                  </button>
                  <button
                    type="button"
                    onClick={() => setEditingFolder(null)}
                    className="h-[var(--control-h-sm)] shrink-0 rounded-[var(--radius-sm)] px-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover)]"
                  >
                    {translate('common.cancel')}
                  </button>
                </div>
              ) : null}
            </div>
          ))
        )}
      </div>

      <div className="flex items-center justify-between border-t border-[var(--border)] px-3 pb-1 pt-2">
        <h2 className="text-[length:var(--text-2xs)] font-medium uppercase tracking-[var(--tracking-wide)] text-[var(--text-tertiary)]">
          {translate('chat.conversations')}
        </h2>
        <div className="relative flex items-center gap-0.5">
          {/*
            Import lives in a menu rather than a bare icon: it is a rare,
            destructive-adjacent action (it writes rows), and an always-visible
            upload arrow next to "new chat" reads as "import a message here".
          */}
          <button
            type="button"
            ref={menuButtonRef}
            data-testid="conversation-menu"
            onClick={() => setMenuOpen((value) => !value)}
            aria-label={translate('chat.conversationMenu')}
            aria-expanded={menuOpen}
            aria-haspopup="menu"
            title={translate('chat.conversationMenu')}
            className={cn(
              'grid size-6 place-items-center rounded-[var(--radius-sm)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
              'hover:bg-[var(--hover)] hover:text-[var(--text)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
            )}
          >
            <MoreHorizontal size={15} aria-hidden="true" />
          </button>
          <button
            type="button"
            data-testid="conversation-new"
            onClick={onNew}
            aria-label={translate('chat.newChat')}
            title={translate('chat.newChat')}
            className={cn(
              'grid size-6 place-items-center rounded-[var(--radius-sm)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
              'hover:bg-[var(--hover)] hover:text-[var(--text)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
            )}
          >
            <MessageSquarePlus size={15} aria-hidden="true" />
          </button>

          {menuOpen ? (
            <div
              ref={menuRef}
              role="menu"
              className="absolute end-0 top-7 z-[var(--z-popover)] flex w-52 flex-col rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] py-1 shadow-[var(--shadow-pop)]"
            >
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  fileRef.current?.click();
                }}
                className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] hover:bg-[var(--hover)]"
              >
                <Upload size={12} aria-hidden="true" />
                {translate('chat.importChat')}
              </button>
              {/*
                **Project creation lives in the Project section only** (2026-11-30).

                It used to be here too — inside the conversation `⋯` menu, between
                "import" and two purge actions. Two entry points for one action made
                the Project section read as a display rather than as the place
                projects are managed, which is the "项目区没有完全独立" report.
              */}
              <div className="my-1 border-t border-[var(--border)]" />
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  void purge({ older_than_days: 30 }, translate('chat.purgeOlder30'));
                }}
                className="px-2.5 py-1.5 text-start text-[length:var(--text-xs)] hover:bg-[var(--hover)]"
              >
                {translate('chat.purgeOlder30')}
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  void purge({ keep: 20 }, translate('chat.purgeKeep20'));
                }}
                className="px-2.5 py-1.5 text-start text-[length:var(--text-xs)] hover:bg-[var(--hover)]"
              >
                {translate('chat.purgeKeep20')}
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenuOpen(false);
                  void clearAll();
                }}
                className="px-2.5 py-1.5 text-start text-[length:var(--text-xs)] text-[var(--danger)] hover:bg-[var(--danger-subtle)]"
              >
                {translate('chat.purgeAll')}
              </button>
            </div>
          ) : null}

          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            aria-label={translate('chat.importChat')}
            className="sr-only"
            onChange={(event) => void importConversation(event.target.files?.[0])}
          />
        </div>
      </div>

      {/*
        Inline project creation. It replaces `window.prompt`, which WebView2 in a
        Tauri window does not implement: the packaged app would have created nothing
        and shown no reason. Enter commits, Escape cancels, and the field keeps its
        value if the request fails (the Save-in-place rule from AGENTS §2.20).
      */}
      {/*
        Project creation is a **dialog**, not an inline row (2026-11-28). A project
        is no longer just a label: it carries a working folder, and every chat
        created inside it inherits that folder as its tool root — which is what
        lets the model read and write files there. A one-line inline field cannot
        ask for a directory, and a project created silently without one would look
        like the Agent capability is broken.
      */}
      <Dialog open={creatingProject} onOpenChange={(open) => {
        if (!open) {
          setCreatingProject(false);
          setProjectName('');
          setProjectFolder(null);
        }
      }}>
        <DialogContent
          title={translate('chat.projectCreateTitle')}
          description={translate('chat.projectCreateHint')}
          size="md"
        >
          <div className="flex flex-col gap-3 p-5" data-testid="project-create-dialog">
            <Field label={translate('chat.projectNamePrompt')} htmlFor="project-name">
              <Input
                id="project-name"
                autoFocus
                value={projectName}
                onChange={(event) => setProjectName(event.target.value)}
                placeholder={translate('chat.projectNamePrompt')}
              />
            </Field>
            <Field
              label={translate('chat.projectFolder')}
              htmlFor="project-folder"
              hint={translate('chat.projectFolderHint')}
            >
              <PathInput
                id="project-folder"
                kind="dir"
                value={projectFolder ?? ''}
                onValueChange={(value) => setProjectFolder(value || null)}
                placeholder={translate('chat.projectFolderNone')}
              />
            </Field>
            <DialogFooter>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  setCreatingProject(false);
                  setProjectName('');
                  setProjectFolder(null);
                }}
              >
                {translate('common.cancel')}
              </Button>
              <Button
                variant="primary"
                size="sm"
                data-testid="project-create-submit"
                disabled={!projectName.trim() || !projectFolder}
                loading={creatingProjectRequest}
                onClick={() => void createProject()}
              >
                {translate('chat.projectCreate')}
              </Button>
            </DialogFooter>
          </div>
        </DialogContent>
      </Dialog>

      <div className="px-2 pb-1.5">
        <div className="flex items-center gap-1.5 rounded-[var(--radius-sm)] border border-[var(--border)] bg-[var(--surface)] px-2">
          <Search size={13} aria-hidden="true" className="shrink-0 text-[length:var(--text-xs)] text-[var(--text-tertiary)]" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={translate('chat.searchConversations')}
            aria-label={translate('chat.searchConversations')}
            className="h-7 w-full min-w-0 bg-transparent text-[length:var(--text-xs)] outline-none text-[var(--text-secondary)] placeholder:text-[length:var(--text-xs)] placeholder:text-[var(--text-tertiary)]"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery('')}
              aria-label={translate('common.close')}
              className="grid size-4 place-items-center rounded-full text-[length:var(--text-xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover-strong)]"
            >
              <X size={11} aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {conversations.isPending ? (
          <div className="flex flex-col gap-1 pt-1">
            <Skeleton className="h-7" />
            <Skeleton className="h-7 w-4/5" />
            <Skeleton className="h-7" />
          </div>
        ) : query.trim() ? (
          results.length ? (
            <ul className="flex flex-col gap-[2px]">
              {results.map((hit) => (
                <li key={`${hit.conversation_id}-${hit.match_type}`}>
                  <button
                    type="button"
                    onClick={() => onSelect(hit.conversation_id)}
                    className={cn(
                      'w-full rounded-[var(--radius-sm)] px-2 py-1.5 text-start',
                      'hover:bg-[var(--hover)]',
                      'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
                      hit.conversation_id === activeId && 'bg-[var(--selected)]',
                    )}
                  >
                    <span className="flex items-center gap-1">
                      <span className="min-w-0 flex-1 truncate text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                        {hit.title || translate('chat.newChat')}
                      </span>
                      <UnreadBadges
                        conversationId={hit.conversation_id}
                        unread={unreadByConversation?.[hit.conversation_id]}
                      />
                    </span>
                    <span className="block truncate text-[length:var(--text-2xs)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                      {hit.snippet}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="px-2 py-3 text-center text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
              {translate('chat.searchEmpty')}
            </p>
          )
        ) : ordered.length ? (
          <ConversationGroups
            conversations={ordered}
            projects={projectList}
            activeId={activeId}
            renaming={renaming}
            renameValue={renameValue}
            onRenameStart={(conversation) => {
              setRenaming(conversation.id);
              setRenameValue(conversation.title ?? '');
            }}
            onRenameChange={setRenameValue}
            onRenameCommit={(conversation) => void commitRename(conversation)}
            onRenameCancel={() => setRenaming(null)}
            onSelect={onSelect}
            onTogglePin={(conversation) => void togglePin(conversation)}
            onExport={(conversation, format) => void exportConversation(conversation, format)}
            onRemove={(conversation) => void remove(conversation)}
            onAssign={assignProject}
            unreadByConversation={unreadByConversation}
          />
        ) : null}
        {/*
          No "还没有对话" card here: the central hero in `ChatThread` already
          carries the first-run / start-a-model guidance. A second compact card in
          the narrow sidebar repeated the same sentence and pushed the projects
          section visually out of balance (C3).
        */}
      </div>
    </div>
  );
}

/** Exported for the page header's relative-time summary. */

/**
 * Unread terminal runs and live approvals for one sidebar row.
 *
 * Kept as a tiny always-visible badge pair rather than a hover control: a run
 * that finished while the user was away must be discoverable without pointing
 * at the row first. Pending approvals use a distinct warning icon and label so
 * they cannot be mistaken for an informational unread count.
 */
function UnreadBadges({
  conversationId,
  unread,
  className,
}: {
  conversationId: string;
  unread?: ConversationUnread;
  className?: string;
}) {
  if (!unread || (unread.unread === 0 && unread.pending === 0)) return null;
  return (
    <span className={cn('ms-auto flex shrink-0 items-center gap-1', className)}>
      {unread.pending > 0 ? (
        <span
          role="img"
          data-testid={`conversation-pending-${conversationId}`}
          aria-label={translate('chat.pendingApprovalBadge', { count: unread.pending })}
          title={translate('chat.pendingApprovalBadge', { count: unread.pending })}
          className="grid size-4 shrink-0 place-items-center rounded-full bg-[var(--danger-subtle)] text-[var(--danger)]"
        >
          <AlertTriangle size={10} aria-hidden="true" />
        </span>
      ) : null}
      {unread.unread > 0 ? (
        <span
          role="status"
          data-testid={`conversation-unread-${conversationId}`}
          aria-label={translate('chat.unreadBadge', { count: unread.unread })}
          title={translate('chat.unreadBadge', { count: unread.unread })}
          className="min-w-4 shrink-0 rounded-[var(--radius-pill)] bg-[var(--accent-subtle)] px-1 text-center text-[length:var(--text-2xs)] font-medium leading-4 text-[var(--accent-text)] tnum"
        >
          {unread.unread > 99 ? '99+' : unread.unread}
        </span>
      ) : null}
    </span>
  );
}

/**
 * Conversations grouped by project.
 *
 * Grouping, not a tree: pinned conversations sit in their own section at the top
 * (they are pinned *across* projects — that is what pinning means), then each
 * project with its members, then the ungrouped remainder. Sections with no members
 * are omitted, because an empty heading is a promise the UI does not keep.
 *
 * A conversation's project is also editable from its row, so moving one between
 * sections does not require opening anything.
 */
function ConversationGroups({
  conversations,
  projects,
  activeId,
  renaming,
  renameValue,
  onRenameStart,
  onRenameChange,
  onRenameCommit,
  onRenameCancel,
  onSelect,
  onTogglePin,
  onExport,
  onRemove,
  onAssign,
  unreadByConversation,
}: {
  conversations: Conversation[];
  projects: Project[];
  activeId: string | null;
  renaming: string | null;
  renameValue: string;
  onRenameStart: (conversation: Conversation) => void;
  onRenameChange: (value: string) => void;
  onRenameCommit: (conversation: Conversation) => void;
  onRenameCancel: () => void;
  onSelect: (id: string) => void;
  onTogglePin: (conversation: Conversation) => void;
  onExport: (conversation: Conversation, format: 'json' | 'md') => void;
  onRemove: (conversation: Conversation) => void;
  onAssign: (conversation: Conversation, projectId: string | null) => Promise<void>;
  unreadByConversation?: Readonly<Record<string, ConversationUnread>>;
}) {
  // Pinned conversations are pinned **within the list they belong to**, so a
  // pinned project chat must not surface here. Projects get their own rows above
  // (see the note below); this list is the plain-chat surface only.
  const knownProjects = new Set(projects.map((item) => item.id));
  const outsideProjects = conversations.filter(
    (item) => !item.project_id || !knownProjects.has(item.project_id),
  );
  const pinned = outsideProjects.filter((item) => item.pinned);
  const rest = outsideProjects.filter((item) => !item.pinned);
  // Which row has its controls revealed. Only that row renders the project select;
  // see the note at the select for why a permanently-rendered hidden control is a
  // keyboard trap rather than a shortcut.
  const [revealed, setRevealed] = useState<string | null>(null);

  const groups: Array<{ key: string; title: string | null; items: Conversation[] }> = [];
  if (pinned.length) {
    groups.push({ key: '__pinned', title: translate('chat.pinnedGroup'), items: pinned });
  }
  /*
    **A project's conversations live under the project, not in this list.**

    Reported 2026-12-07: "项目在上栏，但还是在下栏对话栏下打开" — the sidebar had two
    navigation surfaces showing the same rows. The Projects section above is the
    entry point (create, rename, delete, open), and this section *also* rendered a
    block per project, so every project conversation appeared twice.

    Worse than duplication, it blurred the distinction this product now rests on
    (`AGENTS.md` §4): a conversation inside a project is an **Agent** session with
    tools and file access; one outside is a plain chat. Two copies of the same row
    in two sections made that difference invisible.

    So the split is by ownership: this list shows **only** conversations with no
    project. Moving one into a project makes it leave this list and appear under
    that project — which is the clearest possible feedback that the move happened.

    Conversations whose project no longer exists are still listed here: their
    `project_id` points at nothing, so no project row can ever show them, and losing
    them silently would be worse than a slightly odd grouping.
  */
  if (rest.length) {
    // No title: this section *is* "the chats that are not in a project", and a
    // heading over the only list on screen is noise.
    groups.push({ key: '__ungrouped', title: null, items: rest });
  }

  /*
    **One section per project, for the conversations it owns.**

    The comment above always claimed this ("…and appear under that project"), but
    the code never did it: a conversation moved into a project left this list and
    then appeared **nowhere** — the Projects block above lists project names only.
    Measured 2026-12-10 by the browser acceptance suite
    (`scheduled-and-projects.spec.ts:298`), which asserts exactly this grouping and
    had been failing on a pristine backend.

    So the two halves are now consistent: the ungrouped list excludes project
    conversations (no duplicate rows), and each project gets a titled section here
    holding its own. A project with no conversations still renders nothing in this
    list — it is visible in the Projects block above, which is where it is created,
    renamed and deleted.
  */
  for (const project of projects) {
    const items = conversations.filter((conversation) => conversation.project_id === project.id);
    if (items.length) {
      groups.push({ key: project.id, title: project.name, items });
    }
  }

  const renderRow = (conversation: Conversation) => (
    <li key={conversation.id} className="group/row relative">
      {renaming === conversation.id ? (
        <input
          autoFocus
          value={renameValue}
          onChange={(event) => onRenameChange(event.target.value)}
          onBlur={() => onRenameCommit(conversation)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') onRenameCommit(conversation);
            if (event.key === 'Escape') onRenameCancel();
          }}
          aria-label={translate('chat.renameTitle')}
          className="h-7 w-full rounded-[var(--radius-sm)] border border-[var(--border-focus)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)] outline-none"
        />
      ) : (
        <>
          <button
            type="button"
            data-testid={`conversation-${conversation.id}`}
            onClick={() => onSelect(conversation.id)}
            onDoubleClick={() => onRenameStart(conversation)}
            className={cn(
              'flex h-7 w-full items-center gap-1.5 rounded-[var(--radius-sm)] ps-2 pe-[5.75rem] text-start',
              'text-[length:var(--text-xs)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
              conversation.id === activeId
                ? 'bg-[var(--selected)] font-medium text-[var(--text)]'
                : 'text-[var(--text-secondary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
            )}
            title={conversation.title || translate('chat.newChat')}
          >
            {conversation.pinned ? (
              <Pin size={11} aria-hidden="true" className="shrink-0 text-[var(--accent-text)]" />
            ) : null}
            <span className="min-w-0 flex-1 truncate">
              {conversation.title || translate('chat.newChat')}
            </span>
            <UnreadBadges
              conversationId={conversation.id}
              unread={unreadByConversation?.[conversation.id]}
              className="transition-opacity group-hover/row:opacity-0 group-focus-within/row:opacity-0"
            />
          </button>
          {/*
            All row hover controls share ONE flex toolbar instead of two absolute
            islands (`end-[3.4rem]` and `end-1`) that overlapped each other and the
            title. The row's `pe-[5.75rem]` reserves the full 92px right strip.
          */}
          <div
            className={cn(
              'absolute end-1 top-1/2 flex -translate-y-1/2 items-center gap-0.5 rounded-[var(--radius-xs)] bg-[var(--surface)]',
              'opacity-0 transition-opacity group-hover/row:opacity-100 group-focus-within/row:opacity-100',
            )}
          >
            {projects.length ? (
              revealed === conversation.id ? (
                <select
                  autoFocus
                  aria-label={translate('chat.projectAssign')}
                  value={conversation.project_id ?? ''}
                  onChange={(event) => {
                    const projectId = event.target.value || null;
                    setRevealed(null);
                    void onAssign(conversation, projectId);
                  }}
                  onBlur={() => setRevealed(null)}
                  className={cn(
                    'h-[20px] max-w-[4.5rem] rounded-[var(--radius-xs)]',
                    'border border-[var(--border-control)] bg-[var(--surface)] text-[length:var(--text-2xs)]',
                  )}
                >
                  <option value="">{translate('chat.projectNone')}</option>
                  {projects.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.name}
                    </option>
                  ))}
                </select>
              ) : (
                <button
                  type="button"
                  aria-label={translate('chat.projectAssign')}
                  title={translate('chat.projectAssign')}
                  onClick={() => setRevealed(conversation.id)}
                  className={cn(
                    'grid h-[20px] w-[20px] place-items-center',
                    'rounded-[var(--radius-xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover-strong)] hover:text-[var(--text)]',
                  )}
                >
                  <FolderPlus size={11} aria-hidden="true" />
                </button>
              )
            ) : null}
            <button
              type="button"
              onClick={() => onTogglePin(conversation)}
              aria-label={translate('chat.pinned')}
              aria-pressed={conversation.pinned}
              className="grid size-[20px] place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover-strong)] hover:text-[var(--text)]"
            >
              <Pin size={11} aria-hidden="true" />
            </button>
            <ExportMenuButton conversation={conversation} onExport={onExport} />
            <button
              type="button"
              onClick={() => onRemove(conversation)}
              aria-label={translate('common.delete')}
              className="grid size-[20px] place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] hover:bg-[var(--danger-subtle)] hover:text-[var(--danger)]"
            >
              <Trash2 size={11} aria-hidden="true" />
            </button>
          </div>
        </>
      )}
    </li>
  );

  const flat = groups.length === 1 ? groups[0] : null;
  if (flat && flat.title === null && projects.length === 0) {
    // No projects at all: adding a heading nobody asked for would be noise.
    return <ul className="flex flex-col gap-[2px]">{flat.items.map(renderRow)}</ul>;
  }

  return (
    <div className="flex flex-col gap-1.5">
      {groups.map((group) => (
        <section key={group.key} data-testid={`conversation-group-${group.key}`}>
          {group.title ? (
            <h3 className="flex items-center gap-1 px-2 pb-0.5 text-[length:var(--text-2xs)] font-medium uppercase tracking-wide text-[var(--text-tertiary)]">
              <span className="truncate">{group.title}</span>
              <span className="shrink-0 tnum">{group.items.length}</span>
            </h3>
          ) : null}
          <ul className="flex flex-col gap-[2px]">{group.items.map(renderRow)}</ul>
        </section>
      ))}
    </div>
  );
}

/**
 * Export trigger + menu portalled to `<body>`.
 *
 * Inline menus inside a row whose controls carry `-translate-y-1/2` (a CSS
 * stacking context) and an `overflow-y-auto` list could neither paint above the
 * next `<li>` nor receive real mouse clicks (`elementFromPoint` landed on the
 * next row's title — audit P2-3). A fixed portal escapes both. Position is
 * re-measured on open; outside click uses `click` (not `pointerdown`) so the
 * menu item's own handler never gets unmounted mid-gesture.
 */
function ExportMenuButton({
  conversation,
  onExport,
}: {
  conversation: Conversation;
  onExport: (conversation: Conversation, format: 'json' | 'md') => void;
}) {
  const [open, setOpen] = useState(false);
  const [anchor, setAnchor] = useState<{ top: number; left: number } | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) {
      setAnchor(null);
      return;
    }
    const update = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      setAnchor({
        top: rect.bottom + 2,
        left: Math.max(4, Math.min(rect.right - 152, window.innerWidth - 156)),
      });
    };
    update();
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (menuRef.current?.contains(target)) return;
      if (triggerRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    // A fixed portal cannot follow its trigger when the sidebar list scrolls;
    // dismiss on any scroll instead of leaving a detached menu over other rows.
    const onScroll = () => setOpen(false);
    document.addEventListener('click', onOutsideClick);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      document.removeEventListener('click', onOutsideClick);
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open]);

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        data-testid={`conversation-export-${conversation.id}`}
        onClick={() => setOpen((value) => !value)}
        aria-label={translate('chat.export')}
        aria-haspopup="menu"
        aria-expanded={open}
        title={translate('chat.export')}
        className="grid size-[20px] place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover-strong)] hover:text-[var(--text)]"
      >
        <Download size={11} aria-hidden="true" />
      </button>
      {open && anchor
        ? createPortal(
            <div
              ref={menuRef}
              role="menu"
              aria-label={translate('chat.export')}
              style={{ top: anchor.top, left: anchor.left, width: 152 }}
              className="fixed z-[var(--z-popover)] rounded-[var(--radius-sm)] border border-[var(--border)] bg-[var(--surface)] py-0.5 shadow-[var(--shadow-pop)]"
            >
              <button
                type="button"
                role="menuitem"
                data-testid={`conversation-export-json-${conversation.id}`}
                onClick={() => {
                  setOpen(false);
                  onExport(conversation, 'json');
                }}
                className="block w-full px-2.5 py-1 text-start text-[length:var(--text-2xs)] hover:bg-[var(--hover)]"
              >
                {translate('chat.exportJson')}
              </button>
              <button
                type="button"
                role="menuitem"
                data-testid={`conversation-export-md-${conversation.id}`}
                onClick={() => {
                  setOpen(false);
                  onExport(conversation, 'md');
                }}
                className="block w-full px-2.5 py-1 text-start text-[length:var(--text-2xs)] hover:bg-[var(--hover)]"
              >
                {translate('chat.exportMarkdown')}
              </button>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
