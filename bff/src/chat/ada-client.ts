import { HttpException, Injectable, Logger } from '@nestjs/common';
import { AppConfig } from '../config.ts';
import { apiError } from '../errors.ts';
import type { ChatRequest } from './chat-request.ts';

/** Safe, fixed messages for upstream errors. Upstream text is never forwarded. */
const UPSTREAM_ERRORS: Record<number, [code: string, message: string]> = {
  401: ['upstream_unauthorized', 'The service rejected this tenant.'],
  404: [
    'upstream_tenant_not_found',
    'This tenant is not known to the service.',
  ],
  422: ['upstream_rejected', 'The service rejected the question.'],
  429: [
    'budget_exhausted',
    'The daily token budget is used up. Try again tomorrow.',
  ],
};

/** One SSE frame, in the same wire format the Ada API uses. */
function sseEvent(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

/** HTTP client for the Ada API (the upstream Python service). */
@Injectable()
export class AdaClient {
  private readonly logger = new Logger(AdaClient.name);

  constructor(private readonly config: AppConfig) {}

  /**
   * Starts a chat and resolves once the upstream answered 200 with an event
   * stream. Every other outcome throws an HttpException with a safe message.
   * `signal` aborts the upstream request (the browser went away).
   */
  async openChat(
    request: ChatRequest,
    apiKey: string,
    signal: AbortSignal,
  ): Promise<ReadableStream<Uint8Array>> {
    // The timeout covers the wait for response headers only. An answer may
    // stream for much longer than that.
    const timeout = new AbortController();
    const timer = setTimeout(
      () => timeout.abort(),
      this.config.upstreamTimeoutS * 1000,
    );

    let response: Response;
    try {
      response = await fetch(`${this.config.adaApiUrl}/v1/chat`, {
        method: 'POST',
        headers: {
          authorization: `Bearer ${apiKey}`,
          'content-type': 'application/json',
          accept: 'text/event-stream',
        },
        body: JSON.stringify(request),
        signal: AbortSignal.any([signal, timeout.signal]),
      });
    } catch (err) {
      throw this.connectionError(err, signal, timeout.signal);
    } finally {
      clearTimeout(timer);
    }

    const isEventStream = response.headers
      .get('content-type')
      ?.startsWith('text/event-stream');
    if (response.status === 200 && isEventStream && response.body) {
      return response.body;
    }

    // Not a stream: release the connection, then map the status.
    await response.body?.cancel().catch(() => undefined);
    this.logger.warn(`Ada API answered ${response.status} to a chat request`);
    const known = UPSTREAM_ERRORS[response.status];
    if (known) throw apiError(response.status, known[0], known[1]);
    throw apiError(
      502,
      'upstream_error',
      'The service returned an unexpected response.',
    );
  }

  /**
   * Relays the upstream bytes to the browser as they arrive.
   *
   * An async generator (`async *`) produces values over time. NestJS writes
   * each yielded chunk to the response at once, and waits when the browser
   * is slow (backpressure), so the answer is never buffered as a whole.
   */
  async *relay(
    upstream: ReadableStream<Uint8Array>,
    signal: AbortSignal,
  ): AsyncGenerator<Uint8Array | string> {
    try {
      for await (const chunk of upstream) yield chunk;
    } catch (err) {
      if (signal.aborted) return; // the browser left, nobody is listening
      this.logger.warn(`Ada API stream broke: ${describe(err)}`);
      // The 200 status is already sent, so report the failure in-band. The
      // leading blank line closes any half-received event.
      yield `\n\n${sseEvent('error', {
        code: 'upstream_interrupted',
        message: 'The connection to the service was lost.',
      })}`;
    }
  }

  /** True when the Ada API health endpoint answers 200. */
  async isHealthy(): Promise<boolean> {
    try {
      // Short on purpose: a probe that waits on a silent upstream fails itself.
      const response = await fetch(`${this.config.adaApiUrl}/healthz`, {
        signal: AbortSignal.timeout(this.config.healthTimeoutMs),
      });
      await response.body?.cancel();
      return response.status === 200;
    } catch {
      return false;
    }
  }

  private connectionError(
    err: unknown,
    client: AbortSignal,
    timeout: AbortSignal,
  ): HttpException {
    if (client.aborted) {
      // Nobody will read this response. 499 is the conventional
      // "client closed request" status.
      return apiError(499, 'client_closed', 'Client closed the request.');
    }
    if (timeout.aborted) {
      this.logger.warn('Ada API did not answer in time');
      return apiError(
        504,
        'upstream_timeout',
        'The service did not answer in time.',
      );
    }
    this.logger.warn(`Ada API is unreachable: ${describe(err)}`);
    return apiError(502, 'upstream_unreachable', 'The service is unreachable.');
  }
}

/** Short error text for logs. fetch wraps the real reason in `cause`. */
function describe(err: unknown): string {
  if (!(err instanceof Error)) return String(err);
  const cause = err.cause instanceof Error ? `: ${err.cause.message}` : '';
  return `${err.message}${cause}`;
}
