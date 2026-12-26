import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it } from 'vitest';
import { InterfaceList, interfaceName } from '@/features/settings/PackagePanel';
import { getLocale, setLocale } from '@/lib/i18n';
import type { PackageManifest } from '@/lib/api';

/**
 * The package report says for each entry point whether the launcher drives it.
 * A build output directory holds a dozen executables and most of them are not
 * features of the product, so the list must keep "connected" and "recognized"
 * apart instead of counting files.
 */

const initialLocale = getLocale();

afterEach(() => {
  setLocale(initialLocale);
});

/** Only the fields the list reads; the rest of a manifest is irrelevant here. */
function manifest(interfaces: PackageManifest['interfaces']): PackageManifest {
  return { interfaces } as unknown as PackageManifest;
}

const list = (interfaces: PackageManifest['interfaces']) =>
  renderToStaticMarkup(createElement(InterfaceList, { manifest: manifest(interfaces) }));

describe('the interface list of a package', () => {
  it('keeps the tools the launcher runs apart from the ones it merely found', () => {
    setLocale('zh-CN');
    const html = list([
      { name: 'chat', status: 'wired' },
      { name: 'speech', status: 'wired' },
      { name: 'quantize', status: 'registered' },
      { name: 'bench', status: 'registered' },
    ]);

    const wired = html.match(/<span data-status="wired">(.*?)<\/span>/)?.[1];
    const registered = html.match(/<span data-status="registered">(.*?)<\/span>/)?.[1];
    expect(wired).toBe('已接入: 对话, 语音合成');
    expect(registered).toBe('已识别，尚未接入: 量化, 性能测试');
  });

  it('omits the connected line when the package has nothing the launcher can drive', () => {
    const html = list([{ name: 'quantize', status: 'registered' }]);

    expect(html).not.toContain('data-status="wired"');
    expect(html).toContain('data-status="registered"');
  });

  it('shows every name in the UI language', () => {
    setLocale('en-US');

    expect(interfaceName('openai.chat.completions')).toBe('OpenAI-compatible chat API');
    expect(interfaceName('fit-params')).toBe('Memory-fit preview');
  });

  it('falls back to the raw name rather than showing a key', () => {
    // The backend test keeps this from happening for every name the detector
    // can emit; a manifest from a newer launcher must still render readably.
    expect(interfaceName('some-future-tool')).toBe('some-future-tool');
  });

  it('renders nothing for a manifest without interfaces', () => {
    expect(list([])).toBe('');
  });
});
