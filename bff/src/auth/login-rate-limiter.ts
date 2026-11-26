/**
 * Fixed-window rate limit for login attempts, kept in memory per client IP.
 * Good enough for one process. Several replicas would need a shared store
 * such as Redis.
 */
export interface RateLimitResult {
  allowed: boolean;
  /** Seconds until the window resets. */
  retryAfterS: number;
}

interface Window {
  count: number;
  resetAt: number; // milliseconds since the Unix epoch
}

const MAX_TRACKED_KEYS = 10_000;

export class LoginRateLimiter {
  private readonly windows = new Map<string, Window>();

  constructor(
    private readonly maxAttempts: number,
    private readonly windowS: number,
  ) {}

  /** Records one attempt and says whether it may proceed. */
  hit(key: string, now: number = Date.now()): RateLimitResult {
    let window = this.windows.get(key);
    if (!window || window.resetAt <= now) {
      this.prune(now);
      window = { count: 0, resetAt: now + this.windowS * 1000 };
      this.windows.set(key, window);
    }
    window.count += 1;
    return {
      allowed: window.count <= this.maxAttempts,
      retryAfterS: Math.ceil((window.resetAt - now) / 1000),
    };
  }

  /** Keeps the map bounded: drop expired windows once it grows large. */
  private prune(now: number): void {
    if (this.windows.size < MAX_TRACKED_KEYS) return;
    for (const [key, window] of this.windows) {
      if (window.resetAt <= now) this.windows.delete(key);
    }
    // Still full of live windows: start over rather than grow without limit.
    if (this.windows.size >= MAX_TRACKED_KEYS) this.windows.clear();
  }
}
