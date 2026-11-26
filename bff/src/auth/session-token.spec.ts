import { signSession, verifySession } from './session-token.ts';

const SECRET = 'a'.repeat(40);
const USER = { username: 'alice', tenant: 'tenant-a' };
const NOW = 1_800_000_000;

describe('session token', () => {
  it('round-trips the user and tenant', () => {
    const token = signSession(USER, SECRET, 60, NOW);
    expect(verifySession(token, SECRET, NOW + 59)).toEqual({
      username: 'alice',
      tenant: 'tenant-a',
      exp: NOW + 60,
    });
  });

  it('rejects an expired token', () => {
    const token = signSession(USER, SECRET, 60, NOW);
    expect(verifySession(token, SECRET, NOW + 60)).toBeNull();
  });

  it('rejects a token signed with another secret', () => {
    const token = signSession(USER, 'b'.repeat(40), 60, NOW);
    expect(verifySession(token, SECRET, NOW)).toBeNull();
  });

  it('rejects a modified payload', () => {
    const [header, , sig] = signSession(USER, SECRET, 60, NOW).split('.');
    const payload = Buffer.from(
      JSON.stringify({ sub: 'alice', tenant: 'tenant-b', exp: NOW + 60 }),
    ).toString('base64url');
    expect(
      verifySession(`${header}.${payload}.${sig}`, SECRET, NOW),
    ).toBeNull();
  });

  it('rejects the unsigned "alg: none" trick and garbage', () => {
    const none = Buffer.from('{"alg":"none","typ":"JWT"}').toString(
      'base64url',
    );
    const payload = Buffer.from(
      JSON.stringify({ sub: 'alice', tenant: 'tenant-b', exp: NOW + 60 }),
    ).toString('base64url');
    expect(verifySession(`${none}.${payload}.`, SECRET, NOW)).toBeNull();
    expect(verifySession('', SECRET, NOW)).toBeNull();
    expect(verifySession('a.b', SECRET, NOW)).toBeNull();
  });
});
