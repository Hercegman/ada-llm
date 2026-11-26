# Ada BFF

Backend-for-frontend for the Ada service, built with NestJS and TypeScript.
The browser talks only to the BFF. The BFF logs the user in, knows the
user's tenant, and proxies chat requests to the Ada API with that tenant's
API key. The key never reaches the browser.

```
browser --cookie--> BFF (this) --Bearer tenant key--> Ada API
```

## Commands

```bash
npm ci                   # install pinned dependencies
cp .env.example .env     # then fill in
cp users.example.json users.json
npm run hash-password    # prompts, prints a hash for users.json
npm run build            # compile to dist/
node --env-file=.env dist/main.js
npm run start:dev        # watch mode, reads the shell environment
npm test                 # unit and e2e tests (Vitest, fake upstream)
npm run lint             # oxlint, type-aware
npm run format           # prettier
```

Needs Node 24.15 or newer. Open `http://localhost:$BFF_PORT/` for the chat UI.

## Environment

| Variable | Required | Meaning |
| --- | --- | --- |
| `BFF_PORT` | yes | Port to listen on |
| `ADA_API_URL` | yes | Base URL of the Ada API |
| `BFF_JWT_SECRET` | yes | Signs the session cookie, at least 32 characters |
| `BFF_SESSION_TTL_S` | yes | Session lifetime in seconds |
| `BFF_USERS_FILE` | yes | Path to the users JSON file |
| `BFF_COOKIE_SECURE` | yes | `true` behind HTTPS: Secure cookie and HSTS |
| `<NAME>_API_KEY` | per tenant | Ada API key, named by `apiKeyEnv` in the users file |
| `BFF_BODY_LIMIT_BYTES` | no, 8192 | Maximum JSON body size |
| `BFF_LOGIN_MAX_ATTEMPTS` | no, 5 | Login attempts per IP per window |
| `BFF_LOGIN_WINDOW_S` | no, 60 | Rate limit window in seconds |
| `BFF_UPSTREAM_TIMEOUT_S` | no, 30 | Wait for upstream response headers |
| `BFF_TRUST_PROXY_HOPS` | no, 0 | Reverse proxies in front (for the client IP) |

The process refuses to start and lists every problem when a value is
missing or invalid, including a tenant key variable that is not set.

## Routes

| Route | Session | Purpose |
| --- | --- | --- |
| `POST /api/login` | no | `{username, password}`, sets the cookie |
| `POST /api/logout` | no | Clears the cookie |
| `GET /api/me` | yes | `{username, tenant}` |
| `POST /api/chat` | yes | `{question, model?}`, answers with SSE |
| `GET /healthz` | no | `{status, upstream: "ok" or "unavailable"}`, always 200 |
| `GET /` | no | Static chat UI from `public/` |

## Event contract

`POST /api/chat` relays the Ada API stream byte for byte: `sources`, many
`token`, then `done` (or `error`), each as `event: <name>\ndata: <json>\n\n`.
The BFF adds one event of its own: `error` with code `upstream_interrupted`
when the upstream dies mid-stream.

Failures before the stream are JSON `{statusCode, code, message}`:

| Case | Status | `code` |
| --- | --- | --- |
| No or bad session | 401 | `session_required` |
| Bad input | 400 | `invalid_request` |
| Upstream 401, 404, 422, 429 | same | `upstream_unauthorized`, `upstream_tenant_not_found`, `upstream_rejected`, `budget_exhausted` |
| Other upstream status | 502 | `upstream_error` |
| Upstream unreachable | 502 | `upstream_unreachable` |
| No upstream headers in time | 504 | `upstream_timeout` |

Messages are fixed strings. Upstream bodies are never forwarded.

## Auth and tenant resolution

- Users live in `BFF_USERS_FILE`: username, scrypt hash, tenant slug, and
  the NAME of the env var with that tenant's key. Demo store, loaded at start.
- Passwords: scrypt from `node:crypto`, constant-time compare. An unknown
  user costs the same hash time and gets the same generic 401.
- Session: an HS256 JWT in the `ada_session` cookie (HttpOnly,
  SameSite=Strict, Secure by config) with username, tenant and expiry.
  Stateless: logout clears the cookie, a stolen token lives until expiry.
- Tenant: the guard verifies the cookie, the chat route looks the user up
  and takes the key from the environment. The upstream body is rebuilt from
  `question` and `model` only, so nothing the client sends can pick a tenant.
  `test/chat.e2e-spec.ts` proves it.
- Browser disconnect or Stop aborts the upstream request.
- Login rate limit is in memory per IP: one process only.
- Security headers and the cross-site request check use the NestJS built-ins
  (`useSecurityHeaders`, `enableCsrfProtection`). CORS is off.

## Docker

```bash
docker build -t ada-bff .
docker run --rm --env-file .env -e BFF_USERS_FILE=/config/users.json \
  -v "$PWD/users.json:/config/users.json:ro" -p 3000:3000 ada-bff
```

## Layout

```
src/main.ts, app.module.ts, app.setup.ts   bootstrap, wiring, HTTP hardening
src/config.ts                              env validation
src/auth/                                  password, session token, guard, login routes
src/chat/                                  input validation, Ada client, chat route
public/                                    chat UI (HTML, CSS, JS, no build step)
test/                                      e2e tests with a fake Ada API
```
