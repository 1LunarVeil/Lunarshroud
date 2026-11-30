import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Read a reply aloud with the WebView's own speech synthesis.
 *
 * **System TTS, not a downloaded model.** `speechSynthesis` uses the voices Windows
 * already has installed, so this adds no dependency, no model file and no network.
 * It is the mirror of the recording side: `SpeechRecognition` would need Microsoft's
 * cloud, but plain synthesis is local and has been since IE.
 *
 * Two behaviours worth stating because the API is easy to misuse:
 *
 * - **Voices load asynchronously.** `getVoices()` is empty on the first tick in
 *   Chromium-based webviews; a caller that reads it once at mount finds nothing and
 *   concludes there are no voices. The `voiceschanged` listener is not optional.
 * - **`cancel()` is global.** Speaking a second reply must stop the first, or the two
 *   play over each other — there is one synthesis queue per document, not per
 *   element.
 */
/**
 * The voice names the webview reports, for a picker.
 *
 * Separate from `useSpeechOutput` so the settings page can list voices without
 * creating an utterance queue or subscribing to speaking state. Chromium populates
 * `getVoices()` asynchronously: reading it once at mount returns an empty list and
 * makes the page look like the system has no voices installed.
 */
export function useSpeechVoices(): string[] {
  const [voices, setVoices] = useState<string[]>([]);
  useEffect(() => {
    if (typeof window === 'undefined' || !window.speechSynthesis) return;
    const read = () => {
      setVoices(window.speechSynthesis.getVoices().map((entry) => entry.name));
    };
    read();
    window.speechSynthesis.addEventListener('voiceschanged', read);
    return () => {
      window.speechSynthesis.removeEventListener('voiceschanged', read);
    };
  }, []);
  return voices;
}

export interface SpeechOutputState {
  speaking: boolean;
  /** Voice names the system reports, for the settings picker. */
  voices: string[];
  available: boolean;
  /** The setting is on **and** the webview can synthesise: both are required. */
  enabled: boolean;
}

export function useSpeechOutput({
  enabled,
  voice,
  rate,
}: {
  enabled: boolean;
  voice: string;
  rate: number;
}): SpeechOutputState & { speak: (text: string) => void; stop: () => void } {
  const [speaking, setSpeaking] = useState(false);
  const [voices, setVoices] = useState<string[]>([]);
  const utteranceRef = useRef<SpeechSynthesisUtterance | null>(null);

  const available =
    typeof window !== 'undefined' && typeof window.speechSynthesis !== 'undefined';

  useEffect(() => {
    if (!available) return;
    const read = () => {
      const list = window.speechSynthesis.getVoices();
      setVoices(list.map((entry) => entry.name));
    };
    read();
    // Chromium populates the list later; without this the picker stays empty.
    window.speechSynthesis.addEventListener('voiceschanged', read);
    return () => {
      window.speechSynthesis.removeEventListener('voiceschanged', read);
    };
  }, [available]);

  // Leaving the page or disabling the setting must not leave a voice talking.
  useEffect(() => {
    if (!available) return;
    return () => {
      window.speechSynthesis.cancel();
    };
  }, [available]);

  const stop = useCallback(() => {
    if (!available) return;
    window.speechSynthesis.cancel();
    setSpeaking(false);
  }, [available]);

  const speak = useCallback(
    (text: string) => {
      if (!available || !enabled) return;
      const body = text.trim();
      if (!body) return;
      // One voice at a time: the synthesis queue is per document.
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(body);
      if (voice) {
        const match = window.speechSynthesis
          .getVoices()
          .find((entry) => entry.name === voice);
        if (match) utterance.voice = match;
      }
      if (Number.isFinite(rate) && rate > 0) utterance.rate = rate;
      utterance.onend = () => setSpeaking(false);
      utterance.onerror = () => setSpeaking(false);
      utteranceRef.current = utterance;
      setSpeaking(true);
      window.speechSynthesis.speak(utterance);
    },
    [available, enabled, rate, voice],
  );

  return { speaking, voices, available, enabled, speak, stop };
}
