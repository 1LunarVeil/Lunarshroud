import { useCallback, useRef, useState } from 'react';
import { speechApi } from '@/lib/api';
import { translate, localizeBackendError } from '@/lib/i18n';

/**
 * Record one clip and transcribe it with the user's own speech engine.
 *
 * **Why MediaRecorder and not the Web Speech API.** `SpeechRecognition` in WebView2
 * is backed by Microsoft's cloud service — it needs the network and sends the audio
 * off the machine. This product's offline contract rules that out, and a voice
 * feature that quietly breaks the promise "everything stays local" is worse than no
 * voice feature. `MediaRecorder` records locally; the bytes go to the engine the
 * user registered, which is on their own machine.
 *
 * Three states the caller must render differently, because they mean different
 * things: `idle` (nothing recorded), `recording` (mic open), `transcribing` (bytes
 * sent, waiting). Collapsing them into one boolean makes the button look dead while
 * a transfer is in flight.
 */
export interface SpeechInputState {
  state: 'idle' | 'recording' | 'transcribing';
  /** Human-readable reason the last attempt failed, cleared on the next start. */
  error: string | null;
  /** True when this browser exposes both halves of the pipeline. */
  available: boolean;
}

export function useSpeechInput({
  engineId,
  language,
  onText,
}: {
  engineId: string;
  language: string;
  /** Called with the transcript once it arrives. */
  onText: (text: string) => void;
}) {
  const [state, setState] = useState<'idle' | 'recording' | 'transcribing'>('idle');
  const [error, setError] = useState<string | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);

  /**
   * Both halves have to exist. `MediaRecorder` is absent in some WebView2 builds
   * (it depends on the media feature pack), and `getUserMedia` fails without a
   * microphone permission — checking here keeps the caller from rendering a control
   * that cannot work.
   */
  const available =
    typeof window !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    typeof MediaRecorder !== 'undefined' &&
    Boolean(engineId);

  const stop = useCallback(() => {
    const recorder = recorderRef.current;
    if (recorder && recorder.state !== 'inactive') recorder.stop();
  }, []);

  const start = useCallback(async () => {
    setError(null);
    if (!available) {
      setError(translate('chat.speechUnavailable'));
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (cause) {
      // A denied permission is the common case and deserves its own sentence: the
      // browser's own message is an opaque `NotAllowedError`.
      setError(translate('chat.speechMicDenied'));
      void cause;
      return;
    }

    const recorder = new MediaRecorder(stream);
    chunksRef.current = [];
    recorder.ondataavailable = (event) => {
      if (event.data.size > 0) chunksRef.current.push(event.data);
    };
    recorder.onstop = () => {
      // The tracks must be released or the OS keeps the microphone indicator on.
      stream.getTracks().forEach((track) => track.stop());
      const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
      chunksRef.current = [];
      void send(blob);
    };
    recorderRef.current = recorder;
    recorder.start();
    setState('recording');
  }, [available, engineId, language]);

  const send = useCallback(
    async (blob: Blob) => {
      if (blob.size === 0) {
        setState('idle');
        setError(translate('chat.speechEmpty'));
        return;
      }
      setState('transcribing');
      try {
        const buffer = await blob.arrayBuffer();
        // Converted in the browser: the launcher API is JSON everywhere, and base64
        // is the one shape that survives a JSON body without a multipart exception.
        let binary = '';
        const bytes = new Uint8Array(buffer);
        const CHUNK = 0x8000;
        for (let index = 0; index < bytes.length; index += CHUNK) {
          binary += String.fromCharCode(...bytes.subarray(index, index + CHUNK));
        }
        const result = await speechApi.transcribe({
          engine_id: engineId,
          audio: btoa(binary),
          filename: `clip-${Date.now()}.webm`,
          language,
        });
        const text = result.text.trim();
        if (text) onText(text);
        else setError(translate('chat.speechEmpty'));
      } catch (cause) {
        setError(localizeBackendError(cause instanceof Error ? cause.message : cause));
      } finally {
        setState('idle');
      }
    },
    [engineId, language, onText],
  );

  return { state, error, available, start, stop };
}
