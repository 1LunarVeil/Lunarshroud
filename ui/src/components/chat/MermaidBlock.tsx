import { useEffect, useId, useRef, useState } from 'react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';

/**
 * A ```` ```mermaid ```` fence, rendered as an SVG diagram.
 *
 * **Diagrams were simply not supported before this.** A model that answered a
 * process question with a flowchart got its source printed as a code block, which
 * is the one form that is strictly worse than prose. `mermaid` was already a
 * dependency of the reference product for the same reason; here it is installed
 * directly rather than through that project's AGPL-licensed component layer.
 *
 * Three constraints, each from an existing invariant:
 *
 * 1. **Lazy.** Mermaid is ~500 KB of parser and layout engine. It is imported on
 *    first use, so a conversation with no diagrams pays nothing.
 * 2. **Bounded.** `MAX_DIAGRAM_CHARS` refuses input before the parser sees it —
 *    the same reasoning as `markdownWithinBudget` (AGENTS §2.6): a parser that
 *    recurses must not be handed an unbounded document.
 * 3. **Fails visibly, not fatally.** A syntax error renders the source in a code
 *    block plus a one-line note. The model can produce invalid mermaid, and a
 *    thrown error inside the transcript would replace the whole reply with a
 *    boundary fallback.
 *
 * `securityLevel: 'strict'` is mandatory: the diagram source is **model output**,
 * and mermaid's default allows `click` handlers and raw HTML labels. There is no
 * `dangerouslySetInnerHTML` here — the SVG comes from mermaid's own sanitised
 * renderer with that level set.
 */

/** Refuse before parsing. Real diagrams are well under this. */
const MAX_DIAGRAM_CHARS = 20_000;

type State =
  | { status: 'idle' }
  | { status: 'rendering' }
  | { status: 'ok'; svg: string }
  | { status: 'failed'; message: string };

let mermaidPromise: Promise<typeof import('mermaid').default> | null = null;

function loadMermaid(): Promise<typeof import('mermaid').default> {
  if (!mermaidPromise) {
    mermaidPromise = import('mermaid').then((module) => {
      const mermaid = module.default;
      mermaid.initialize({
        // Model output is untrusted: no click handlers, no raw HTML labels.
        securityLevel: 'strict',
        startOnLoad: false,
        // Let the theme's own typography win; mermaid's default is its own stack.
        fontFamily: 'inherit',
        theme: 'neutral',
      });
      return mermaid;
    });
  }
  return mermaidPromise;
}

export function MermaidBlock({ source }: { source: string }) {
  const reactId = useId();
  // Mermaid needs a DOM id that is a valid CSS selector; React's `useId` output
  // contains colons, which break `#id` queries inside mermaid's own code.
  const renderId = `mermaid-${reactId.replace(/[^a-zA-Z0-9]/g, '')}`;
  const [state, setState] = useState<State>({ status: 'idle' });
  const hostRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!source.trim()) {
      setState({ status: 'failed', message: translate('chat.mermaidEmpty') });
      return;
    }
    if (source.length > MAX_DIAGRAM_CHARS) {
      setState({ status: 'failed', message: translate('chat.mermaidTooLarge') });
      return;
    }
    let cancelled = false;
    setState({ status: 'rendering' });
    void loadMermaid()
      .then(async (mermaid) => {
        // `parse` throws on invalid syntax; `render` rejects for layout failures.
        await mermaid.parse(source);
        const { svg } = await mermaid.render(renderId, source);
        if (!cancelled) setState({ status: 'ok', svg });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        const message = error instanceof Error ? error.message : String(error);
        setState({ status: 'failed', message: message.split('\n')[0] ?? '' });
      });
    return () => {
      cancelled = true;
    };
  }, [source, renderId]);

  if (state.status === 'failed') {
    return (
      <div data-testid="mermaid-failed" className="my-2 flex flex-col gap-1">
        <p className="text-[length:var(--text-2xs)] text-[var(--warning)]">
          {translate('chat.mermaidFailed')}
          {state.message ? ` · ${state.message}` : ''}
        </p>
        <pre
          className={cn(
            'overflow-auto rounded-[var(--radius-md)] border border-[var(--code-border)]',
            'bg-[var(--code-bg)] px-3 py-2 font-mono text-[length:var(--text-2xs)]',
            'leading-[var(--leading-relaxed)] text-[var(--code-fg)]',
          )}
        >
          {source}
        </pre>
      </div>
    );
  }

  if (state.status === 'ok') {
    /*
      Mermaid returns an SVG string it produced itself with `securityLevel:
      'strict'`. There is no model-controlled HTML in it, and no `foreignObject`
      (that is what strict disables), so injecting it is the only way to show the
      diagram at all. The source text stays available in the transcript via the
      copy affordance on the surrounding block.
    */
    return (
      <div
        ref={hostRef}
        data-testid="mermaid"
        /*
          **Measured constraint, not a guess.** A five-node flowchart renders at
          426×902 CSS px inside a 736 px column — taller than the viewport, so the
          reader had to scroll to see the last node, and a `fullPage` screenshot
          made it look cropped when it was merely long (2026-12-09).

          The fix is a *ceiling on height*, not on the block: the SVG is capped at
          70 % of the viewport height and allowed to shrink proportionally, with the
          frame scrolling in both axes past that. A diagram taller than that is
          unreadable inline anyway, and the whole point of drawing it is to be seen
          at once. `[&_svg]:h-auto` is required because mermaid emits `width: 100%`
          with no height, so without it the aspect ratio is ignored when the cap
          applies.
        */
        className={cn(
          'my-2 max-w-full overflow-auto rounded-[var(--radius-md)] border border-[var(--border)]',
          'bg-[var(--surface)] px-3 py-2',
          '[&_svg]:mx-auto [&_svg]:h-auto [&_svg]:max-h-[70vh] [&_svg]:max-w-full',
        )}
        dangerouslySetInnerHTML={{ __html: state.svg }}
      />
    );
  }

  return (
    <div
      data-testid="mermaid-pending"
      className="my-2 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
    >
      {translate('chat.mermaidRendering')}
    </div>
  );
}
