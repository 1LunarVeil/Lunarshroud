import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Mic, Volume2 } from 'lucide-react';
import { enginesApi, speechApi } from '@/lib/api';
import { translate, localizeBackendError } from '@/lib/i18n';
import { useConfigForm, SaveRow } from '@/features/settings/useConfigForm';
import { useSpeechVoices } from '@/features/chat/useSpeechOutput';
import { Button } from '@/components/ui/Button';
import { Field, Input, Switch } from '@/components/ui/Input';
import { SectionHeader } from '@/components/ui/Feedback';

/**
 * Voice settings (2026-11-29).
 *
 * Speech used to live at the bottom of the *Chat* tab, below startup timeouts and
 * log retention — two unrelated settings between "how long a voice reply takes" and
 * the switch that enables it. The reference apps all give voice its own section,
 * because it has two independent halves with different prerequisites:
 *
 * - **Input** needs an engine the user runs (the launcher does not bundle whisper:
 *   that means torch/CUDA and would take the 40 MB portable package to gigabytes).
 * - **Output** uses the WebView's own synthesis, so it works with nothing configured.
 *
 * Two controls exist here that only exist because a settings page without them is
 * untestable by the user: **Test microphone** records three seconds and shows the
 * transcription (or the failure), and **Preview** speaks a sample sentence. Before
 * this, a denied mic permission or a dead engine produced *nothing at all* — the
 * composer's mic button simply returned to idle, and `useSpeechInput.error` had no
 * reader.
 */
export function VoiceTab() {
  const { draft, patch, save, saving, dirty } = useConfigForm();
  const voices = useSpeechVoices();
  const engines = useQuery({
    queryKey: ['engines', 'list'],
    queryFn: enginesApi.list,
    staleTime: 30_000,
  });

  const [testState, setTestState] = useState<'idle' | 'recording' | 'working'>('idle');
  const [testResult, setTestResult] = useState<string | null>(null);
  const [testError, setTestError] = useState<string | null>(null);

  const engineId = String(draft?.speech_engine_id ?? '');
  const available = useMemo(
    () =>
      typeof navigator !== 'undefined' &&
      Boolean(navigator.mediaDevices?.getUserMedia) &&
      typeof MediaRecorder !== 'undefined',
    [],
  );

  /**
   * Three-second capture → the configured engine → the transcript on screen.
   *
   * Deliberately not `useSpeechInput`: that hook appends to the composer draft,
   * which is the wrong destination for a settings-page test. What it shares is the
   * only thing that matters — `MediaRecorder` (local) rather than
   * `SpeechRecognition` (Microsoft's cloud), so this test cannot silently make the
   * offline promise untrue.
   */
  const testMicrophone = async () => {
    setTestError(null);
    setTestResult(null);
    if (!engineId) {
      setTestError(translate('settings.speechTestNoEngine'));
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setTestError(translate('settings.speechTestMicDenied'));
      return;
    }
    setTestState('recording');
    const chunks: Blob[] = [];
    const recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (event) => {
      if (event.data.size > 0) chunks.push(event.data);
    };
    const stopped = new Promise<void>((resolve) => {
      recorder.onstop = () => resolve();
    });
    recorder.start();
    await new Promise((resolve) => setTimeout(resolve, 3000));
    recorder.stop();
    stream.getTracks().forEach((track) => track.stop());
    await stopped;
    setTestState('working');
    try {
      const blob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' });
      const buffer = await blob.arrayBuffer();
      let binary = '';
      const bytes = new Uint8Array(buffer);
      const CHUNK = 0x8000;
      for (let index = 0; index < bytes.length; index += CHUNK) {
        binary += String.fromCharCode(...bytes.subarray(index, index + CHUNK));
      }
      const result = await speechApi.transcribe({
        engine_id: engineId,
        audio: btoa(binary),
        filename: `mic-test-${Date.now()}.webm`,
        language: String(draft?.speech_language ?? ''),
      });
      const text = result.text.trim();
      setTestResult(text || translate('settings.speechTestEmpty'));
    } catch (error) {
      setTestError(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setTestState('idle');
    }
  };

  const previewSpeech = () => {
    if (typeof window === 'undefined' || !window.speechSynthesis) return;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(
      translate('settings.speechPreviewSentence'),
    );
    const chosen = String(draft?.speech_tts_voice ?? '');
    if (chosen) {
      const match = window.speechSynthesis.getVoices().find((voice) => voice.name === chosen);
      if (match) utterance.voice = match;
    }
    const rate = Number(draft?.speech_tts_rate ?? 1);
    if (Number.isFinite(rate) && rate > 0) utterance.rate = rate;
    window.speechSynthesis.speak(utterance);
  };

  if (!draft) return <SectionHeader title={translate('settings.catVoice')} />;

  return (
    <div className="flex flex-col gap-5" data-testid="voice-tab">
      <SectionHeader
        title={translate('settings.catVoice')}
        description={translate('settings.voiceSubtitle')}
      />

      <section className="flex flex-col gap-3">
        <h3 className="text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.speechInputTitle')}
        </h3>
        <Field
          label={translate('settings.speechEngine')}
          hint={translate('settings.speechEngineHelp')}
          htmlFor="settings-speech-engine"
        >
          <select
            id="settings-speech-engine"
            data-testid="speech-engine"
            value={engineId}
            onChange={(event) => patch({ speech_engine_id: event.target.value })}
            className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)]"
          >
            <option value="">{translate('settings.speechEngineNone')}</option>
            {(engines.data?.engines ?? []).map((engine) => (
              <option key={engine.id} value={engine.id}>
                {engine.label || engine.id}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label={translate('settings.speechLanguage')}
          hint={translate('settings.speechLanguageHelp')}
          htmlFor="settings-speech-language"
        >
          <Input
            id="settings-speech-language"
            value={String(draft.speech_language ?? '')}
            maxLength={20}
            placeholder="zh / en"
            onChange={(event) => patch({ speech_language: event.target.value })}
          />
        </Field>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            data-testid="speech-test-mic"
            loading={testState !== 'idle'}
            disabled={!available}
            onClick={() => void testMicrophone()}
          >
            <Mic size={13} aria-hidden="true" />
            {testState === 'recording'
              ? translate('settings.speechTestRecording')
              : testState === 'working'
                ? translate('settings.speechTestWorking')
                : translate('settings.speechTestMic')}
          </Button>
          {testResult ? (
            <span
              data-testid="speech-test-result"
              className="min-w-0 flex-1 truncate text-[length:var(--text-xs)] text-[var(--text-secondary)]"
            >
              {testResult}
            </span>
          ) : null}
          {testError ? (
            <span
              role="alert"
              data-testid="speech-test-error"
              className="text-[length:var(--text-xs)] text-[var(--danger)]"
            >
              {testError}
            </span>
          ) : null}
        </div>
      </section>

      <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-4">
        <h3 className="text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.speechOutputTitle')}
        </h3>
        <Switch
          checked={Boolean(draft.speech_tts_enabled)}
          onCheckedChange={(next) => patch({ speech_tts_enabled: next })}
          label={translate('settings.speechTtsEnabled')}
          description={translate('settings.speechTtsEnabledHelp')}
          id="settings-speech-tts"
          testId="speech-tts-enabled"
        />
        {draft.speech_tts_enabled ? (
          <>
            <Field
              label={translate('settings.speechTtsVoice')}
              hint={translate('settings.speechTtsVoiceHelp')}
              htmlFor="settings-speech-voice"
            >
              <select
                id="settings-speech-voice"
                value={String(draft.speech_tts_voice ?? '')}
                onChange={(event) => patch({ speech_tts_voice: event.target.value })}
                className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)]"
              >
                <option value="">{translate('settings.speechTtsVoiceDefault')}</option>
                {voices.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label={translate('settings.speechTtsRate')}
              hint={translate('settings.speechTtsRateHelp')}
              htmlFor="settings-speech-rate"
            >
              <Input
                id="settings-speech-rate"
                type="number"
                min={0.1}
                max={10}
                step={0.05}
                value={Number(draft.speech_tts_rate ?? 1)}
                onChange={(event) => {
                  const next = Number(event.target.value);
                  if (Number.isFinite(next) && next >= 0.1 && next <= 10) {
                    patch({ speech_tts_rate: next });
                  }
                }}
              />
            </Field>
            <Switch
              checked={Boolean(draft.speech_tts_auto)}
              onCheckedChange={(next) => patch({ speech_tts_auto: next })}
              label={translate('settings.speechTtsAuto')}
              description={translate('settings.speechTtsAutoHelp')}
              testId="speech-tts-auto"
            />
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                data-testid="speech-preview"
                onClick={previewSpeech}
              >
                <Volume2 size={13} aria-hidden="true" />
                {translate('settings.speechPreview')}
              </Button>
            </div>
          </>
        ) : null}
      </section>

      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}
