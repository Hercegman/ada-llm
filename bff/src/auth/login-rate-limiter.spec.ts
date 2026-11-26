import { LoginRateLimiter } from './login-rate-limiter.ts';

describe('LoginRateLimiter', () => {
  it('allows the configured number of attempts per window', () => {
    const limiter = new LoginRateLimiter(2, 60);
    expect(limiter.hit('1.1.1.1', 0).allowed).toBe(true);
    expect(limiter.hit('1.1.1.1', 1000).allowed).toBe(true);
    expect(limiter.hit('1.1.1.1', 2000)).toEqual({
      allowed: false,
      retryAfterS: 58,
    });
  });

  it('tracks each IP separately', () => {
    const limiter = new LoginRateLimiter(1, 60);
    expect(limiter.hit('1.1.1.1', 0).allowed).toBe(true);
    expect(limiter.hit('2.2.2.2', 0).allowed).toBe(true);
    expect(limiter.hit('1.1.1.1', 0).allowed).toBe(false);
  });

  it('starts a new window after the old one ends', () => {
    const limiter = new LoginRateLimiter(1, 60);
    limiter.hit('1.1.1.1', 0);
    expect(limiter.hit('1.1.1.1', 59_999).allowed).toBe(false);
    expect(limiter.hit('1.1.1.1', 60_000).allowed).toBe(true);
  });
});
