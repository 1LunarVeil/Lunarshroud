import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * The 2.2 surfaces that only exist as a *rendered* behaviour: scheduled tasks and
 * project grouping.
 *
 * Both are things a source assertion cannot vouch for. A task list that renders an
 * empty state because the response envelope was wrong, and a "grouped" sidebar that
 * still renders one flat list, both look correct in the source and in the type.
 *
 * The state check watches **the app's own request** (`page.waitForResponse`) rather
 * than making a side request from the test: that proves the page really called the
 * route and really understood the answer, which is the whole point.
 */

async function openSettings(page: import('@playwright/test').Page) {
  await page.getByTestId('nav-settings').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet).toBeVisible({ timeout: 10_000 });
  return sheet;
}

test('the scheduled-tasks tab creates a task and shows its schedule', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  const sheet = await openSettings(page);

  await sheet.getByRole('button', { name: /定时任务|Scheduled tasks/ }).click();

  // The editor only exists after the button is pressed — no stub panel.
  await sheet.getByRole('button', { name: /新建任务|New task/ }).click();

  const name = `e2e-${Date.now()}`;
  await sheet.getByLabel(/任务名|Task name/).fill(name);
  await sheet.getByLabel(/提示词|Prompt/).fill('Summarise the day in one line.');
  // "Daily" is the default shape; the time field must be present and accepted.
  await sheet.getByLabel(/^时间$|^Time$/).fill('09:30');

  const created = page.waitForResponse(
    (response) => response.url().includes('/api/scheduled-tasks') && response.request().method() === 'POST',
  );
  await sheet.getByRole('button', { name: /保存|Save/ }).click();

  const response = await created;
  expect(response.status(), 'the create call failed').toBe(200);
  const stored = await response.json();

  // The server's own label is what the row shows; `schedule_label` is the backend's
  // answer, so a wrong unit or a refused schedule surfaces here.
  expect(stored.schedule).toEqual({ kind: 'daily', at: '09:30' });
  expect(typeof stored.next_run_at).toBe('number');
  expect(stored.schedule_label).toContain('09:30');

  await expect(sheet.getByText(name, { exact: false })).toBeVisible({ timeout: 10_000 });

  // Clean up through the UI's own delete button so the suite is idempotent against a
  // shared backend, and so the delete path is exercised too.
  page.once('dialog', (dialog) => void dialog.accept());
  const row = sheet.locator('li', { hasText: name }).first();
  await row.getByRole('button', { name: /删除|Delete/ }).click();
  await expect(sheet.getByText(name, { exact: false })).toHaveCount(0, { timeout: 10_000 });
});

test('choosing an accent preset repaints real elements, not just an attribute', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  /*
    The hexes asserted below are the **light** theme's accent values. Every spec
    shares one backend, and `core-paths` cycles the theme (… → dark) without
    restoring it, so pin the theme before booting — otherwise this test reads the
    dark token block and fails for a reason that has nothing to do with accents.
  */
  // Seed non-blue so clicking `accent-blue` below is a real diff (clean drafts
  // keep Save disabled by design).
  await page.request.put('/api/system/config', { data: { theme: 'light', accent_preset: 'teal' } });
  await boot(page, evidence);
  const sheet = await openSettings(page);
  await sheet.getByRole('button', { name: /外观|Appearance/ }).click();

  // Read the computed colour of an element that really uses the accent, before and
  // after. Asserting `data-accent` alone would pass even if no CSS block matched.
  const accentColor = () =>
    page.evaluate(() => {
      const node = document.querySelector('[data-testid="nav-chat"]');
      if (!node) return '';
      return getComputedStyle(node).getPropertyValue('--accent').trim();
    });

  const before = await accentColor();
  expect(before).not.toBe('');

  // Reset to a known value first. The shared dev backend keeps state across runs, so
  // a previous failed attempt could have left another preset applied; without this
  // the "changed" assertion can start from the value it is about to set.
  const blue = sheet.getByTestId('accent-blue');
  await blue.click();
  await sheet.getByRole('button', { name: /保存|Save/ }).click();
  await expect.poll(accentColor, { timeout: 10_000 }).toBe('#2c5fd6');
  const baseline = await accentColor();

  const swatch = sheet.getByTestId('accent-teal');
  await expect(swatch).toBeVisible({ timeout: 5000 });
  await swatch.click();
  await sheet.getByRole('button', { name: /保存|Save/ }).click();
  // Wait for the config to land; the effect reads from the config query.
  await expect
    .poll(accentColor, { timeout: 10_000 })
    .not.toBe(baseline);

  // Restore, so the shared dev backend is left as it was.
  const reset = sheet.getByTestId('accent-blue');
  await reset.click();
  await sheet.getByRole('button', { name: /保存|Save/ }).click();
  await expect.poll(accentColor, { timeout: 10_000 }).toBe(baseline);
});

test('the three font roles change the faces they actually render', async ({ page }) => {
  const evidence = collectEvidence(page);
  // Seed non-baseline fonts before boot so the baseline selects below change
  // the draft and enable Save (a clean draft disables Save by design).
  await page.request.put('/api/system/config', { data: { font_ui: 'mono', font_code: 'mono' } });
  await boot(page, evidence);
  const sheet = await openSettings(page);
  await sheet.getByRole('button', { name: /外观|Appearance/ }).click();

  /*
    **Computed families, not attributes.** `data-font-ui="mono"` with no matching CSS
    rule renders in the old face while every attribute assertion stays green — that
    is exactly how `--z-dropdown` shipped. Three roles also matter: the UI face and
    the code face are separate settings now, so a change to one must not move the
    other.
  */
  /*
    Read the **resolved role tokens** on the root, not a `pre`/`code` element: the
    chat page has no code block, so a `querySelector('pre, code') ?? body` fallback
    measured the body face and reported "the code font did not change" no matter what
    was selected. The token is what every code element inherits, so it is the honest
    subject of this assertion.
  */
  const fonts = () =>
    page.evaluate(() => {
      const root = getComputedStyle(document.documentElement);
      return {
        ui: root.getPropertyValue('--font-ui').trim().toLowerCase(),
        chat: root.getPropertyValue('--font-chat').trim().toLowerCase(),
        code: root.getPropertyValue('--font-code').trim().toLowerCase(),
        body: getComputedStyle(document.body).fontFamily.toLowerCase(),
      };
    });

  // Known state first: the shared dev backend keeps config across runs.
  await sheet.getByTestId('font-ui-family').selectOption('inter');
  await sheet.getByTestId('font-code-family').selectOption('jetbrains');
  await sheet.getByRole('button', { name: /保存|Save/ }).click();
  // The UI role resolves through `--font-sans` → Inter; the code role through
  // `--font-mono` → JetBrains Mono. Assert the *rendered* body face for the UI role
  // (that is what a user sees) and the token for the code role.
  await expect
    .poll(async () => (await fonts()).body, { timeout: 10_000 })
    .toContain('inter');
  const baseline = await fonts();

  // Switching the **code** role must move the code face only.
  await sheet.getByTestId('font-code-family').selectOption('mono');
  await sheet.getByRole('button', { name: /保存|Save/ }).click();
  await expect
    .poll(async () => (await fonts()).code, { timeout: 10_000 })
    .toContain('mono');
  const afterCode = await fonts();
  expect(afterCode.ui, 'changing the code font moved the UI font').toBe(baseline.ui);
  expect(afterCode.body, 'changing the code font moved the body face').toBe(baseline.body);

  // Restore.
  await sheet.getByTestId('font-code-family').selectOption('jetbrains');
  await sheet.getByRole('button', { name: /保存|Save/ }).click();
  await expect.poll(async () => (await fonts()).code, { timeout: 10_000 }).toBe(
    baseline.code,
  );
});

test('the wallpaper is clipped by the content pane, not painted behind the window', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  /*
    This drives the **layer**, not the settings file.

    An earlier version wrote `chat_background_image` through the config API and left
    it cleared afterwards — which still changed global state for every later spec:
    `core-paths` compares the body colour in both themes, and a wallpaper makes that
    ground transparent, so the two themes resolved to the same value and an unrelated
    test failed. Injecting the same custom properties the effect writes proves the CSS
    contract without touching shared state.

    **What changed (2026-12-13, user report).** The picture used to be a fixed
    `body::before` filling the viewport with the content pane tinting over it, so the
    pane's rounded corner had nothing to clip: outside the arc the wallpaper still
    showed. The user called that 「蒙版上搞个弧度来骗我」, and the reference
    (`study/unsloth界面设计/桌面1.png`) has page ground outside the arc instead. The
    picture is now a layer *inside* `<main>`, which already clips to its radius.
  */
  const onePixel =
    'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';

  await page.evaluate((image) => {
    const style = document.body.style;
    style.setProperty('--wallpaper-image', `url("${image}")`);
    style.setProperty('--wallpaper-opacity', '0.5');
    style.setProperty('--wallpaper-blur', '0px');
    style.setProperty('--wallpaper-fit', 'cover');
    style.setProperty('--wallpaper-position', 'center');
    style.setProperty('--wallpaper-repeat', 'no-repeat');
    style.setProperty(
      '--wallpaper-mask',
      'linear-gradient(to bottom, transparent 0%, black 12%, black 58%, transparent 100%)',
    );
  }, onePixel);

  const layer = await page.evaluate(() => {
    const node = document.querySelector('.page-wallpaper') as HTMLElement | null;
    const main = node?.closest('main') as HTMLElement | null;
    if (!node || !main) return null;
    const style = getComputedStyle(node);
    const mainStyle = getComputedStyle(main);
    return {
      position: style.position,
      pointerEvents: style.pointerEvents,
      image: style.backgroundImage,
      size: style.backgroundSize,
      mask: style.maskImage || style.webkitMaskImage || 'none',
      overlay: style.opacity,
      // The clip is the point: the pane hides its overflow and has a radius, so the
      // picture cannot reach past the arc.
      mainOverflow: mainStyle.overflow,
      mainRadius: mainStyle.borderStartStartRadius,
      // The pane must be *inside* the main element, never a fixed window layer.
      insideMain: main.contains(node),
      bodyBefore: getComputedStyle(document.body, '::before').backgroundImage,
    };
  });

  expect(layer, 'the wallpaper layer or its pane is missing').not.toBeNull();
  expect(layer!.insideMain).toBe(true);
  expect(layer!.position).toBe('absolute');
  expect(layer!.pointerEvents).toBe('none');
  expect(layer!.image).toContain('data:image/png');
  expect(layer!.bodyBefore).toBe('none');
  // Clipped by the pane: hidden overflow plus a non-zero radius.
  expect(layer!.mainOverflow).toBe('hidden');
  expect(Number.parseFloat(layer!.mainRadius)).toBeGreaterThan(0);
  expect(layer!.size).toContain('cover');
  // Fade is the image's own alpha, not a second covering layer.
  expect(layer!.mask).toContain('linear-gradient');

  // The opacity transition is 180 ms; sample until it settles. Reading once measures
  // a mixed value (observed 0.131 for a target of 0.5) — the same mid-animation race
  // that made the a11y gate report a varying violation count.
  const settled = () =>
    page.evaluate(
      () =>
        Number.parseFloat(
          getComputedStyle(document.querySelector('.page-wallpaper') as HTMLElement).opacity,
        ) || 0,
    );
  await expect.poll(() => settled(), { timeout: 5000 }).toBeCloseTo(0.5, 2);
  // Clearing the properties must take the layer away rather than leave it half-on.
  await page.evaluate(() => {
    const style = document.body.style;
    for (const name of [
      '--wallpaper-image',
      '--wallpaper-opacity',
      '--wallpaper-blur',
      '--wallpaper-fit',
      '--wallpaper-position',
      '--wallpaper-repeat',
      '--wallpaper-mask',
      '--wallpaper-background',
      '--wallpaper-gradient',
      '--wallpaper-scale',
    ]) {
      style.removeProperty(name);
    }
  });
  // Clearing the properties starts a 180 ms fade-out; poll until it settles rather
  // than sampling once (the same mid-transition race as the fade-in above).
  await expect
    .poll(
      () =>
        page.evaluate(
          () =>
            Number.parseFloat(
              getComputedStyle(document.querySelector('.page-wallpaper') as HTMLElement)
                .opacity,
            ) || 0,
        ),
      { timeout: 5000 },
    )
    .toBeCloseTo(0, 2);
  const after = await page.evaluate(() => ({
    image: getComputedStyle(document.querySelector('.page-wallpaper') as HTMLElement)
      .backgroundImage,
    bodyBackground: getComputedStyle(document.body).backgroundColor,
  }));
  // With the variables gone the layer paints nothing, and the page ground is opaque
  // again — the picture is no longer a window-wide layer that needs a transparent
  // body to be visible.
  expect(['none', '']).toContain(after.image.trim());
  expect(after.bodyBackground).not.toBe('rgba(0, 0, 0, 0)');
});

test('a project groups the conversations assigned to it', async ({ page }) => {
  const evidence = collectEvidence(page);
  /*
    Free the conversation slots this test needs. The dev backend is shared and the
    store caps at 500; earlier runs had filled it, so creating the conversation this
    test groups answered 400 and the failure looked like a UI problem.
  */
  const cleared = await page.request.post('/api/chats/clear');
  expect(cleared.ok(), await cleared.text()).toBe(true);
  await boot(page, evidence);

  // Start from a conversation so there is something to group.
  await page.getByTestId('nav-chat').click();

  // Count first: the shared dev backend keeps conversations from earlier runs, so
  // "a row is visible" is true before this test does anything. That false green is
  // exactly how the missing list invalidation survived the first version of this
  // test — a `first()` locator matched an old row 54 ms after the click.
  const rows = () => page.locator('[data-testid^="conversation-chat_"]');
  const before = await rows().count();

  /*
    **Click the list's own "+" by test id, not by accessible name.**

    This used to be `getByRole('button', { name: /新建对话|New chat/i }).last()`,
    which matched **four** buttons in the empty state — measured 2026-11-30:

        [0] text="New chat" testid=nav-chat        y=56    (sidebar destination)
        [1] text=""         testid=nav-menu-chat   y=59    (its row menu)
        [2] text=""         testid=null            y=380   (the list's "+")  ← wanted
        [3] text="New chat" testid=null            y=623   (the empty-state CTA)

    `.last()` therefore picked the **empty-state** button, whose position depends on
    how much vertical space the (now empty) conversation list takes. Locally it
    created a row anyway; on CI the click landed before the shell finished laying
    out and the row never appeared — `24 × locator resolved to 0 elements`.

    `conversation-new` is the stable handle: one element, the control the comment
    above always meant.
  */
  await page.getByTestId('conversation-new').click();
  await expect(rows()).toHaveCount(before + 1, { timeout: 15_000 });

  // The newest row is the one at the top of the list.
  const row = rows().first();

  /*
    **Create a project through the Projects section, and prove the conversation menu
    no longer offers it.**

    The previous version of this test clicked "新建项目" *inside the conversation `⋯`
    menu* — and after that entry was removed the test still passed locally because it
    had not been re-run. Two entry points for one action is exactly the "项目区没有
    完全独立规划出" report: the Project section read as a display, while the real
    control hid three levels down next to "purge older than 30 days".

    So this asserts both directions: the menu must **not** offer it, and the section
    header must.
  */
  const projectName = `group-${Date.now()}`;
  await page.getByTestId('conversation-menu').click();
  await expect(page.getByRole('menu')).toBeVisible({ timeout: 5000 });
  await expect(
    page.getByRole('menuitem', { name: /新建项目|创建项目|New project|Create project/ }),
  ).toHaveCount(0);
  await page.keyboard.press('Escape');

  await page.getByTestId('project-create-open').click();
  const dialog = page.getByTestId('project-create-dialog');
  await expect(dialog).toBeVisible({ timeout: 5000 });
  await dialog.getByRole('textbox', { name: /项目名称|Project name/ }).fill(projectName);
  /*
    The working folder is **required** now: a project without one is a plain
    grouping that grants nothing, and creating one by accident was the default.
    Type a real absolute directory (the backend validates existence and type).
  */
  const folder = process.cwd();
  await dialog.locator('#project-folder').fill(folder);
  await page.getByTestId('project-create-submit').click();
  await expect(dialog).toBeHidden({ timeout: 10_000 });

  /*
    Assign the conversation to it: the row's project control opens a select, which
    only exists while that row is being edited. Assigning an *existing* conversation
    stays in the conversation row on purpose — that is where the conversation is, and
    the project itself is created, renamed and deleted in the Projects section.
  */
  const rowItem = page.locator('li', { has: row }).first();
  await rowItem.getByRole('button', { name: /归属项目|Project/ }).click();
  const select = rowItem.getByRole('combobox');
  await select.selectOption({ label: projectName });

  /*
    The row must end up **inside that project's group** in the Projects tree.
    The 2026-12-29 report ("项目中的会话出现在了对话栏") came from the old split:
    project chats rendered in the flat Conversations list under a second heading,
    so they never looked like they belonged to the project. Assert both
    directions: visible under the project, absent from the plain list.
  */
  const projectsResponse = await page.request.get('/api/projects');
  expect(projectsResponse.ok(), await projectsResponse.text()).toBe(true);
  const projectRows = ((await projectsResponse.json()) as {
    projects: Array<{ id: string; name: string }>;
  }).projects;
  const createdProject = projectRows.find((item) => item.name === projectName);
  expect(createdProject, 'the project just created is missing from /api/projects').toBeTruthy();

  const group = page.getByTestId(`project-group-${createdProject!.id}`);
  await expect(group).toBeVisible({ timeout: 10_000 });
  await expect(group.locator('[data-testid^="conversation-chat_"]')).toHaveCount(1);
  // The Conversations heading/list must not contain the project chat.
  const plainList = page.getByTestId('conversation-list');
  await expect(plainList.locator('[data-testid^="conversation-chat_"]')).toHaveCount(0);
  const projectRow = page.getByTestId(`project-row-${createdProject!.id}`);
  await expect(projectRow).toContainText(projectName);
  // Working folder is printed on the project row (not only in a title attribute).
  await expect(page.getByTestId(`project-folder-label-${createdProject!.id}`)).toContainText(folder);
  // Toggling folds the project and hides its chat; toggling again restores it.
  await page.getByTestId(`project-toggle-${createdProject!.id}`).click();
  await expect(group.locator('[data-testid^="conversation-chat_"]')).toHaveCount(0);
  await page.getByTestId(`project-toggle-${createdProject!.id}`).click();
  await expect(group.locator('[data-testid^="conversation-chat_"]')).toHaveCount(1);
});

test('the conversation visibility is the picture alpha, not an opaque veil', async ({
  page,
}) => {
  /*
    The report this pins, verbatim: *"不透明浮层仍然存在，且无论是对话时还是启动前
    都无法消除，仅有在参数选择的时候会漏出原貌"*.

    Root cause: the transcript painted its **own** copy of the wallpaper plus a
    `--canvas` scrim at `1 - wallpaper_conversation_visibility`. At the shipped
    default (`0`) that scrim was fully opaque, so the picture was painted and then
    covered — and the "参数选择" observation was simply the parameter dialog
    unmounting the transcript.

    The contract now: one picture, painted inside the content pane, and in a
    conversation its alpha equals `wallpaper_conversation_visibility` rather than
    being reduced by a second layer. (The layer used to be `body::before`, a
    window-wide fixed element; it is `.page-wallpaper` inside `<main>` so the pane's
    rounded corner actually clips it.) This test drives the **real** config endpoint
    so the actual effect runs, and reads the computed style of the layer that paints.

    Shared-state discipline (§6.9): the dev backend is one process for every spec, so
    the wallpaper keys are restored afterwards even when an assertion throws.
  */
  const onePixel =
    'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';

  const original = await page.request.get('/api/system/config');
  expect(original.ok(), await original.text()).toBe(true);
  const saved = (await original.json()) as Record<string, unknown>;
  // Declared outside `try` so `finally` can delete it when an assertion throws.
  let probeId = '';

  const alpha = () =>
    page.evaluate(() => {
      const node = document.querySelector('.page-wallpaper') as HTMLElement | null;
      if (!node) return { opacity: -1, image: 'missing' };
      const style = getComputedStyle(node);
      return {
        opacity: Number.parseFloat(style.opacity) || 0,
        image: style.backgroundImage,
      };
    });

  try {
    const patched = await page.request.put('/api/system/config', {
      data: {
        chat_background_image: onePixel,
        wallpaper_visibility: 80,
        // The whole point: the conversation alpha is a *low* number while the
        // home-screen alpha stays 80.
        wallpaper_conversation_visibility: 25,
        wallpaper_scope: 'all',
        wallpaper_fade: false,
        chat_background_blur: 0,
      },
    });
    expect(patched.ok(), await patched.text()).toBe(true);

    const evidence = collectEvidence(page);
    await boot(page, evidence);
    await page.getByTestId('nav-chat').click();

    // --- New chat (no conversation open) --------------------------------
    await expect.poll(() => alpha(), { timeout: 10_000 }).toMatchObject({
      image: expect.stringContaining('data:image/png'),
    });
    await expect
      .poll(async () => (await alpha()).opacity, { timeout: 5000 })
      .toBeCloseTo(0.8, 2);

    /*
      **The home screen keeps the picture visible behind the transcript chrome.**
      A veil inside the transcript would make the composite opaque even though the
      layer's own opacity is right; measuring the stacked layers is what
      distinguishes "same picture, lower alpha" from "picture covered by a film".
    */
    const veils = await page.evaluate(() => {
      const out: Array<{ bg: string; opacity: number }> = [];
      for (const node of Array.from(
        document.querySelectorAll('[data-testid="chat-surface"], [data-testid="chat-thread"]'),
      )) {
        const style = getComputedStyle(node);
        out.push({
          bg: style.backgroundColor,
          opacity: Number.parseFloat(style.opacity) || 1,
        });
      }
      return out;
    });
    for (const node of veils) {
      // `--chat-well` is transparent while a wallpaper is on; an opaque canvas here
      // is the "对话框被糊了一层" defect at the page level.
      expect(node.bg).not.toBe('rgb(0, 0, 0)');
      expect(node.opacity).toBeCloseTo(1, 2);
    }

    // --- Inside a conversation ------------------------------------------
    /*
      Open a conversation **through a real conversation**, created through the API and
      then rendered by a fresh boot.

      Two earlier versions were wrong in opposite ways:

      - `page.goto('/?chat=…')`: there is no query-string router, so it landed on the
        new-chat home and the assertion below read the home alpha (0.8) while claiming
        to test the conversation (0.25).
      - Clicking "new chat" and waiting for the row count to grow: that depends on the
        conversation list having rendered *and* on how many rows an earlier spec left
        behind. It passed locally and failed intermittently in a full-suite run — the
        violation count varied between runs, which is the signal for a race rather
        than a fixed defect (AGENTS §2.35).

      Creating the row through the API and booting the page once makes the test
      measure the wallpaper, not the list's refresh timing. The conversation is
      deleted in `finally` so it leaves no trace for the specs that follow (§6.9).
    */
    const created = await page.request.post('/api/chats', {
      data: { title: 'wallpaper visibility probe' },
    });
    expect(created.ok(), await created.text()).toBe(true);
    const probe = (await created.json()) as { id?: string };
    probeId = probe.id ?? '';
    expect(probeId, 'the chat route did not return an id').not.toBe('');

    await boot(page, evidence);
    const row = page.locator(`[data-testid="conversation-${probeId}"]`);
    await expect(row, 'the probe conversation never rendered').toHaveCount(1, {
      timeout: 15_000,
    });
    await row.click();

    /*
      The transcript must not mount a second copy of the picture. `chat-background`
      was that copy; its absence is asserted directly so a future "restore the layer"
      change fails here rather than silently double-painting.
    */
    await expect(page.locator('[data-testid="chat-background"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="chat-background-scrim"]')).toHaveCount(0);

    await expect
      .poll(async () => (await alpha()).opacity, { timeout: 10_000 })
      .toBeCloseTo(0.25, 2);
  } finally {
    const restored = await page.request.put('/api/system/config', {
      data: {
        chat_background_image: saved.chat_background_image ?? '',
        wallpaper_visibility: saved.wallpaper_visibility ?? 70,
        wallpaper_conversation_visibility: saved.wallpaper_conversation_visibility ?? 70,
        wallpaper_scope: saved.wallpaper_scope ?? 'all',
        wallpaper_fade: saved.wallpaper_fade ?? true,
        chat_background_blur: saved.chat_background_blur ?? 0,
      },
    });
    expect(restored.ok(), await restored.text()).toBe(true);
    // Remove only this spec's probe conversation; never `/chats/clear`, which
    // would delete rows other specs count on (AGENTS §6.9).
    if (probeId) await page.request.delete(`/api/chats/${probeId}`);
  }
});
