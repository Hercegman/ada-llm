// Chat UI for the Ada BFF. Plain browser JavaScript, no framework.
// Text from the server is always written with textContent, never innerHTML,
// so it cannot inject markup.
import { readSse } from './sse.js';

const $ = (id) => document.getElementById(id);

const el = {
  login: $('login'),
  loginForm: $('login-form'),
  username: $('username'),
  password: $('password'),
  loginError: $('login-error'),
  desk: $('desk'),
  tenant: $('tenant'),
  who: $('who'),
  model: $('model'),
  clear: $('clear'),
  logout: $('logout'),
  thread: $('thread'),
  empty: $('empty'),
  examples: $('examples'),
  composer: $('composer'),
  question: $('question'),
  count: $('count'),
  send: $('send'),
  stop: $('stop'),
  railHeading: $('rail-heading'),
  railCount: $('rail-count'),
  railEmpty: $('rail-empty'),
  railList: $('rail-list'),
};

const MAX_QUESTION = 1000;

const REFUSALS = {
  blocked_input: [
    'Blocked',
    'bad',
    'The question was stopped by the input filter.',
  ],
  no_context: [
    'No answer',
    'warn',
    'Nothing in the catalogue matches this question.',
  ],
  model_refused: [
    'No answer',
    'warn',
    'The sources found do not answer this question.',
  ],
};

const EXAMPLES = {
  series: [
    'Which series is about a town sealed under a transparent dome?',
    'Is there a show about a billionaire who returns from a remote island?',
    'Find me a science fiction drama about a machine that predicts crimes.',
  ],
  movies: [
    'Which film follows a detective hunting a killer through a rainy city?',
    'Is there a movie about a heist that goes wrong in its last minutes?',
    'Find a war film told from the point of view of a submarine crew.',
  ],
  any: [
    'What do you have about time travel?',
    'Recommend something about a family secret.',
    'Which titles are set in space?',
  ],
};

/** The request in flight, if any: { controller, turn }. */
let inFlight = null;
/** The turn whose sources the rail shows. */
let selected = null;

// ---------- small helpers ----------

function show(node, visible) {
  node.hidden = !visible;
}

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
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

/** Only http(s) links become clickable, so a javascript: URL cannot run. */
function safeHref(url) {
  try {
    const parsed = new URL(url);
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

function seconds(ms) {
  return `${(ms / 1000).toFixed(1)} s`;
}

// ---------- session ----------

function renderExamples(tenant) {
  const kind = tenant.includes('series')
    ? 'series'
    : tenant.includes('movie')
      ? 'movies'
      : 'any';
  el.examples.replaceChildren(
    ...EXAMPLES[kind].map((text) => {
      const item = make('li');
      const button = make('button', '', text);
      button.type = 'button';
      button.addEventListener('click', () => {
        el.question.value = text;
        el.composer.requestSubmit();
      });
      item.append(button);
      return item;
    }),
  );
}

function showDesk(me) {
  el.tenant.textContent = me.tenant;
  el.who.textContent = me.username;
  renderExamples(me.tenant);
  show(el.login, false);
  show(el.desk, true);
  fitComposer(); // needs a visible box to measure
  el.question.focus();
}

function showLogin(message = '') {
  inFlight?.controller.abort();
  clearThread();
  show(el.desk, false);
  show(el.login, true);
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
    if (!response.ok) return showLogin((await readError(response)).message);
    showDesk(await response.json());
  } catch {
    showLogin('Cannot reach the server.');
  }
});

el.logout.addEventListener('click', async () => {
  await fetch('/api/logout', { method: 'POST' }).catch(() => undefined);
  showLogin();
});

// ---------- sources rail ----------

function renderRail(turn) {
  selected = turn;
  for (const node of el.thread.querySelectorAll('.turn')) {
    node.classList.toggle(
      'is-selected',
      node === turn?.node && el.thread.children.length > 2,
    );
  }
  const sources = turn?.sources ?? [];
  const cited = new Set(turn?.cited ?? []);
  el.railList.replaceChildren(
    ...sources.map((source) => {
      const item = make('li', 'source');
      item.dataset.n = String(source.n);
      item.classList.toggle('is-cited', cited.has(source.n));
      item.append(make('span', 'source-n', String(source.n).padStart(2, '0')));

      const label = String(source.title ?? source.source_id ?? 'Untitled');
      const href = safeHref(source.source_url);
      const title = make(href ? 'a' : 'span', 'source-title', label);
      if (href) {
        title.href = href;
        title.target = '_blank';
        title.rel = 'noopener noreferrer';
      }
      const part = Number.isInteger(source.chunk_index)
        ? ` · part ${source.chunk_index + 1}`
        : '';
      item.append(
        title,
        make('span', 'source-meta', `row ${source.source_id ?? '?'}${part}`),
      );
      return item;
    }),
  );
  el.railList.classList.toggle(
    'is-settled',
    Boolean(turn?.settled) && cited.size > 0,
  );
  show(el.railEmpty, sources.length === 0);
  el.railCount.textContent = sources.length
    ? `${cited.size ? `${cited.size} cited · ` : ''}${sources.length} found`
    : '';
}

/** Lights up source n in the rail and the matching chips in the answer. */
function lightSource(turn, n, on) {
  if (selected !== turn) renderRail(turn);
  el.railList.querySelector(`[data-n="${n}"]`)?.classList.toggle('is-lit', on);
  for (const chip of turn.node.querySelectorAll(`.cite[data-n="${n}"]`)) {
    chip.classList.toggle('is-lit', on);
  }
}

// ---------- a turn: one question and its answer ----------

function clearThread() {
  el.thread.replaceChildren(el.empty);
  show(el.empty, true);
  renderRail(null);
}

el.clear.addEventListener('click', () => {
  inFlight?.controller.abort();
  clearThread();
  el.question.focus();
});

function createTurn(question) {
  const node = make('article', 'turn streaming');
  const head = make('h2', 'turn-q');
  const pick = make('button', '', question);
  pick.type = 'button';
  pick.title = 'Show the sources of this answer';
  head.append(pick);

  const status = make('p', 'status');
  status.setAttribute('role', 'status');
  const phase = make('span', '', 'Searching the catalogue');
  const clock = make('span', 'clock', '0.0 s');
  status.append(make('span', 'pulse'), phase, clock);

  const answer = make('p', 'answer');
  answer.setAttribute('aria-live', 'polite');
  node.append(head, status, answer);

  const turn = {
    node,
    answer,
    status,
    phase,
    clock,
    text: '',
    sources: [],
    cited: [],
    settled: false,
    started: performance.now(),
    firstToken: null,
    timer: 0,
    frame: 0,
  };
  pick.addEventListener('click', () => renderRail(turn));
  turn.timer = setInterval(() => {
    clock.textContent = seconds(performance.now() - turn.started);
  }, 100);

  show(el.empty, false);
  el.thread.append(node);
  return turn;
}

/** Writes the answer text, turning [1] style citations into chips. */
function paintAnswer(turn) {
  turn.frame = 0;
  const known = new Set(turn.sources.map((source) => source.n));
  const parts = [];
  let last = 0;
  for (const match of turn.text.matchAll(/\[(\d{1,2})\]/g)) {
    const n = Number(match[1]);
    if (!known.has(n)) continue; // not a real source: leave it as plain text
    parts.push(turn.text.slice(last, match.index));
    const chip = make('button', 'cite', String(n));
    chip.type = 'button';
    chip.dataset.n = String(n);
    chip.title = `Source ${n}`;
    chip.addEventListener('mouseenter', () => lightSource(turn, n, true));
    chip.addEventListener('mouseleave', () => lightSource(turn, n, false));
    chip.addEventListener('focus', () => lightSource(turn, n, true));
    chip.addEventListener('blur', () => lightSource(turn, n, false));
    chip.addEventListener('click', () => {
      lightSource(turn, n, true);
      el.railList
        .querySelector(`[data-n="${n}"]`)
        ?.scrollIntoView({ block: 'nearest' });
    });
    parts.push(chip);
    last = match.index + match[0].length;
  }
  parts.push(turn.text.slice(last));
  turn.answer.replaceChildren(...parts);
  followBottom();
}

/** Repaint at most once per frame, however fast the tokens arrive. */
function schedulePaint(turn) {
  if (!turn.frame) turn.frame = requestAnimationFrame(() => paintAnswer(turn));
}

/** Keep the newest text in view, unless the reader scrolled up on purpose. */
function followBottom() {
  const gap =
    el.thread.scrollHeight - el.thread.scrollTop - el.thread.clientHeight;
  if (gap < 160) el.thread.scrollTop = el.thread.scrollHeight;
}

function addVerdict(turn, label, kind, note) {
  turn.node.append(make('span', `verdict ${kind}`, label));
  if (note) turn.node.append(make('p', 'verdict-note', note));
}

function addMeta(turn, entries) {
  const meta = make('p', 'meta');
  for (const [name, value] of entries) {
    const entry = make('span', '', `${name} `);
    entry.append(make('b', '', value));
    meta.append(entry);
  }
  turn.node.append(meta);
}

function settle(turn) {
  clearInterval(turn.timer);
  cancelAnimationFrame(turn.frame);
  turn.settled = true;
  turn.node.classList.remove('streaming');
  turn.status.remove();
}

function finishDone(turn, done) {
  settle(turn);
  // The final answer is authoritative (a cached answer may send no tokens).
  if (typeof done.answer === 'string') turn.text = done.answer;
  turn.cited = (Array.isArray(done.citations) ? done.citations : []).map(
    (source) => source.n,
  );
  paintAnswer(turn);

  if (done.refused || done.blocked) {
    const [label, kind, note] = REFUSALS[done.refusal_reason] ?? [
      'Withheld',
      'bad',
      'The answer failed a safety check and is not shown.',
    ];
    turn.node.classList.add(
      done.blocked || kind === 'bad' ? 'is-blocked' : 'is-refused',
    );
    addVerdict(turn, label, kind, note);
  } else if (done.grounded === false) {
    addVerdict(
      turn,
      'Unverified',
      'warn',
      'The citations do not fully back this answer. Check the sources before relying on it.',
    );
  } else if (done.grounded === true) {
    addVerdict(turn, 'Grounded', 'ok');
  }

  const usage = done.usage ?? {};
  const total = performance.now() - turn.started;
  const entries = [
    ['model', String(done.model ?? '?')],
    ['prompt', String(done.prompt_version ?? '?')],
    ['time', done.cached ? `${seconds(total)} (cached)` : seconds(total)],
  ];
  if (turn.firstToken !== null && !done.cached) {
    entries.push(['first word', seconds(turn.firstToken)]);
  }
  if (usage.input_tokens || usage.output_tokens) {
    entries.push([
      'tokens',
      `${usage.input_tokens ?? 0} in · ${usage.output_tokens ?? 0} out`,
    ]);
  }
  if (typeof done.support === 'number' && !done.refused) {
    entries.push(['support', done.support.toFixed(2)]);
  }
  if (typeof done.trace_id === 'string')
    entries.push(['trace', done.trace_id.slice(0, 12)]);
  addMeta(turn, entries);
  renderRail(turn);
  followBottom();
}

function finishError(turn, message, label = 'Error') {
  settle(turn);
  turn.node.classList.add('is-error');
  if (!turn.text) turn.answer.remove();
  addVerdict(turn, label, 'bad', message);
  addMeta(turn, [['time', seconds(performance.now() - turn.started)]]);
  renderRail(turn);
}

// ---------- asking ----------

function setBusy(busy) {
  show(el.send, !busy);
  show(el.stop, busy);
  el.question.readOnly = busy;
}

async function ask(question) {
  const controller = new AbortController();
  const turn = createTurn(question);
  inFlight = { controller, turn };
  renderRail(turn);
  setBusy(true);
  el.thread.scrollTop = el.thread.scrollHeight;
  let finished = false; // true once a done or error event arrived

  try {
    const body = el.model.value
      ? { question, model: el.model.value }
      : { question };
    const response = await postJson('/api/chat', body, controller.signal);
    if (!response.ok) {
      const error = await readError(response);
      finished = true;
      if (error.code === 'session_required') return showLogin(error.message);
      return finishError(turn, error.message);
    }

    await readSse(response, (event, raw) => {
      const data = parseJson(raw);
      if (data === null) return; // ignore a damaged frame
      if (event === 'sources') {
        turn.sources = Array.isArray(data.sources) ? data.sources : [];
        turn.phase.textContent = `Reading ${turn.sources.length} sources`;
        if (selected === turn) renderRail(turn);
      } else if (event === 'token') {
        if (turn.firstToken === null) {
          turn.firstToken = performance.now() - turn.started;
          turn.phase.textContent = 'Writing';
        }
        turn.text += String(data.text ?? '');
        schedulePaint(turn);
      } else if (event === 'done') {
        finished = true;
        finishDone(turn, data);
      } else if (event === 'error') {
        finished = true;
        finishError(turn, String(data.message ?? 'The service failed.'));
      }
    });
    if (!finished)
      finishError(turn, 'The answer ended before it was complete.');
  } catch {
    if (finished) return;
    if (controller.signal.aborted)
      finishError(turn, 'You stopped this answer.', 'Stopped');
    else finishError(turn, 'The connection was lost.');
  } finally {
    if (inFlight?.controller === controller) {
      inFlight = null;
      setBusy(false);
      el.question.focus();
    }
  }
}

// ---------- composer ----------

function fitComposer() {
  // Grow the box with the text. Set through the CSSOM, which the CSP allows.
  el.question.style.height = 'auto';
  el.question.style.height = `${el.question.scrollHeight}px`;
  const used = el.question.value.length;
  el.count.textContent = `${used} / ${MAX_QUESTION}`;
  el.count.classList.toggle('is-near', used > MAX_QUESTION * 0.9);
}

el.question.addEventListener('input', fitComposer);

el.composer.addEventListener('submit', (submit) => {
  submit.preventDefault();
  const question = el.question.value.trim();
  if (!question || inFlight) return;
  el.question.value = '';
  fitComposer();
  void ask(question);
});

// Enter sends, Shift+Enter adds a new line.
el.question.addEventListener('keydown', (key) => {
  if (key.key === 'Enter' && !key.shiftKey && !key.isComposing) {
    key.preventDefault();
    el.composer.requestSubmit();
  }
});

// Aborting the fetch closes the connection. The BFF then aborts the
// upstream request too, so the model stops generating.
el.stop.addEventListener('click', () => inFlight?.controller.abort());
document.addEventListener('keydown', (key) => {
  if (key.key === 'Escape') inFlight?.controller.abort();
});

// ---------- start ----------

fitComposer();
try {
  const response = await fetch('/api/me');
  if (response.ok) showDesk(await response.json());
  else showLogin();
} catch {
  showLogin('Cannot reach the server.');
}
