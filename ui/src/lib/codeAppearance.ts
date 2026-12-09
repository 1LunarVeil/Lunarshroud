import { createContext, useContext } from 'react';

/**
 * Resolved code-block appearance.
 *
 * The values come from the backend settings (`code_theme`, `code_line_numbers`,
 * `code_wrap`, `code_ligatures`); `App` resolves `code_theme: 'auto'` against the
 * current theme and provides the result here, so a code block never has to fetch
 * or know about configuration. Context (rather than a query) also keeps the
 * standalone `Markdown` renderer usable in SSR tests with no QueryClient.
 */
export interface CodeAppearance {
  theme: 'light' | 'dark';
  lineNumbers: boolean;
  wrap: boolean;
  ligatures: boolean;
}

/** Defaults match `DEFAULT_CONFIG`, so a render without the provider is faithful. */
export const DEFAULT_CODE_APPEARANCE: CodeAppearance = {
  theme: 'dark',
  lineNumbers: false,
  wrap: false,
  ligatures: true,
};

export const CodeAppearanceContext = createContext<CodeAppearance>(DEFAULT_CODE_APPEARANCE);

export function useCodeAppearance(): CodeAppearance {
  return useContext(CodeAppearanceContext);
}
