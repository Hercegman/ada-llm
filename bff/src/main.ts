import { NestFactory } from '@nestjs/core';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { AppModule } from './app.module.ts';
import { APP_OPTIONS, configureApp } from './app.setup.ts';
import { AppConfig } from './config.ts';

// A bad environment or users file makes NestFactory.create log the list of
// problems and exit with code 1, before the port is opened.
const app = await NestFactory.create<NestExpressApplication>(
  AppModule,
  APP_OPTIONS,
);
configureApp(app);
app.enableShutdownHooks(); // close cleanly on SIGTERM (docker stop)
await app.listen(app.get(AppConfig).port);
