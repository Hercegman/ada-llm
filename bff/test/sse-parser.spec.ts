// The browser's SSE parser is a plain ES module, so it can be tested here.
import { createSseParser } from '../public/sse.js';

function parse(chunks: string[]): [string, string][] {
  const events: [string, string][] = [];
  const parser = createSseParser((event: string, data: string) =>
    events.push([event, data]),
  );
  chunks.forEach((chunk) => parser.push(chunk));
  return events;
}

describe('browser SSE parser', () => {
  it('parses named events in order', () => {
    expect(
      parse(['event: token\ndata: {"text":"Hi"}\n\nevent: done\ndata: {}\n\n']),
    ).toEqual([
      ['token', '{"text":"Hi"}'],
      ['done', '{}'],
    ]);
  });

  it('handles events split at any byte across chunks', () => {
    const lf =
      'event: token\ndata: {"text":"Hello"}\n\nevent: done\ndata: {"a":1}\n\n';
    for (const wire of [lf, lf.replaceAll('\n', '\r\n')]) {
      for (let cut = 1; cut < wire.length; cut++) {
        expect(parse([wire.slice(0, cut), wire.slice(cut)])).toEqual([
          ['token', '{"text":"Hello"}'],
          ['done', '{"a":1}'],
        ]);
      }
    }
  });

  it('supports CRLF, comments, multi-line data and the default event name', () => {
    expect(parse([': keep-alive\r\ndata: a\r\ndata: b\r\n\r\n'])).toEqual([
      ['message', 'a\nb'],
    ]);
  });

  it('does not emit an event before its blank line arrives', () => {
    expect(parse(['event: token\ndata: {"text":"Hi"}\n'])).toEqual([]);
  });
});
