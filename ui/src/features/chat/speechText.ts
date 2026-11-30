/**
 * Markdown → text that is pleasant to *hear*.
 *
 * The synthesiser has no idea what Markdown is: it reads `##` as "hash hash",
 * backticks as "backtick", and a link as "bracket title bracket paren url paren".
 * A reply full of code fences is unlistenable. This is deliberately a
 * **presentation-only** transform — the transcript, the export and the model still
 * see the original text.
 *
 * It is not a Markdown parser and must not become one: the goal is "no syntax
 * noise", not "semantic fidelity". Anything that would need a parser (nested lists,
 * tables) is handled by a coarse rule that produces readable text, which is the
 * most a listener can use anyway.
 */
export function plainTextForSpeech(markdown: string): string {
  let text = markdown;

  // Fenced code blocks: read the *content* is wrong (it is source, usually with
  // identifiers nobody can pronounce), and reading the fences is noise. Announce
  // that code was there instead — a listener needs to know it was skipped.
  text = text.replace(/```[\s\S]*?```/g, '\n（代码块）\n');

  // Inline code: keep the identifier, drop the backticks.
  text = text.replace(/`([^`\n]+)`/g, '$1');

  // Images: the alt text is the only audible part.
  text = text.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1');

  // Links: keep the label, drop the URL. A URL read aloud is 30 seconds of
  // "h-t-t-p-s-colon-slash-slash".
  text = text.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');

  // Headings and block quotes: drop the marker, keep the line.
  text = text.replace(/^\s{0,3}#{1,6}\s+/gm, '');
  text = text.replace(/^\s{0,3}>\s?/gm, '');

  // Emphasis markers. Ordered so `***x***` is handled before `**x**` and `*x*`.
  text = text.replace(/(\*\*\*|___)(.+?)\1/g, '$2');
  text = text.replace(/(\*\*|__)(.+?)\1/g, '$2');
  text = text.replace(/(\*|_)([^*_\n]+)\1/g, '$2');
  text = text.replace(/~~(.+?)~~/g, '$1');

  // Horizontal rules and table pipes: punctuation with no spoken meaning.
  text = text.replace(/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/gm, '');
  text = text.replace(/^\s*\|(.*)\|\s*$/gm, (_match, row: string) =>
    row
      .split('|')
      .map((cell) => cell.trim())
      .filter((cell) => cell && !/^:?-{2,}:?$/.test(cell))
      .join('，'),
  );

  // List bullets become a pause rather than "dash".
  text = text.replace(/^\s{0,3}[-*+]\s+/gm, '');
  text = text.replace(/^\s{0,3}\d+\.\s+/gm, '');

  // Collapse the whitespace the removals leave behind.
  return text.replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}
