import { apiError } from '../errors.ts';

export interface ChatRequest {
  question: string;
  model?: string;
}

export const MAX_QUESTION_LENGTH = 1000;
const MAX_MODEL_LENGTH = 100;

/**
 * Validates the browser's body and returns a NEW object with only the
 * allowed fields. Anything else in the body (a tenant, a key, ...) is
 * dropped here and can never reach the upstream.
 */
export function parseChatRequest(body: unknown): ChatRequest {
  const invalid = (message: string) =>
    apiError(400, 'invalid_request', message);

  if (typeof body !== 'object' || body === null || Array.isArray(body)) {
    throw invalid('The body must be a JSON object.');
  }
  const { question, model } = body as Record<string, unknown>;

  if (typeof question !== 'string' || question.trim().length === 0) {
    throw invalid('question is required.');
  }
  if (question.length > MAX_QUESTION_LENGTH) {
    throw invalid(
      `question must be at most ${MAX_QUESTION_LENGTH} characters.`,
    );
  }
  if (model === undefined || model === null || model === '') {
    return { question };
  }
  if (typeof model !== 'string' || model.length > MAX_MODEL_LENGTH) {
    throw invalid(
      `model must be a string of at most ${MAX_MODEL_LENGTH} characters.`,
    );
  }
  return { question, model };
}
