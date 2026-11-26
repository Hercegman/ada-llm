// Chat UI for the Ada BFF. Plain browser JavaScript, no framework.
// Text from the server is always written with textContent, never innerHTML,
// so it cannot inject markup.
import { readSse } from './sse.js';

const $ = (id) => document.getElementById(id);

const el = {
  session: $('session'),
  who: $('who'),
  logout: $('logout'),
  loginForm: $('login-form'),
  username: $('username'),
  password: $('password'),
  loginError: $('login-error'),
  chat: $('chat'),
  chatForm: $('chat-form'),
  question: $('question'),
  ask: $('ask'),
  stop: $('stop'),
  result: $('result'),
  badges: $('badges'),
  notice: $('notice'),
  answer: $('answer'),
  sources: $('sources'),
  sourcesTitle: $('sources-title'),
  sourcesList: $('sources-list'),
  meta: $('meta'),
};

const REFUSAL_REASONS = {
  blocked_input: 'The question was blocked by the input filter.',
  no_context: 'No relevant sources were found for this question.',
  model_refused: 'The model declined to answer.',
};

/** The AbortController of the request in flight, if any. */
let inFlight = null;

// ---------- small DOM helpers ----------

function show(node, visible) {
  node.hidden = !visible;
}

function setNotice(text, isError) {
  el.notice.textContent = text;
  el.notice.classList.toggle('error', isError);
  show(el.notice, text !== '');
}

function addBadge(text, kind) {
  const badge = document.createElement('li');
  badge.className = `badge ${kind}`;
  badge.textContent = text;
  el.badges.append(badge);
}

function parseJson(text) {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/** Reads the BFF error body: { statusCode, code, message }. */
async function readError(response) {
  const body = parseJson(await response.text());
  return {
    code: typeof body?.code === 'string' ? body.code : '',
    message:
      typeof body?.message === 'string'
        ? body.message
        : `Request failed (${response.status}).`,
  };
}

function postJson(url, body, signal) {
  return fetch(url, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
}

// ---------- session ----------

function showLoggedIn(me) {
  el.who.textContent = `${me.username} (${me.tenant})`;
  show(el.session, true);
  show(el.loginForm, false);
  show(el.chat, true);
  el.question.focus();
}

function showLoggedOut(message = '') {
  inFlight?.abort();
  show(el.session, false);
  show(el.chat, false);
  show(el.result, false);
  show(el.loginForm, true);
  el.loginError.textContent = message;
  show(el.loginError, message !== '');
  el.username.focus();
}

el.loginForm.addEventListener('submit', async (submit) => {
  submit.preventDefault();
  show(el.loginError, false);
  try {
    const response = await postJson('/api/login', {
      username: el.username.value,
      password: el.password.value,
    });
    el.password.value = '';
    if (!response.ok) return showLoggedOut((await readError(response)).message);
    showLoggedIn(await response.json());
  } catch {
    showLoggedOut('Cannot reach the server.');
  }
});

el.logout.addEventListener('click', async () => {
  await fetch('/api/logout', { method: 'POST' }).catch(() => undefined);
  showLoggedOut();
});

// ---------- rendering an answer ----------

function resetResult() {
  el.badges.replaceChildren();
  el.answer.textContent = '';
  el.sourcesList.replaceChildren();
  el.meta.textContent = '';
  show(el.sources, false);
  setNotice('', false);
  show(el.result, true);
}

/** Only http(s) links become clickable, so a javascript: URL cannot run. */
function safeHref(url) {
  try {
    const parsed = new URL(url);
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

function renderSources(title, sources) {
  el.sourcesTitle.textContent = title;
  el.sourcesList.replaceChildren();
  for (const source of Array.isArray(sources) ? sources : []) {
    const item = document.createElement('li');
    // Keep the number the answer cites, for example [2].
    if (Number.isInteger(source.n)) item.value = source.n;
    const label = String(source.title ?? source.source_id ?? 'Untitled');
    const href = safeHref(source.source_url);
    if (href) {
      const link = document.createElement('a');
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = label;
      item.append(link);
    } else {
      item.textContent = label;
    }
    el.sourcesList.append(item);
  }
  show(el.sources, el.sourcesList.childElementCount > 0);
}

function renderDone(done) {
  // The final answer is authoritative (a cached answer may send no tokens).
  if (typeof done.answer === 'string') el.answer.textContent = done.answer;
  renderSources('Citations', done.citations);

  if (done.blocked) addBadge('Blocked', 'bad');
  if (done.refused) addBadge('Refused', 'warn');
  if (done.grounded === true) addBadge('Grounded', 'ok');
  if (done.grounded === false) addBadge('Not grounded', 'warn');

  if (done.refused || done.blocked) {
    setNotice(
      REFUSAL_REASONS[done.refusal_reason] ?? 'The request was refused.',
      Boolean(done.blocked),
    );
  } else if (done.grounded === false) {
    setNotice(
      'This answer is not fully supported by the cited sources. Check it before relying on it.',
      false,
    );
  }

  const usage = done.usage ?? {};
  const meta = [
    `model: ${done.model ?? 'unknown'}`,
    `prompt: ${done.prompt_version ?? 'unknown'}`,
    done.cached ? 'cached' : 'not cached',
    `tokens: ${usage.input_tokens ?? '?'} in, ${usage.output_tokens ?? '?'} out` +
      (usage.estimated ? ' (estimated)' : ''),
  ];
  if (typeof done.support === 'number') {
    meta.push(`support: ${done.support.toFixed(2)}`);
  }
  el.meta.textContent = meta.join(' | ');
}

function renderError(message) {
  addBadge('Error', 'bad');
  setNotice(message, true);
}

// ---------- asking a question ----------

function setBusy(busy) {
  el.ask.disabled = busy;
  el.stop.disabled = !busy;
  el.result.classList.toggle('streaming', busy);
}

async function ask(question) {
  const controller = new AbortController();
  inFlight = controller;
  resetResult();
  setBusy(true);
  let finished = false; // true once a done or error event arrived

  try {
    const response = await postJson(
      '/api/chat',
      { question },
      controller.signal,
    );
    if (!response.ok) {
      const error = await readError(response);
      if (error.code === 'session_required')
        return showLoggedOut(error.message);
      return renderError(error.message);
    }

    await readSse(response, (event, raw) => {
      const data = parseJson(raw);
      if (data === null) return; // ignore a damaged frame
      if (event === 'sources') renderSources('Sources', data.sources);
      else if (event === 'token') el.answer.append(String(data.text ?? ''));
      else if (event === 'done') {
        finished = true;
        renderDone(data);
      } else if (event === 'error') {
        finished = true;
        renderError(String(data.message ?? 'The service failed.'));
      }
    });
    if (!finished) renderError('The answer ended unexpectedly.');
  } catch {
    if (controller.signal.aborted) {
      addBadge('Stopped', 'warn');
    } else {
      renderError('The connection was lost.');
    }
  } finally {
    setBusy(false);
    if (inFlight === controller) inFlight = null;
  }
}

el.chatForm.addEventListener('submit', (submit) => {
  submit.preventDefault();
  const question = el.question.value.trim();
  if (question && !inFlight) void ask(question);
});

// Enter sends, Shift+Enter adds a new line.
el.question.addEventListener('keydown', (key) => {
  if (key.key === 'Enter' && !key.shiftKey) {
    key.preventDefault();
    el.chatForm.requestSubmit();
  }
});

// Aborting the fetch closes the connection. The BFF then aborts the
// upstream request too.
el.stop.addEventListener('click', () => inFlight?.abort());

// ---------- start ----------

try {
  const response = await fetch('/api/me');
  if (response.ok) showLoggedIn(await response.json());
  else showLoggedOut();
} catch {
  showLoggedOut('Cannot reach the server.');
}
