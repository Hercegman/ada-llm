import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { hashPassword } from './password.ts';
import { UserDirectory } from './user-directory.ts';

describe('UserDirectory', () => {
  let dir: string;
  let hash: string;

  beforeAll(async () => {
    dir = mkdtempSync(join(tmpdir(), 'ada-bff-users-'));
    hash = await hashPassword('pw', { N: 1024, r: 8, p: 1 });
  });

  afterAll(() => rmSync(dir, { recursive: true, force: true }));

  const write = (content: unknown): string => {
    const path = join(dir, 'users.json');
    writeFileSync(path, JSON.stringify(content));
    return path;
  };

  const alice = (extra: object = {}) => ({
    username: 'alice',
    passwordHash: hash,
    tenant: 'acme',
    apiKeyEnv: 'ACME_API_KEY',
    ...extra,
  });

  it('resolves the API key from the named environment variable', () => {
    const users = UserDirectory.fromFile(write([alice()]), {
      ACME_API_KEY: 'k-1',
    });
    expect(users.find('alice')).toMatchObject({
      tenant: 'acme',
      apiKey: 'k-1',
    });
    expect(users.find('bob')).toBeUndefined();
  });

  it('fails at startup when the key variable is not set', () => {
    expect(() => UserDirectory.fromFile(write([alice()]), {})).toThrow(
      /environment variable ACME_API_KEY is not set/,
    );
  });

  it('refuses a variable name that is not an API key variable', () => {
    const path = write([alice({ apiKeyEnv: 'BFF_JWT_SECRET' })]);
    expect(() => UserDirectory.fromFile(path, { BFF_JWT_SECRET: 'x' })).toThrow(
      /apiKeyEnv must be a name ending in _API_KEY/,
    );
  });

  it('refuses plain-text passwords, duplicates and missing files', () => {
    const env = { ACME_API_KEY: 'k-1' };
    expect(() =>
      UserDirectory.fromFile(write([alice({ passwordHash: 'hunter2' })]), env),
    ).toThrow(/not a scrypt hash/);
    expect(() =>
      UserDirectory.fromFile(write([alice(), alice()]), env),
    ).toThrow(/duplicate/);
    expect(() =>
      UserDirectory.fromFile(join(dir, 'missing.json'), env),
    ).toThrow(/Cannot read users file/);
  });
});
