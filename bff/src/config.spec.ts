import { ConfigError, loadConfig } from './config.ts';

const VALID = {
  BFF_PORT: '3000',
  ADA_API_URL: 'http://localhost:8000/',
  BFF_JWT_SECRET: 's'.repeat(32),
  BFF_SESSION_TTL_S: '3600',
  BFF_USERS_FILE: './users.json',
  BFF_COOKIE_SECURE: 'true',
};

describe('loadConfig', () => {
  it('reads a valid environment and applies defaults', () => {
    expect(loadConfig(VALID)).toEqual({
      port: 3000,
      adaApiUrl: 'http://localhost:8000', // trailing slash removed
      jwtSecret: 's'.repeat(32),
      sessionTtlS: 3600,
      usersFile: './users.json',
      cookieSecure: true,
      bodyLimitBytes: 8192,
      loginMaxAttempts: 5,
      loginWindowS: 60,
      upstreamTimeoutS: 30,
      healthTimeoutMs: 500,
      trustProxyHops: 0,
    });
  });

  it('lists every problem in one clear error', () => {
    const load = () =>
      loadConfig({
        BFF_PORT: 'abc',
        ADA_API_URL: 'ftp://example.org',
        BFF_JWT_SECRET: 'too-short',
        BFF_COOKIE_SECURE: 'yes',
      });

    expect(load).toThrow(ConfigError);
    expect(load).toThrow(/BFF_PORT must be an integer/);
    expect(load).toThrow(/ADA_API_URL must be an http or https URL/);
    expect(load).toThrow(/BFF_JWT_SECRET must be at least 32 characters/);
    expect(load).toThrow(/BFF_SESSION_TTL_S is required/);
    expect(load).toThrow(/BFF_USERS_FILE is required/);
    expect(load).toThrow(/BFF_COOKIE_SECURE must be true or false/);
  });

  it('never prints the secret in the error', () => {
    const secret = 'short-secret';
    expect(() => loadConfig({ ...VALID, BFF_JWT_SECRET: secret })).toThrow(
      expect.not.objectContaining({ message: expect.stringContaining(secret) }),
    );
  });
});
