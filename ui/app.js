/* The kit's page.  It has no logic of its own about Strata: every button asks the kit to run one ./kit command
   (POST /api/run) and shows that command's output.  What it shows comes from /api/state (after each task) and
   /api/live (every few seconds).  Text from the kit is always put in as text, never as HTML. */
'use strict';
(function () {
  const $ = (id) => document.getElementById(id);

  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'for') el.htmlFor = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k in el && k !== 'list' && k !== 'form') el[k] = v;
      else el.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  async function call(method, path, body) {
    const opt = { method, credentials: 'same-origin', headers: {} };
    if (method !== 'GET') {
      opt.headers['X-Kit-UI'] = '1';
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body || {});
    }
    let res;
    try { res = await fetch(path, opt); } catch (e) {
      throw new Error('The page cannot reach the kit. Is ./kit ui still running on that machine?');
    }
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON: the status says enough */ }
    if (!res.ok) throw new Error((data && data.error) || ('The kit answered ' + res.status));
    return data;
  }

  // ---------------------------------------------------------------- small helpers
  let S = null;
  let L = { instances: [], cards: [], tasks: [] };
  let view = 'overview';
  let liveFns = [];
  const VIEWS = [['overview', 'Overview'], ['serve', 'Serve'], ['models', 'Models'], ['build', 'Build'],
    ['sync', 'Sync'], ['measure', 'Measure'], ['tasks', 'Tasks']];

  const num = (n) => Number(n).toLocaleString('en-US');
  const short = (s) => String(s || '').slice(0, 12);
  const list = (x) => (Array.isArray(x) ? x : []);
  const err = (x) => (x && !Array.isArray(x) && x.error) || '';
  function size(b) {
    if (b >= 1e9) return (b / 1e9).toFixed(2) + ' GB';
    if (b >= 1e6) return (b / 1e6).toFixed(1) + ' MB';
    return Math.max(1, Math.round(b / 1e3)) + ' kB';
  }
  function when(t) {
    if (!t) return '';
    const d = new Date(t * 1000);
    const day = d.toDateString() === new Date().toDateString() ? '' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ' ';
    return day + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }
  function took(a, b) {
    const s = Math.max(0, Math.round((b || Date.now() / 1000) - a));
    return s < 90 ? s + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : (s / 3600).toFixed(1) + ' h';
  }
  const ctxK = (c) => (!Number(c) ? '?' : Number(c) % 1048576 === 0 ? Number(c) / 1048576 + 'M' : Math.round(Number(c) / 1024) + 'K');

  function pill(kind, mark, label) {
    return h('span', { class: 'pill ' + kind }, h('span', { class: 'dot' + (mark === 'check' ? ' check' : ''), 'aria-hidden': 'true' }, mark === 'check' ? '' : mark), label);
  }
  const INST = {
    loaded: ['good', 'check', 'Running, model loaded'], loading: ['warn', '…', 'Running, loading the model'],
    starting: ['warn', '…', 'Starting'], stopped: ['bad', '!', 'Stopped: its container ended'], none: ['idle', '', 'Not started'],
  };
  const TASK = {
    done: ['good', 'check', 'Done'], failed: ['bad', '✕', 'Failed'], stopped: ['idle', '', 'Stopped'],
    lost: ['idle', '', 'Ended with the page'],
  };
  const instPill = (i) => pill(...(INST[i.state] || INST.none));
  function taskPill(t) {
    if (t.state === 'running') return h('span', { class: 'pill' }, h('span', { class: 'spin', 'aria-hidden': 'true' }), 'Running');
    return pill(...(TASK[t.state] || TASK.lost));
  }

  function card(title, sub, ...body) {
    return h('section', { class: 'card' }, h('header', null, h('h2', null, title), sub ? h('span', { class: 'sub' }, sub) : null), body);
  }
  function fact(dl, term, ...desc) { dl.append(h('dt', null, term), h('dd', null, desc)); }
  function field(label, input) { return h('label', { class: 'field' }, label, input); }
  function check(name, label, checked) {
    return h('label', { class: 'check' }, h('input', { type: 'checkbox', name, checked: !!checked }), h('span', null, label));
  }
  const val = (name) => { const el = document.querySelector('#view [name="' + name + '"]'); return el ? (el.type === 'checkbox' ? el.checked : el.value.trim()) : ''; };
  function button(label, fn, cls) { return h('button', { class: 'btn ' + (cls || ''), type: 'button', onclick: fn }, label); }
  function table(heads, rows) {
    return h('div', { class: 'scroll-x' }, h('table', null,
      h('thead', null, h('tr', null, heads.map((x) => h('th', { scope: 'col' }, x)))), h('tbody', null, rows)));
  }

  let bannerTimer = null;
  function fail(e) {
    const b = $('banner');
    b.textContent = e && e.message ? e.message : String(e);
    b.hidden = false;
    clearTimeout(bannerTimer);
    bannerTimer = setTimeout(() => { b.hidden = true; }, 12000);
  }

  function ask(title, text, yes) {
    const d = $('ask');
    $('ask-title').textContent = title;
    $('ask-text').textContent = text || '';
    $('ask-yes').textContent = yes || 'Yes';
    if (!d.showModal) return Promise.resolve(window.confirm(title + '\n\n' + (text || '')));
    return new Promise((resolve) => {
      d.returnValue = 'no';
      d.addEventListener('close', () => resolve(d.returnValue === 'yes'), { once: true });
      d.showModal();
    });
  }

  // ---------------------------------------------------------------- the output panel
  const Con = {
    id: null, run: null, next: 0,
    head(pillEl, title, cmd, stoppable) {
      $('c-pill').replaceWith(Object.assign(pillEl, { id: 'c-pill' }));
      $('c-title').textContent = title;
      $('c-cmd').textContent = cmd || '';
      $('c-cmd').hidden = !cmd;
      $('c-stop').hidden = !stoppable;
      $('console').hidden = false;
    },
    add(text) {
      const out = $('c-out');
      const stick = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
      out.append(document.createTextNode(text));
      if (out.textContent.length > 600000) out.textContent = '[the start is in out/ui/tasks/' + Con.id + '.log]\n' + out.textContent.slice(-400000);
      if (stick) out.scrollTop = out.scrollHeight;
    },
    open(task) {
      const mine = Con.run = {};
      Con.id = task.id;
      Con.next = 0;
      $('c-out').textContent = '';
      Con.head(taskPill(task), task.title, task.command, task.state === 'running');
      const loop = async () => {
        if (Con.run !== mine) return;
        let d;
        try { d = await call('GET', '/api/task/' + task.id + '?from=' + Con.next); } catch (e) { fail(e); return; }
        if (Con.run !== mine) return;
        if (d.text) Con.add(d.text);
        const more = d.next > Con.next;
        Con.next = d.next;
        Con.head(taskPill(d.task), d.task.title, d.task.command, d.task.state === 'running');
        if (d.task.state === 'running' || more) { setTimeout(loop, more ? 150 : 800); return; }
        if (d.task.exit !== null && d.task.exit !== 0 && d.task.state === 'failed') Con.add('\n[the command ended with exit code ' + d.task.exit + ']\n');
        ended(task.id);
      };
      loop();
    },
    text(title, sub, text) {
      Con.run = {};
      Con.id = null;
      $('c-out').textContent = text;
      Con.head(h('span', { class: 'pill' }), title, sub, false);
      $('c-out').scrollTop = 0;
    },
  };

  async function go(action, params, question) {
    if (question && !(await ask(question[0], question[1], question[2]))) return;
    try {
      const t = await call('POST', '/api/run', { action, params: params || {} });
      seenRunning.add(t.id);
      Con.open(t);
      loadLive();
    } catch (e) { fail(e); }
  }

  // ---------------------------------------------------------------- data
  async function loadState() { S = await call('GET', '/api/state'); }
  async function loadLive() {
    try { L = await call('GET', '/api/live'); } catch (e) { fail(e); return; }
    tick();
  }
  // A task that ended may have changed what the page shows: read it again, once per task.
  const seenRunning = new Set();
  const refreshed = new Set();
  function ended(id) {
    if (!seenRunning.has(id) || refreshed.has(id)) return;
    refreshed.add(id);
    afterTask();
  }
  async function afterTask() {
    try { await loadState(); } catch (e) { fail(e); }
    await loadLive();
    render();
  }

  function tick() {
    const running = list(L.tasks).filter((t) => t.state === 'running');
    for (const t of running) seenRunning.add(t.id);
    for (const t of list(L.tasks)) if (t.state !== 'running') ended(t.id);
    const chip = $('taskchip');
    chip.hidden = !running.length;
    if (running.length) {
      chip.replaceChildren(h('span', { class: 'spin', 'aria-hidden': 'true' }),
        h('span', null, running[0].title + (running.length > 1 ? ' and ' + (running.length - 1) + ' more' : '')));
      chip.onclick = () => Con.open(running[0]);
    }
    for (const fn of liveFns) fn();
  }

  // ---------------------------------------------------------------- views
  function head(title, lead) { return h('div', null, h('h1', null, title), lead ? h('p', { class: 'lead' }, lead) : null); }
  const errNote = (x) => h('p', { class: 'note error-note' }, x);

  function cardsLive(box) {
    liveFns.push(() => {
      if (err(L.cards)) { box.replaceChildren(errNote(err(L.cards))); return; }
      const cards = list(L.cards);
      if (!cards.length) { box.replaceChildren(h('p', { class: 'note' }, 'No NVIDIA cards answer on this machine.')); return; }
      const grid = h('div', { class: 'meters' });
      for (const c of cards) {
        const pct = c.total ? Math.min(100, 100 * c.used / c.total) : 0;
        const bar = h('i');
        bar.style.width = pct.toFixed(1) + '%';
        grid.append(h('span', null, 'Card ' + c.index, h('span', { class: 'muted' }, '  ' + c.name + '  ·  ' + (c.by || 'free'))),
          h('div', { class: 'meter', role: 'meter', 'aria-valuemin': '0', 'aria-valuemax': String(c.total), 'aria-valuenow': String(c.used),
            'aria-label': 'Memory in use on card ' + c.index, title: num(c.total - c.used) + ' MiB free' }, bar),
          h('span', { class: 'fig' }, num(c.used) + ' of ' + num(c.total) + ' MiB', c.busy === null ? '' : h('small', null, '  ·  ' + c.busy + '% busy')));
      }
      box.replaceChildren(grid);
    });
  }

  // Which cards an engine gets.  sizes: how many cards each engine has, [3] for one engine, [1, 3] for a router.
  const cardNumbers = (n) => { const have = list(L.cards).map((c) => c.index); return have.length ? have : Array.from({ length: Math.max(4, n) }, (_, i) => i); };
  const heldBy = (card, me) => { const c = list(L.cards).find((x) => x.index === card); return c && c.by && c.by !== me ? c.by : ''; };
  function pick(from, n) {                         // every way to take n of these cards
    if (n === 0) return [[]];
    return from.flatMap((c, i) => pick(from.slice(i + 1), n - 1).map((rest) => [c, ...rest]));
  }
  function cardChoices(sizes) {                    // as ./kit takes them: '1,2,3', for a router '3+0,1,2'
    const go1 = (from, left, before) => {
      if (!left.length) return [''];
      return pick(from, left[0]).filter((g) => !(before && before.length === g.length && g[0] < before[0]))      // two engines of one size: one order is enough
        .flatMap((g) => go1(from.filter((c) => !g.includes(c)), left.slice(1), g).map((rest) => g.join(',') + (rest ? '+' + rest : '')));
    };
    const total = sizes.reduce((a, b) => a + b, 0);
    return cardNumbers(total).length > 8 ? [] : go1(cardNumbers(total), sizes, null);
  }
  const freeCards = (me) => list(L.cards).map((c) => c.index).filter((c) => !heldBy(c, me));
  function cardLabel(v, sizes, me) {
    const total = sizes.reduce((a, b) => a + b, 0);
    if (v === 'auto') {
      if (!list(L.cards).length) return 'Automatic: free cards when it starts';
      const free = freeCards(me);
      return 'Automatic: free cards when it starts (now ' + (free.length >= total ? free.slice(0, total).join(',') : free.length + ' free, needs ' + total) + ')';
    }
    const by = new Map();                           // who holds which of them
    for (const c of v.split(/[+,]/).map(Number).sort((x, y) => x - y)) { const who = heldBy(c, me); if (who) by.set(who, [...(by.get(who) || []), c]); }
    const busy = Array.from(by, ([who, cards]) => (total === 1 ? '' : cards.join(',') + ' ') + 'in use by ' + who).join('; ');
    const names = sizes.length > 1 ? v.split('+').map((g, i) => 'engine ' + i + ' on ' + g).join(' | ') : (total === 1 ? 'Card ' : 'Cards ') + v;
    const mine = me && v.split(/[+,]/).some((c) => (list(L.cards).find((x) => x.index === Number(c)) || {}).by === me);
    return names + (busy ? '   (' + busy + ')' : mine ? '   (in use by this one)' : list(L.cards).length ? '   (free)' : '');
  }
  function fillCards(sel, sizes, value, me) {       // value: what is chosen; it stays in the list whatever the cards do
    const all = ['auto', ...cardChoices(sizes)];
    if (value && !all.includes(value)) all.push(value);
    if (Array.from(sel.options).map((o) => o.value).join() !== all.join()) sel.replaceChildren(...all.map((v) => h('option', { value: v })));
    for (const o of sel.options) { const t = cardLabel(o.value, sizes, me); if (o.textContent !== t) o.textContent = t; }
    if (value) sel.value = value;
  }

  // The context of a request and the requests at once: the usual values, and what is set already.
  const CONTEXTS = [8, 16, 32, 64, 96, 128, 192, 256, 512, 1024].map((k) => k * 1024);
  const PARALLEL = [1, 2, 3, 4, 5, 6, 7, 8, 12, 16];
  function fillSizes(ctxSel, parSel, ctx, par) {
    const put = (sel, usual, value, text) => {
      const all = usual.includes(value) || !value ? usual : [...usual, value].sort((a, b) => a - b);
      if (Array.from(sel.options).map((o) => o.value).join() !== all.join()) sel.replaceChildren(...all.map((v) => h('option', { value: String(v) }, text(v))));
      if (value) sel.value = String(value);
    };
    put(ctxSel, CONTEXTS, Number(ctx), (v) => ctxK(v) + ' tokens');
    put(parSel, PARALLEL, Number(par), (v) => String(v));
  }
  function sizeText(recipe, size, own) {           // own: the recipe's setting for this variant or layout
    const r = list(S.recipes).find((x) => x.name === recipe);
    const m = r && r.request_memory;
    if (!m) return '';
    const gib = ([ctx, par]) => (ctx * m.bytes_per_token + m.bytes_fixed) * par / 1073741824;
    const more = own ? gib(size) - gib(own) : 0;
    return 'Conversations take up to ' + gib(size).toFixed(1) + ' GiB of card memory in each engine (' + size[1] + ' × ' + ctxK(size[0]) + ').' +
      (more > 0.05 ? ' That is ' + more.toFixed(1) + " GiB more than the recipe's " + own[1] + ' × ' + ctxK(own[0]) +
        ': if it does not fit, the engine runs fewer requests at once or keeps experts in system memory, which is slower. The start says so.' : '');
  }
  function ownSize(recipe, variant, layout) {
    const r = list(S.recipes).find((x) => x.name === recipe) || {};
    const v = ((layout ? r.layouts : r.variants) || []).find((x) => x.name === (layout || variant));
    return v && v.size;
  }

  function cardsText(i) {
    const many = (s) => (String(s).split(/[+,]/).length === 1 ? 'card ' : 'cards ') + s;
    if (i.on && i.on !== 'none') return 'runs on ' + many(i.on);
    return i.cards === 'auto' ? list(i.sizes).reduce((a, b) => a + b, 0) + ' free card(s), chosen at start' : 'host ' + many(i.cards || '?');
  }

  function instLine(i) {
    const what = i.layout ? 'router ' + i.layout : (i.variant || 'config');
    return [i.recipe || 'no recipe', what, i.engines + (i.engines > 1 ? ' engines' : ' engine'),
      cardsText(i), 'port ' + (i.port || '?'),
      (i.parallel || '?') + ' at once', 'context ' + ctxK(i.context), 'release ' + (i.release || '?')].join('\u00a0\u00a0\u00b7 ');
  }

  function vOverview() {
    const facts = h('dl', { class: 'facts' });
    fact(facts, 'This machine', S.role === 'server' ? 'Server: has the cards, runs the releases' : 'Laptop: has the network, builds', h('span', { class: 'muted' }, '  ·  ' + S.host));
    if (err(S.kit)) fact(facts, 'Kit', errNote(err(S.kit)));
    else fact(facts, 'Kit', h('code', null, short(S.kit.commit)), '  ' + S.kit.subject, S.kit.changed ? h('span', { class: 'muted' }, '  ·  ' + S.kit.changed + ' changed file(s) not committed') : null);
    if (err(S.source)) fact(facts, 'Strata', errNote(err(S.source)));
    else {
      const ap = S.source.applied;
      fact(facts, 'Strata', S.source.describe + ' ', h('code', null, short(S.source.pin)), '  ·  ' + S.source.patches.length + ' A16 patches  ·  applied tree: ' +
        (!ap ? 'none yet' : ap.current ? 'current' : 'old, apply again'));
    }
    const rel = S.releases;
    if (err(rel)) fact(facts, 'Release', errNote(err(rel)));
    else {
      const cur = rel.rows.find((r) => r.current);
      fact(facts, 'Release', (rel.current || '?') + '  ·  ', cur ? 'built here, engines: ' + cur.engines.join(', ') : 'not built here');
    }
    if (err(S.images)) fact(facts, 'Images', errNote(err(S.images)));
    else fact(facts, 'Images', S.images.map((i) => i.kind + ' image: ' + (i.here ? 'here' : 'not here')).join('  ·  '));
    fact(facts, 'Folders', 'models ', h('code', null, S.paths.models), '  data ', h('code', null, S.paths.data));

    const cards = h('div');
    cardsLive(cards);
    const insts = h('div');
    liveFns.push(() => {
      if (err(L.instances)) { insts.replaceChildren(errNote(err(L.instances))); return; }
      const rows = list(L.instances);
      if (!rows.length) { insts.replaceChildren(h('p', { class: 'note' }, 'No config yet. Make one under Serve.')); return; }
      insts.replaceChildren(table(['Instance', 'State', 'What it is'], rows.map((i) => h('tr', null,
        h('td', null, h('strong', null, i.name)), h('td', null, instPill(i)), h('td', { class: 'muted' }, instLine(i))))));
    });
    return [head('Overview', 'What is on this machine and what runs. Every button on these pages runs one ./kit command and shows its output below.'),
      card('This machine', null, facts, h('div', { class: 'row' }, button('Check this machine', () => go('doctor'), 'primary'),
        h('span', { class: 'note' }, 'Looks at podman, the images, the cards, the driver and the disk. Changes nothing.'))),
      card('Cards', 'memory in use', cards),
      card('Instances', null, insts, h('div', { class: 'row' }, button('Go to Serve', () => show('serve'))))];
  }

  function vServe() {
    const box = h('div');
    let shown = null;
    const build = () => {
      const rows = list(L.instances);
      shown = rows.map((i) => i.name).join('|');
      if (err(L.instances)) { box.replaceChildren(errNote(err(L.instances))); return; }
      if (!rows.length) { box.replaceChildren(h('p', { class: 'note' }, 'No config yet. Write one below.')); return; }
      const rels = err(S.releases) ? [] : S.releases.rows.map((r) => r.name);
      box.replaceChildren(...rows.map((i) => {
        const n = i.name;
        const st = h('span');
        const runs = h('span', { class: 'muted' });
        st.dataset.inst = n;
        st._runs = runs;
        const start = () => go('serve.start', { instance: n, mock: val('s-mock-' + n), replace: val('s-replace-' + n), force: val('s-force-' + n),
          no_wait: val('s-nowait-' + n), restart: val('s-restart-' + n), release: val('s-release-' + n),
          gpus: cardSel.value === st._cards ? '' : cardSel.value,         // (what is changed here is written into the config)
          context: ctxSel.value === String(st._size[0]) ? '' : ctxSel.value, parallel: parSel.value === String(st._size[1]) ? '' : parSel.value });
        const ctxSel = h('select', { name: 's-ctx-' + n });
        const parSel = h('select', { name: 's-par-' + n });
        const sizeLine = h('div', { class: 'note' });
        st._size = [Number(i.context), Number(i.parallel)];
        fillSizes(ctxSel, parSel, ...st._size);
        const showSize = () => {
          const now = [Number(ctxSel.value), Number(parSel.value)];
          sizeLine.textContent = now.join() === st._size.join() ? '' : 'From the next start. ' + sizeText(i.recipe, now, ownSize(i.recipe, i.variant, i.layout));
        };
        ctxSel.onchange = parSel.onchange = showSize;
        st._sizes = (x) => {                        // the config changed: follow it, except where a choice waits for its start
          const now = [Number(x.context), Number(x.parallel)];
          if (now.join() !== st._size.join()) {
            fillSizes(ctxSel, parSel, Number(ctxSel.value) === st._size[0] ? now[0] : Number(ctxSel.value), Number(parSel.value) === st._size[1] ? now[1] : Number(parSel.value));
            st._size = now;
          }
          showSize();
        };
        const cardSel = h('select', { name: 's-cards-' + n });
        st._cards = i.cards;
        st._sel = cardSel;
        fillCards(cardSel, list(i.sizes), i.cards, n);
        const line = h('div', { class: 'note' }, instLine(i));
        st._line = line;
        const del = button('Delete', () => go('serve.delete', { instance: n }, ['Delete ' + n + '?',
          'Its config (with your changes to it), its logs and its measured profile are deleted. This cannot be undone. The model, its prepared files and the results of rounds stay.', 'Delete it']), 'danger');
        st._del = del;
        return h('div', { class: 'inst' },
          h('div', { class: 'row' }, h('span', { class: 'name' }, n), st, runs),
          line,
          h('div', { class: 'row cards' }, h('label', { class: 'row' }, h('span', { class: 'muted' }, 'Cards'), cardSel),
            h('label', { class: 'row' }, h('span', { class: 'muted' }, 'Context'), ctxSel),
            h('label', { class: 'row' }, h('span', { class: 'muted' }, i.engines > 1 ? 'At once, each engine' : 'Requests at once'), parSel)),
          sizeLine,
          h('div', { class: 'row' }, button('Start', start, 'primary'),
            button('Stop', () => go('serve.stop', { instance: n }, ['Stop ' + n + '?', 'Requests that are running are cut off. The config, the logs and the prepared files stay.', 'Stop it']), 'danger'),
            button('Plan', () => go('serve.plan', { instance: n, release: val('s-release-' + n) })),
            button('Logs', () => go('serve.logs', { instance: n, n: 200 })), del),
          h('details', null, h('summary', null, 'Start options'),
            h('div', { class: 'form' },
              field('Release', h('select', { name: 's-release-' + n }, h('option', { value: '' }, "the config's (" + (i.release || 'current') + ')'), rels.map((r) => h('option', { value: r }, r)))),
              field('If it ends by itself', h('select', { name: 's-restart-' + n }, h('option', { value: '' }, 'leave it stopped'),
                h('option', { value: 'on-failure:3' }, 'start again after a failure, 3 times'), h('option', { value: 'unless-stopped' }, 'always start again'))),
              h('div', { class: 'full' }, check('s-mock-' + n, 'Mock engine: no cards, no model. Tries the config and the server only.')),
              h('div', { class: 'full' }, check('s-replace-' + n, 'Replace the instance of this name if it runs')),
              h('div', { class: 'full' }, check('s-force-' + n, 'Start even when its cards hold memory already')),
              h('div', { class: 'full' }, check('s-nowait-' + n, 'Do not wait until the model is loaded')))));
      }));
    };
    build();
    liveFns.push(() => {
      if (list(L.instances).map((i) => i.name).join('|') !== shown) { keep(build); }
      for (const st of box.querySelectorAll('[data-inst]')) {
        const i = list(L.instances).find((x) => x.name === st.dataset.inst);
        if (!i) continue;
        st.replaceChildren(instPill(i));
        const chosen = st._sel.value === st._cards ? i.cards : st._sel.value;       // a choice not started yet stays
        st._cards = i.cards;
        fillCards(st._sel, list(i.sizes), chosen, i.name);
        st._line.textContent = instLine(i);
        st._sizes(i);
        st._del.disabled = !(i.state === 'none' || i.state === 'stopped');
        st._del.title = st._del.disabled ? 'It runs. Stop it first.' : '';
        st._runs.textContent = i.status ? i.status + (i.runs ? ', release ' + i.runs : '') : '';
      }
    });

    // a new config from a recipe
    const recipes = list(S.recipes);
    const which = h('select', { name: 'nc-which' });
    const about = h('p', { class: 'note full' });
    const recipeSel = h('select', { name: 'nc-recipe' }, recipes.map((r) => h('option', { value: r.name }, r.name)));
    const kindSel = h('select', { name: 'nc-kind' }, h('option', { value: 'variant' }, 'One engine'), h('option', { value: 'layout' }, 'Router: several engines behind one port'));
    const cardsIn = h('select', { name: 'nc-cards' });
    const fit = h('p', { class: 'note full' });
    const ncCtx = h('select', { name: 'nc-ctx' });
    const ncPar = h('select', { name: 'nc-par' });
    const sizeFit = h('p', { class: 'note full' });
    const own = () => ownSize(recipeSel.value, which.value, kindSel.value === 'layout' ? which.value : '') || [0, 0];
    const showSizes = () => { sizeFit.textContent = sizeText(recipeSel.value, [Number(ncCtx.value), Number(ncPar.value)], own()); };
    ncCtx.onchange = ncPar.onchange = showSizes;
    const sizesNow = () => {
      const r = recipes.find((x) => x.name === recipeSel.value) || {};
      const size = (n) => ((r.variants || []).find((v) => v.name === n) || {}).cards || 1;
      const lay = (r.layouts || []).find((x) => x.name === which.value);
      return kindSel.value === 'layout' ? (lay ? lay.engines.map(size) : [1]) : [size(which.value)];
    };
    const showCards = (value) => {
      const sizes = sizesNow();
      fillCards(cardsIn, sizes, value, '');
      const need = sizes.reduce((a, b) => a + b, 0);
      const free = freeCards('');
      fit.textContent = !list(L.cards).length ? '' : 'Free now: ' + (free.length ? (free.length === 1 ? 'card ' : 'cards ') + free.join(', ') : 'no card') + '. This needs ' + need +
        (free.length >= need ? '.' : ': you can write it now, and start it when enough cards are free.');
    };
    const portIn = h('input', { type: 'number', name: 'nc-port', min: '1024', max: '65535' });
    const fill = (keepChoice) => {
      const r = recipes.find((x) => x.name === recipeSel.value);
      if (!r) return;
      const items = kindSel.value === 'layout' ? r.layouts : r.variants;
      const before = which.value;
      which.replaceChildren(...items.map((v) => h('option', { value: v.name }, v.name)));
      if (keepChoice && items.some((v) => v.name === before)) which.value = before;
      else if (kindSel.value === 'variant' && r.default_variant) which.value = r.default_variant;
      const v = items.find((x) => x.name === which.value);
      about.textContent = v ? v.about : (kindSel.value === 'layout' ? 'This recipe has no router layout.' : '');
      const had = cardsIn.value;
      showCards('auto');
      if (!keepChoice || !ncCtx.value) fillSizes(ncCtx, ncPar, ...own());
      showSizes();
      if (keepChoice && Array.from(cardsIn.options).some((o) => o.value === had)) cardsIn.value = had;
      portIn.placeholder = String(r.port || '');
    };
    recipeSel.onchange = kindSel.onchange = () => fill(false);
    which.onchange = () => { fill(true); fillSizes(ncCtx, ncPar, ...own()); showSizes(); };
    fill(false);
    const write = () => go('model.config', { name: recipeSel.value, [kindSel.value]: which.value, gpus: val('nc-cards'), port: val('nc-port'),
      context: ncCtx.value === String(own()[0]) ? '' : ncCtx.value, parallel: ncPar.value === String(own()[1]) ? '' : ncPar.value,
      instance: val('nc-name'), force: val('nc-force') });
    const fresh = recipes.length ? h('div', { class: 'form' },
      field('Recipe', recipeSel), field('Kind', kindSel), field('Variant or layout', which), about,
      h('label', { class: 'field full' }, 'Cards', cardsIn), fit,
      field('Context of each request', ncCtx), field('Requests at once (a router: in each engine)', ncPar), sizeFit, field('Port', portIn),
      field('Name of the instance', h('input', { type: 'text', name: 'nc-name', placeholder: 'empty: named after the recipe' })),
      h('div', { class: 'full' }, check('nc-force', 'Write over a config of this name, losing changes made to it by hand')),
      h('div', { class: 'full row' }, button('Write the config', write, 'primary'), h('span', { class: 'note' }, 'A config is a file under the data folder. It is yours to edit afterwards.')))
      : errNote(err(S.recipes) || 'There is no recipe in models/.');

    if (recipes.length) liveFns.push(() => showCards(cardsIn.value));
    return [head('Serve', 'Start and stop Strata on the cards. The kit stops only what it started; stop a server of your own yourself before you start one here on the same cards.'),
      card('Instances', null, box, h('div', { class: 'row' }, button('What runs', () => go('serve.status')),
        button("Compare with the recipe's switches", () => go('model.switches', { dry_run: true })),
        button("Take the recipe's switches", () => go('model.switches', {}, ["Give every instance the recipe's switches?",
          'It changes the switches in the configs and nothing else in them; a copy of each config is kept. An instance that runs has them after its next start.', 'Change them'])))),
      card('A new config', 'from a recipe', fresh)];
  }

  function vModels() {
    const recipes = list(S.recipes);
    const out = [head('Models', 'A recipe names the GGUF files, the steps that turn them into what the engine loads, and the run config. The model files stay in the models folder; the kit only reads them.')];
    if (err(S.recipes)) out.push(card('Recipes', null, errNote(err(S.recipes))));
    for (const r of recipes) {
      const n = r.name;
      const facts = h('dl', { class: 'facts' });
      fact(facts, 'Engine shape', h('code', null, r.geometry));
      fact(facts, 'Source files', h('div', null, r.sources.map((s) => h('div', null, h('code', null, s.file), h('span', { class: 'muted' }, s.bytes ? '  ' + size(s.bytes) : '')))));
      fact(facts, 'Steps', r.steps.join('  →  '));
      const opts = () => ({ name: n, force: val('m-force-' + n), no_verify: val('m-nov-' + n) });
      const kinds = r.variants.map((v) => h('tr', null, h('td', null, 'one engine'), h('td', null, h('code', null, v.name)), h('td', { class: 'num' }, v.cards + (v.cards === 1 ? ' card' : ' cards')), h('td', { class: 'muted' }, v.about)))
        .concat(r.layouts.map((v) => h('tr', null, h('td', null, 'router'), h('td', null, h('code', null, v.name)), h('td', { class: 'num' }, v.engines.join(' + ')), h('td', { class: 'muted' }, v.about))));
      out.push(card(n, r.about, facts,
        h('div', { class: 'row' }, button('Check', () => go('model.check', { name: n }), 'primary'),
          button('Check and read every file', () => go('model.check', { name: n, verify: true }, ['Read every source file?', 'This compares checksums. It reads tens of GB and takes minutes.', 'Read them'])),
          button('See the steps', () => go('model.prepare', Object.assign(opts(), { dry_run: true }))),
          button('Prepare', () => go('model.prepare', opts(), ['Prepare ' + n + '?', 'Runs the steps that are not done yet. It writes into the data folder, not into the models folder.', 'Prepare']))),
        h('details', null, h('summary', null, 'Options'),
          h('div', { class: 'form' },
            h('div', { class: 'full' }, check('m-force-' + n, 'Run every step again, also the ones that are done')),
            h('div', { class: 'full' }, check('m-nov-' + n, 'Do not read the source files for their checksums first')),
            h('div', { class: 'full row' }, button('Lock the files', () => go('model.lock', { name: n }, ['Write the checksums of the files that are here into the recipe?', 'Use it when you chose these files on purpose. The recipe in models/ changes; commit it afterwards.', 'Lock'])),
              h('span', { class: 'note' }, 'Writes the sizes and checksums of the source files that are here into the recipe.')))),
        h('h3', null, 'Ways to run it'), table(['Kind', 'Name', 'Cards', 'What it is'], kinds)));
    }
    return out;
  }

  function vBuild() {
    const out = [head('Build', S.role === 'server'
      ? 'This server has no network. A new Strata release is prepared on the laptop and comes here with a sync. Building here needs the build image.'
      : 'Strata plus the A16 patches, compiled in the build image. A build needs no network.')];
    const src = S.source;
    if (err(src)) out.push(card('Source', null, errNote(err(src))));
    else {
      const facts = h('dl', { class: 'facts' });
      fact(facts, 'Release name', src.release);
      fact(facts, 'Strata', src.describe + ' ', h('code', null, short(src.pin)), src.recorded ? h('span', { class: 'error-note' }, "  ·  the kit's last commit records " + short(src.recorded) + ': commit the kit to keep this') : null);
      fact(facts, 'A16 patches', h('div', null, src.patches.map((p) => h('div', null, h('code', null, p)))));
      const ap = src.applied;
      fact(facts, 'Applied tree', !ap ? 'none yet' : [h('code', null, short(ap.tree)), ap.current ? '  current' : '  old: the release or a patch changed since', ap.extra.length ? '  ·  holds optional: ' + ap.extra.join(', ') : '']);
      const optional = src.optional.map((p) => { const id = p.split('/').pop().replace(/\.[^.]+$/, ''); return [id, check('b-with-' + id, 'Also the optional patch ' + id)]; });
      const withs = () => optional.filter(([id]) => val('b-with-' + id)).map(([id]) => id);
      out.push(card('Source', 'upstream plus patches', facts, optional.map(([, c]) => c),
        h('div', { class: 'row' }, button('Apply the patches', () => go('source.apply', { with: withs() }), 'primary'), button('Status', () => go('source.status'))),
        h('details', null, h('summary', null, 'A new Strata release'),
          h('div', { class: 'form' },
            field('Tag or commit', h('input', { type: 'text', name: 'b-ref', placeholder: 'for example v0.2.31' })),
            h('div', { class: 'row' }, button('Move to it and try the patches', () => go('source.update', { ref: val('b-ref') }, ['Move to ' + val('b-ref') + '?', 'The kit moves strata/ there and applies the patches. It stops at a patch that does not fit and leaves the work for you to fix.', 'Move']))),
            h('div', { class: 'full row' }, button('Write the patches again', () => go('source.refresh', {}, ['Write the patch files again?', 'For after you fixed a patch that did not apply. It writes patches/ from the work branch.', 'Write'])),
              h('span', { class: 'note' }, 'After a conflict was fixed by hand in the work tree.'))))));
    }
    // images
    if (err(S.images)) out.push(card('Images', null, errNote(err(S.images))));
    else {
      out.push(card('Images', 'the build image compiles, the run image serves',
        table(['Image', 'Name', 'Here', 'Saved to carry', ''], S.images.map((i) => h('tr', null, h('td', null, i.kind), h('td', null, h('code', null, i.ref)),
          h('td', null, i.here ? pill('good', 'check', 'here') : pill('idle', '', 'not here')), h('td', { class: 'muted' }, i.saved ? size(i.bytes) : 'no'),
          h('td', null, S.role === 'laptop' ? h('div', { class: 'row' }, button('Build', () => go('image.build', { kind: i.kind }), 'small'), button('Save', () => go('image.save', { kind: i.kind }), 'small')) : null)))),
        h('div', { class: 'form' }, field('Load an image archive from this machine', h('input', { type: 'text', name: 'b-img', class: 'wide', placeholder: '/full/path/to/strata-a16-run_….tar.zst' })),
          h('div', { class: 'row' }, button('Load', () => go('image.load', { path: val('b-img') }))))));
    }
    // engines
    const geos = list(S.geometries);
    out.push(card('Engines', 'one per model shape',
      h('div', { class: 'row' }, geos.map((g) => check('b-geo-' + g, g, true))),
      h('div', { class: 'form' }, field('Jobs at once', h('input', { type: 'number', name: 'b-jobs', min: '1', max: '512', placeholder: 'empty: the kit chooses' })),
        h('div', null, check('b-force', 'Build again what is built already'))),
      h('div', { class: 'row' }, button('Build', () => go('build', { geometry: geos.filter((g) => val('b-geo-' + g)), jobs: val('b-jobs'), force: val('b-force') }), 'primary'),
        h('span', { class: 'note' }, 'One shape took 18 minutes on a 12-core laptop with 3 jobs.'))));
    // releases
    const rel = S.releases;
    out.push(card('Releases', 'built here', err(rel) ? errNote(err(rel)) : !rel.rows.length ? h('p', { class: 'note' }, 'No release is built here yet.')
      : table(['Release', 'Built', 'Engines', 'Patches', ''], rel.rows.map((r) => h('tr', null, h('td', null, h('strong', null, r.name), r.current ? h('span', { class: 'muted' }, '  current') : null),
        h('td', { class: 'num' }, (r.built || '').replace('T', ' ').replace('Z', '')), h('td', null, r.engines.join(', ')), h('td', { class: 'muted' }, r.patches.join(', ')),
        h('td', null, button('Details', () => go('release.show', { name: r.name }), 'small')))))));
    return out;
  }

  function fileRow(f, actions) {
    return h('tr', null, h('td', null, h('code', null, f.name)), h('td', { class: 'num' }, size(f.bytes)), h('td', { class: 'num' }, when(f.time)),
      h('td', { class: 'muted mono', title: f.sha256 || '' }, f.sha256 ? f.sha256.slice(0, 16) + '…' : ''), h('td', null, h('div', { class: 'row' }, actions)));
  }
  const dl = (f) => h('a', { class: 'btn small', href: '/api/download?where=' + f.where + '&name=' + encodeURIComponent(f.name), download: f.name }, 'Download');

  function vSync() {
    const sy = S.sync;
    const server = S.role === 'server';
    const out = [head('Sync', server
      ? 'Take a file that was made on the laptop. Make the answer file that tells the laptop what is here and carries the results back.'
      : 'One small file with only what the server lacks. The full bundle is for the first time; after it, use this.')];
    if (err(sy)) { out.push(card('Sync', null, errNote(err(sy)))); return out; }

    if (!server) {
      const p = sy.peer;
      const facts = h('dl', { class: 'facts' });
      const nothing = !p.kit && !p.sent.length && !p.told;
      if (nothing) fact(facts, 'The server has', 'nothing, as far as this laptop knows: no file came back from it and none was sent');
      else {
        fact(facts, 'Kit', h('code', null, short(p.kit) || 'none'));
        fact(facts, 'Strata', h('code', null, short(p.pin) || 'none'));
        fact(facts, 'Images', p.images.join(', ') || 'none');
        fact(facts, 'Releases', p.releases.join(', ') || 'none');
        fact(facts, 'Known from', p.told ? 'the server told it in ' + p.told : 'what this laptop sent; the server has not told yet');
        if (p.sent.length) fact(facts, 'Sent since', p.sent.join(', '), h('span', { class: 'muted' }, '  (taken as applied)'));
      }
      out.push(card('What the server has', 'as far as this laptop knows', facts,
        h('div', { class: 'row' }, button('See what a sync would carry', () => go('sync.status')),
          button('Forget what was sent', () => go('sync.forget', {}, ['Forget what was sent?', 'For a file that never arrived. The next sync is made from what the server last told.', 'Forget'])))));
      out.push(card('Make a sync file', 'for the server',
        h('div', null, check('y-kitonly', "Only the kit's commits: recipes, variants, layouts, the kit's code"),
          check('y-norelease', 'No release'), check('y-buildimage', 'Also the build image (2.9 GB), for a server that compiles'),
          check('y-full', 'The server has nothing: carry everything it needs to run (574 MB)')),
        h('div', { class: 'row' }, button('Make the file', () => go('sync.make', { kit_only: val('y-kitonly'), no_release: val('y-norelease'), build_image: val('y-buildimage'), full: val('y-full') }), 'primary'),
          h('span', { class: 'note' }, 'It appears in the list below. Download it, carry it to the server, and apply it there.'))));
    } else {
      out.push(card('Applied here', null, list(sy.applied).length
        ? table(['Sync', 'Applied', 'Kit'], list(sy.applied).slice().reverse().map((a) => h('tr', null, h('td', null, h('code', null, a.name)), h('td', { class: 'num' }, (a.applied || '').replace('T', ' ').replace('Z', '')), h('td', null, h('code', null, short(a.kit))))))
        : h('p', { class: 'note' }, 'No sync was applied here yet.')));
      out.push(card('Make the answer file', 'for the laptop',
        h('div', null, check('y-allrounds', "Every round's results, not only the new ones")),
        h('div', { class: 'row' }, button('Make the file', () => go('sync.make', { all_rounds: val('y-allrounds') }), 'primary'),
          h('span', { class: 'note' }, 'What this server has, the results of the rounds, the run configs and the report of the check. Under 1 MB.'))));
    }

    // a file from the other machine
    const file = h('input', { type: 'file', accept: '.tar,.json' });
    const prog = h('progress', { max: 1, value: 0, hidden: true });
    const said = h('span', { class: 'note' });
    const send = async () => {
      const f = file.files && file.files[0];
      if (!f) { fail(new Error('Choose the file first.')); return; }
      if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}\.tar(\.json)?$/.test(f.name)) { fail(new Error('Only a sync or bundle file goes here: a .tar, or its .tar.json.')); return; }
      prog.hidden = false;
      said.textContent = '';
      try {
        await new Promise((resolve, reject) => {
          const x = new XMLHttpRequest();
          x.open('PUT', '/api/upload?name=' + encodeURIComponent(f.name));
          x.setRequestHeader('X-Kit-UI', '1');
          x.upload.onprogress = (e) => { if (e.total) { prog.value = e.loaded / e.total; said.textContent = size(e.loaded) + ' of ' + size(e.total); } };
          x.onload = () => { if (x.status === 200) resolve(); else { let m = 'The upload failed (' + x.status + ').'; try { m = JSON.parse(x.responseText).error || m; } catch (e) { /* keep m */ } reject(new Error(m)); } };
          x.onerror = () => reject(new Error('The upload broke off.'));
          x.send(f);
        });
        said.textContent = f.name + ' is here.';
        await loadState();
        render();
      } catch (e) { fail(e); } finally { prog.hidden = true; }
    };
    const applyQ = (name) => ['Apply ' + name + '?', server
      ? "The kit moves to the file's commits and puts the release and images it carries in place. A file that does not fit changes nothing but the kit's commits."
      : 'The laptop notes what the server has, and unpacks the results into out/from-server.', 'Apply'];
    const inboxRows = list(sy.inbox).map((f) => fileRow(f, [button('Apply', () => go('sync.apply', { where: 'inbox', file: f.name }, applyQ(f.name)), 'small primary')]));
    out.push(card('A file from the ' + (server ? 'laptop' : 'server'), null,
      h('div', { class: 'row' }, file, button('Upload', send), prog, said),
      inboxRows.length ? table(['File', 'Size', 'When', 'sha256', ''], inboxRows) : h('p', { class: 'note' }, 'Nothing uploaded yet. Or name a file that is on this machine already:'),
      h('div', { class: 'form' }, field('Full path of a sync file on this machine', h('input', { type: 'text', name: 'y-path', class: 'wide', placeholder: '/path/to/sync-….tar' })),
        h('div', { class: 'row' }, button('Apply this path', () => go('sync.apply', { path: val('y-path') }, applyQ(val('y-path') || 'it')))))));

    const made = list(sy.files);
    out.push(card('Files made here', 'to carry to the other machine', made.length
      ? table(['File', 'Size', 'When', 'sha256', ''], made.map((f) => fileRow(f, [dl(f)])))
      : h('p', { class: 'note' }, 'None yet.'),
    !server ? h('details', null, h('summary', null, 'The full bundle (first time only)'),
      h('div', null, check('y-bimages', 'With the build and the run image'), check('y-brelease', 'With the built release', true)),
      h('div', { class: 'row' }, button('Make a full bundle', () => go('bundle', { images: val('y-bimages'), release: val('y-brelease') }, ['Make a full bundle?', 'With both images it is about 4 GB. After the first time, a sync file is enough.', 'Make it'])))) : null));
    return out;
  }

  function vMeasure() {
    const insts = list(L.instances);
    const sel = h('select', { name: 'r-inst' }, insts.map((i) => h('option', { value: i.name }, i.name)));
    const params = (extra) => ({ instance: val('r-inst'), round: val('r-name'), args: extra === undefined ? val('r-args') : extra, mock: val('r-mock'), force: val('r-force') });
    const rounds = list(S.rounds);
    const openFile = async (r, f) => {
      try {
        const d = await call('GET', '/api/text?round=' + encodeURIComponent(r) + '&file=' + encodeURIComponent(f));
        Con.text(r + ' / ' + d.name, size(d.bytes), d.text);
      } catch (e) { fail(e); }
    };
    const roundRow = (r) => {
      const files = r.files.length ? r.files.map((f) => button(f, () => openFile(r.name, f), 'small')) : h('span', { class: 'muted' }, 'no text files');
      return h('tr', null, h('td', null, h('strong', null, r.name)), h('td', { class: 'num' }, when(r.time)), h('td', null, h('div', { class: 'row' }, files)));
    };
    const results = rounds.length ? table(['Round', 'When', 'Files'], rounds.map(roundRow))
      : h('p', { class: 'note' }, err(S.rounds) || 'No round has run here yet.');
    return [head('Measure', 'A round starts the engine several times with different switches, sends the same requests to each, and writes speed, card use, memory and a hash of each answer.'),
      card('A round', null, insts.length ? h('div', { class: 'form' },
        field('Instance (its config is the base)', sel),
        field('Name of the round', h('input', { type: 'text', name: 'r-name', placeholder: 'empty: the date and time' })),
        h('label', { class: 'field full' }, 'Arguments for the harness', h('input', { type: 'text', name: 'r-args', class: 'wide', value: '--arms base,m_fast --rounds 3 --sample' })),
        h('div', { class: 'full' }, check('r-mock', "A dry run with Strata's mock engine: no cards, checks the harness only")),
        h('div', { class: 'full' }, check('r-force', 'Run even when the cards hold memory already')),
        h('div', { class: 'full row' },
          button('Start the round', () => go('round', params(), ['Start the round?', 'A round needs the cards: stop the instance on them first. Nobody else may send requests while it runs.', 'Start']), 'primary'),
          button('Show the arms', () => go('round', Object.assign(params('--list'), { mock: true, round: '' }))),   // a list starts no engine and needs no card
          h('span', { class: 'note' }, 'Always measure with sampling (--sample): a test with greedy answers only missed a broken switch once.')))
        : h('p', { class: 'note' }, 'A round needs a config. Write one under Serve.')),
      card('Results', 'under the data folder', results)];
  }

  function vTasks() {
    const box = h('div', null, h('p', { class: 'note' }, 'Loading…'));
    const fill = async () => {
      let rows;
      try { rows = await call('GET', '/api/tasks'); } catch (e) { return; }
      if (view !== 'tasks') return;
      box.replaceChildren(rows.length ? table(['Task', 'State', 'Started', 'Took', 'Command', ''], rows.map((t) => h('tr', null,
        h('td', null, h('strong', null, t.title)), h('td', null, taskPill(t)), h('td', { class: 'num' }, when(t.started)), h('td', { class: 'num' }, took(t.started, t.ended)),
        h('td', null, h('code', null, t.command)), h('td', null, button('Output', () => Con.open(t), 'small')))))
        : h('p', { class: 'note' }, 'No task has run from this page yet.'));
    };
    fill();
    liveFns.push(fill);
    return [head('Tasks', 'Every command this page ran, with its output. They are kept in out/ui/tasks.'), card('Recent', null, box)];
  }

  const RENDER = { overview: vOverview, serve: vServe, models: vModels, build: vBuild, sync: vSync, measure: vMeasure, tasks: vTasks };

  // Keep what was typed or ticked when the page is drawn again after a task.
  function keep(fn) {
    const had = {};
    for (const el of document.querySelectorAll('#view [name]')) {
      if (el.type === 'file') continue;
      had[el.name] = el.type === 'checkbox' ? el.checked : el.value;
    }
    const open = Array.from(document.querySelectorAll('#view details[open] > summary')).map((s) => s.textContent);
    fn();
    for (const el of document.querySelectorAll('#view [name]')) {
      if (!(el.name in had) || el.type === 'file') continue;
      if (el.type === 'checkbox') el.checked = had[el.name];
      else if (el.tagName !== 'SELECT' || Array.from(el.options).some((o) => o.value === had[el.name])) el.value = had[el.name];
    }
    for (const s of document.querySelectorAll('#view details > summary')) if (open.includes(s.textContent)) s.parentElement.open = true;
    const rs = document.querySelector('#view select[name="nc-recipe"]');      // the list of variants follows the recipe and the kind
    const ws = document.querySelector('#view select[name="nc-which"]');
    if (rs && ws) {
      rs.dispatchEvent(new Event('change'));
      if (Array.from(ws.options).some((o) => o.value === had['nc-which'])) ws.value = had['nc-which'];
      ws.dispatchEvent(new Event('change'));
      const cs = document.querySelector('#view select[name="nc-cards"]');
      if (Array.from(cs.options).some((o) => o.value === had['nc-cards'])) cs.value = had['nc-cards'];
      for (const n of ['nc-ctx', 'nc-par']) {
        const el = document.querySelector('#view select[name="' + n + '"]');
        if (had[n]) { el.value = had[n]; el.dispatchEvent(new Event('change')); }
      }
    }
  }

  function render() {
    if (!S) return;
    const tags = [h('span', { class: 'tag' }, S.role === 'server' ? 'Server' : 'Laptop'), h('span', null, S.host)];
    if (!err(S.releases) && S.releases.current) tags.push(h('span', { class: 'tag' }, 'release ' + S.releases.current));
    $('where').replaceChildren(...tags);
    for (const b of $('nav').querySelectorAll('button')) b.setAttribute('aria-current', b.dataset.view === view ? 'page' : 'false');
    keep(() => {
      liveFns = [];
      $('view').replaceChildren(...RENDER[view]());
    });
    tick();
  }

  function show(v) {
    view = RENDER[v] ? v : 'overview';
    if (location.hash !== '#' + view) history.replaceState(null, '', '#' + view);
    liveFns = [];
    $('banner').hidden = true;
    $('view').replaceChildren();
    render();
    document.querySelector('.main').scrollTop = 0;
  }

  async function begin() {
    if (location.search) history.replaceState(null, '', location.pathname + location.hash);   // the key does not stay in the address bar
    $('nav').append(...VIEWS.map(([v, label]) => h('button', { type: 'button', 'data-view': v, onclick: () => show(v) }, label)),
      h('p', { class: 'hint' }, 'Each button runs one ./kit command. The command and what it printed appear at the bottom.'));
    $('c-close').onclick = () => { $('console').hidden = true; };
    $('banner').onclick = () => { $('banner').hidden = true; };
    $('banner').title = 'Click to put this away';
    $('c-stop').onclick = async () => {
      if (!Con.id || !(await ask('Stop this task?', 'The command and what it started are ended. What it had finished stays.', 'Stop it'))) return;
      try { await call('POST', '/api/task/' + Con.id + '/stop'); } catch (e) { fail(e); }
    };
    window.addEventListener('hashchange', () => show(location.hash.slice(1)));
    try { await loadState(); } catch (e) { fail(e); return; }
    await loadLive();
    show(location.hash.slice(1) || 'overview');
    setInterval(loadLive, 4000);
  }
  begin();
})();
