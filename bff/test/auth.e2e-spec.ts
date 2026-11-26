import request from 'supertest';
import { signSession } from '../src/auth/session-token.ts';
import {
  FakeAda,
  login,
  PASSWORD_A,
  startApp,
  type TestApp,
} from './helpers.ts';

describe('auth (e2e)', () => {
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

  it('logs in and sets a signed HttpOnly SameSite=Strict cookie', async () => {
    const res = await http()
      .post('/api/login')
      .send({ username: 'alice', password: PASSWORD_A })
      .expect(200);

    expect(res.body).toEqual({ username: 'alice', tenant: 'tenant-a' });
    const cookie = res.get('Set-Cookie')?.[0] ?? '';
    expect(cookie).toMatch(/^ada_session=[\w-]+\.[\w-]+\.[\w-]+;/);
    expect(cookie).toContain('HttpOnly');
    expect(cookie).toContain('SameSite=Strict');
    expect(cookie).toContain('Path=/');
    expect(cookie).toContain('Max-Age=600');
    expect(cookie).not.toContain('Secure'); // BFF_COOKIE_SECURE=false here
  });

  it('adds the Secure flag when configured', async () => {
    const secure = await startApp({ adaApiUrl: ada.url, cookieSecure: true });
    try {
      const res = await request(secure.app.getHttpServer())
        .post('/api/login')
        .send({ username: 'alice', password: PASSWORD_A })
        .expect(200);
      expect(res.get('Set-Cookie')?.[0]).toContain('Secure');
    } finally {
      await secure.close();
    }
  });

  it('answers a wrong password and an unknown user with the same generic error', async () => {
    const wrongPassword = await http()
      .post('/api/login')
      .send({ username: 'alice', password: 'not-the-password' })
      .expect(401);
    const unknownUser = await http()
      .post('/api/login')
      .send({ username: 'nobody', password: PASSWORD_A })
      .expect(401);

    expect(wrongPassword.body).toEqual({
      statusCode: 401,
      code: 'invalid_credentials',
      message: 'Invalid username or password.',
    });
    expect(unknownUser.body).toEqual(wrongPassword.body);
    expect(wrongPassword.get('Set-Cookie')).toBeUndefined();
  });

  it('rejects a malformed login body with the generic error', async () => {
    await http()
      .post('/api/login')
      .send({ username: ['alice'] })
      .expect(401);
    await http().post('/api/login').send({}).expect(401);
  });

  it('returns the current user on /api/me', async () => {
    const cookie = await login(bff, 'alice', PASSWORD_A);
    const res = await http().get('/api/me').set('Cookie', cookie).expect(200);
    expect(res.body).toEqual({ username: 'alice', tenant: 'tenant-a' });
  });

  it('requires a session on /api/me and /api/chat', async () => {
    const me = await http().get('/api/me').expect(401);
    expect(me.body.code).toBe('session_required');

    const chat = await http()
      .post('/api/chat')
      .send({ question: 'Hi' })
      .expect(401);
    expect(chat.body.code).toBe('session_required');
    expect(ada.chatRequests).toHaveLength(0);
  });

  it('rejects a tampered, a foreign-signed and an expired session cookie', async () => {
    const cookie = await login(bff, 'alice', PASSWORD_A);
    const [header, payload, sig] = cookie
      .replace('ada_session=', '')
      .split('.');

    // Change the tenant in the payload but keep the old signature.
    const claims = JSON.parse(
      Buffer.from(payload ?? '', 'base64url').toString(),
    );
    const forged = Buffer.from(
      JSON.stringify({ ...claims, tenant: 'tenant-b' }),
    ).toString('base64url');
    await http()
      .get('/api/me')
      .set('Cookie', `ada_session=${header}.${forged}.${sig}`)
      .expect(401);

    const user = { username: 'alice', tenant: 'tenant-a' };
    const otherSecret = signSession(user, 'x'.repeat(40), 600);
    await http()
      .get('/api/me')
      .set('Cookie', `ada_session=${otherSecret}`)
      .expect(401);

    const expired = signSession(
      user,
      'test-secret-test-secret-test-secret-0123',
      -1,
    );
    await http()
      .get('/api/me')
      .set('Cookie', `ada_session=${expired}`)
      .expect(401);
  });

  it('clears the cookie on logout', async () => {
    const res = await http().post('/api/logout').expect(204);
    const cookie = res.get('Set-Cookie')?.[0] ?? '';
    expect(cookie).toMatch(/^ada_session=;/);
    expect(cookie).toMatch(/Max-Age=0|Expires=Thu, 01 Jan 1970/);
  });
});

describe('login rate limit (e2e)', () => {
  it('blocks an IP after the configured number of attempts', async () => {
    const ada = await FakeAda.start();
    const bff = await startApp({ adaApiUrl: ada.url, loginMaxAttempts: 3 });
    try {
      const attempt = () =>
        request(bff.app.getHttpServer())
          .post('/api/login')
          .send({ username: 'alice', password: 'wrong' });

      for (let i = 0; i < 3; i++) await attempt().expect(401);

      const blocked = await attempt().expect(429);
      expect(blocked.body.code).toBe('too_many_attempts');
      expect(Number(blocked.get('Retry-After'))).toBeGreaterThan(0);

      // The right password is blocked too until the window resets.
      await request(bff.app.getHttpServer())
        .post('/api/login')
        .send({ username: 'alice', password: PASSWORD_A })
        .expect(429);
    } finally {
      await bff.close();
      await ada.close();
    }
  });
});
