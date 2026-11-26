import { hashPassword, isPasswordHash, verifyPassword } from './password.ts';

const CHEAP = { N: 1024, r: 8, p: 1 }; // fast parameters for tests

describe('password hashing', () => {
  it('verifies the right password and rejects a wrong one', async () => {
    const hash = await hashPassword('correct horse', CHEAP);
    expect(hash).toMatch(/^scrypt\$1024\$8\$1\$[\w-]+\$[\w-]+$/);
    expect(await verifyPassword('correct horse', hash)).toBe(true);
    expect(await verifyPassword('wrong horse', hash)).toBe(false);
  });

  it('salts every hash', async () => {
    const a = await hashPassword('same', CHEAP);
    const b = await hashPassword('same', CHEAP);
    expect(a).not.toBe(b);
  });

  it('works with the default parameters', async () => {
    const hash = await hashPassword('default cost');
    expect(hash.startsWith('scrypt$32768$8$3$')).toBe(true);
    expect(await verifyPassword('default cost', hash)).toBe(true);
  });

  it('rejects malformed hashes instead of throwing', async () => {
    for (const bad of [
      '',
      'plain',
      'scrypt$3$8$1$c2FsdHNhbHQ$aGFzaA',
      'bcrypt$1$2$3$4$5',
    ]) {
      expect(isPasswordHash(bad)).toBe(false);
      expect(await verifyPassword('x', bad)).toBe(false);
    }
  });
});
