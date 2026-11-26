// Parser for Server-Sent Events (SSE) read from a fetch() response body.
// EventSource cannot send a POST, so the stream is read by hand.
//
// Wire format: lines of "field: value". A blank line ends one event.
//   event: token
//   data: {"text": "Hi"}

/**
 * Creates an incremental parser. Call push() with each decoded text chunk.
 * A chunk can end in the middle of a line, so the tail is kept until the
 * rest arrives.
 *
 * @param {(event: string, data: string) => void} onEvent
 * @returns {{ push: (text: string) => void }}
 */
export function createSseParser(onEvent) {
  let buffer = '';
  let event = 'message';
  let data = [];

  const handleLine = (line) => {
    if (line === '') {
      // Blank line: the event is complete.
      if (data.length > 0) onEvent(event, data.join('\n'));
      event = 'message';
      data = [];
      return;
    }
    if (line.startsWith(':')) return; // comment, used as a keep-alive
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') event = value;
    else if (field === 'data') data.push(value);
  };

  return {
    push(text) {
      buffer += text;
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? ''; // unfinished last line
      // Servers may end lines with \r\n: drop the \r.
      for (const line of lines) handleLine(line.replace(/\r$/, ''));
    },
  };
}

/**
 * Reads a streaming response to its end and reports each event.
 *
 * @param {Response} response
 * @param {(event: string, data: string) => void} onEvent
 */
export async function readSse(response, onEvent) {
  const parser = createSseParser(onEvent);
  const decoder = new TextDecoder();
  const reader = response.body.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    // stream: true keeps a multi-byte character that is split across chunks.
    parser.push(decoder.decode(value, { stream: true }));
  }
}
