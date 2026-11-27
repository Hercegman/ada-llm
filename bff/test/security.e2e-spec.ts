import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import request from 'supertest';
import { closedPort, FakeAda, startApp, type TestApp } from './helpers.ts';

describe('security and health (e2e)', () => {
  let ada: FakeAda;
  let bff: TestApp;

  beforeAll(async () => {
    ada = await FakeAda.start();
    bff = await startApp({ adaApiUrl: ada.url });
  });

  afterAll(async () => {
    await bff.close();
    await ada.close();
  });

  const http = () => request(bff.app.getHttpServer());

  it.each([
    ['the UI page', '/'],
    ['a static script', '/app.js'],
    ['an API error', '/api/me'],
    ['a 404', '/nope'],
    ['the health check', '/healthz'],
  ])('sets security headers on %s', async (_name, path) => {
    const res = await http().get(path);

    const csp = res.get('Content-Security-Policy') ?? '';
    expect(csp).toContain("default-src 'none'");
    expect(csp).toContain("script-src 'self'");
    expect(csp).toContain("style-src 'self'");
    expect(csp).toContain("connect-src 'self'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).not.toContain('unsafe-inline');
    expect(res.get('X-Content-Type-Options')).toBe('nosniff');
    expect(res.get('Referrer-Policy')).toBe('no-referrer');
    expect(res.get('X-Frame-Options')).toBe('DENY');
    expect(res.get('X-Powered-By')).toBeUndefined();
  });

  it('serves the static chat UI', async () => {
    const page = await http()
      .get('/')
      .expect(200)
      .expect('Content-Type', /text\/html/);
    expect(page.text).toContain('<form id="login-form"');
    // The CSP forbids inline code, so the page must not contain any.
    expect(page.text).not.toMatch(/<script(?![^>]*\bsrc=)/);
    expect(page.text).not.toMatch(/\son\w+=|style=/);

    await http()
      .get('/app.js')
      .expect(200)
      .expect('Content-Type', /javascript/);
    await http().get('/sse.js').expect(200);
    await http()
      .get('/app.css')
      .expect(200)
      .expect('Content-Type', /text\/css/);
  });

  it('does not enable CORS', async () => {
    const res = await http()
      .get('/api/me')
      .set('Origin', 'https://other.example');
    expect(res.get('Access-Control-Allow-Origin')).toBeUndefined();

    const preflight = await http()
      .options('/api/chat')
      .set('Origin', 'https://other.example')
      .set('Access-Control-Request-Method', 'POST');
    expect(preflight.get('Access-Control-Allow-Origin')).toBeUndefined();
  });

  it('rejects cross-site POSTs', async () => {
    await http()
      .post('/api/login')
      .set('Sec-Fetch-Site', 'cross-site')
      .set('Origin', 'https://other.example')
      .send({ username: 'alice', password: 'x' })
      .expect(403);
  });

  it('rejects a body over the size limit', async () => {
    await http()
      .post('/api/login')
      .send({ username: 'alice', password: 'x'.repeat(10_000) })
      .expect(413);
  });

  it('reports upstream health on /healthz', async () => {
    const up = await http().get('/healthz').expect(200);
    expect(up.body).toEqual({ status: 'ok', upstream: 'ok' });

    ada.healthy = false;
    const failing = await http().get('/healthz').expect(200);
    expect(failing.body).toEqual({ status: 'ok', upstream: 'unavailable' });
    ada.healthy = true;
  });

  it('reports an unreachable upstream on /healthz', async () => {
    const down = await startApp({
      adaApiUrl: `http://127.0.0.1:${await closedPort()}`,
    });
    try {
      const res = await request(down.app.getHttpServer())
        .get('/healthz')
        .expect(200);
      expect(res.body).toEqual({ status: 'ok', upstream: 'unavailable' });
    } finally {
      await down.close();
    }
  });

  it('answers /healthz quickly when the upstream is silent', async () => {
    // A server that accepts the connection and never answers, like a pod
    // behind a network policy that drops packets.
    const silent = createServer(() => undefined);
    await new Promise<void>((resolve) => silent.listen(0, '127.0.0.1', resolve));
    const { port } = silent.address() as AddressInfo;
    const stuck = await startApp({
      adaApiUrl: `http://127.0.0.1:${port}`,
      healthTimeoutMs: 100,
    });
    try {
      const started = Date.now();
      const res = await request(stuck.app.getHttpServer())
        .get('/healthz')
        .expect(200);
      expect(res.body).toEqual({ status: 'ok', upstream: 'unavailable' });
      expect(Date.now() - started).toBeLessThan(900);
    } finally {
      await stuck.close();
      silent.closeAllConnections();
      silent.close();
    }
  });
});
