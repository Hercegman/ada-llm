import { readFileSync } from 'node:fs';
import { isPasswordHash } from './password.ts';

export interface User {
  username: string;
  passwordHash: string;
  tenant: string;
  /** The tenant's Ada API key, resolved from the environment at startup. */
  apiKey: string;
}

/** Shape of one entry in the users file. Note: it names an env var, not a key. */
interface UserRecord {
  username: string;
  passwordHash: string;
  tenant: string;
  apiKeyEnv: string;
}

// Only variables with this shape may be referenced, so the users file
// cannot point at an unrelated secret such as BFF_JWT_SECRET.
const API_KEY_ENV_PATTERN = /^[A-Z][A-Z0-9_]*_API_KEY$/;
const NAME_PATTERN = /^[a-z0-9][a-z0-9_.-]{0,63}$/;

function isRecord(value: unknown): value is UserRecord {
  if (typeof value !== 'object' || value === null) return false;
  const v = value as Record<string, unknown>;
  return ['username', 'passwordHash', 'tenant', 'apiKeyEnv'].every(
    (key) => typeof v[key] === 'string',
  );
}

/**
 * The demo user store: a JSON file loaded once at startup.
 * A real deployment would use an identity provider instead.
 */
export class UserDirectory {
  private constructor(private readonly users: ReadonlyMap<string, User>) {}

  static fromFile(
    path: string,
    env: Record<string, string | undefined>,
  ): UserDirectory {
    let parsed: unknown;
    try {
      parsed = JSON.parse(readFileSync(path, 'utf8'));
    } catch (err) {
      const reason = err instanceof Error ? err.message : String(err);
      throw new Error(`Cannot read users file ${path}: ${reason}`);
    }
    if (!Array.isArray(parsed) || parsed.length === 0) {
      throw new Error(`Users file ${path} must be a non-empty JSON array`);
    }

    const users = new Map<string, User>();
    const problems: string[] = [];
    parsed.forEach((entry: unknown, i) => {
      const where = `users[${i}]`;
      if (!isRecord(entry)) {
        problems.push(
          `${where} needs string fields username, passwordHash, tenant, apiKeyEnv`,
        );
        return;
      }
      const { username, passwordHash, tenant, apiKeyEnv } = entry;
      if (!NAME_PATTERN.test(username)) {
        problems.push(`${where}.username is not a valid name`);
      }
      if (users.has(username)) {
        problems.push(`${where}.username is a duplicate`);
      }
      if (!NAME_PATTERN.test(tenant)) {
        problems.push(`${where}.tenant is not a valid slug`);
      }
      if (!isPasswordHash(passwordHash)) {
        problems.push(
          `${where}.passwordHash is not a scrypt hash (run npm run hash-password)`,
        );
      }
      const apiKey = API_KEY_ENV_PATTERN.test(apiKeyEnv) ? env[apiKeyEnv] : '';
      if (!API_KEY_ENV_PATTERN.test(apiKeyEnv)) {
        problems.push(`${where}.apiKeyEnv must be a name ending in _API_KEY`);
      } else if (!apiKey) {
        problems.push(`environment variable ${apiKeyEnv} is not set`);
      }
      users.set(username, {
        username,
        passwordHash,
        tenant,
        apiKey: apiKey ?? '',
      });
    });

    if (problems.length > 0) {
      throw new Error(
        `Invalid users file ${path}:\n- ${problems.join('\n- ')}`,
      );
    }
    return new UserDirectory(users);
  }

  find(username: string): User | undefined {
    return this.users.get(username);
  }
}
