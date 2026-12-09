import { describe, expect, it } from 'vitest';
import {
  describeRunCalls,
  turnSegments,
  type SegmentCall,
  type TurnPart,
  type TurnSegment,
} from '@/features/chat/turnSegments';

function call(id: string, name: string, args: Record<string, unknown> = {}): SegmentCall {
  return {
    call: { id, type: 'function', function: { name, arguments: JSON.stringify(args) } },
    args,
  };
}

const reasoning = (text: string): TurnPart => ({ type: 'reasoning', text });
const text = (value: string): TurnPart => ({ type: 'text', text: value });
const tool = (name: string, id = name): TurnPart => ({ type: 'tool', call: call(id, name) });

/**
 * Narrowing helper. `turnSegments` returns a union, and indexing a `Segment[]`
 * yields `Segment | undefined` under `noUncheckedIndexedAccess`; asserting the
 * kind once here keeps every test's intent readable.
 */
function at(segments: TurnSegment[], index: number): TurnSegment {
  const segment = segments[index];
  if (!segment) throw new Error(`no segment at ${index}`);
  return segment;
}

function run(segment: TurnSegment): Extract<TurnSegment, { kind: 'run' }> {
  if (segment.kind !== 'run') throw new Error(`expected a run, got ${segment.kind}`);
  return segment;
}

describe('turnSegments', () => {
  it('folds thinking and tool calls into one run, then the answer', () => {
    const parts: TurnPart[] = [
      reasoning('先想一下'),
      tool('kb_search', 'a'),
      tool('kb_search', 'b'),
      text('这是答案。'),
    ];
    const segments = turnSegments(parts);

    expect(segments).toHaveLength(2);
    expect(run(at(segments, 0)).reasoning).toBe('先想一下');
    expect(run(at(segments, 0)).calls).toHaveLength(2);
    expect(at(segments, 1)).toMatchObject({ kind: 'answer', text: '这是答案。' });
  });

  it('keeps a second run after an answer, so interleaving is preserved', () => {
    const parts: TurnPart[] = [
      reasoning('第一次'),
      tool('read_file'),
      text('第一段答案'),
      reasoning('再想'),
      tool('run_command'),
      text('第二段答案'),
    ];
    const segments = turnSegments(parts);

    expect(segments.map((s) => s.kind)).toEqual(['run', 'answer', 'run', 'answer']);
  });

  it('blank text does not split a run', () => {
    // Streaming produces whitespace-only deltas; they must not end the run, or one
    // thinking block would explode into several.
    const parts: TurnPart[] = [
      reasoning('思考'),
      text('   '),
      text('\n\n'),
      tool('kb_search'),
      text('答案'),
    ];
    const segments = turnSegments(parts);

    expect(segments).toHaveLength(2);
    expect(run(at(segments, 0)).calls).toHaveLength(1);
  });

  it('a turn that is only tool calls yields a single run with no answer', () => {
    const segments = turnSegments([tool('kb_search', 'a'), tool('kb_search', 'b')]);
    expect(segments).toHaveLength(1);
    expect(run(at(segments, 0)).calls).toHaveLength(2);
  });

  it('a turn that is only thinking is one run', () => {
    const segments = turnSegments([reasoning('想了很久'), reasoning('继续想')]);
    expect(segments).toHaveLength(1);
    expect(run(at(segments, 0)).reasoning).toBe('想了很久\n\n继续想');
  });

  it('joins consecutive text parts into one answer block', () => {
    const segments = turnSegments([text('前半'), text('后半')]);
    expect(segments).toHaveLength(1);
    expect(at(segments, 0)).toMatchObject({ kind: 'answer', text: '前半后半' });
  });

  it('drops whitespace-only answers entirely', () => {
    expect(turnSegments([text('   '), text('\n')])).toEqual([]);
  });

  it('keys are stable and index-based', () => {
    const segments = turnSegments([tool('a'), text('答案')]);
    expect(at(segments, 0).key).toBe('run-0');
    expect(at(segments, 1).key).toBe('text-1');
  });

  it('honours startIndex in keys', () => {
    expect(at(turnSegments([tool('a')], 7), 0).key).toBe('run-7');
  });
});

describe('describeRunCalls', () => {
  it('counts repeats and lists distinct names', () => {
    const calls = [
      call('1', 'kb_search'),
      call('2', 'kb_search'),
      call('3', 'kb_search'),
      call('4', 'memory_read_notes'),
    ];
    expect(describeRunCalls(calls)).toBe('kb_search × 3 · memory_read_notes');
  });

  it('collapses the tail past the limit', () => {
    const calls = [call('1', 'a'), call('2', 'b'), call('3', 'c'), call('4', 'd')];
    expect(describeRunCalls(calls, 2)).toBe('a · b · +2');
  });

  it('is empty for no calls', () => {
    expect(describeRunCalls([])).toBe('');
  });
});
