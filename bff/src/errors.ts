import { HttpException } from '@nestjs/common';

/**
 * Every error the BFF returns has the same JSON shape:
 * { statusCode, code, message }. The UI switches on `code`, never on text.
 */
export function apiError(
  statusCode: number,
  code: string,
  message: string,
): HttpException {
  return new HttpException({ statusCode, code, message }, statusCode);
}
