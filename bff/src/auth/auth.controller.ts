import { randomBytes } from 'node:crypto';
import {
  Body,
  Controller,
  Get,
  HttpCode,
  OnModuleInit,
  Post,
  Req,
  Res,
  UseGuards,
} from '@nestjs/common';
import { HttpAdapterHost } from '@nestjs/core';
import type { Request, Response } from 'express';
import { AppConfig } from '../config.ts';
import { apiError } from '../errors.ts';
import { LoginRateLimiter } from './login-rate-limiter.ts';
import { hashPassword, verifyPassword } from './password.ts';
import { type Session, signSession } from './session-token.ts';
import {
  CurrentSession,
  SESSION_COOKIE,
  SessionGuard,
} from './session.guard.ts';
import { UserDirectory } from './user-directory.ts';

const MAX_CREDENTIAL_LENGTH = 256;

interface Me {
  username: string;
  tenant: string;
}

@Controller('api')
export class AuthController implements OnModuleInit {
  /** Verified when the username is unknown, so both cases take the same time. */
  private dummyHash = '';

  constructor(
    private readonly config: AppConfig,
    private readonly users: UserDirectory,
    private readonly limiter: LoginRateLimiter,
    private readonly adapterHost: HttpAdapterHost,
  ) {}

  async onModuleInit(): Promise<void> {
    this.dummyHash = await hashPassword(randomBytes(16).toString('hex'));
  }

  @Post('login')
  @HttpCode(200)
  async login(
    @Body() body: unknown,
    @Req() req: Request,
    // passthrough: we only touch headers, Nest still sends the return value.
    @Res({ passthrough: true }) res: Response,
  ): Promise<Me> {
    const limit = this.limiter.hit(req.ip ?? 'unknown');
    if (!limit.allowed) {
      res.setHeader('Retry-After', String(limit.retryAfterS));
      throw apiError(
        429,
        'too_many_attempts',
        'Too many login attempts. Try again later.',
      );
    }

    const { username, password } = (body ?? {}) as Record<string, unknown>;
    const wellFormed =
      typeof username === 'string' &&
      typeof password === 'string' &&
      username.length <= MAX_CREDENTIAL_LENGTH &&
      password.length <= MAX_CREDENTIAL_LENGTH;

    const user = wellFormed ? this.users.find(username) : undefined;
    // Always run one scrypt verification (constant-time compare inside), so
    // the response time does not reveal whether the username exists.
    const passwordOk = await verifyPassword(
      wellFormed ? password : '',
      user?.passwordHash ?? this.dummyHash,
    );
    if (!user || !passwordOk) {
      throw apiError(
        401,
        'invalid_credentials',
        'Invalid username or password.',
      );
    }

    const token = signSession(
      user,
      this.config.jwtSecret,
      this.config.sessionTtlS,
    );
    this.adapterHost.httpAdapter.setCookie(res, SESSION_COOKIE, token, {
      httpOnly: true, // not readable from browser JavaScript
      sameSite: 'strict', // never sent on cross-site requests
      secure: this.config.cookieSecure,
      path: '/',
      maxAge: this.config.sessionTtlS, // seconds
    });
    return { username: user.username, tenant: user.tenant };
  }

  @Post('logout')
  @HttpCode(204)
  logout(@Res({ passthrough: true }) res: Response): void {
    // Sessions are stateless, so logging out means dropping the cookie.
    this.adapterHost.httpAdapter.clearCookie(res, SESSION_COOKIE, {
      httpOnly: true,
      sameSite: 'strict',
      secure: this.config.cookieSecure,
      path: '/',
    });
  }

  @Get('me')
  @UseGuards(SessionGuard)
  me(@CurrentSession() session: Session): Me {
    return { username: session.username, tenant: session.tenant };
  }
}
