import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * Settings search, and the two new sections that only exist as grouping.
 *
 * The search box is the one thing borrowed from the reference apps' settings
 * surface, and it is easy to ship broken in a way no unit test sees: filtering a
 * list that is rendered from a constant, with a stale memo, or matching the raw
 * i18n key instead of the translated label all produce a plausible-looking column
 * that never narrows. So this asserts **counts that change**, not that a search
 * box exists.
 */
test('settings search narrows the section list and can be cleared', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  await page.getByTestId('nav-settings').click();
  await page.getByTestId('settings-body').waitFor();

  const visibleTabs = () => page.locator('[data-testid^="settings-tab-"]:visible');

  const all = await visibleTabs().count();
  expect(all, 'all sections visible before searching').toBeGreaterThan(10);

  // A label word that appears in exactly one section.
  const search = page.getByTestId('settings-search');
  await search.fill('知识库');
  await expect(visibleTabs()).toHaveCount(1);
  await expect(page.getByTestId('settings-tab-knowledge')).toBeVisible();

  // A keyword that is NOT in the translated label: "rag" only exists in the
  // sheet's `keywords` list. Matching the label alone would leave the column
  // empty here, which is exactly the kind of "search is decorative" defect this
  // catches.
  await search.fill('rag');
  await expect(page.getByTestId('settings-tab-knowledge')).toBeVisible();

  // A miss must say so rather than render an empty column that reads as a crash.
  await search.fill('zzzz-no-such-setting');
  await expect(visibleTabs()).toHaveCount(0);
  await expect(page.getByText(/没有匹配的设置项|No matching settings/)).toBeVisible();

  // Clearing restores every section.
  await search.fill('');
  await expect(visibleTabs()).toHaveCount(all);
});

test('the profile section edits identity, and the security section states the boundary', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  await page.getByTestId('nav-settings').click();
  await page.getByTestId('settings-tab-profile').click();

  // Identity lives here now, not under Chat — it applies app-wide.
  await expect(page.locator('#settings-user-name')).toBeVisible();
  await expect(page.locator('#settings-assistant-name')).toBeVisible();

  await page.getByTestId('settings-tab-security').click();
  /*
    The section must *state* the boundary, and the trust dial must be a
    **button** dial, not a switch: since the 2.1.1 consent-levels round the
    section offers the four consent levels (AGENTS §4), but the four structural
    guards stay outside that dial, and nothing here may demote AGENTS §2.37 to a
    suggestion — hence "no switch that turns the boundary off" still holds.
  */
  await expect(
    page.getByText(/哪些动作必须由你按下确认|Which actions need your confirmation/),
  ).toBeVisible();
  await expect(page.getByTestId('tool-permission-request')).toBeVisible();
  await expect(page.getByRole('switch', { name: /自动运行|automatic|bypass/i })).toHaveCount(0);
});

test('a short conversation renders without a crash after the wave-3 props land', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await page.getByTestId('nav-chat').click();

  // The new `showReplyTime` / `showModelName` / `threadWidth` props all land on
  // the transcript; a wrong default would surface as a render-time TypeError.
  await expect(page.getByTestId('app-crash')).toHaveCount(0);
  await expect(page.getByTestId('composer')).toBeVisible();
  expect(evidence.consoleErrors, evidence.consoleErrors.join('\n')).toEqual([]);
});
