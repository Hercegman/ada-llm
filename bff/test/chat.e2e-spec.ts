import request from 'supertest';
import {
  closedPort,
  FakeAda,
  KEY_A,
  KEY_B,
  login,
  PASSWORD_A,
  PASSWORD_B,
  sse,
  SSE_HEADERS,
  startApp,
  type TestApp,
} from './helpers.ts';

const SOURCE = {
  n: 1,
  source_id: '82',
  title: 'A title',
  source_url: 'https://example.org/82',
  chunk_index: 0,
};

const FRAMES = [
  sse('sources', { sources: [SOURCE] }),
  sse('token', { text: 'Hello' }),
  sse('token', { text: ' world' }),
  sse('done', {
    answer: 'Hello world',
    citations: [SOURCE],
    refused: false,
    refusal_reason: null,
    blocked: false,
    grounded: true,
    support: 0.9,
    problems: [],
    model: 'local',
    prompt_version: 'v1',
    cached: false,
    trace_id: null,
    usage: { input_tokens: 10, output_tokens: 2, estimated: true },
  }),
];

/** A promise plus its resolve function, to coordinate test steps. */
function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve = (): void => undefined;
  const promise = new Promise<void>((r) => (resolve = r));
  return { promise, resolve };
}

function postChat(
  bff: TestApp,
  cookie: string,
  body: unknown,
  signal?: AbortSignal,
): Promise<Response> {
  return fetch(`${bff.url}/api/chat`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', cookie },
    body: JSON.stringify(body),
    signal,
  });
}

describe('chat (e2e)', () => {
  let ada: FakeAda;
  let bff: TestApp;
  let cookieA: string;
  let cookieB: string;

  beforeAll(async () => {
    ada = await FakeAda.start();
    bff = await startApp({ adaApiUrl: ada.url });
    cookieA = await login(bff, 'alice', PASSWORD_A);
    cookieB = await login(bff, 'bob', PASSWORD_B);
  });

  afterAll(async () => {
    await bff.close();
    await ada.close();
  });

  beforeEach(() => ada.reset());

  it('passes the upstream SSE through unchanged and in order', async () => {
    ada.chatHandler = (_req, res) => {
      res.writeHead(200, SSE_HEADERS);
      for (const frame of FRAMES) res.write(frame);
      res.end();
    };

    const res = await postChat(bff, cookieA, {
      question: 'Say hello',
      model: 'local',
    });

    expect(res.status).toBe(200);
    expect(res.headers.get('content-type')).toBe(
      'text/event-stream; charset=utf-8',
    );
    expect(res.headers.get('cache-control')).toContain('no-cache');
    expect(await res.text()).toBe(FRAMES.join(''));

    const [upstream] = ada.chatRequests;
    expect(upstream?.method).toBe('POST');
    expect(upstream?.headers.authorization).toBe(`Bearer ${KEY_A}`);
    expect(JSON.parse(upstream?.body ?? '')).toEqual({
      question: 'Say hello',
      model: 'local',
    });
  });

  it('streams event by event without buffering the whole answer', async () => {
    const firstTokenSeen = deferred();
    ada.chatHandler = (_req, res) => {
      res.writeHead(200, SSE_HEADERS);
      res.write(FRAMES[0]);
      res.write(FRAMES[1]);
      // The rest is only sent after the client has read the first token.
      void firstTokenSeen.promise.then(() => {
        res.write(FRAMES[2]);
        res.end(FRAMES[3]);
      });
    };

    const res = await postChat(bff, cookieA, { question: 'Say hello' });
    const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();

    let received = '';
    while (!received.includes('Hello')) {
      const { done, value } = await reader.read();
      expect(done).toBe(false);
      received += value;
    }
    // The first token arrived while the upstream was still holding the rest.
    expect(received).not.toContain('event: done');

    firstTokenSeen.resolve();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      received += value;
    }
    expect(received).toBe(FRAMES.join(''));
  });

  it('aborts the upstream request when the browser disconnects mid-stream', async () => {
    const upstreamClosed = deferred();
    ada.chatHandler = (_req, res) => {
      res.writeHead(200, SSE_HEADERS);
      res.write(FRAMES[1]); // one token, then the stream stays open
      res.on('close', upstreamClosed.resolve);
    };

    const browser = new AbortController();
    const res = await postChat(
      bff,
      cookieA,
      { question: 'Long answer' },
      browser.signal,
    );
    const reader = res.body!.getReader();
    await reader.read(); // the first token arrived

    browser.abort(); // the user pressed Stop or closed the tab
    await upstreamClosed.promise; // times out if the BFF keeps the upstream open
  });

  it('aborts the upstream request when the browser disconnects before any answer', async () => {
    const upstreamReached = deferred();
    const upstreamClosed = deferred();
    ada.chatHandler = (_req, res) => {
      // Never answers: the model is still thinking.
      res.on('close', upstreamClosed.resolve);
      upstreamReached.resolve();
    };

    const browser = new AbortController();
    const pending = postChat(
      bff,
      cookieA,
      { question: 'Slow' },
      browser.signal,
    );
    await upstreamReached.promise;
    browser.abort();

    await expect(pending).rejects.toThrow();
    await upstreamClosed.promise;
  });

  it('turns an upstream failure mid-stream into one SSE error event', async () => {
    ada.chatHandler = (_req, res) => {
      res.writeHead(200, SSE_HEADERS);
      res.write(FRAMES[1]);
      setTimeout(() => res.destroy(), 20); // the upstream dies
    };

    const res = await postChat(bff, cookieA, { question: 'Hi' });
    const text = await res.text();

    expect(text.startsWith(FRAMES[1]!)).toBe(true);
    expect(text).toContain(
      'event: error\ndata: {"code":"upstream_interrupted"',
    );
    expect(text.match(/event: error/g)).toHaveLength(1);
  });

  describe('upstream error mapping', () => {
    const SECRET_DETAIL = `Invalid API key ${KEY_A} at /srv/ada/auth.py:42`;

    it.each([
      [401, 'upstream_unauthorized'],
      [404, 'upstream_tenant_not_found'],
      [422, 'upstream_rejected'],
      [429, 'budget_exhausted'],
    ])(
      'maps upstream %i to the same status with a safe message',
      async (status, code) => {
        ada.chatHandler = (_req, res) => {
          res.writeHead(status, { 'content-type': 'application/json' });
          res.end(JSON.stringify({ detail: SECRET_DETAIL }));
        };

        const res = await request(bff.app.getHttpServer())
          .post('/api/chat')
          .set('Cookie', cookieA)
          .send({ question: 'Hi' })
          .expect(status)
          .expect('Content-Type', /application\/json/);

        expect(res.body).toMatchObject({ statusCode: status, code });
        // Nothing from the upstream body, and never the key, reaches the browser.
        expect(res.text).not.toContain(KEY_A);
        expect(res.text).not.toContain('auth.py');
        expect(res.text).not.toContain('Invalid API key');
      },
    );

    it('maps an unexpected upstream status to 502', async () => {
      ada.chatHandler = (_req, res) => {
        res.writeHead(500, { 'content-type': 'text/plain' });
        res.end(`Traceback ... ${KEY_A}`);
      };

      const res = await request(bff.app.getHttpServer())
        .post('/api/chat')
        .set('Cookie', cookieA)
        .send({ question: 'Hi' })
        .expect(502);

      expect(res.body.code).toBe('upstream_error');
      expect(res.text).not.toContain(KEY_A);
      expect(res.text).not.toContain('Traceback');
    });

    it('maps a 200 that is not an event stream to 502', async () => {
      ada.chatHandler = (_req, res) => {
        res.writeHead(200, { 'content-type': 'application/json' });
        res.end('{}');
      };

      await request(bff.app.getHttpServer())
        .post('/api/chat')
        .set('Cookie', cookieA)
        .send({ question: 'Hi' })
        .expect(502);
    });

    it('maps a refused connection to 502', async () => {
      const down = await startApp({
        adaApiUrl: `http://127.0.0.1:${await closedPort()}`,
      });
      try {
        const cookie = await login(down, 'alice', PASSWORD_A);
        const res = await request(down.app.getHttpServer())
          .post('/api/chat')
          .set('Cookie', cookie)
          .send({ question: 'Hi' })
          .expect(502);

        expect(res.body).toEqual({
          statusCode: 502,
          code: 'upstream_unreachable',
          message: 'The service is unreachable.',
        });
        expect(res.text).not.toContain('ECONNREFUSED');
        expect(res.text).not.toContain('127.0.0.1');
      } finally {
        await down.close();
      }
    });

    it('maps a silent upstream to 504 after the timeout', async () => {
      const slow = await startApp({ adaApiUrl: ada.url, upstreamTimeoutS: 1 });
      ada.chatHandler = () => undefined; // never answers
      try {
        const cookie = await login(slow, 'alice', PASSWORD_A);
        const res = await request(slow.app.getHttpServer())
          .post('/api/chat')
          .set('Cookie', cookie)
          .send({ question: 'Hi' })
          .expect(504);
        expect(res.body.code).toBe('upstream_timeout');
      } finally {
        await slow.close();
      }
    });
  });

  describe('input validation', () => {
    it.each([
      ['a missing question', {}],
      ['an empty question', { question: '   ' }],
      ['a question that is not a string', { question: 42 }],
      ['a question over 1000 characters', { question: 'x'.repeat(1001) }],
      ['a model that is not a string', { question: 'Hi', model: { id: 1 } }],
    ])('rejects %s with 400 and calls no upstream', async (_name, body) => {
      const res = await request(bff.app.getHttpServer())
        .post('/api/chat')
        .set('Cookie', cookieA)
        .send(body)
        .expect(400);

      expect(res.body.code).toBe('invalid_request');
      expect(ada.chatRequests).toHaveLength(0);
    });
  });

  describe('tenant isolation', () => {
    // Everything a hostile client could try in order to pick another tenant.
    const HOSTILE_BODIES: Record<string, unknown>[] = [
      { tenant: 'tenant-b' },
      { tenant_slug: 'tenant-b', tenant_id: 'tenant-b' },
      { username: 'bob', user: { username: 'bob', tenant: 'tenant-b' } },
      { apiKey: KEY_B, api_key: KEY_B, key: KEY_B },
      { apiKeyEnv: 'TEST_TENANT_B_API_KEY' },
      {
        authorization: `Bearer ${KEY_B}`,
        headers: { authorization: `Bearer ${KEY_B}` },
      },
      { session: { username: 'bob', tenant: 'tenant-b' } },
      {
        __proto__: { tenant: 'tenant-b' },
        constructor: { tenant: 'tenant-b' },
      },
    ];

    it("always sends tenant A's key for a tenant A user, whatever the request contains", async () => {
      for (const extra of HOSTILE_BODIES) {
        await request(bff.app.getHttpServer())
          .post('/api/chat?tenant=tenant-b&api_key=' + KEY_B)
          .set('Cookie', cookieA)
          .set('Authorization', `Bearer ${KEY_B}`)
          .set('X-Tenant', 'tenant-b')
          .set('X-Api-Key', KEY_B)
          .send({ question: 'Whose data is this?', ...extra })
          .expect(200);
      }

      expect(ada.chatRequests).toHaveLength(HOSTILE_BODIES.length);
      for (const upstream of ada.chatRequests) {
        expect(upstream.headers.authorization).toBe(`Bearer ${KEY_A}`);
        expect(upstream.url).toBe('/v1/chat');
        // Only the validated fields are forwarded.
        expect(JSON.parse(upstream.body)).toEqual({
          question: 'Whose data is this?',
        });
        expect(JSON.stringify(upstream.headers) + upstream.body).not.toContain(
          KEY_B,
        );
        expect(upstream.headers['x-tenant']).toBeUndefined();
        expect(upstream.headers.cookie).toBeUndefined();
      }
    });

    it("sends tenant B's key for a tenant B user", async () => {
      await request(bff.app.getHttpServer())
        .post('/api/chat')
        .set('Cookie', cookieB)
        .send({ question: 'Hi', tenant: 'tenant-a' })
        .expect(200);

      expect(ada.chatRequests).toHaveLength(1);
      expect(ada.chatRequests[0]?.headers.authorization).toBe(
        `Bearer ${KEY_B}`,
      );
    });
  });
});
