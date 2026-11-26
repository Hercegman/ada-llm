import {
  Body,
  Controller,
  HttpCode,
  Post,
  Res,
  UseGuards,
} from '@nestjs/common';
import type { Response } from 'express';
import type { Session } from '../auth/session-token.ts';
import { CurrentSession, SessionGuard } from '../auth/session.guard.ts';
import { UserDirectory } from '../auth/user-directory.ts';
import { apiError } from '../errors.ts';
import { AdaClient } from './ada-client.ts';
import { parseChatRequest } from './chat-request.ts';

@Controller('api')
@UseGuards(SessionGuard)
export class ChatController {
  constructor(
    private readonly users: UserDirectory,
    private readonly ada: AdaClient,
  ) {}

  /**
   * Proxies one question to the Ada API and streams the answer back as
   * Server-Sent Events (SSE): text frames of `event: <name>` and
   * `data: <json>` separated by a blank line.
   *
   * A plain POST route that returns a stream is used instead of @Sse(),
   * because the upstream bytes are already SSE and pass through unchanged.
   */
  @Post('chat')
  @HttpCode(200)
  async chat(
    @Body() body: unknown,
    @CurrentSession() session: Session,
    @Res({ passthrough: true }) res: Response,
  ): Promise<AsyncGenerator<Uint8Array | string>> {
    const request = parseChatRequest(body);

    // Tenant resolution: the API key comes from the logged-in user's record,
    // looked up by the username in the signed session. Nothing in the body
    // takes part in this.
    const user = this.users.find(session.username);
    if (!user || user.tenant !== session.tenant) {
      throw apiError(401, 'session_required', 'Please log in.');
    }

    // 'close' fires when the browser disconnects (and also after a normal
    // end, where aborting is a no-op). Aborting cancels the upstream fetch,
    // so the model stops generating for a reader who left.
    const abort = new AbortController();
    res.once('close', () => abort.abort());

    const upstream = await this.ada.openChat(
      request,
      user.apiKey,
      abort.signal,
    );

    // Set only now, so the JSON errors thrown above keep their own type.
    res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
    res.setHeader('Cache-Control', 'no-cache, no-transform');
    res.setHeader('X-Accel-Buffering', 'no'); // tells nginx not to buffer
    return this.ada.relay(upstream, abort.signal);
  }
}
