import { expect, test } from '@playwright/test';
import { boot, collectEvidence, goTo } from './helpers';

/**
 * Voice, both directions.
 *
 * The point of these assertions is that the controls are **absent when the feature
 * is off** and present when it is configured. A microphone that always answers
 * "voice is unavailable" and a speaker that silently does nothing are both worse
 * than no control: the user reads them as a broken app rather than as an unset
 * option.
 */
test('the microphone stays hidden until a speech engine is configured', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await goTo(page, 'chat');

  // A fresh dev backend has `speech_engine_id: ""`, which is the shipped default.
  const config = await page.evaluate(async () => {
    const response = await fetch('/api/system/config');
    return (await response.json()) as { speech_engine_id: string; speech_tts_enabled: boolean };
  });
  expect(config.speech_engine_id).toBe('');

  await expect(page.getByTestId('composer-mic')).toHaveCount(0);
});

test('the speech settings render and a disabled engine picker is the default', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  /*
    Voice has its own settings section now (2026-11-29). It used to sit at the
    bottom of the Chat tab, between startup timeouts and log retention, with two
    unrelated settings above it — so "where do I configure the microphone" had no
    answer that a user would find.
  */
  await page.getByTestId('nav-settings').click();
  await page.getByTestId('settings-tab-voice').click();

  // The engine picker is a `select`, so its empty option is the "disabled" state.
  const picker = page.locator('#settings-speech-engine');
  await expect(picker).toBeVisible();
  await expect(picker).toHaveValue('');

  // TTS is off by default, so its voice/rate controls must not be rendered: a
  // control that only edits a value nothing reads is a lie about capability.
  await expect(page.locator('#settings-speech-voice')).toHaveCount(0);

  await page.getByTestId('speech-tts-enabled').click();
  await expect(page.locator('#settings-speech-rate')).toBeVisible();
  // The two controls that make the feature testable without a chat turn.
  await expect(page.getByTestId('speech-test-mic')).toBeVisible();
  await expect(page.getByTestId('speech-preview')).toBeVisible();
});

test('the transcribe route refuses with an actionable message when no engine is set', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  const result = await page.evaluate(async () => {
    const response = await fetch('/api/speech/transcribe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ engine_id: '', audio: 'AAAA' }),
    });
    return { status: response.status, body: await response.json() };
  });

  // 400, not 500: "you have not picked an engine" is a user action, and the detail
  // has to say which setting to change.
  expect(result.status).toBe(400);
  expect(String(result.body.detail)).toMatch(/speech engine is selected/i);
});

test('a non-base64 body is a 400, not a decode surprise', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  const result = await page.evaluate(async () => {
    const response = await fetch('/api/speech/transcribe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ engine_id: 'eng_missing', audio: '!!!not base64!!!' }),
    });
    return { status: response.status };
  });
  // Either 404 (no such engine) or 400 (bad base64) is acceptable depending on
  // ordering; a 500 is not.
  expect([400, 404]).toContain(result.status);
});
