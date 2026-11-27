/**
 * Runtime configuration, read from environment variables only.
 *
 * AppConfig is a class so NestJS can use it as an injection token
 * (interfaces do not exist at runtime, classes do).
 */
export class AppConfig {
  readonly port!: number;
  /** Base URL of the Ada API, without a trailing slash. */
  readonly adaApiUrl!: string;
  readonly jwtSecret!: string;
  readonly sessionTtlS!: number;
  readonly usersFile!: string;
  readonly cookieSecure!: boolean;
  readonly bodyLimitBytes!: number;
  readonly loginMaxAttempts!: number;
  readonly loginWindowS!: number;
  /** Maximum wait for the upstream response headers, in seconds. */
  readonly upstreamTimeoutS!: number;
  /** Maximum wait for the upstream health check. Must stay below the probe timeout. */
  readonly healthTimeoutMs!: number;
  readonly trustProxyHops!: number;
}

export class ConfigError extends Error {
  constructor(problems: string[]) {
    super(`Invalid configuration:\n- ${problems.join('\n- ')}`);
    this.name = 'ConfigError';
  }
}

type Env = Record<string, string | undefined>;

/** Validates the environment and returns the config, or throws one error that lists every problem. */
export function loadConfig(env: Env): AppConfig {
  const problems: string[] = [];

  const required = (name: string): string => {
    const value = env[name]?.trim();
    if (!value) problems.push(`${name} is required`);
    return value ?? '';
  };

  const integer = (name: string, min: number, fallback?: number): number => {
    const raw = env[name]?.trim();
    if (!raw) {
      if (fallback !== undefined) return fallback;
      problems.push(`${name} is required`);
      return 0;
    }
    const value = Number(raw);
    if (!Number.isInteger(value) || value < min) {
      problems.push(`${name} must be an integer >= ${min}`);
    }
    return value;
  };

  const port = integer('BFF_PORT', 1);
  if (port > 65535) problems.push('BFF_PORT must be <= 65535');

  let adaApiUrl = required('ADA_API_URL');
  if (adaApiUrl) {
    const url = URL.canParse(adaApiUrl) ? new URL(adaApiUrl) : undefined;
    if (!url || !['http:', 'https:'].includes(url.protocol)) {
      problems.push('ADA_API_URL must be an http or https URL');
    }
    adaApiUrl = adaApiUrl.replace(/\/+$/, '');
  }

  const jwtSecret = env.BFF_JWT_SECRET ?? '';
  if (jwtSecret.length < 32) {
    problems.push('BFF_JWT_SECRET must be at least 32 characters');
  }

  const cookieSecureRaw = required('BFF_COOKIE_SECURE').toLowerCase();
  if (cookieSecureRaw && !['true', 'false'].includes(cookieSecureRaw)) {
    problems.push('BFF_COOKIE_SECURE must be true or false');
  }

  const config: AppConfig = {
    port,
    adaApiUrl,
    jwtSecret,
    sessionTtlS: integer('BFF_SESSION_TTL_S', 1),
    usersFile: required('BFF_USERS_FILE'),
    cookieSecure: cookieSecureRaw === 'true',
    bodyLimitBytes: integer('BFF_BODY_LIMIT_BYTES', 1024, 8192),
    loginMaxAttempts: integer('BFF_LOGIN_MAX_ATTEMPTS', 1, 5),
    loginWindowS: integer('BFF_LOGIN_WINDOW_S', 1, 60),
    upstreamTimeoutS: integer('BFF_UPSTREAM_TIMEOUT_S', 1, 30),
    healthTimeoutMs: integer('BFF_HEALTH_TIMEOUT_MS', 50, 500),
    trustProxyHops: integer('BFF_TRUST_PROXY_HOPS', 0, 0),
  };

  if (problems.length > 0) throw new ConfigError(problems);
  return config;
}
