import { Module } from '@nestjs/common';
import { AuthController } from './auth/auth.controller.ts';
import { LoginRateLimiter } from './auth/login-rate-limiter.ts';
import { SessionGuard } from './auth/session.guard.ts';
import { UserDirectory } from './auth/user-directory.ts';
import { AdaClient } from './chat/ada-client.ts';
import { ChatController } from './chat/chat.controller.ts';
import { AppConfig, loadConfig } from './config.ts';
import { HealthController } from './health.controller.ts';

/**
 * A module tells NestJS which controllers (routes) and providers (injectable
 * objects) exist. The factories below run once at startup, so a bad
 * environment or users file stops the process before it serves anything.
 */
@Module({
  controllers: [AuthController, ChatController, HealthController],
  providers: [
    { provide: AppConfig, useFactory: () => loadConfig(process.env) },
    {
      provide: UserDirectory,
      inject: [AppConfig],
      useFactory: (config: AppConfig) =>
        UserDirectory.fromFile(config.usersFile, process.env),
    },
    {
      provide: LoginRateLimiter,
      inject: [AppConfig],
      useFactory: (config: AppConfig) =>
        new LoginRateLimiter(config.loginMaxAttempts, config.loginWindowS),
    },
    AdaClient,
    SessionGuard,
  ],
})
export class AppModule {}
