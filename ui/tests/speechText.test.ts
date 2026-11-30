import { describe, expect, it } from 'vitest';
import { plainTextForSpeech } from '@/features/chat/speechText';
import {
  isAudioAttachmentName,
  isImageAttachmentName,
  isSupportedAttachmentName,
} from '@/lib/ported/attachments';

/**
 * Two presentation contracts that are easy to get silently wrong.
 *
 * Read-aloud quality is not cosmetic: a synthesiser that spells out `##` and
 * `https://` makes the feature unusable, and the user's only lever is turning it
 * off. Likewise, an audio file that is classified as text would be decoded as
 * UTF-8 garbage and sent to the model as "content".
 */

describe('plainTextForSpeech', () => {
  it('drops code fences but keeps a spoken marker', () => {
    const spoken = plainTextForSpeech('Before\n```ts\nconst x = 1;\n```\nAfter');
    expect(spoken).not.toContain('```');
    expect(spoken).not.toContain('const x = 1');
    expect(spoken).toContain('（代码块）');
    expect(spoken).toContain('Before');
    expect(spoken).toContain('After');
  });

  it('keeps inline code identifiers but drops the backticks', () => {
    expect(plainTextForSpeech('Call `run()` first.')).toBe('Call run() first.');
  });

  it('keeps link labels and drops URLs', () => {
    const spoken = plainTextForSpeech('See [the docs](https://example.com/a/b) now.');
    expect(spoken).toBe('See the docs now.');
    expect(spoken).not.toContain('http');
  });

  it('drops heading and quote markers', () => {
    expect(plainTextForSpeech('## Title\n> quote')).toBe('Title\nquote');
  });

  it('drops emphasis markers in all three widths', () => {
    expect(plainTextForSpeech('**bold** and *italic* and ***both***')).toBe(
      'bold and italic and both',
    );
  });

  it('turns a table row into readable cells', () => {
    const spoken = plainTextForSpeech('| a | b |\n| --- | --- |\n| 1 | 2 |');
    expect(spoken).not.toContain('|');
    expect(spoken).toContain('a');
    expect(spoken).toContain('2');
  });

  it('leaves plain prose untouched', () => {
    const prose = '请把这份报告整理成三点。';
    expect(plainTextForSpeech(prose)).toBe(prose);
  });
});

describe('attachment classification', () => {
  it('classifies audio separately from text', () => {
    for (const name of ['note.mp3', 'voice.WAV', 'clip.webm', 'a.m4a']) {
      expect(isAudioAttachmentName(name), name).toBe(true);
      // An audio extension must NOT fall through to the text set, or the bytes
      // would be decoded as UTF-8 and sent as content.
      expect(isSupportedAttachmentName(name), name).toBe(false);
    }
    expect(isAudioAttachmentName('notes.txt')).toBe(false);
  });

  it('keeps images on their own path', () => {
    expect(isImageAttachmentName('shot.PNG')).toBe(true);
    expect(isAudioAttachmentName('shot.PNG')).toBe(false);
    expect(isSupportedAttachmentName('shot.PNG')).toBe(false);
  });
});
