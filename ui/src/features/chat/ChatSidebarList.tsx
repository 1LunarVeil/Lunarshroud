import { AlertTriangle, ChevronDown, ChevronRight, Download, FolderOpen, FolderPlus, MessageSquarePlus, MoreHorizontal, Pencil, Pin, Search, Trash2, Upload, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type ReactElement } from 'react';
import { createPortal } from 'react-dom';
import { toast } from 'sonner';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { chatPresetsApi, chatsApi, projectsApi, type Project } from '@/lib/api';
import { saveTextAsFile } from '@/lib/api/client';
import type { Conversation, Preset } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { sortConversations, parseConversationImport, buildConversationMarkdown } from '@/lib/ported/conversations';
import { useChatSearch, useConversations } from '@/features/chat/queries';
import { Skeleton } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Field, Input, PathInput } from '@/components/ui/Input';
import { Dialog, DialogContent, DialogFooter } from '@/components/ui/Dialog';
import type { ConversationUnread } from '@/features/chat/agentNotifications';
import { useChatPresetHandoff } from '@/lib/stores/chatPreset';
import {
  applyPresetToConversationParams,
  presetMatchesConversation,
} from '@/features/chat/presetParams';
import { CHAT_PRESETS_QUERY_KEY, PresetManager } from '@/features/chat/PresetManager';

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
  onPresetApplied,
  onActiveRemoved,
  onAllRemoved,
}: {
  activeId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void | Promise<unknown>;
  /** Create a chat *inside* a project so it inherits the project's folder. */
  onNewInProject: (projectId: string) => void | Promise<unknown>;
  /** Unread terminal results and live pending approvals, keyed by conversation id. */
  unreadByConversation?: Readonly<Record<string, ConversationUnread>>;
  /**
   * Called after a preset PATCH lands on the active conversation, so the page
   * can re-read the row it already holds (its detail is page state, not a query
   * cache entry the sidebar could invalidate).
   */
  onPresetApplied?: (conversationId: string) => void;
  /**
   * A conversation was deleted and it was the active one. The page must drop its
   * stale `activeId`/transcript/run state instead of showing a ghost chat whose
   * next send answers 404 (audit D9-3).
   */
  onActiveRemoved?: (conversationId: string) => void;
  /** Every conversation was cleared; the page returns to the new-chat state. */
  onAllRemoved?: () => void;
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
  const rootRef = useRef<HTMLDivElement | null>(null);
  /**
   * Projects are **expanded** by default; this holds only the ids the user folded.
   * A fresh project conversation therefore shows up under its project immediately —
   * which is the visible proof that the chat belongs to the project and inherited its
   * working folder (2026-12-29 acceptance: project chats used to render flat in the
   * "Conversations" section and looked like plain chats).
   */
  const [collapsedProjects, setCollapsedProjects] = useState<ReadonlySet<string>>(new Set());
  const [revealedRow, setRevealedRow] = useState<string | null>(null);
  const [presetManagerOpen, setPresetManagerOpen] = useState(false);
  const [applyingPresetId, setApplyingPresetId] = useState<string | null>(null);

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
  const projectsQuery = useQuery({ queryKey: ['projects'], queryFn: projectsApi.list });
  const projectList = useMemo<Project[]>(
    () => projectsQuery.data?.projects ?? [],
    [projectsQuery.data],
  );

  const ordered = useMemo(
    () => sortConversations<Conversation>(conversations.data ?? []),
    [conversations.data],
  );
  const knownProjectIds = useMemo(
    () => new Set(projectList.map((project) => project.id)),
    [projectList],
  );
  /**
   * The plain-chat list shows **only** conversations that belong to no project.
   * Project chats live in the project tree above; chats whose project was deleted
   * fall back here so no conversation can become unreachable.
   */
  const plainConversations = useMemo(
    () =>
      ordered.filter(
        (conversation) =>
          !conversation.project_id || !knownProjectIds.has(conversation.project_id),
      ),
    [ordered, knownProjectIds],
  );

  /**
   * Presets: one compact action row above the single scroller.
   *
   * Choosing a preset applies it immediately (unlike the inspector, which edits
   * a draft): the sidebar is the "one-click apply" surface the user asked for.
   * With no active conversation the preset is parked in the one-shot handoff and
   * the page's "new chat" creates the conversation with it.
   */
  const presetsQuery = useQuery({
    queryKey: CHAT_PRESETS_QUERY_KEY,
    queryFn: chatPresetsApi.list,
    staleTime: 30_000,
  });
  const presets = useMemo(() => presetsQuery.data?.presets ?? [], [presetsQuery.data]);
  const defaultPresetId = presetsQuery.data?.default_preset_id ?? null;
  const defaultPreset = useMemo(
    () => presets.find((preset) => preset.id === defaultPresetId) ?? null,
    [presets, defaultPresetId],
  );
  const activeConversation = useMemo(
    () => ordered.find((conversation) => conversation.id === activeId) ?? null,
    [ordered, activeId],
  );
  const activePresetId = useMemo(() => {
    if (!activeConversation) return '';
    return (
      presets.find((preset) => presetMatchesConversation(preset, activeConversation.params))
        ?.id ?? ''
    );
  }, [presets, activeConversation]);

  const applyPreset = async (preset: Preset) => {
    if (!activeId) {
      useChatPresetHandoff.getState().requestPreset(preset);
      // Announce only once the new conversation actually exists; a failed create
      // already reports its own error and must not also claim the preset is queued.
      const created = await onNew();
      if (created !== null) toast.success(translate('chat.presetApplyPending'));
      return;
    }
    setApplyingPresetId(preset.id);
    try {
      /*
        PATCH replaces `params` wholesale, so read the freshest stored record
        first: the list cache can lag behind a composer pill write (tools,
        memory, knowledge), and merging onto a stale row would silently drop
        those capability keys. Only the generation keys, `thinking` and the
        system prompt come from the preset.
      */
      let existing: Record<string, unknown>;
      try {
        const detail = await chatsApi.detail(activeId);
        existing = detail.params ?? {};
      } catch {
        existing = activeConversation?.params ?? {};
      }
      const params = applyPresetToConversationParams(existing, preset);
      await chatsApi.update(activeId, { params });
      void client.invalidateQueries({ queryKey: ['chats'] });
      onPresetApplied?.(activeId);
      toast.success(translate('chat.presetApplied'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setApplyingPresetId(null);
    }
  };

  const toggleProject = (projectId: string) => {
    setCollapsedProjects((current) => {
      const next = new Set(current);
      if (next.has(projectId)) next.delete(projectId);
      else next.add(projectId);
      return next;
    });
  };
  const expandProject = (projectId: string) => {
    setCollapsedProjects((current) => {
      if (!current.has(projectId)) return current;
      const next = new Set(current);
      next.delete(projectId);
      return next;
    });
  };

  /**
   * A newly active conversation inside a folded project must become visible — the
   * create-in-project flow highlights the row it just made, and hiding it in a
   * collapsed section would read as "the chat did not appear".
   */
  useEffect(() => {
    if (!activeId) return;
    const active = ordered.find((item) => item.id === activeId);
    if (active?.project_id) {
      setCollapsedProjects((current) => {
        if (!current.has(active.project_id as string)) return current;
        const next = new Set(current);
        next.delete(active.project_id as string);
        return next;
      });
    }
    const node = rootRef.current?.querySelector<HTMLElement>(
      `[data-testid="conversation-${activeId}"]`,
    );
    node?.scrollIntoView?.({ block: 'nearest' });
    // Deliberately NOT keyed on `collapsedProjects`: collapsing the project that
    // holds the active chat is a user choice, and re-running this effect on that
    // toggle would immediately re-expand it (the row could never be folded).
  }, [activeId, ordered]);

  /** The chat header's project chip asks the sidebar to reveal its row. */
  useEffect(() => {
    const onLocate = (event: Event) => {
      const projectId = (event as CustomEvent<{ projectId?: string }>).detail?.projectId;
      if (!projectId) return;
      expandProject(projectId);
      window.setTimeout(() => {
        const row = rootRef.current?.querySelector<HTMLElement>(
          `[data-testid="project-row-${projectId}"]`,
        );
        row?.scrollIntoView?.({ block: 'nearest' });
        row?.focus?.({ preventScroll: true });
      }, 0);
    };
    window.addEventListener('lunarshroud:locate-project', onLocate);
    return () => window.removeEventListener('lunarshroud:locate-project', onLocate);
  }, []);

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
      if (active) void client.invalidateQueries({ queryKey: ['chats'] });
    }, 2500);
    return () => window.clearInterval(timer);
  }, [untitledKey, client]);

  const results = query.trim() ? (search.data?.results ?? []) : [];

  const togglePin = async (conversation: Conversation) => {
    try {
      await chatsApi.update(conversation.id, { pinned: !conversation.pinned });
      // The chats domain prefix covers both the list and the server-side search
      // results; `['chats','list']` never invalidated `['chats','search',q]`
      // (audit D9-2).
      await client.invalidateQueries({ queryKey: ['chats'] });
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
      await client.invalidateQueries({ queryKey: ['chats'] });
      if (conversation.id === activeId) onActiveRemoved?.(conversation.id);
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
      await client.invalidateQueries({ queryKey: ['chats'] });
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
      const filename = format === 'md' ? `${safeTitle}.md` : `${safeTitle}.lunarshroud.json`;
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
      // The packaged app saves through the in-app dialog and Rust write (never the
// Windows Save dialog, whose own permission pre-flight rejects some folders):
      // `<a download>` in WebView2 is rejected by the native dialog with "you do
      // not have permission to save in this location" for every folder. The
      // helper keeps the anchor path only for the browser source-run channel.
      const result = await saveTextAsFile(filename, body, {
        filters:
          format === 'md'
            ? [{ name: 'Markdown', extensions: ['md'] }]
            : [{ name: 'JSON', extensions: ['json'] }],
        mimeType: format === 'md' ? 'text/markdown;charset=utf-8' : 'application/json',
      });
      // Cancelling is not an export: no success toast, no error toast.
      if (!result.saved) return;
      toast.success(translate('chat.exported'), {
        description: result.path ? translate('chat.exportedTo', { path: result.path }) : undefined,
      });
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
      await client.invalidateQueries({ queryKey: ['chats'] });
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
      await client.invalidateQueries({ queryKey: ['chats'] });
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
      await client.invalidateQueries({ queryKey: ['chats'] });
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
      await client.invalidateQueries({ queryKey: ['chats'] });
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
      await client.invalidateQueries({ queryKey: ['chats'] });
      // Purge reports only a count, not which ids went. Verify the active row is
      // still there; if it is gone the page must leave the ghost conversation.
      if (activeId) {
        try {
          await chatsApi.detail(activeId);
        } catch {
          onActiveRemoved?.(activeId);
        }
      }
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
      await client.invalidateQueries({ queryKey: ['chats'] });
      if (activeId) onActiveRemoved?.(activeId);
      onAllRemoved?.();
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
      await client.invalidateQueries({ queryKey: ['chats'] });
      await client.invalidateQueries({ queryKey: ['projects'] });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  /** One conversation row, shared by the project tree and the plain-chat list. */
  const renderConversationRow = (conversation: Conversation): ReactElement => (
    <li key={conversation.id} className="group/row relative">
      {renaming === conversation.id ? (
        <input
          autoFocus
          value={renameValue}
          onChange={(event) => setRenameValue(event.target.value)}
          onBlur={() => void commitRename(conversation)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void commitRename(conversation);
            if (event.key === 'Escape') setRenaming(null);
          }}
          aria-label={translate('chat.renameTitle')}
          className="h-7 w-full rounded-[var(--radius-sm)] border border-[var(--border-focus)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)] outline-none"
        />
      ) : (
        <>
          <button
            type="button"
            data-testid={`conversation-${conversation.id}`}
            aria-current={conversation.id === activeId ? 'true' : undefined}
            onClick={() => onSelect(conversation.id)}
            onDoubleClick={() => {
              setRenaming(conversation.id);
              setRenameValue(conversation.title ?? '');
            }}
            className={cn(
              'flex h-7 w-full items-center gap-1.5 rounded-[var(--radius-sm)] ps-2 pe-[5.75rem] text-start',
              'text-[length:var(--text-xs)] transition-colors duration-100',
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
              'opacity-0 transition-opacity duration-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100',
            )}
          >
            {projectList.length ? (
              revealedRow === conversation.id ? (
                <select
                  autoFocus
                  aria-label={translate('chat.projectAssign')}
                  value={conversation.project_id ?? ''}
                  onChange={(event) => {
                    const projectId = event.target.value || null;
                    setRevealedRow(null);
                    void assignProject(conversation, projectId);
                  }}
                  onBlur={() => setRevealedRow(null)}
                  className={cn(
                    'h-[20px] max-w-[4.5rem] rounded-[var(--radius-xs)]',
                    'border border-[var(--border-control)] bg-[var(--surface)] text-[length:var(--text-2xs)]',
                  )}
                >
                  <option value="">{translate('chat.projectNone')}</option>
                  {projectList.map((project) => (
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
                  onClick={() => setRevealedRow(conversation.id)}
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
              onClick={() => void togglePin(conversation)}
              aria-label={translate('chat.pinned')}
              aria-pressed={conversation.pinned}
              className="grid size-[20px] place-items-center rounded-[var(--radius-xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover-strong)] hover:text-[var(--text)]"
            >
              <Pin size={11} aria-hidden="true" />
            </button>
            <ExportMenuButton
              conversation={conversation}
              onExport={(item, format) => void exportConversation(item, format)}
            />
            <button
              type="button"
              onClick={() => void remove(conversation)}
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

  return (
    <div
      ref={rootRef}
      data-testid="chat-sidebar-list"
      className="flex h-full min-h-0 flex-1 flex-col border-t border-[var(--border)]"
    >
      {/*
        **One fixed utility row, one scrolling list.**

        Search, new chat and the import/cleanup menu stay put; everything that can
        grow (project groups and every conversation, grouped or plain) lives in the
        single `sidebar-scroll` below. The previous build had two independent
        scroll regions — projects capped at 38% and conversations sharing the rest —
        which read as two lists bolted together and produced two scrollbars at the
        same time. A unified list is how native agent sidebars behave (and it lets
        the Projects heading scroll away with the project rows it describes).
      */}
      <div className="flex shrink-0 items-center gap-1 px-2 pb-1 pt-2">
        <div className="flex h-7 min-w-0 flex-1 items-center gap-1.5 rounded-[var(--radius-sm)] border border-[var(--border)] bg-[var(--surface)] px-2 transition-colors focus-within:border-[var(--border-focus)]">
          <Search size={13} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
          <input
            data-testid="conversation-search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={translate('chat.searchConversations')}
            aria-label={translate('chat.searchConversations')}
            className="h-full w-full min-w-0 bg-transparent text-[length:var(--text-xs)] text-[var(--text-secondary)] outline-none placeholder:text-[var(--text-tertiary)]"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery('')}
              aria-label={translate('common.close')}
              className="grid size-4 shrink-0 place-items-center rounded-full text-[var(--text-tertiary)] hover:bg-[var(--hover-strong)]"
            >
              <X size={11} aria-hidden="true" />
            </button>
          ) : null}
        </div>
        {/*
          The list's own "+" creates a plain chat (`onNew`); the top navigation row
          also starts a new chat, but that path keeps the current project context.
          Keeping the list-level action here mirrors the `⋯` beside it and leaves
          the group headings free of controls.
        */}
        <button
          type="button"
          data-testid="conversation-new"
          onClick={onNew}
          aria-label={translate('chat.newChat')}
          title={translate('chat.newChat')}
          className={cn(
            'grid size-7 shrink-0 place-items-center rounded-[var(--radius-sm)] text-[var(--text-tertiary)]',
            'hover:bg-[var(--hover)] hover:text-[var(--text)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          )}
        >
          <MessageSquarePlus size={15} aria-hidden="true" />
        </button>
        <div className="relative flex shrink-0 items-center">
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
              'grid size-7 place-items-center rounded-[var(--radius-sm)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
              'hover:bg-[var(--hover)] hover:text-[var(--text)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
            )}
          >
            <MoreHorizontal size={15} aria-hidden="true" />
          </button>

          {menuOpen ? (
            <div
              ref={menuRef}
              role="menu"
              className="absolute end-0 top-[calc(100%+0.25rem)] z-[var(--z-popover)] flex w-52 flex-col rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] py-1 shadow-[var(--shadow-pop)]"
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
        One compact preset row: pick a preset to apply it to the current
        conversation (or to the next new one), or open the manager. It stays
        outside the scroller with the utility row so it is always reachable and
        the single-scroll contract below is untouched.
      */}
      <div className="flex shrink-0 items-center gap-1.5 px-2 pb-1">
        <label
          htmlFor="sidebar-preset-select"
          className="shrink-0 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
        >
          {translate('chat.presetLabel')}
        </label>
        <select
          id="sidebar-preset-select"
          data-testid="sidebar-preset-select"
          aria-label={translate('chat.presetLabel')}
          value={activePresetId}
          disabled={applyingPresetId !== null}
          onChange={(event) => {
            const preset = presets.find((item) => item.id === event.target.value);
            if (preset) void applyPreset(preset);
          }}
          className="h-[var(--control-h-sm)] min-w-0 flex-1 rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-1.5 text-[length:var(--text-2xs)]"
        >
          <option value="">
            {activeConversation
              ? translate('chat.presetNone')
              : defaultPreset
                ? translate('chat.presetDefaultOption', { name: defaultPreset.name })
                : translate('chat.presetGlobalDefaults')}
          </option>
          {presets.map((preset) => (
            <option key={preset.id} value={preset.id}>
              {preset.name}
              {preset.id === defaultPresetId
                ? ` · ${translate('chat.presetDefaultBadge')}`
                : ''}
            </option>
          ))}
        </select>
        <button
          type="button"
          data-testid="sidebar-preset-manage"
          onClick={() => setPresetManagerOpen(true)}
          className={cn(
            'h-[var(--control-h-sm)] shrink-0 rounded-[var(--radius-sm)] border border-[var(--border-control)] px-2 text-[length:var(--text-2xs)] text-[var(--text-secondary)]',
            'hover:bg-[var(--hover)] hover:text-[var(--text)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          )}
        >
          {translate('chat.presetManageShort')}
        </button>
      </div>

      {/*
        **The only scroll region in the sidebar list.**

        `min-h-0 flex-1` lets it shrink inside the sidebar column; `overflow-y-auto`
        plus `.sidebar-scroll` (token-coloured thin scrollbar) gives it one stable
        scroll affordance; `tabIndex=0` keeps it reachable and arrow-key scrollable
        for keyboard users (axe `scrollable-region-focusable`). The tabIndex is on
        the scroller itself, not on the two semantic sections inside it, so there
        are no nested focusable scroll panes.
      */}
      <div
        data-testid="sidebar-scroll"
        role="region"
        aria-label={translate('chat.sidebarRegion')}
        tabIndex={0}
        className={cn(
          'sidebar-scroll min-h-0 flex-1 overflow-y-auto px-2 pb-3',
          'focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--border-focus)]',
        )}
      >
        {query.trim() ? (
          <section data-testid="conversation-list" aria-label={translate('chat.searchResults')}>
            <div
              data-testid="search-results-header"
              className="sidebar-sticky -mx-2 px-3 pb-1 pt-2"
            >
              <h2 className="text-[length:var(--text-2xs)] font-medium uppercase tracking-[var(--tracking-wide)] text-[var(--text-tertiary)]">
                {translate('chat.searchResults')}
              </h2>
            </div>
            {results.length ? (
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
                      <span className="block truncate text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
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
            )}
          </section>
        ) : (
          <>
            {/*
              **Projects are a first-class group above the plain chats.**

              A project row is a two-line group node: chevron + folder + name +
              count on line one, the working folder as a quiet single-line
              subtitle below. The row owns its chats; the plain "对话" group below
              keeps only chats without a project (and those whose project was
              deleted). The sticky heading travels with its rows inside the one
              scroller, so both groups share the same rhythm and scrollbar.
            */}
            <section
              data-testid="project-list"
              aria-label={translate('chat.projects')}
              className="pb-1"
            >
              <div
                data-testid="projects-header"
                className="sidebar-sticky -mx-2 flex items-center justify-between gap-2 px-3 pb-1 pt-2"
              >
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
                    'flex h-6 shrink-0 items-center gap-1 rounded-[var(--radius-sm)] px-1.5 text-[length:var(--text-2xs)]',
                    'text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
                    'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
                  )}
                >
                  <FolderPlus size={12} aria-hidden="true" />
                  {translate('chat.projectCreate')}
                </button>
              </div>
              {projectsQuery.isPending ? (
                <div className="flex flex-col gap-1 px-1 pb-1 pt-0.5">
                  <Skeleton className="h-9" />
                  <Skeleton className="h-9 w-4/5" />
                </div>
              ) : projectList.length === 0 ? (
                <p className="px-2 pb-1 pt-0.5 text-[length:var(--text-2xs)] leading-relaxed text-[var(--text-tertiary)]">
                  {translate('chat.projectEmptyHint')}
                </p>
              ) : (
                <div className="flex flex-col gap-0.5">
                  {projectList.map((project) => {
                    const items = ordered.filter(
                      (conversation) => conversation.project_id === project.id,
                    );
                    const expanded = !collapsedProjects.has(project.id);
                    const childrenId = `project-conversations-${project.id}`;
                    const toggleLabel = translate(
                      expanded ? 'chat.projectCollapse' : 'chat.projectExpand',
                      { name: project.name },
                    );
                    return (
                      <section
                        key={project.id}
                        data-testid={`project-group-${project.id}`}
                        data-project-id={project.id}
                        className="min-w-0"
                      >
                        <div
                          data-testid={`project-row-${project.id}`}
                          tabIndex={-1}
                          onClick={(event) => {
                            const target = event.target as HTMLElement;
                            if (target.closest('button, input, select, a')) return;
                            toggleProject(project.id);
                          }}
                          className="group/projrow flex min-w-0 items-start gap-0.5 rounded-[var(--radius-sm)] pe-0.5 ps-0.5 transition-colors hover:bg-[var(--hover)]"
                        >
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
                              className="my-1 h-6 min-w-0 flex-1 rounded-[var(--radius-xs)] border border-[var(--border-focus)] bg-[var(--surface)] px-1 text-[length:var(--text-xs)] outline-none"
                            />
                          ) : (
                            <button
                              type="button"
                              data-testid={`project-toggle-${project.id}`}
                              aria-expanded={expanded}
                              aria-controls={childrenId}
                              aria-label={toggleLabel}
                              title={toggleLabel}
                              onClick={() => toggleProject(project.id)}
                              className="flex min-w-0 flex-1 items-start gap-1 rounded-[var(--radius-xs)] px-1 py-1 text-start focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--border-focus)]"
                            >
                              {expanded ? (
                                <ChevronDown
                                  aria-hidden="true"
                                  className="mt-0.5 size-3.5 shrink-0 text-[var(--text-tertiary)]"
                                />
                              ) : (
                                <ChevronRight
                                  aria-hidden="true"
                                  className="mt-0.5 size-3.5 shrink-0 text-[var(--text-tertiary)]"
                                />
                              )}
                              <FolderOpen
                                aria-hidden="true"
                                className="mt-0.5 size-3.5 shrink-0 text-[var(--text-tertiary)]"
                              />
                              <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                                <span className="flex min-w-0 items-center gap-1.5">
                                  <span className="min-w-0 truncate text-[length:var(--text-xs)] font-medium leading-4 text-[var(--text)]">
                                    {project.name}
                                  </span>
                                  {items.length ? (
                                    <span className="shrink-0 rounded-[var(--radius-pill)] bg-[var(--hover)] px-1.5 text-[length:var(--text-2xs)] leading-4 text-[var(--text-tertiary)] tnum">
                                      {items.length}
                                    </span>
                                  ) : null}
                                </span>
                                {/*
                                  The working folder is printed, not just tooltipped:
                                  "which directory will the model actually read?" must
                                  be answerable at a glance from the sidebar, not by
                                  hovering every row. It sits on its own muted line so
                                  the project name keeps the primary weight and a long
                                  path truncates without pushing the name or controls.
                                */}
                                <span
                                  data-testid={`project-folder-label-${project.id}`}
                                  className="truncate text-[length:var(--text-2xs)] leading-4 text-[var(--text-tertiary)]"
                                  title={
                                    project.working_folder ?? translate('chat.projectFolderNone')
                                  }
                                >
                                  {project.working_folder ?? translate('chat.projectFolderNone')}
                                </span>
                              </span>
                            </button>
                          )}
                          {/*
                            Hover/focus actions share one compact strip after the
                            row's flexible title area, so a long name truncates
                            instead of pushing them out. Opacity (not display)
                            keeps them in the tab order; `focus-within` reveals
                            them for keyboard users and the coarse-pointer media
                            query keeps them visible on touch screens. They reserve
                            a fixed 3rem so revealing them never shifts the title.
                          */}
                          <div
                            className={cn(
                              'flex shrink-0 items-center gap-0.5',
                              'opacity-0 transition-opacity duration-100',
                              'group-hover/projrow:opacity-100 group-focus-within/projrow:opacity-100',
                              '[@media(hover:none)]:opacity-100',
                            )}
                          >
                            <button
                              type="button"
                              data-testid={`project-row-new-chat-${project.id}`}
                              aria-label={translate('chat.projectNewChatNamed', {
                                name: project.name,
                              })}
                              title={translate('chat.projectNewChatNamed', { name: project.name })}
                              onClick={() => onNewInProject(project.id)}
                              className="grid size-6 place-items-center rounded-[var(--radius-sm)] text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]"
                            >
                              <MessageSquarePlus size={14} aria-hidden="true" />
                            </button>
                            <ProjectActionMenu
                              project={project}
                              busy={projectBusy === project.id}
                              onEditFolder={() => {
                                setEditingFolder(editingFolder === project.id ? null : project.id);
                                setFolderDraft(project.working_folder ?? '');
                              }}
                              onRename={() => {
                                setRenamingProject(project.id);
                                setProjectNameDraft(project.name);
                              }}
                              onDelete={() => void removeProject(project)}
                            />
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
                        {expanded ? (
                          <div
                            id={childrenId}
                            data-testid={`project-conversations-${project.id}`}
                            role="group"
                            aria-label={translate('chat.projectConversations', {
                              name: project.name,
                            })}
                          >
                            {items.length ? (
                              <ul className="ms-[1.125rem] flex flex-col gap-[2px] border-s border-[var(--border)] pb-1 ps-4 pt-0.5">
                                {items.map(renderConversationRow)}
                              </ul>
                            ) : (
                              <p className="ms-[1.125rem] border-s border-[var(--border)] ps-4 pb-1 pt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                                {translate('chat.projectNoChats')}
                              </p>
                            )}
                          </div>
                        ) : null}
                      </section>
                    );
                  })}
                </div>
              )}
            </section>

            <section
              data-testid="conversation-list"
              aria-label={translate('chat.conversations')}
              className="pb-1"
            >
              <div
                data-testid="conversations-header"
                className="sidebar-sticky -mx-2 flex items-center justify-between px-3 pb-1 pt-2"
              >
                <h2 className="text-[length:var(--text-2xs)] font-medium uppercase tracking-[var(--tracking-wide)] text-[var(--text-tertiary)]">
                  {translate('chat.conversations')}
                </h2>
              </div>
              {conversations.isPending ? (
                <div className="flex flex-col gap-1 px-1 pb-1 pt-0.5">
                  <Skeleton className="h-7" />
                  <Skeleton className="h-7 w-4/5" />
                  <Skeleton className="h-7" />
                </div>
              ) : plainConversations.length ? (
                <ConversationGroups
                  conversations={plainConversations}
                  renderRow={renderConversationRow}
                />
              ) : null}
            </section>
          </>
        )}
      </div>

      {/*
        Inline project creation. It replaces `window.prompt`, which WebView2 in
        a Tauri window does not implement: the packaged app would have created
        nothing and shown no reason. Enter commits, Escape cancels, and the field
        keeps its value if the request fails (the Save-in-place rule from
        AGENTS §2.20).
      */}
      {/*
        Project creation is a **dialog**, not an inline row (2026-11-28). A project
        is no longer just a label: it carries a working folder, and every chat
        created inside it inherits that folder as its tool root — which is what
        lets the model read and write files there. A one-line inline field cannot
        ask for a directory, and a project created silently without one would look
        like the Agent capability is broken.
      */}
      <Dialog
        open={creatingProject}
        onOpenChange={(open) => {
          if (!open) {
            setCreatingProject(false);
            setProjectName('');
            setProjectFolder(null);
          }
        }}
      >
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

      <PresetManager
        open={presetManagerOpen}
        onClose={() => setPresetManagerOpen(false)}
        onApply={applyPreset}
      />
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
 * The plain-chat list: conversations that belong to no project.
 *
 * Pinned **plain** chats get their own section at the top; project chats never
 * appear here (their pin lives inside their project group). The row renderer is
 * supplied by the parent so the project tree and this list share one row
 * implementation — two copies would drift on hover controls, unread badges and
 * the project-assignment select.
 */
function ConversationGroups({
  conversations,
  renderRow,
}: {
  conversations: Conversation[];
  renderRow: (conversation: Conversation) => ReactElement;
}) {
  const pinned = conversations.filter((item) => item.pinned);
  const rest = conversations.filter((item) => !item.pinned);
  if (!pinned.length && !rest.length) return null;

  return (
    <div className="flex flex-col gap-1">
      {pinned.length ? (
        <section data-testid="conversation-group-__pinned">
          <h3 className="flex items-center gap-1 px-2 pb-0.5 text-[length:var(--text-2xs)] font-medium uppercase tracking-[var(--tracking-wide)] text-[var(--text-tertiary)]">
            <span className="truncate">{translate('chat.pinnedGroup')}</span>
            <span className="shrink-0 tnum">{pinned.length}</span>
          </h3>
          <ul className="flex flex-col gap-[2px]">{pinned.map(renderRow)}</ul>
        </section>
      ) : null}
      {rest.length ? (
        <section data-testid="conversation-group-__ungrouped">
          <ul className="flex flex-col gap-[2px]">{rest.map(renderRow)}</ul>
        </section>
      ) : null}
    </div>
  );
}

/**
 * A project's management actions, collapsed behind one overflow trigger.
 *
 * Four permanent icon buttons on the two-line project node (new chat, folder,
 * rename, delete) crowded the title and made every row look busy at rest. The
 * frequent action — new chat — stays next to this trigger; the three management
 * actions move behind `⋯`, the same hierarchy native agent sidebars use for
 * project nodes. Every item keeps its existing `data-testid` so the flows and
 * their tests are unchanged, only one click deeper.
 *
 * The popup is portalled to `<body>` for the same reason as the conversation
 * export menu: the sidebar list is an `overflow-y-auto` scroller, and a menu
 * positioned inside it would be clipped at the row boundary. It closes on
 * outside click, Escape and any scroll; Escape returns focus to the trigger.
 */
function ProjectActionMenu({
  project,
  busy,
  onEditFolder,
  onRename,
  onDelete,
}: {
  project: Project;
  busy: boolean;
  onEditFolder: () => void;
  onRename: () => void;
  onDelete: () => void;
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
        // Keep the 3-item menu inside the window: below the trigger when there is
        // room, otherwise lifted above it.
        top: Math.max(4, Math.min(rect.bottom + 2, window.innerHeight - 132)),
        left: Math.max(4, Math.min(rect.right - 168, window.innerWidth - 172)),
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
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    // A fixed portal cannot follow its trigger while the list scrolls; dismiss
    // on any scroll instead of leaving a detached menu over other rows.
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

  const run = (action: () => void) => {
    setOpen(false);
    action();
  };

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        data-testid={`project-menu-${project.id}`}
        disabled={busy}
        aria-label={translate('chat.projectActions')}
        aria-haspopup="menu"
        aria-expanded={open}
        title={translate('chat.projectActions')}
        onClick={(event) => {
          event.stopPropagation();
          setOpen((value) => !value);
        }}
        className={cn(
          'grid size-6 place-items-center rounded-[var(--radius-sm)] text-[var(--text-tertiary)]',
          'hover:bg-[var(--hover)] hover:text-[var(--text)]',
          'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
        )}
      >
        <MoreHorizontal size={15} aria-hidden="true" />
      </button>
      {open && anchor
        ? createPortal(
            <div
              ref={menuRef}
              role="menu"
              aria-label={translate('chat.projectActions')}
              style={{ top: anchor.top, left: anchor.left, minWidth: 168 }}
              className="fixed z-[var(--z-popover)] flex flex-col rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] py-1 shadow-[var(--shadow-pop)]"
            >
              <button
                type="button"
                role="menuitem"
                data-testid={`project-folder-${project.id}`}
                onClick={() => run(onEditFolder)}
                className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
              >
                <FolderOpen size={12} aria-hidden="true" />
                {translate('chat.projectFolderEdit')}
              </button>
              <button
                type="button"
                role="menuitem"
                data-testid={`project-rename-${project.id}`}
                onClick={() => run(onRename)}
                className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
              >
                <Pencil size={12} aria-hidden="true" />
                {translate('chat.projectRename')}
              </button>
              <div className="my-1 border-t border-[var(--border)]" />
              <button
                type="button"
                role="menuitem"
                data-testid={`project-delete-${project.id}`}
                onClick={() => run(onDelete)}
                className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] text-[var(--danger)] hover:bg-[var(--danger-subtle)]"
              >
                <Trash2 size={12} aria-hidden="true" />
                {translate('chat.projectDelete')}
              </button>
            </div>,
            document.body,
          )
        : null}
    </>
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
