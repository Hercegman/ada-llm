import { createHmac, timingSafeEqual } from 'node:crypto';

/**
 * The session is a JWT (JSON Web Token) signed with HMAC-SHA256 (HS256):
 * base64url(header).base64url(payload).base64url(signature).
 * It is signed, not encrypted: the browser could read it, but cannot change
 * it without the secret. It only carries the username, tenant and expiry.
 */
export interface Session {
  username: string;
  tenant: string;
  /** Expiry, in seconds since the Unix epoch. */
  exp: number;
}

const HEADER = Buffer.from(
  JSON.stringify({ alg: 'HS256', typ: 'JWT' }),
).toString('base64url');

function signature(data: string, secret: string): Buffer {
  return createHmac('sha256', secret).update(data).digest();
}

const nowSeconds = (): number => Math.floor(Date.now() / 1000);

export function signSession(
  user: { username: string; tenant: string },
  secret: string,
  ttlSeconds: number,
  now: number = nowSeconds(),
): string {
  const claims = {
    sub: user.username,
    tenant: user.tenant,
    iat: now,
    exp: now + ttlSeconds,
  };
  const payload = Buffer.from(JSON.stringify(claims)).toString('base64url');
  const data = `${HEADER}.${payload}`;
  return `${data}.${signature(data, secret).toString('base64url')}`;
}

/** Returns the session, or null when the token is malformed, forged or expired. */
export function verifySession(
  token: string,
  secret: string,
  now: number = nowSeconds(),
): Session | null {
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  const [header, payload, sig] = parts as [string, string, string];
  // Only our own fixed header is accepted, so the algorithm cannot be swapped.
  if (header !== HEADER) return null;

  const expected = signature(`${header}.${payload}`, secret);
  const given = Buffer.from(sig, 'base64url');
  // timingSafeEqual throws on different lengths, so check the length first.
  if (given.length !== expected.length || !timingSafeEqual(given, expected)) {
    return null;
  }

  try {
    const claims: unknown = JSON.parse(
      Buffer.from(payload, 'base64url').toString('utf8'),
    );
    if (typeof claims !== 'object' || claims === null) return null;
    const { sub, tenant, exp } = claims as Record<string, unknown>;
    if (typeof sub !== 'string' || typeof tenant !== 'string') return null;
    if (typeof exp !== 'number' || exp <= now) return null;
    return { username: sub, tenant, exp };
  } catch {
    return null;
  }
}
