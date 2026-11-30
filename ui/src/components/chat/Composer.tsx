import { Loader2, Mic, Paperclip, SendHorizontal, Square } from 'lucide-react';
import {
  forwardRef,
  useCallback,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import {
  ATTACHMENT_ACCEPT,
  AUDIO_EXTENSIONS,
  MAX_ATTACHMENT_CHARS,
  MAX_AUDIO_BYTES,
  MAX_IMAGE_BYTES,
  MAX_MESSAGE_ATTACHMENT_CHARS,
  classifyAttachmentFile,
  formatAttachmentSize,
  isAudioAttachmentName,
  looksBinaryText,
  type AttachmentKind,
} from '@/lib/ported/attachments';

/**
 * The composer.
 *
 * This is the window's signature element and its most-used control, so it gets the
 * compositional freedom the rest of the app does not: a 28px outer radius with an
 * 18px send circle inset 10px, concentric by construction (outer = inner + inset).
 *
 * Behaviour that must hold:
 * - **Enter sends, Shift+Enter inserts a line break**, and IME composition is
 *   respected: sending mid-composition breaks Chinese and Japanese input.
 * - The field grows to a ceiling and then scrolls, so a long draft never pushes
 *   the transcript off screen.
 * - While generating, the send button becomes stop. One control, two states, so
 *   the user's finger stays in the same place.
 * - Attachments are read locally (File API). Nothing is uploaded.
 */
export interface PendingAttachment {
  id: string;
  name: string;
  kind: AttachmentKind;
  content: string;
  size: number;
}

export interface ComposerHandle {
  focus: () => void;
  clear: () => void;
  insertText: (text: string) => void;
}

export interface ComposerProps {
  value: string;
  onValueChange: (value: string) => void;
  onSend: (attachments: PendingAttachment[]) => void;
  onStop: () => void;
  streaming: boolean;
  disabled?: boolean;
  supportsVision: boolean;
  contextLabel?: string;
  contextPercent?: number | null;
  placeholder?: string;
  /** Which key combo sends. Defaults to `enter` so a caller that omits it is unchanged. */
  sendKey?: 'enter' | 'ctrl-enter';
  /** `chat_composer_position`: docks above the transcript when `top`. */
  position?: 'bottom' | 'top';
  /** `chat_paste_threshold`: pastes at or above this length become `.txt` attachments. `0` disables. */
  pasteThreshold?: number;
  /** Omitted when no speech engine is configured — the microphone then does not render. */
  onToggleDictation?: () => void;
  dictationState?: 'idle' | 'recording' | 'transcribing';
  /**
   * A readable reason the last dictation attempt failed. Rendered in the same
   * slot attachments use — speech failures used to be dropped on the floor, so a
   * denied microphone looked like the button "just didn't work".
   */
  dictationError?: string | null;
  /**
   * Transcribe one audio clip to text. Omitted when no speech engine is
   * configured — the audio branch then refuses the file with a readable sentence
   * instead of attaching bytes the model cannot read.
   */
  onTranscribeAudio?: (file: File) => Promise<string | null>;
  /**
   * The conversation-capability pill row (tools / web search / knowledge / agent),
   * rendered between the microphone and the trailing cluster. A slot rather than
   * in-component state: the pills write through the conversation's own record,
   * which only the page owns — the composer stays a text surface.
   */
  pills?: React.ReactNode;
  /**
   * Live tool-status strip (Unsloth contract), rendered above the composer box
   * **inside the sticky container** so it never scrolls away with the transcript.
   */
  statusStrip?: React.ReactNode;
}

/**
 * The auto-grow ceiling, in **logical** px at a 100% UI scale.
 *
 * `scrollHeight` is reported in CSS px, so a raw `220` cap would stop the box at
 * ~5 lines for a user at 140% (the text is bigger, the ceiling is not) — the
 * composer would begin scrolling long before it did for everyone else. The cap
 * therefore has to be measured in the same unit as the content: multiply by the
 * ratio between the *resolved* root font size and the 16px a rem was designed
 * against. The root size already folds in both the UI-scale setting and any
 * OS/browser default-font preference, so one ratio covers both.
 */
const MAX_ROWS_PX = 220;
const ROOT_FONT_BASE_PX = 16;

/** The ceiling in CSS px for the current root font size. */
function scaledCeilingPx(): number {
  const rootPx = Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
  const factor = Number.isFinite(rootPx) && rootPx > 0 ? rootPx / ROOT_FONT_BASE_PX : 1;
  return MAX_ROWS_PX * factor;
}

export const Composer = forwardRef<ComposerHandle, ComposerProps>(function Composer(
  {
    value,
    onValueChange,
    onSend,
    onStop,
    streaming,
    disabled = false,
    supportsVision,
    contextLabel,
    contextPercent = null,
    placeholder,
    sendKey = 'enter',
    position = 'bottom',
    pasteThreshold = 4000,
    onToggleDictation,
    dictationState = 'idle',
    dictationError = null,
    onTranscribeAudio,
    pills,
    statusStrip,
  },
  ref,
) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [attachments, setAttachments] = useState<PendingAttachment[]>([]);
  const [error, setError] = useState<string | null>(null);
  const composing = useRef(false);

  useImperativeHandle(ref, () => ({
    focus: () => textareaRef.current?.focus(),
    clear: () => setAttachments([]),
    insertText: (text: string) => {
      const field = textareaRef.current;
      if (!field) {
        onValueChange(`${value}${text}`);
        return;
      }
      const start = field.selectionStart ?? value.length;
      const end = field.selectionEnd ?? value.length;
      const next = `${value.slice(0, start)}${text}${value.slice(end)}`;
      onValueChange(next);
      requestAnimationFrame(() => {
        field.focus();
        const caret = start + text.length;
        field.setSelectionRange(caret, caret);
      });
    },
  }));

  // Autosize: reset to the minimum, then grow to fit, clamped by the ceiling.
  // The ceiling is converted to CSS px on every run rather than captured once at
  // mount: the root font size changes when the user saves a new UI scale, and a
  // memoised value would leave this box clamped to the old height until the next
  // keystroke recomputed it.
  useLayoutEffect(() => {
    const field = textareaRef.current;
    if (!field) return;
    field.style.height = 'auto';
    field.style.height = `${Math.min(field.scrollHeight, scaledCeilingPx())}px`;
  }, [value]);

  const addFiles = useCallback(
    async (files: FileList | File[]) => {
      setError(null);
      const accepted = Array.from(files);
      const nextAudio: PendingAttachment[] = [];
      /*
        **Audio becomes text.** The chat store holds text and images only, so an
        audio clip is transcribed with the user's engine and its transcript becomes
        a normal text attachment — keeping the recording's name so the turn is
        traceable. With no engine configured the file is refused with a sentence
        that says where to configure one; silently attaching bytes the model cannot
        read would be worse.
      */
      const audio = accepted.filter((file) => isAudioAttachmentName(file.name));
      for (const file of audio) {
        if (!onTranscribeAudio) {
          setError(translate('chat.attachAudioNoEngine', { name: file.name }));
          continue;
        }
        if (file.size > MAX_AUDIO_BYTES) {
          setError(translate('chat.attachTooLarge', { name: file.name }));
          continue;
        }
        const transcript = await onTranscribeAudio(file);
        if (!transcript) {
          setError(translate('chat.attachAudioFailed', { name: file.name }));
          continue;
        }
        nextAudio.push({
          id: `${file.name}-${file.lastModified}`,
          name: translate('chat.attachTranscriptName', { name: file.name }),
          kind: 'text',
          content: transcript,
          size: transcript.length,
        });
      }
      const next: PendingAttachment[] = nextAudio;
      let textTotal = attachments.reduce(
        (sum, attachment) => sum + (attachment.kind === 'text' ? attachment.content.length : 0),
        0,
      );

      for (const file of accepted) {
        if (isAudioAttachmentName(file.name)) continue;
        const verdict = classifyAttachmentFile({
          name: file.name,
          size: file.size,
          supportsVision,
        });
        if (!verdict.ok) {
          setError(
            verdict.reason === 'no-vision'
              ? translate('chat.attachNoVision')
              : verdict.reason === 'too-large'
                ? translate('chat.attachTooLarge', { name: file.name })
                : translate('chat.attachUnsupported', { name: file.name }),
          );
          continue;
        }

        if (verdict.kind === 'image') {
          if (file.size > MAX_IMAGE_BYTES) {
            setError(translate('chat.attachTooLarge', { name: file.name }));
            continue;
          }
          const dataUrl = await readAsDataUrl(file);
          next.push({
            id: `${file.name}-${file.lastModified}`,
            name: file.name,
            kind: 'image',
            content: dataUrl,
            size: file.size,
          });
          continue;
        }

        // Check the size **before** reading. `await file.text()` on a 4 GB log in
        // the accept list allocates the whole thing first, and only the cumulative
        // check afterwards would reject it — the app freezes before the user is
        // told anything (audit L7). The byte cap is the char cap with headroom for
        // multi-byte UTF-8.
        if (file.size > MAX_ATTACHMENT_CHARS * 4) {
          setError(translate('chat.attachTooLarge', { name: file.name }));
          continue;
        }
        const text = await file.text();
        if (looksBinaryText(text)) {
          setError(translate('chat.attachBinary', { name: file.name }));
          continue;
        }
        if (text.length > MAX_ATTACHMENT_CHARS) {
          setError(translate('chat.attachTooLarge', { name: file.name }));
          continue;
        }
        textTotal += text.length;
        if (textTotal > MAX_MESSAGE_ATTACHMENT_CHARS) {
          setError(translate('chat.attachTooLarge', { name: file.name }));
          break;
        }
        next.push({
          id: `${file.name}-${file.lastModified}`,
          name: file.name,
          kind: 'text',
          content: text,
          size: file.size,
        });
      }

      if (next.length) {
        setAttachments((current) => {
          const merged = [...current, ...next];
          return merged.slice(0, 5);
        });
      }
      if (fileRef.current) fileRef.current.value = '';
    },
    [attachments, supportsVision, onTranscribeAudio],
  );

  /**
   * Send.
   *
   * `streaming` no longer blocks the button outright. Pressing send during a
   * reply now means one of two things, decided by the page from
   * `chat_queue_mode`: **queue** it for after this turn, or **steer** — abort and
   * use it now. Both are strictly better than the previous behaviour, which
   * silently did nothing; a disabled button would also have been honest, but the
   * composer is exactly where a user types their next thought.
   *
   * An explicit `disabled` (no instance, no conversation) still wins.
   */
  const submit = () => {
    if (disabled) return;
    const trimmed = value.trim();
    if (!trimmed && !attachments.length) return;
    onSend(attachments);
    setAttachments([]);
  };

  const canSend = Boolean(value.trim() || attachments.length) && !disabled;

  return (
    /*
      `chat_composer_position = top` docks the composer above the transcript
      instead of below it. Implemented here rather than in the thread because the
      composer owns its own sticky container — moving the node from outside would
      leave that container anchoring to the wrong edge.
    */
    <div
      className={cn(
        'pointer-events-none sticky z-[var(--z-sticky)] px-[var(--thread-pad)]',
        position === 'top' ? 'top-0 pt-3' : 'bottom-0 pb-3',
      )}
      data-composer-position={position}
    >
      <div className="pointer-events-auto mx-auto w-full max-w-[var(--thread-max)]">
        {/*
          Live tool-status strip. Kept inside this container on purpose: the
          container is `sticky`, so the strip stays glued above the composer even
          when the transcript scrolls — that is the whole point of the Unsloth
          contract ("you can always see what the tools are doing").
        */}
        {statusStrip}
        {error || dictationError ? (
          <p
            role="alert"
            data-testid="composer-error"
            className="mb-1.5 px-1 text-[length:var(--text-xs)] text-[var(--danger)]"
          >
            {error ?? dictationError}
          </p>
        ) : null}

        <div
          data-testid="composer"
          className={cn(
            'border border-[var(--border)] bg-[var(--composer-surface)]',
            'rounded-[var(--radius-composer)] p-2.5 shadow-[var(--shadow-composer)]',
            'transition-[border-color] duration-100',
            'focus-within:border-[var(--border-control)]',
          )}
        >
          {attachments.length ? (
            <ul
              aria-label={translate('chat.pendingAttachments')}
              className="mb-2 flex flex-wrap gap-1.5"
            >
              {attachments.map((attachment) => (
                <li
                  key={attachment.id}
                  className={cn(
                    'inline-flex max-w-[15rem] items-center gap-1.5 rounded-[var(--radius-sm)] px-1.5 py-1',
                    'text-[length:var(--text-2xs)]',
                    attachment.kind === 'image'
                      ? 'bg-[var(--accent-subtle)] text-[var(--accent-text)]'
                      : 'bg-[var(--surface-sunken)] text-[length:var(--text-sm)] text-[var(--text-secondary)]',
                  )}
                >
                  <span className="truncate">{attachment.name}</span>
                  <span className="shrink-0 tnum text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                    {formatAttachmentSize(attachment.size)}
                  </span>
                  <button
                    type="button"
                    onClick={() =>
                      setAttachments((current) => current.filter((item) => item.id !== attachment.id))
                    }
                    aria-label={translate('chat.removeAttachment')}
                    className="grid size-4 shrink-0 place-items-center rounded-full hover:bg-[var(--hover-strong)]"
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          ) : null}

          <textarea
            ref={textareaRef}
            value={value}
            rows={1}
            onChange={(event) => onValueChange(event.target.value)}
            onCompositionStart={() => {
              composing.current = true;
            }}
            onCompositionEnd={() => {
              composing.current = false;
            }}
            onKeyDown={(event) => {
              // `sendKey` is a user preference: 'enter' (default) or 'ctrl-enter'.
              // With 'ctrl-enter', a bare Enter must insert a newline, so it is
              // **not** prevented here — the textarea's default does the right thing.
              const sends =
                sendKey === 'ctrl-enter'
                  ? event.key === 'Enter' && (event.ctrlKey || event.metaKey)
                  : event.key === 'Enter' && !event.shiftKey && !event.ctrlKey && !event.metaKey;
              if (!sends) return;
              // Never send mid-composition: an IME commit is not a send intent.
              if (composing.current || event.nativeEvent.isComposing) return;
              event.preventDefault();
              submit();
            }}
            onPaste={(event) => {
              const files = event.clipboardData?.files;
              if (files && files.length) {
                event.preventDefault();
                void addFiles(files);
                return;
              }
              /*
                `chat_paste_threshold`: a long paste becomes a `.txt` attachment
                instead of a wall of text in the composer.

                The check is on the **pasted** text, not on the whole value: a
                user pasting 5 KB into an already-60 KB draft is not making it
                worse, and converting the paste would silently move their cursor
                content into a file they did not ask for. `0` disables the rule.
              */
              const pasted = event.clipboardData?.getData('text') ?? '';
              if (pasteThreshold > 0 && pasted.length >= pasteThreshold) {
                event.preventDefault();
                const name = `pasted-${new Date()
                  .toISOString()
                  .slice(0, 19)
                  .replace(/[:T]/g, '-')}.txt`;
                setAttachments((current) => {
                  if (current.length >= 5) return current;
                  const next = [
                    ...current,
                    {
                      id: `${Date.now()}-${current.length}`,
                      name,
                      kind: 'text' as const,
                      content: pasted,
                      size: new Blob([pasted]).size,
                    },
                  ];
                  return next.slice(0, 5);
                });
                setError(translate('chat.pasteAsAttachment', { name }));
              }
            }}
            placeholder={placeholder ?? translate('chat.composerPlaceholder')}
            aria-label={translate('chat.composerPlaceholder')}
            disabled={disabled}
            className={cn(
              // 13.75rem = 220px at 100%: the stylesheet cap must scale with the
              // ceiling the effect computes, or the smaller of the two wins and the
              // scale-aware value would be inert.
              'block max-h-[13.75rem] w-full resize-none bg-transparent px-1.5 py-1',
              'text-[length:var(--text-md)] leading-[var(--leading-relaxed)] outline-none',
              /*
                Placeholder uses `--text-tertiary`, not `--text-quaternary`.

                Measured on the light theme, `--text-quaternary` on white came out at
                3.18:1 — under the 4.5:1 AA floor — and axe reported it on the chat
                page in both themes. `--text-tertiary` measures 5.03:1 light and
                5.90:1 dark, which passes. This is the same downgrade AGENTS §2.44
                records for the sidebar search placeholder: a colour that only looked
                fine because the declaration around it was invalid.
              */
              'placeholder:text-[length:var(--text-2xs)] text-[var(--text-tertiary)]',
              'disabled:cursor-not-allowed',
            )}
          />

          <div className="mt-1 flex items-center gap-1">
            <input
              ref={fileRef}
              type="file"
              multiple
              accept={`${ATTACHMENT_ACCEPT},image/png,image/jpeg,image/webp,image/gif,image/bmp,${AUDIO_EXTENSIONS.map((ext) => `.${ext}`).join(',')}`}
              onChange={(event) => {
                if (event.target.files) void addFiles(event.target.files);
              }}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              disabled={disabled}
              aria-label={translate('chat.attach')}
              title={translate('chat.attach')}
              className={cn(
                'grid size-[26px] place-items-center rounded-full text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
                'hover:bg-[var(--hover)] hover:text-[var(--text)]',
                'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
                'disabled:opacity-40',
              )}
            >
              <Paperclip size={15} aria-hidden="true" />
            </button>

            {/*
              Microphone. Rendered **only** when a speech engine is configured and the
              webview exposes both MediaRecorder and getUserMedia: a button that always
              answers "voice is unavailable" is worse than no button. Recording is
              local (MediaRecorder); the bytes go to the engine the user registered,
              never to a cloud service — `SpeechRecognition` would use Microsoft's.
            */}
            {onToggleDictation ? (
              <button
                type="button"
                data-testid="composer-mic"
                onClick={onToggleDictation}
                disabled={disabled || dictationState === 'transcribing'}
                aria-pressed={dictationState === 'recording'}
                aria-label={
                  dictationState === 'recording'
                    ? translate('chat.speechStop')
                    : translate('chat.speechStart')
                }
                title={
                  dictationState === 'recording'
                    ? translate('chat.speechStop')
                    : translate('chat.speechStart')
                }
                className={cn(
                  'grid size-[26px] place-items-center rounded-full text-[length:var(--text-xs)]',
                  'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
                  dictationState === 'recording'
                    ? 'bg-[var(--danger-subtle)] text-[var(--danger)]'
                    : 'text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
                  'disabled:opacity-40',
                )}
              >
                {dictationState === 'transcribing' ? (
                  <Loader2 size={15} className="animate-spin" aria-hidden="true" />
                ) : (
                  <Mic size={15} aria-hidden="true" />
                )}
              </button>
            ) : null}

            {/*
              Capability pills. `min-w-0` + `flex-1` so at narrow widths the row
              squeezes instead of pushing the send cluster off; the pill labels
              collapse to icon-only under `sm:` (in the pills themselves), which is
              the 360px-pane budget: 4×28px icons + attach + mic + send all fit.
            */}
            {pills ? <div className="min-w-0 flex-1">{pills}</div> : null}

            <span className="flex-1" />

            {contextLabel ? (
              <span
                className={cn(
                  'me-1 flex items-center gap-1 text-[length:var(--text-2xs)] tnum',
                  contextPercent !== null && contextPercent >= 85
                    ? 'text-[var(--warning)]'
                    : 'text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
                )}
                title={contextLabel}
              >
                {contextPercent !== null ? `${contextPercent}%` : translate('chat.contextUnknown')}
              </span>
            ) : null}

            {streaming ? (
              <button
                type="button"
                data-testid="composer-stop"
                onClick={onStop}
                aria-label={translate('chat.stop')}
                title={translate('chat.stop')}
                className={cn(
                  'grid size-[30px] place-items-center rounded-full',
                  'fill-danger',
                  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
                )}
              >
                <Square size={13} aria-hidden="true" className="fill-current" />
              </button>
            ) : (
              <button
                type="button"
                data-testid="composer-send"
                onClick={submit}
                disabled={!canSend}
                aria-label={translate('chat.send')}
                title={translate('chat.send')}
                className={cn(
                  // 18px circle + 6px padding = 30px, inset 10px from the 28px shell.
                  'grid size-[30px] place-items-center rounded-full',
                  // `.fill-primary` owns both the fill and its hover state: the
                  // theme-dependent pair must not be re-applied as utilities.
                  'fill-primary',
                  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
                  'disabled:bg-[var(--surface-sunken)] disabled:text-[length:var(--text-2xs)] text-[var(--text-quaternary)]',
                  'disabled:hover:bg-[var(--surface-sunken)]',
                )}
              >
                <SendHorizontal size={15} aria-hidden="true" />
              </button>
            )}
          </div>
        </div>

        <p className="mt-1.5 px-1 text-center text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('chat.localOnly')}
        </p>
      </div>
    </div>
  );
});

function readAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ''));
    reader.onerror = () => reject(reader.error ?? new Error('read failed'));
    reader.readAsDataURL(file);
  });
}

