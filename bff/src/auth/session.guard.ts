import {
  CanActivate,
  createParamDecorator,
  ExecutionContext,
  Injectable,
} from '@nestjs/common';
import type { Request } from 'express';
import { AppConfig } from '../config.ts';
import { apiError } from '../errors.ts';
import { type Session, verifySession } from './session-token.ts';

export const SESSION_COOKIE = 'ada_session';

/** An Express request after the guard attached the verified session. */
type RequestWithSession = Request & { session?: Session };

function readCookie(header: string | undefined, name: string): string | null {
  for (const pair of header?.split(';') ?? []) {
    const eq = pair.indexOf('=');
    if (eq > 0 && pair.slice(0, eq).trim() === name) {
      return pair.slice(eq + 1).trim();
    }
  }
  return null;
}

/**
 * A guard runs before the route handler and decides whether the request may
 * continue. This one requires a valid session cookie.
 */
@Injectable()
export class SessionGuard implements CanActivate {
  constructor(private readonly config: AppConfig) {}

  canActivate(context: ExecutionContext): boolean {
    const request = context.switchToHttp().getRequest<RequestWithSession>();
    const token = readCookie(request.headers.cookie, SESSION_COOKIE);
    const session = token ? verifySession(token, this.config.jwtSecret) : null;
    if (!session) {
      throw apiError(401, 'session_required', 'Please log in.');
    }
    request.session = session;
    return true;
  }
}

/** Parameter decorator: injects the session that SessionGuard verified. */
export const CurrentSession = createParamDecorator(
  (_data: unknown, context: ExecutionContext): Session => {
    const request = context.switchToHttp().getRequest<RequestWithSession>();
    if (!request.session) {
      throw new Error('CurrentSession used on a route without SessionGuard');
    }
    return request.session;
  },
);
