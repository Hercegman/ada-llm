import { join } from 'node:path';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { AppConfig } from './config.ts';

/** Options for NestFactory.create. The JSON parser is registered below with a size limit. */
export const APP_OPTIONS = { bodyParser: false };

/**
 * HTTP setup shared by main.ts and the e2e tests, so the tests exercise the
 * same headers, limits and static files as production.
 */
export function configureApp(app: NestExpressApplication): void {
  const config = app.get(AppConfig);

  // Makes req.ip the real client address behind N reverse proxies.
  app.set('trust proxy', config.trustProxyHops);

  // Security headers on every response, static files and errors included.
  // The UI is same-origin files only, so the policy allows nothing else.
  app.useSecurityHeaders({
    contentSecurityPolicy: {
      useDefaults: false,
      directives: {
        defaultSrc: ["'none'"],
        scriptSrc: ["'self'"],
        styleSrc: ["'self'"],
        imgSrc: ["'self'"],
        connectSrc: ["'self'"],
        formAction: ["'self'"],
        baseUri: ["'none'"],
        frameAncestors: ["'none'"],
      },
    },
    referrerPolicy: { policy: 'no-referrer' },
    xFrameOptions: { action: 'deny' },
    // HSTS only makes sense when the site is served over HTTPS.
    strictTransportSecurity: config.cookieSecure,
  });

  // Rejects state-changing requests that a browser marks as cross-site
  // (CSRF). CORS is never enabled: the UI and the API share one origin.
  app.enableCsrfProtection();

  app.useBodyParser('json', { limit: config.bodyLimitBytes });

  // The chat UI: plain files, no build step. import.meta.dirname is the
  // folder of this file (src/ in tests, dist/ after the build).
  app.useStaticAssets(join(import.meta.dirname, '..', 'public'));
}
