import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import {
  WALLPAPER_FADE_MASK,
  wallpaperBackgroundSize,
  wallpaperPresentation,
} from '@/lib/utils';

/**
 * Tasks 5.2–5.4: one wallpaper, two explainable presentations, tokens only.
 *
 * These are cheap source-level assertions on purpose. The browser suites prove
 * the layer paints; this file proves the *rules* that keep it from drifting back
 * into two implementations, and that the home/conversation difference is a
 * decision (a policy function) rather than an accident of two code paths.
 */

const source = (relative: string) =>
  readFileSync(fileURLToPath(new URL(relative, import.meta.url)), 'utf8');

const utilsSource = source('../src/lib/utils.ts');
const appSource = source('../src/app/App.tsx');
const tokensSource = source('../src/styles/tokens.css');

/** The value of one token declaration (`--name: value;`). */
function tokenValue(token: string): string {
  const match = tokensSource.match(new RegExp(`${token}:\\s*([^;]*);`));
  return match?.[1]?.trim() ?? '';
}

describe('wallpaper helpers stay single-sourced', () => {
  it('defines the fade mask and fit mapping exactly once, in utils', () => {
    expect(utilsSource.match(/WALLPAPER_FADE_MASK/g) ?? []).toHaveLength(1);
    expect(utilsSource.match(/function wallpaperBackgroundSize/g) ?? []).toHaveLength(1);
    // App imports them; it must not declare a second copy.
    expect(appSource).not.toMatch(/WALLPAPER_FADE_MASK\s*=/);
    expect(appSource).not.toMatch(/function\s+wallpaperBackgroundSize/);
  });

  it('maps every fit keyword to a background-size value', () => {
    expect(wallpaperBackgroundSize('cover')).toBe('cover');
    expect(wallpaperBackgroundSize('contain')).toBe('contain');
    expect(wallpaperBackgroundSize('fill')).toBe('100% 100%');
    expect(wallpaperBackgroundSize('tile')).toBe('auto');
    expect(wallpaperBackgroundSize('center')).toBe('auto');
    expect(WALLPAPER_FADE_MASK).toContain('linear-gradient');
  });
});

describe('home and conversation read differently', () => {
  it('chooses a different gradient token and a different scale per state', () => {
    const home = wallpaperPresentation(false);
    const conversation = wallpaperPresentation(true);
    expect(home.gradient).not.toBe(conversation.gradient);
    expect(home.scale).not.toBe(conversation.scale);
    expect(home.gradient).toBe('var(--wallpaper-gradient-home)');
    expect(conversation.gradient).toBe('var(--wallpaper-gradient-conversation)');
    expect(home.scale).toBe('var(--wallpaper-scale-home)');
    expect(conversation.scale).toBe('var(--wallpaper-scale-conversation)');
  });

  it('names only tokens declared in tokens.css', () => {
    const names = new Set<string>();
    for (const state of [false, true]) {
      const { gradient, scale } = wallpaperPresentation(state);
      for (const value of [gradient, scale]) {
        for (const match of value.matchAll(/var\((--[a-z0-9-]+)\)/gi)) {
          if (match[1]) names.add(match[1]);
        }
      }
    }
    expect(names.size).toBeGreaterThan(0);
    for (const name of names) {
      expect(tokensSource).toContain(`${name}:`);
    }
  });

  it('carries no covering wash, and the scale stays unitless', () => {
    /*
      **The gradient tokens are `none` on purpose** (2026-12-13, user report
      「蒙版似的盖在界面上，一直不改，要的是渐变」). They used to hold a
      `linear-gradient(... surface 58% ...)` layer composited *over* the picture —
      that is a veil: it desaturates the whole image and reads as a tinted film. The
      fade now lives entirely in `--wallpaper-mask`, which fades the image's own
      alpha into the page ground, exactly like the reference
      (`study/unsloth界面设计/桌面1.png`).
    */
    expect(tokenValue('--wallpaper-gradient-home').trim()).toBe('none');
    expect(tokenValue('--wallpaper-gradient-conversation').trim()).toBe('none');
    expect(tokenValue('--wallpaper-scale-home')).toMatch(/^[\d.]+$/);
    expect(tokenValue('--wallpaper-scale-conversation')).toMatch(/^[\d.]+$/);

    // The policy itself may only point at tokens — no colours, no px.
    const policy = utilsSource.slice(utilsSource.indexOf('export function wallpaperPresentation'));
    expect(policy).not.toMatch(/#[0-9a-f]{3,8}|rgba?\(|hsla?\(|oklch\(|\b\d+px\b/i);
  });
});

describe('macOS materials are token-backed', () => {
  it('declares every material/separator token the shell references', () => {
    for (const name of [
      '--material-panel',
      '--material-well',
      '--material-edge',
      '--material-blur',
      '--separator',
    ]) {
      expect(tokensSource).toContain(`${name}:`);
    }
  });
});

describe('the settings preview obeys the same rule as the painted layer', () => {
  /*
    Reported on a deployed 2.2.1 build (2026-12-05 acceptance): "点联网搜索后背景图
    立即失效" and, separately, "加载模型并启动对话，背景图即刻失效". Both actions only
    open a conversation, and both turned out to be the same contradiction:
    `wallpaper_scope: "all"` promised every page while the shipped
    `wallpaper_conversation_visibility: 0` painted nothing on the chat page.

    Two regressions are possible and neither throws:
    - the default going back to 0 (backend assertion, test_regressions.py), and
    - the settings **preview** interpreting the pair differently from the renderer,
      which is how the previous version showed the picture appearing as the slider
      went down. The preview is a second implementation of the same decision, so it
      has to be checked here.
  */
  const fieldSource = source('../src/features/settings/WallpaperField.tsx');

  it('applies min(page, conversation) rather than a 1 - value scrim', () => {
    expect(fieldSource).toContain(
      'visibility={Math.min(visibility, conversationVisibility)}',
    );
    // The old semantic: an extra veil whose thickness is the complement of the
    // slider. It made 0 mean "fully veiled" in the preview and "fully transparent"
    // in the app — opposite outcomes from one stored number.
    expect(fieldSource).not.toMatch(/scrimOpacity=\{1\s*-\s*conversationVisibility/);
  });

  it('passes the picture to both cards (a preview with no image cannot be judged)', () => {
    const cards = fieldSource.split('<PreviewCard').slice(1);
    expect(cards).toHaveLength(2);
    for (const card of cards) {
      expect(card).toContain('image={image}');
    }
  });
});

describe('the content pane is the window, not a card laid over it', () => {
  /*
    The user rejected the rounded card twice, in these words: "并非添加有圆弧设计的
    蒙版，而是直接将原生的界面边角改成圆弧设计". The difference is structural, not a
    colour or a radius value, and it is invisible to every interaction test — the
    card and the flush pane both click and scroll identically.

    What makes it a "蒙版" (veil) is the combination of three utilities, so all three
    are asserted absent on the pane: an inset margin (lifts it off the window), a
    full border (`border` without a side = a frame on all four edges) and a drop
    shadow (visually floats it). The curved corner must be on the pane's own
    start-side edges, so the interface itself has the arc.
  */
  const shellSource = source('../src/app/AppShell.tsx');
  const pane = shellSource.slice(shellSource.indexOf('<main className='));
  const paneTag = pane.slice(0, pane.indexOf('>') + 1);

  it('keeps the pane flush with the sidebar and the window edges', () => {
    expect(paneTag).not.toMatch(/\bm-1\.5\b/);
    expect(paneTag).not.toMatch(/\bshadow-\[/);
    // `border-s` is a seam between the columns; a bare `border` is a frame.
    expect(paneTag).toMatch(/\bborder-s\b/);
    expect(paneTag).not.toMatch(/\sborder\s/);
  });

  it('puts the arc on the pane itself, on the start side', () => {
    expect(paneTag).toContain('rounded-s-[var(--radius-pane)]');
  });
});
