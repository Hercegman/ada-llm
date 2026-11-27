import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import {
  createServer,
  type IncomingMessage,
  type Server,
  type ServerResponse,
} from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { Test } from '@nestjs/testing';
import request from 'supertest';
import { AppModule } from '../src/app.module.ts';
import { APP_OPTIONS, configureApp } from '../src/app.setup.ts';
import { hashPassword } from '../src/auth/password.ts';
import { AppConfig } from '../src/config.ts';

export const KEY_A = 'test-key-for-tenant-a';
export const KEY_B = 'test-key-for-tenant-b';
export const PASSWORD_A = 'alice-test-password';
export const PASSWORD_B = 'bob-test-password';

/** One SSE frame in the Ada API wire format. */
export function sse(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

export const SSE_HEADERS = {
  'content-type': 'text/event-stream; charset=utf-8',
};

export interface RecordedRequest {
  method: string;
  url: string;
  headers: IncomingMessage['headers'];
  body: string;
}

type Handler = (req: IncomingMessage, res: ServerResponse) => void;

const DEFAULT_CHAT_HANDLER: Handler = (_req, res) => {
  res.writeHead(200, SSE_HEADERS);
  res.end(sse('done', { answer: 'ok' }));
};

/** A stand-in for the Ada API: a real HTTP server on a random local port. */
export class FakeAda {
  readonly requests: RecordedRequest[] = [];
  /** Replace per test to script the chat response. */
  chatHandler: Handler = DEFAULT_CHAT_HANDLER;
  healthy = true;

  private constructor(private readonly server: Server) {}

  static async start(): Promise<FakeAda> {
    const server = createServer();
    const fake = new FakeAda(server);
    server.on('request', (req: IncomingMessage, res: ServerResponse) => {
      let body = '';
      req.setEncoding('utf8');
      req.on('data', (chunk: string) => (body += chunk));
      req.on('end', () => {
        fake.requests.push({
          method: req.method ?? '',
          url: req.url ?? '',
          headers: req.headers,
          body,
        });
        if (req.url === '/healthz') {
          res.writeHead(fake.healthy ? 200 : 503, {
            'content-type': 'application/json',
          });
          res.end(JSON.stringify({ status: 'ok', version: 'test' }));
        } else {
          fake.chatHandler(req, res);
        }
      });
    });
    await new Promise<void>((resolve) =>
      server.listen(0, '127.0.0.1', resolve),
    );
    return fake;
  }

  get url(): string {
    const { port } = this.server.address() as AddressInfo;
    return `http://127.0.0.1:${port}`;
  }

  get chatRequests(): RecordedRequest[] {
    return this.requests.filter((r) => r.url === '/v1/chat');
  }

  /** Forgets recorded requests and restores the default chat response. */
  reset(): void {
    this.requests.length = 0;
    this.chatHandler = DEFAULT_CHAT_HANDLER;
  }

  async close(): Promise<void> {
    this.server.closeAllConnections();
    await new Promise((resolve) => this.server.close(resolve));
  }
}

export interface TestApp {
  app: NestExpressApplication;
  /** Base URL of the BFF, for tests that need a real socket (streaming). */
  url: string;
  close: () => Promise<void>;
}

/** Boots the real AppModule with a test config and a temporary users file. */
export async function startApp(
  overrides: Partial<AppConfig> & { adaApiUrl: string },
): Promise<TestApp> {
  // A low scrypt cost keeps the tests fast. The cost is stored in each hash.
  const cheap = { N: 1024, r: 8, p: 1 };
  const dir = mkdtempSync(join(tmpdir(), 'ada-bff-test-'));
  const usersFile = join(dir, 'users.json');
  writeFileSync(
    usersFile,
    JSON.stringify([
      {
        username: 'alice',
        passwordHash: await hashPassword(PASSWORD_A, cheap),
        tenant: 'tenant-a',
        apiKeyEnv: 'TEST_TENANT_A_API_KEY',
      },
      {
        username: 'bob',
        passwordHash: await hashPassword(PASSWORD_B, cheap),
        tenant: 'tenant-b',
        apiKeyEnv: 'TEST_TENANT_B_API_KEY',
      },
    ]),
  );
  process.env.TEST_TENANT_A_API_KEY = KEY_A;
  process.env.TEST_TENANT_B_API_KEY = KEY_B;

  const config: AppConfig = {
    port: 0,
    jwtSecret: 'test-secret-test-secret-test-secret-0123',
    sessionTtlS: 600,
    usersFile,
    cookieSecure: false,
    bodyLimitBytes: 8192,
    loginMaxAttempts: 1000,
    loginWindowS: 60,
    upstreamTimeoutS: 5,
    healthTimeoutMs: 500,
    trustProxyHops: 0,
    ...overrides,
  };

  const moduleRef = await Test.createTestingModule({ imports: [AppModule] })
    .overrideProvider(AppConfig)
    .useValue(config)
    .compile();
  const app =
    moduleRef.createNestApplication<NestExpressApplication>(APP_OPTIONS);
  app.useLogger(false);
  configureApp(app);
  await app.listen(0, '127.0.0.1');
  const { port } = app.getHttpServer().address() as AddressInfo;

  return {
    app,
    url: `http://127.0.0.1:${port}`,
    close: async () => {
      await app.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

/** Logs in and returns the session cookie as a `name=value` string. */
export async function login(
  target: TestApp,
  username: string,
  password: string,
): Promise<string> {
  const res = await request(target.app.getHttpServer())
    .post('/api/login')
    .send({ username, password })
    .expect(200);
  const setCookie = res.get('Set-Cookie')?.[0];
  if (!setCookie) throw new Error('login did not set a cookie');
  return setCookie.split(';')[0] ?? '';
}

/** A port on which nothing listens, for connection-refused tests. */
export async function closedPort(): Promise<number> {
  const server = createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise((resolve) => server.close(resolve));
  return port;
}
