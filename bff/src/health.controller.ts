import { Controller, Get, Header } from '@nestjs/common';
import { AdaClient } from './chat/ada-client.ts';

@Controller()
export class HealthController {
  constructor(private readonly ada: AdaClient) {}

  /**
   * Always 200 while the BFF itself runs (liveness). The `upstream` field
   * tells whether the Ada API health check succeeded.
   */
  @Get('healthz')
  @Header('Cache-Control', 'no-store')
  async health(): Promise<{ status: 'ok'; upstream: 'ok' | 'unavailable' }> {
    const healthy = await this.ada.isHealthy();
    return { status: 'ok', upstream: healthy ? 'ok' : 'unavailable' };
  }
}
