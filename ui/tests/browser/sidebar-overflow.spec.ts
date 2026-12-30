import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * The sidebar must survive a real amount of history **and** project rows.
 *
 * 2026-12-29 live acceptance #4: with many conversations the list could not be
 * scrolled at all. Root cause: `#sidebar-list-slot` was a plain block with
 * `overflow-hidden`, so ChatSidebarList's `flex-1` root grew to fit its content
 * and the inner `overflow-y-auto` region never got a bounded height (JS DOM tests
 * cannot observe that layout — only a real browser can).
 *
 * The 2026-12-29 sidebar-polish follow-up then replaced the two independent
 * scrollers (projects capped at 38% + conversations sharing the rest) with **one**
 * unified list: the page-owned list root is still `flex h-full min-h-0 flex-col`,
 * the slot still passes a bounded height down as a flex column, and the single
 * `sidebar-scroll` region is the only element that overflows.
 *
 * This spec asserts the properties that actually matter:
 * - exactly one scroll region inside the sidebar list, and it overflows;
 *   the project/conversation sections inside it are semantic groups, not scrollers;
 * - that region scrolls with a real mouse wheel and with the keyboard;
 * - the last conversation and the project rows can be reached, and the project "+"
 *   still works on the row;
 * - sticky "Projects"/"Conversations" headings stick to the top of the region
 *   while their rows are in view, without covering the fixed search box/footer;
 * - creating a chat with a project's "+" persists `project_id` and the inherited
 *   `tool_root`, nests the row under the project (auto-expanded and highlighted)
 *   and never puts it in the plain conversation section;
 * - the scrollbar thumb colour is a non-transparent token in light, dark and
 *   high-contrast palettes.
 */
test('one sidebar scroll region scrolls by wheel and keyboard and project "+" creates a rooted chat', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  const stamp = Date.now();

  // Own the state this test measures (§6.9): the dev backend is shared.
  const cleared = await page.request.post('/api/chats/clear');
  expect(cleared.ok(), await cleared.text()).toBe(true);

  const createdProjectIds: string[] = [];
  for (let index = 0; index < 15; index += 1) {
    const response = await page.request.post('/api/projects', {
      data: { name: `overflow-proj-${stamp}-${index}`, working_folder: process.cwd() },
    });
    expect(response.ok(), await response.text()).toBe(true);
    createdProjectIds.push(((await response.json()) as { id: string }).id);
  }

  let extraChatId = '';
  try {
    for (let index = 0; index < 80; index += 1) {
      const response = await page.request.post('/api/chats', {
        data: { title: `overflow-seed-${index}` },
      });
      expect(response.ok(), await response.text()).toBe(true);
    }

    await boot(page, evidence);
    const convList = page.getByTestId('conversation-list');
    const projList = page.getByTestId('project-list');
    const scroller = page.getByTestId('sidebar-scroll');
    await expect(scroller).toBeVisible({ timeout: 20_000 });
    await expect(convList).toBeVisible({ timeout: 20_000 });
    await expect(projList).toBeVisible({ timeout: 20_000 });

    // Wait until every seeded conversation painted (80 rows); a sample would race.
    await expect(convList.locator('[data-testid^="conversation-chat_"]')).toHaveCount(80, {
      timeout: 20_000,
    });
    await expect(projList.locator('[data-testid^="project-group-"]').first()).toBeVisible();

    const geometry = await page.evaluate(() => {
      const slot = document.getElementById('sidebar-list-slot')!;
      const listRoot = document.querySelector('[data-testid="chat-sidebar-list"]')!;
      const scroll = document.querySelector('[data-testid="sidebar-scroll"]') as HTMLElement;
      const conv = document.querySelector('[data-testid="conversation-list"]') as HTMLElement;
      const proj = document.querySelector('[data-testid="project-list"]') as HTMLElement;
      const settings = document.querySelector('[data-testid="nav-settings"]')!.getBoundingClientRect();
      const hit = document.elementFromPoint(
        settings.left + settings.width / 2,
        settings.top + settings.height / 2,
      );
      const search = document.querySelector('[data-testid="conversation-search"]')!;
      const searchBox = search.getBoundingClientRect();
      const stickyTop = (testId: string) => {
        const sticky = document.querySelector(`[data-testid="${testId}"]`) as HTMLElement | null;
        return sticky ? Math.round(sticky.getBoundingClientRect().top) : null;
      };
      const isScrollContainer = (node: HTMLElement) =>
        ['auto', 'scroll'].includes(getComputedStyle(node).overflowY);
      // Every descendant that currently overflows and can scroll on its own.
      const overflowing = Array.from(listRoot.querySelectorAll('*')).filter((node) => {
        const el = node as HTMLElement;
        return isScrollContainer(el) && el.scrollHeight > el.clientHeight + 1;
      });
      return {
        viewport: window.innerHeight,
        slotHeight: Math.round(slot.getBoundingClientRect().height),
        scrollClientHeight: scroll.clientHeight,
        scrollScrollHeight: scroll.scrollHeight,
        scrollScrollTop: scroll.scrollTop,
        scrollTop: Math.round(scroll.getBoundingClientRect().top),
        overflowCount: overflowing.length,
        overflowIds: overflowing.map(
          (node) => (node as HTMLElement).dataset.testid ?? (node as HTMLElement).tagName,
        ),
        projectOverflow: getComputedStyle(proj).overflowY,
        conversationOverflow: getComputedStyle(conv).overflowY,
        projectHasOwnMaxHeight: proj.style.maxHeight !== '',
        stickyProjectTop: stickyTop('projects-header'),
        stickyConversationTop: stickyTop('conversations-header'),
        settingsBottom: Math.round(settings.bottom),
        hitIsSettings: Boolean(hit && document.querySelector('[data-testid="nav-settings"]')!.contains(hit)),
        searchVisible: searchBox.top >= 0 && searchBox.bottom <= window.innerHeight,
        searchInsideScroll: scroll.contains(search),
        searchInsideConv: conv.contains(search),
        searchInsideProj: proj.contains(search),
        sectionsInsideScroll: scroll.contains(conv) && scroll.contains(proj),
        slotIsFlexColumn: getComputedStyle(slot).display === 'flex',
        slotGrew: Math.round(slot.getBoundingClientRect().height) > 200,
      };
    });
    expect(geometry.slotIsFlexColumn, '#sidebar-list-slot must be a flex column').toBe(true);
    expect(geometry.slotGrew, 'the page list must take the remaining sidebar height').toBe(true);
    expect(geometry.scrollScrollHeight).toBeGreaterThan(geometry.scrollClientHeight);
    // **One** scrollbar: no nested/project/conversation scroller can overflow.
    expect(geometry.overflowIds, 'only the unified sidebar-scroll may overflow').toEqual([
      'sidebar-scroll',
    ]);
    expect(geometry.overflowCount).toBe(1);
    expect(geometry.projectOverflow).toBe('visible');
    expect(geometry.conversationOverflow).toBe('visible');
    expect(geometry.projectHasOwnMaxHeight).toBe(false);
    expect(geometry.sectionsInsideScroll).toBe(true);
    expect(geometry.stickyProjectTop).toBe(geometry.scrollTop);
    expect(geometry.settingsBottom).toBeLessThanOrEqual(geometry.viewport + 1);
    expect(geometry.hitIsSettings, 'something covers the footer settings button').toBe(true);
    expect(geometry.searchVisible).toBe(true);
    expect(geometry.searchInsideScroll).toBe(false);
    expect(geometry.searchInsideConv).toBe(false);
    expect(geometry.searchInsideProj).toBe(false);

    // --- Real mouse-wheel scroll on the unified region ----------------------
    const scrollBox = (await scroller.boundingBox())!;
    await page.mouse.move(scrollBox.x + scrollBox.width / 2, scrollBox.y + scrollBox.height / 2);
    await page.mouse.wheel(0, 600);
    await expect
      .poll(() => scroller.evaluate((node) => node.scrollTop), { timeout: 5000 })
      .toBeGreaterThan(0);

    // --- Keyboard scroll: focusable region + arrow key moves it -------------
    await scroller.focus();
    const beforeKeys = await scroller.evaluate((node) => node.scrollTop);
    await page.keyboard.press('ArrowDown');
    await expect
      .poll(() => scroller.evaluate((node) => node.scrollTop), { timeout: 5000 })
      .toBeGreaterThan(beforeKeys);

    // While the project section is still in view its heading sticks to the top
    // of the one scroller (and the search box above is untouched).
    await scroller.evaluate((node) => {
      node.scrollTop = 220;
    });
    await expect
      .poll(() =>
        page.evaluate(() => {
          const scroll = document.querySelector('[data-testid="sidebar-scroll"]') as HTMLElement;
          const sticky = document.querySelector('[data-testid="projects-header"]') as HTMLElement | null;
          const box = scroll.getBoundingClientRect();
          return sticky
            ? Math.abs(sticky.getBoundingClientRect().top - box.top) <= 1
            : false;
        }),
      )
      .toBe(true);

    // Reach the oldest row (bottom) and click it. The conversation heading now
    // sticks at the top; the last row must be fully visible above the footer.
    await scroller.evaluate((node) => {
      node.scrollTop = node.scrollHeight;
    });
    await expect
      .poll(() =>
        page.evaluate(() => {
          const scroll = document.querySelector('[data-testid="sidebar-scroll"]') as HTMLElement;
          const sticky = document.querySelector('[data-testid="conversations-header"]') as HTMLElement | null;
          const box = scroll.getBoundingClientRect();
          return sticky
            ? Math.abs(sticky.getBoundingClientRect().top - box.top) <= 1
            : false;
        }),
      )
      .toBe(true);
    const convRows = convList.locator('[data-testid^="conversation-chat_"]');
    const lastConv = convRows.last();
    await expect(lastConv).toBeVisible();
    const lastBox = (await lastConv.boundingBox())!;
    expect(lastBox.y + lastBox.height).toBeLessThanOrEqual(scrollBox.y + scrollBox.height + 1);
    await lastConv.click();
    await expect(lastConv).toHaveAttribute('aria-current', 'true');
    // The search box and footer are still on screen after opening that chat.
    await expect(page.getByTestId('conversation-search')).toBeVisible();
    await expect(page.getByTestId('nav-settings')).toBeVisible();

    // --- Project rows are reachable in the same list and "+" still works -----
    const lastProjectId = createdProjectIds[0]!;
    const lastProjectRow = page.getByTestId(`project-row-${lastProjectId}`);
    await lastProjectRow.scrollIntoViewIfNeeded();
    await expect(lastProjectRow).toBeVisible();
    const projectRowBox = (await lastProjectRow.boundingBox())!;
    const scrollBoxNow = (await scroller.boundingBox())!;
    expect(projectRowBox.y + projectRowBox.height).toBeLessThanOrEqual(
      scrollBoxNow.y + scrollBoxNow.height + 1,
    );

    // Creating through the project "+" (revealed by hovering the row) must nest
    // the new chat and persist the root.
    const project = (await (
      await page.request.get(`/api/projects/${lastProjectId}`)
    ).json()) as { id: string; name: string; working_folder: string };
    const newChatButton = page.getByTestId(`project-row-new-chat-${lastProjectId}`);
    await lastProjectRow.hover();
    await newChatButton.click();

    const group = page.getByTestId(`project-group-${lastProjectId}`);
    const projectChats = group.locator('[data-testid^="conversation-chat_"]');
    await expect(projectChats).toHaveCount(1, { timeout: 15_000 });
    const newRow = projectChats.first();
    await expect(newRow).toHaveAttribute('aria-current', 'true');
    await expect(newRow).toHaveClass(/bg-\[var\(--selected\)\]/);
    await expect(
      convList.locator(`[data-testid="${await newRow.getAttribute('data-testid')}"]`),
    ).toHaveCount(0);

    extraChatId = (await newRow.getAttribute('data-testid'))!.replace('conversation-', '');
    const stored = (await (
      await page.request.get(`/api/chats/${extraChatId}`)
    ).json()) as { project_id: string | null; tool_root: string | null };
    expect(stored.project_id).toBe(lastProjectId);
    expect(stored.tool_root).toBe(project.working_folder);

    // The transcript header names the project + working folder.
    const banner = page.getByTestId('chat-workspace-banner');
    await expect(banner).toHaveAttribute('data-context', 'project');
    await expect(banner).toHaveAttribute('data-project-id', lastProjectId);
    await expect(banner).toContainText(project.name);
    await expect(banner).toContainText(project.working_folder);

    // --- Scrollbar visibility in every palette ----------------------------
    const scrollbarProbe = () =>
      page.evaluate(() => {
        const node = document.querySelector('[data-testid="sidebar-scroll"]') as HTMLElement;
        const style = getComputedStyle(node);
        const root = getComputedStyle(document.documentElement);
        return {
          width: style.scrollbarWidth,
          color: style.scrollbarColor,
          control: root.getPropertyValue('--border-control').trim(),
        };
      });
    const thumbIsVisible = (color: string) =>
      color.split(/\s+(?=rgb|transparent)/)[0] !== 'transparent' &&
      !color.startsWith('rgba(0, 0, 0, 0)') &&
      color.trim() !== '';

    const originalTheme = await page.evaluate(() => ({
      dark: document.documentElement.classList.contains('theme-dark'),
      contrast: document.documentElement.getAttribute('data-contrast'),
    }));
    // Pin each palette explicitly: the backend's saved theme decides the initial one.
    await page.evaluate(() => {
      document.documentElement.classList.remove('theme-dark');
      document.documentElement.removeAttribute('data-contrast');
    });
    const light = await scrollbarProbe();
    expect(light.width).toBe('thin');
    expect(thumbIsVisible(light.color), `light scrollbar color=${light.color}`).toBe(true);

    await page.evaluate(() => {
      document.documentElement.classList.add('theme-dark');
    });
    const dark = await scrollbarProbe();
    expect(thumbIsVisible(dark.color), `dark scrollbar color=${dark.color}`).toBe(true);
    expect(dark.control).not.toBe(light.control);

    await page.evaluate(() => {
      document.documentElement.setAttribute('data-contrast', 'high');
    });
    const high = await scrollbarProbe();
    expect(thumbIsVisible(high.color), `high-contrast scrollbar color=${high.color}`).toBe(true);
    expect(high.control).not.toBe(dark.control);

    await page.evaluate((theme) => {
      document.documentElement.classList.toggle('theme-dark', theme.dark);
      if (theme.contrast) document.documentElement.setAttribute('data-contrast', theme.contrast);
      else document.documentElement.removeAttribute('data-contrast');
    }, originalTheme);
  } finally {
    // Leave no seeded rows or projects for the next spec (§6.9).
    if (extraChatId) await page.request.delete(`/api/chats/${extraChatId}`);
    await page.request.post('/api/chats/clear');
    for (const id of createdProjectIds) {
      await page.request.delete(`/api/projects/${id}`);
    }
  }
});
