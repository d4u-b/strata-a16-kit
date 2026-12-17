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
  const VIEWS = [['overview', 'Overview'], ['serve', 'Serve'], ['tune', 'Tune'], ['share', 'Share'], ['models', 'Models'], ['build', 'Build'],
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
    try { await Promise.all([loadState(), loadLive()]); } catch (e) { fail(e); }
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
  function layerTries(s, cards) { return cards === 4 ? list(s.try) : cards === 3 ? list(s.try3 || ['auto']) : ['auto']; }   // the layer lists to offer, for 4 or 3 cards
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
      (i.parallel || '?') + ' at once', 'context ' + ctxK(i.context), 'release ' + (i.release || '?'),
      i.cpu_cores ? i.cpu_cores + ' CPU cores' : 'every CPU'].join('\u00a0\u00a0\u00b7 ');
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
      insts.replaceChildren(table(['Instance', 'State', 'Now', 'What it is'], rows.map((i) => h('tr', null,
        h('td', null, h('strong', null, i.name)), h('td', null, instPill(i)), h('td', { class: 'num' }, nowText(i) || '–'), h('td', { class: 'muted' }, instLine(i))))));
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
          cpu_cores: cpuIn.value === String(i.cpu_cores || '') ? '' : (cpuIn.value || 'all'),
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
        const cpuIn = h('input', { type: 'number', name: 's-cpus-' + n, min: '1', max: '1024', class: 'short', placeholder: 'all',
          value: i.cpu_cores ? String(i.cpu_cores) : '',
          title: 'Whole CPU cores of the NUMA node of its cards, none that another running instance holds. Empty: every CPU, as Strata places its threads. From the next start.' });
        st._cards = i.cards;
        st._sel = cardSel;
        fillCards(cardSel, list(i.sizes), i.cards, n);
        const line = h('div', { class: 'note' }, instLine(i));
        st._line = line;
        const setLine = h('div', { class: 'note' });
        st._set = setLine;
        const del = button('Delete', () => go('serve.delete', { instance: n }, ['Delete ' + n + '?',
          'Its config (with your changes to it), its logs and its measured profile are deleted. This cannot be undone. The model, its prepared files and the results of rounds stay.', 'Delete it']), 'danger');
        st._del = del;
        return h('div', { class: 'inst' },
          h('div', { class: 'row' }, h('span', { class: 'name' }, n), st, runs),
          line, setLine,
          h('div', { class: 'row cards' }, h('label', { class: 'row' }, h('span', { class: 'muted' }, 'Cards'), cardSel),
            h('label', { class: 'row' }, h('span', { class: 'muted' }, 'Context'), ctxSel),
            h('label', { class: 'row' }, h('span', { class: 'muted' }, i.engines > 1 ? 'At once, each engine' : 'Requests at once'), parSel),
            h('label', { class: 'row' }, h('span', { class: 'muted' }, 'CPU cores'), cpuIn)),
          sizeLine,
          h('div', { class: 'row' }, button('Start', start, 'primary'),
            button('Stop', () => go('serve.stop', { instance: n }, ['Stop ' + n + '?', 'Requests that are running are cut off. The config, the logs and the prepared files stay.', 'Stop it']), 'danger'),
            button('Tune', () => { T.inst = n; T.data = null; T.req = null; T.edits = {}; T.own = ''; T.tries = []; T.bad = ''; show('tune'); }),
            button('Plan', () => go('serve.plan', { instance: n, release: val('s-release-' + n) })),
            button('Logs', () => go('serve.logs', { instance: n, n: 200 })), del),
          h('details', null, h('summary', null, 'Start options'),
            h('div', { class: 'form' },
              field('Release', h('select', { name: 's-release-' + n }, h('option', { value: '' }, "the config's (" + (i.release || 'current') + ')'), rels.map((r) => h('option', { value: r }, r)))),
              h('div', { class: 'row' }, button('Use this release from now on', () => {
                const r = val('s-release-' + n);
                if (!r) { fail(new Error('Choose a release in the list first.')); return; }
                go('serve.release', { instance: n, release: r }, ['Start ' + n + ' on ' + r + ' from now on?', 'It is written into its config. Nothing restarts: if it runs, it moves at its next start (Start, with "Replace" ticked).', 'Write it']);
              })),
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
        const diff = list(i.changes);
        st._set.textContent = (i.trial ? 'Runs with settings on trial now. ' : i.stale ? 'Its settings were changed after it was started: they count after a restart. ' : '') + (diff.length ? 'Not as the recipe: ' + diff.join(', ') : '');
        st._sizes(i);
        st._del.disabled = !(i.state === 'none' || i.state === 'stopped');
        st._del.title = st._del.disabled ? 'It runs. Stop it first.' : '';
        st._runs.textContent = [i.status ? i.status + (i.runs ? ', release ' + i.runs : '') + (i.cpus ? ', CPUs ' + i.cpus : '') : '', nowText(i)].filter(Boolean).join('  ·  ');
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
      : table(['Release', 'Built', 'Engines', 'Patches', 'Instances on it', ''], rel.rows.map((r) => {
        const on = list(L.instances).filter((i) => i.release === r.name).map((i) => i.name);
        const others = list(L.instances).filter((i) => i.release !== r.name).map((i) => i.name);
        const useAll = button('Use for every instance', () => go('serve.release', { release: r.name, all: true }, ['Start every instance on ' + r.name + ' from now on?',
          'It is written into the configs of ' + others.join(', ') + '. Nothing restarts: an instance that runs moves at its next start (Serve: Start, with "Replace" ticked). ' +
          'Going back is the same button on the old release.', 'Write it']), 'small');
        useAll.disabled = !others.length;
        useAll.title = others.length ? '' : 'Every instance is on it already.';
        return h('tr', null, h('td', null, h('strong', null, r.name), r.current ? h('span', { class: 'muted' }, '  current') : null),
          h('td', { class: 'num' }, (r.built || '').replace('T', ' ').replace('Z', '')), h('td', null, r.engines.join(', ')), h('td', { class: 'muted' }, r.patches.join(', ')),
          h('td', null, on.join(', ') || h('span', { class: 'muted' }, 'none')),
          h('td', null, h('div', { class: 'row' }, button('Details', () => go('release.show', { name: r.name }), 'small'), useAll)));
      }))));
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
    const rels = err(S.releases) ? [] : S.releases.rows.map((r) => r.name);
    const relSel = (name, none) => h('select', { name }, [h('option', { value: '' }, none)].concat(rels.map((r) => h('option', { value: r }, r))));
    const two = () => (val('r-old') && val('r-new') ? val('r-old') + ',' + val('r-new') : '');
    const params = (extra) => ({ instance: val('r-inst'), round: val('r-name'), args: extra === undefined ? val('r-args') : extra, mock: val('r-mock'), force: val('r-force'),
      releases: extra === undefined ? two() : '', pause: extra === undefined ? val('r-pause') : false });
    const startRound = () => {
      if (!!val('r-old') !== !!val('r-new') || (val('r-old') && val('r-old') === val('r-new'))) { fail(new Error('To compare, choose two different releases (or neither).')); return; }
      const what = two() ? 'The same arms run on ' + val('r-old') + ' and then on ' + val('r-new') + ', and a table puts them side by side (compare.md). ' : '';
      go('round', params(), ['Start the round?', what + (val('r-pause') ? 'The instances on the cards stop now and start again at the end. ' : 'A round needs the cards: stop the instance on them first. ') +
        'Nobody else may send requests while it runs.', 'Start']);
    };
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
        field('Compare: the release in use', relSel('r-old', 'none: one release')),
        field('with the new release', relSel('r-new', 'none')),
        h('p', { class: 'note full' }, 'A new Strata release: choose both, and --stage update --rounds 3 --sample --long as the arguments (docs/UPDATING.md).'),
        h('div', { class: 'full' }, check('r-pause', 'Stop the instances on the cards for the round, and start them again after it')),
        h('div', { class: 'full' }, check('r-mock', "A dry run with Strata's mock engine: no cards, checks the harness only")),
        h('div', { class: 'full' }, check('r-force', 'Run even when the cards hold memory already')),
        h('div', { class: 'full row' },
          button('Start the round', startRound, 'primary'),
          button('Show the arms', () => go('round', Object.assign(params('--list'), { mock: true, round: '' }))),   // a list starts no engine and needs no card
          h('span', { class: 'note' }, 'Always measure with sampling (--sample): a test with greedy answers only missed a broken switch once.')))
        : h('p', { class: 'note' }, 'A round needs a config. Write one under Serve.')),
      card('Results', 'under the data folder', results)];
  }

  // ---------------------------------------------------------------- Tune
  // What is being edited stays here while the page draws itself again: T.edits holds the settings changed on the page
  // and not yet written, T.tries the changes to test, each a list of name=value words.
  const T = { inst: '', data: null, error: '', edits: {}, own: '', tries: [], open: {}, all: false, req: null, reqError: '', base: {},
    only: { one: true, long: true, two: true }, rounds: 2, long: 80000, label: '', noBase: false, mock: false, vary: 'spec', varyText: '' };
  const VERDICT = { better: 'faster here', 'no gain': 'no gain here', worse: 'slower here', mixed: 'mixed', measured: 'measured', 'in use': 'in use',
    'not measured': 'not measured here', risk: 'costs quality' };
  const tuning = () => (S && S.tuning && !S.tuning.error ? S.tuning : { settings: [], groups: [], suggested: [], layers: 40 });
  const setOf = (id) => tuning().settings.find((s) => s.id === id);
  const rowOf = (id) => (T.data ? T.data.rows.find((r) => r.id === id) : null);
  const fmt1 = (x) => (x === null || x === undefined ? '–' : Number(x).toFixed(1));

  function layersOf(value, cards) {                // '12,24,36' -> [12, 12, 12, 4]; null for automatic
    if (!value || !/^[0-9]+(,[0-9]+)*$/.test(value)) return null;
    const cuts = [0, ...value.split(',').map(Number), tuning().layers];
    const each = cuts.slice(1).map((x, i) => x - cuts[i]);
    return each.length === cards ? each : null;
  }
  function showValue(s, v, cards) {                 // a value as a person reads it
    if (v === null || v === undefined || v === '') return 'not set (' + s.default + ')';
    if (s.type === 'layers') { const l = layersOf(v, cards); return l ? l.join('/') : 'automatic'; }
    if (s.type === 'context') return ctxK(v);
    const one = (x) => (s.type === 'switch' ? { 1: 'on', 0: 'off' }[x] || x : ((s.values || []).find((c) => c[0] === x) || [x, x])[1]);
    return String(v).split(' | ').map(one).join(' | ');
  }
  const cardsOf = () => (T.data ? Math.max(...T.data.cards) : 1);
  const word = (id, v) => id + '=' + (v === null || v === '' ? 'default' : v);
  const ownWords = () => T.own.split(/[\s]+/).filter(Boolean);
  const editWords = () => Object.entries(T.edits).map(([id, v]) => word(id, v)).concat(ownWords());
  function wordText(w) {                            // 'spec=4' -> 'spec 4'
    const at = w.indexOf('=');
    const s = setOf(w.slice(0, at));
    const v = w.slice(at + 1);
    return s ? s.name + ': ' + (v === 'default' ? 'not set' : showValue(s, s.type === 'layers' && v.includes('/') ? v.split('/').map(Number).reduce((a, x) => [...a, (a[a.length - 1] || 0) + x], []).slice(0, -1).join(',') : v, cardsOf())) : w;
  }

  async function loadTune() {
    if (!T.inst) return false;
    const inst = T.inst;
    let d;
    try { d = await call('GET', '/api/tune?instance=' + encodeURIComponent(inst)); T.error = ''; } catch (e) { T.error = e.message; T.data = null; return true; }
    if (inst !== T.inst) return false;
    const changed = JSON.stringify(d) !== JSON.stringify(T.data);
    T.data = d;
    for (const [id, v] of Object.entries(T.edits)) { const r = rowOf(id); if (!r || r.off || (r.now === null ? '' : r.now) === (v === null ? '' : v)) delete T.edits[id]; }
    return changed;
  }

  function control(s, r, cards, changed) {         // one setting's input; it writes T.edits
    const now = r.now === null ? '' : r.now;
    const cur = s.id in T.edits ? (T.edits[s.id] === null ? '' : T.edits[s.id]) : now;
    const put = (v) => { if (v === now) delete T.edits[s.id]; else T.edits[s.id] = v === '' ? null : v; changed(); };
    const label = { 'aria-label': s.name };
    if (s.type === 'layers') {
      const each = layersOf(cur, cards);
      const auto = h('input', { type: 'checkbox', checked: !each });
      const even = Array.from({ length: cards }, (_, i) => Math.floor(tuning().layers / cards) + (i < tuning().layers % cards ? 1 : 0));
      const boxes = (each || even).map((n, i) => h('input', { type: 'number', min: '1', max: String(tuning().layers - cards + 1), value: String(n), disabled: !each, 'aria-label': 'Layers on card ' + (i + 1) + ' of ' + cards }));
      const sum = h('span', { class: 'note' });
      const read = () => {
        const n = boxes.map((b) => Number(b.value));
        const total = n.reduce((a, b) => a + b, 0);
        const good = auto.checked || (total === tuning().layers && n.every((x) => Number.isInteger(x) && x > 0));
        sum.textContent = auto.checked ? '' : total + ' of ' + tuning().layers + (good ? '' : ': must add up to ' + tuning().layers);
        sum.className = 'note' + (good ? '' : ' error-note');
        T.bad = good ? '' : 'The layers on the cards must add up to ' + tuning().layers + '.';
        for (const b of boxes) b.disabled = auto.checked;
        if (good) put(auto.checked ? 'auto' : n.slice(0, -1).reduce((a, x) => [...a, (a[a.length - 1] || 0) + x], []).join(',')); else changed();
      };
      auto.onchange = read;
      for (const b of boxes) b.oninput = read;
      sum.textContent = each ? each.reduce((a, b) => a + b, 0) + ' of ' + tuning().layers : '';
      return h('div', { class: 'layers' }, h('label', { class: 'check' }, auto, h('span', null, 'Automatic')), h('div', { class: 'row' }, boxes), sum);
    }
    if (s.type === 'switch' || s.type === 'choice' || s.type === 'context') {
      const opts = s.type === 'switch' ? [['1', 'on'], ['0', 'off']] : s.type === 'choice' ? s.values : CONTEXTS.map((c) => [String(c), ctxK(c) + ' tokens']);
      const all = (['mtp', 'context'].includes(s.id) ? [] : [['', 'not set (' + s.default + ')']]).concat(opts);
      if (!all.some((o) => o[0] === cur)) all.push([cur, showValue(s, cur, cards)]);      // a value put in by hand, or a router's two
      const sel = h('select', label, all.map(([v, t]) => h('option', { value: v }, t)));
      sel.value = cur;
      sel.onchange = () => put(sel.value);
      return sel;
    }
    const dl = h('datalist', { id: 'dl-' + s.id }, list(s.type === 'layers' ? layerTries(s, cards) : s.try).map((v) => h('option', { value: v })));
    const isNum = (s.type === 'int' || s.type === 'num') && !/\|/.test(cur);
    const inp = h('input', Object.assign({ type: isNum ? 'number' : 'text', value: cur, placeholder: 'not set (' + s.default + ')', list: 'dl-' + s.id }, label,
      isNum ? { min: String(s.min), max: String(s.max), step: s.type === 'int' ? '1' : 'any' } : {}));
    inp.oninput = () => { if (inp.validity.valid) put(inp.value.trim()); };
    return h('span', null, inp, dl);
  }

  function settingRow(s, r, cards, onchange) {
    const mark = h('div', { class: 'was' });
    const line = h('div', { class: 'set' });
    const show1 = () => {
      const edited = s.id in T.edits;
      line.classList.toggle('edited', edited);
      const bits = [];
      if (edited) bits.push('was ' + showValue(s, r.now, cards));
      if (r.changed) bits.push('recipe: ' + showValue(s, r.recipe, cards));
      const back = r.changed && !edited && !/\|/.test(r.recipe || '') ? h('button', { type: 'button', class: 'link', onclick: () => { T.edits[s.id] = r.recipe; drawTune(); } }, 'take it back') : null;
      const undo = edited ? h('button', { type: 'button', class: 'link', onclick: () => { delete T.edits[s.id]; T.bad = ''; drawTune(); } }, 'undo') : null;
      mark.replaceChildren(...[bits.join(' · '), bits.length ? ' ' : '', undo || back].filter(Boolean).map((x) => (x.nodeType ? x : document.createTextNode(x))));
    };
    line.append(h('div', { class: 'what' }, h('div', null, h('strong', null, s.name), h('code', { class: 'id' }, s.id), s.live ? h('span', { class: 'chip', title: 'Each request can carry it, so a test needs no restart of the engine.' }, 'tested without a restart') : null,
      s.text ? h('span', { class: 'chip', title: 'Rounding changes, so the same question gets another text.' }, 'changes the text') : null), h('p', { class: 'note' }, s.what),
    r.off ? h('p', { class: 'note' }, 'Does nothing here: ' + r.off + '.') : null),
    h('div', { class: 'ctl' }, r.off ? h('span', { class: 'muted' }, showValue(s, r.now, cards)) : control(s, r, cards, () => { show1(); onchange(); }), mark),
    h('div', { class: 'seen' }, h('span', { class: 'verdict' }, VERDICT[s.verdict] || s.verdict), h('p', { class: 'note' }, s.a16)));
    show1();
    return line;
  }

  const liveInst = () => list(L.instances).find((x) => x.name === T.inst);

  function settingsCard() {
    const d = T.data;
    const cards = cardsOf();
    const bar = h('div', { class: 'savebar' });
    const showBar = () => {
      const i = liveInst();
      const runs = i && i.state !== 'none' && i.state !== 'stopped';
      const words = editWords();
      bar.hidden = !words.length && !T.bad;
      const restart = ['Restart ' + T.inst + ' with these settings?', 'The engine loads the model again, and requests that are running are cut off.', 'Save and restart'];
      bar.replaceChildren(h('div', { class: 'grow' }, h('strong', null, T.bad ? 'Not complete' : words.length + (words.length === 1 ? ' change' : ' changes') + ' not saved'),
        h('div', { class: 'note' }, T.bad || words.map(wordText).join(' · '))),
      h('div', { class: 'row' }, button('Test first', () => { runSpeed([words.join(' ')]); }, 'primary'),
        button('Add to the tests', () => { addTry(words); }),
        button(runs ? 'Save and restart' : 'Save and start', () => go('serve.start', { instance: T.inst, set: words, replace: runs }, runs ? restart : null)),
        button('Save', () => go('tune', { instance: T.inst, set: words })),
        button('Undo all', () => { T.edits = {}; T.own = ''; T.bad = ''; drawTune(); })));
      if (T.bad) for (const b of bar.querySelectorAll('button')) if (b.textContent !== 'Undo all') b.disabled = true;
    };
    const off = d.rows.filter((r) => r.off).length;
    const groups = tuning().groups.map((g) => {
      const mine = tuning().settings.filter((s) => s.group === g.id).map((s) => [s, rowOf(s.id)]).filter(([, r]) => r && (T.all || !r.off));
      if (!mine.length) return null;
      const n = mine.filter(([, r]) => r.changed).length;
      const det = h('details', { class: 'group', open: !!T.open[g.id] }, h('summary', null, h('strong', null, g.name), h('span', { class: 'muted' }, '  ' + mine.length + (n ? ' · ' + n + ' not as the recipe' : '')), h('span', { class: 'note about' }, g.about)), mine.map(([s, r]) => settingRow(s, r, cards, showBar)));
      det.ontoggle = () => { T.open[g.id] = det.open; };
      return det;
    });
    const ownIn = h('input', { type: 'text', class: 'wide', value: T.own, placeholder: 'STRATA_NAME=value   --flag=value', 'aria-label': 'Other switches' });
    ownIn.oninput = () => { T.own = ownIn.value.trim(); showBar(); };
    const have = Object.entries(d.own);
    const more = h('details', { class: 'group', open: !!T.open.own }, h('summary', null, h('strong', null, 'Any other switch'), h('span', { class: 'muted' }, '  by its own name')),
      h('p', { class: 'note' }, "Strata has about 2,000 switches; the ones above are those that matter for speed on this machine. Another one goes here by its own name, several parted by spaces. NAME=default takes one out. The kit refuses a name the release does not know."),
      h('div', { class: 'row' }, ownIn), have.length ? h('p', { class: 'note' }, 'In the config: ', have.map(([k, v], i) => [i ? ', ' : '', h('code', null, v === '' ? k : k + '=' + v)])) : null);
    more.ontoggle = () => { T.open.own = more.open; };
    const all = h('input', { type: 'checkbox', checked: T.all, onchange: () => { T.all = all.checked; drawTune(); } });
    showBar();
    liveFns.push(showBar);
    return card('Settings', d.recipe ? 'changes against the recipe are marked' : 'the kit did not write this config from a recipe',
      d.recipe && d.changes.length ? h('p', null, h('span', { class: 'muted' }, 'Not as the recipe: '), d.changes.join(' · '), '  ', button("Back to the recipe's", () => go('tune', { instance: T.inst, recipe: true },
        ["Give " + T.inst + " the recipe's settings?", 'A copy of the config is kept. It counts from the next start.', 'Change them']), 'small')) : d.recipe ? h('p', { class: 'note' }, 'Every setting is as the recipe has it.') : null,
      h('div', null, groups, more), off ? h('label', { class: 'check note' }, all, h('span', null, off === 1 ? 'Also show the one setting that does nothing for this instance' : 'Also show the ' + off + ' settings that do nothing for this instance')) : null, bar);
  }

  // ---- tests
  function addTry(words) {
    const t = words.join(' ');
    if (t && !T.tries.includes(t)) T.tries.push(t);
    drawTune();
  }
  function secondsOf() {                            // about how long one test takes, from the last one's speeds
    const r = (list(T.data && T.data.tests).slice().reverse().find((x) => x.results && x.results.one) || {}).results || {};
    const one = Math.max(5, r.one || 60);
    return 8 + (T.only.one ? T.rounds * 1200 / one : 0) + (T.only.long ? T.long / Math.max(200, r.read || 2000) + 1500 / Math.max(5, r.long || one) : 0) + (T.only.two ? 900 / one : 0);
  }
  function needsRestart(t) { return t.split(' ').some((w) => { const s = setOf(w.split('=')[0]); return !s || !s.live || w.endsWith('=default'); }); }
  function runSpeed(tries) {
    const only = Object.keys(T.only).filter((k) => T.only[k]);
    if (!only.length) { fail(new Error('Choose at least one test.')); return; }
    const i = liveInst();
    const up = i && i.state === 'loaded';
    const restart = tries.some(needsRestart) || !up;
    const p = { instance: T.inst, only, rounds: T.rounds, long_tokens: T.long, label: tries.length ? '' : T.label, tries, no_base: tries.length ? T.noBase : false, mock: T.mock };
    go('speed', p, tries.length && restart ? ['Test ' + tries.length + (tries.length === 1 ? ' change' : ' changes') + ' on ' + T.inst + '?',
      (up ? 'The engine is restarted for each change, and once more at the end with its own settings. Requests of others are cut off. ' : 'It does not run now: it is started for the tests and stopped at the end. ') +
      'The config stays as it is.', 'Test'] : null);
  }
  function testCard() {
    const d = T.data;
    const i = liveInst();
    const chk = (k, text) => { const c = h('input', { type: 'checkbox', checked: T.only[k], onchange: () => { T.only[k] = c.checked; say1(); } }); return h('label', { class: 'check' }, c, h('span', null, text)); };
    const pickNum = (vals, cur, text, set) => { const s = h('select', null, vals.map((v) => h('option', { value: String(v) }, text(v)))); s.value = String(cur); s.onchange = () => { set(Number(s.value)); say1(); }; return s; };
    const said = h('span', { class: 'note' });
    const runBtn = button('', () => runSpeed(T.tries), 'primary');
    const say1 = () => {
      const x = liveInst();
      const up = x && x.state === 'loaded';
      const n = T.tries.length;
      const tests = n + (n && T.noBase ? 0 : 1);
      const starts = T.tries.filter(needsRestart).length;
      runBtn.textContent = n ? (T.noBase ? 'Test ' : 'Test it as it runs, then ') + n + (n === 1 ? ' change' : ' changes') : 'Test it as it runs';
      runBtn.disabled = !n && !up;
      said.textContent = (!n && !up ? 'It does not run. Start it under Serve, or add changes to try. ' : '') + 'About ' + Math.max(1, Math.round(tests * secondsOf() / 60)) + ' min of requests' +
        (starts ? ' and ' + (starts + 1) + ' starts of the engine.' : '.') + ' Others should not use it meanwhile.';
    };
    const vs = h('select', { 'aria-label': 'Setting to vary' }, tuning().settings.filter((s) => { const r = rowOf(s.id); return r && !r.off; }).map((s) => h('option', { value: s.id }, s.name)));
    if (Array.from(vs.options).some((o) => o.value === T.vary)) vs.value = T.vary;
    const vt = h('input', { type: 'text', 'aria-label': 'Values to try', placeholder: 'values, parted by spaces' });
    const usual = () => {
      const s = setOf(vs.value);
      if (!s) return '';
      const now = showValue(s, rowOf(s.id).now, cardsOf());
      const all = s.type === 'switch' ? ['on', 'off'] : s.type === 'layers' ? layerTries(s, cardsOf()) : s.try || (s.values || []).map((v) => v[0]);
      return all.filter((v) => v !== rowOf(s.id).now && v !== now).join(' ');
    };
    vt.value = T.varyText || usual();
    vs.onchange = () => { T.vary = vs.value; T.varyText = ''; vt.value = usual(); };
    vt.oninput = () => { T.varyText = vt.value; };
    const addVary = () => { for (const v of vt.value.split(/\s+/).filter(Boolean)) { const t = vs.value + '=' + v; if (!T.tries.includes(t)) T.tries.push(t); } drawTune(); };
    const fits = (g) => Object.keys(g.set).every((id) => { const r = rowOf(id); return r && !r.off; }) && Object.entries(g.set).some(([id, v]) => rowOf(id).now !== v);
    const tested = (t) => list(d.tests).some((x) => !x.mock && x.results && !x.results.error && t.split(' ').every((w) => list(x.words).includes(w)));
    const ideas = tuning().suggested.filter(fits).map((g) => [Object.entries(g.set).map(([id, v]) => id + '=' + v).join(' '), g.why]);
    const idea = h('details', { open: !!T.open.ideas }, h('summary', null, 'Worth trying on this instance (' + ideas.length + ')'), ideas.map(([t, why]) => h('div', { class: 'idea' },
      button(T.tries.includes(t) ? 'Added' : 'Add', () => addTry(t.split(' ')), 'small'), h('div', null, h('div', null, t.split(' ').map(wordText).join(' · '), tested(t) ? h('span', { class: 'chip' }, 'tested, see the results') : null), h('p', { class: 'note' }, why)))));
    idea.ontoggle = () => { T.open.ideas = idea.open; };
    for (const b of idea.querySelectorAll('button')) if (b.textContent === 'Added') b.disabled = true;
    const lab = h('input', { type: 'text', value: T.label, placeholder: 'a name for this test (optional)', 'aria-label': 'Name' });
    lab.oninput = () => { T.label = lab.value; };
    const nb = h('input', { type: 'checkbox', checked: T.noBase, onchange: () => { T.noBase = nb.checked; say1(); } });
    const mk = h('input', { type: 'checkbox', checked: T.mock, onchange: () => { T.mock = mk.checked; } });
    say1();
    liveFns.push(say1);
    return card('Speed test', 'the same questions each time, sampled with fixed seeds',
      h('div', { class: 'row gap' }, chk('one', 'One request'), chk('long', 'Long conversation, with follow-ups'), chk('two', 'Two requests at once')),
      h('div', { class: 'row gap' }, h('label', { class: 'row' }, h('span', { class: 'muted' }, 'Each question'), pickNum([1, 2, 3, 5], T.rounds, (v) => (v === 1 ? 'once' : v + ' times'), (v) => { T.rounds = v; })),
        h('label', { class: 'row' }, h('span', { class: 'muted' }, 'Long conversation'), pickNum([20000, 40000, 80000, 120000], T.long, (v) => v / 1000 + 'K tokens', (v) => { T.long = v; })), lab),
      h('h3', null, 'Changes to try'),
      T.tries.length ? h('ul', { class: 'tries' }, T.tries.map((t) => h('li', null, h('span', null, t.split(' ').map(wordText).join(' · ')), needsRestart(t) ? null : h('span', { class: 'chip' }, 'no restart'),
        h('button', { type: 'button', class: 'link', onclick: () => { T.tries = T.tries.filter((x) => x !== t); drawTune(); } }, 'remove'))))
        : h('p', { class: 'note' }, 'None yet. Change a setting above and press "Add to the tests", vary one setting here, or take one of the ideas.'),
      h('div', { class: 'row' }, h('span', { class: 'muted' }, 'Vary'), vs, vt, button('Add each value', addVary, 'small')), idea,
      h('div', { class: 'row' }, runBtn, T.tries.length ? button('Clear the list', () => { T.tries = []; drawTune(); }) : null, said),
      h('details', null, h('summary', null, 'Test options'), h('label', { class: 'check' }, nb, h('span', null, 'Do not test the present settings first')),
        h('label', { class: 'check' }, mk, h('span', null, 'Mock engine: no cards, no model. Tries the page and the server only.'))),
      i && i.trial ? h('p', { class: 'note error-note' }, 'It runs with settings on trial now. A test that is under way puts its own back at the end; if none is, start it again under Serve.') : null);
  }

  function resultsCard() {
    const tests = list(T.data.tests);
    if (!tests.length) return card('Results', null, h('p', { class: 'note' }, 'No test yet. Each test is kept with the settings it ran with, so you can compare them and go back.'));
    const groups = [];
    for (const t of tests) { const g = groups.find((x) => x.id === t.group); if (g) g.rows.push(t); else groups.push({ id: t.group, rows: [t] }); }
    const top = {};
    for (const k of ['one', 'long', 'two']) top[k] = Math.max(1, ...tests.map((t) => (t.results && t.results[k]) || 0));
    const speedCell = (t, b, k) => {
      const v = t.results[k];
      if (v === null || v === undefined) return h('td', { class: 'num muted' }, '–');
      const bar = h('i');
      bar.style.width = (100 * v / top[k]).toFixed(1) + '%';
      const was = b && b !== t && b.results && b.results[k];
      const diff = was ? 100 * v / was - 100 : null;
      const each = k === 'one' && t.results.one_each ? Object.entries(t.results.one_each).map(([n, x]) => n + ' ' + fmt1(x)).join(', ') : k === 'long' && t.results.long_each ? t.results.long_each.map(fmt1).join(', ') : '';
      return h('td', { class: 'num sp', title: each }, h('div', null, h('strong', null, fmt1(v)), diff === null ? null : h('span', { class: 'muted' }, '  ' + (diff >= 0 ? '+' : '−') + Math.abs(diff).toFixed(0) + '%')), h('div', { class: 'bar' }, bar));
    };
    const rows = [];
    for (const g of groups.slice().reverse()) {
      const b = g.rows.find((t) => !t.trial) || g.rows[0];
      rows.push(h('tr', { class: 'grp' }, h('td', { colSpan: 9 }, when(g.rows[0].time) + '  ·  ' + g.rows[0].parallel + ' at once, context ' + ctxK(g.rows[0].context) + (g.rows[0].cards && g.rows[0].cards !== 'none' ? ', card(s) ' + g.rows[0].cards : '') +
        (g.rows[0].mock ? ', mock engine' : '') + '  ·  release ' + g.rows[0].release)));
      for (const t of g.rows) {
        const r = t.results || {};
        const what = h('td', { class: 'setcol' }, t.label ? h('strong', null, t.label + '  ') : null, t.changes.length ? t.changes.join(' · ') : t.recipe ? 'as the recipe has it' : 'as its config has it', t.trial ? null : h('span', { class: 'chip' }, g.rows.length > 1 ? 'compared with this' : 'as it ran'),
          r.text && b !== t && b.results && b.results.text ? h('span', { class: 'chip', title: 'The answers to the short questions, compared with the first test of this group.' }, r.text === b.results.text ? 'same text' : 'other text') : null,
          list(r.notes).map((n) => h('p', { class: 'note' }, n)));
        const acts = h('td', null, h('div', { class: 'row tight' }, r.error || t.mock ? null : button('Use', () => go('speed.use', { instance: T.inst, id: t.id }, ['Write these settings into ' + T.inst + '?', (t.changes.join(', ') || 'As the recipe has it') + '. They count from the next start.', 'Write them']), 'small'),
          button('Remove', () => go('speed.forget', { instance: T.inst, id: t.id }), 'small')));
        if (r.error) { rows.push(h('tr', null, what, h('td', { colSpan: 7, class: 'error-note' }, r.error), acts)); continue; }
        const busy = list(r.busy).filter((x) => x !== null);
        const mem = list(r.mem_mib).filter((x) => x !== null);
        rows.push(h('tr', null, what, speedCell(t, b, 'one'), speedCell(t, b, 'long'), speedCell(t, b, 'two'), h('td', { class: 'num' }, r.read ? num(r.read) : '–'), h('td', { class: 'num' }, r.follow_ms ? (r.follow_ms / 1000).toFixed(2) + ' s' : '–'),
          h('td', { class: 'num' }, r.kept === null || r.kept === undefined ? '–' : Math.round(r.kept) + '%'), h('td', { class: 'num', title: mem.length ? 'Most memory in use: ' + mem.map((m) => num(m) + ' MiB').join(', ') : '' }, busy.length ? busy.join(' / ') + '%' : '–'), acts));
      }
    }
    return card('Results', 'newest first; percentages compare with the first test of the same run',
      table(['Settings, against the recipe', 'One request, tok/s', 'Long, tok/s', 'Two, together', 'First read, tok/s', 'Follow-up starts after', 'Drafts kept', 'Cards busy', ''], rows),
      h('p', { class: 'note' }, 'Two runs of the same settings can differ by a few percent. Repeat a test before you trust a small gain, and look at your own requests below.'));
  }

  function requestsCard() {
    const box = h('div');
    const draw = () => {
      const i = liveInst();
      if (!i || i.state !== 'loaded') { box.replaceChildren(h('p', { class: 'note' }, 'It does not run. When it does, the last requests of your own programs are listed here with their speeds.')); return; }
      const rows = list(T.req && T.req.rows);
      if (!rows.length) { box.replaceChildren(h('p', { class: 'note' }, T.req ? 'No request since it was started.' : 'Loading…')); return; }
      const mid = (xs) => { const s = xs.filter((x) => x !== null && x !== undefined).sort((a, b) => a - b); return s.length ? s[Math.floor(s.length / 2)] : null; };
      const big = rows.filter((r) => (r.out || 0) >= 50);
      box.replaceChildren(h('p', null, h('span', { class: 'muted' }, 'Middle of the last ' + big.length + ' answers of 50 tokens or more:  '), h('strong', null, fmt1(mid(big.map((r) => r.tok_s))) + ' tok/s'),
        h('span', { class: 'muted' }, '  ·  drafts kept ' + (mid(big.map((r) => r.kept)) === null ? '–' : mid(big.map((r) => r.kept)) + '%'))),
      table(['Time', 'Prompt', 'Of it reused', 'Read, tok/s', 'Answer', 'Written, tok/s', 'Drafts kept', 'Took'], rows.slice(0, 20).map((r) => h('tr', null,
        h('td', { class: 'num' }, when(r.time)), h('td', { class: 'num' }, r.prompt === null ? '–' : num(r.prompt)), h('td', { class: 'num' }, r.reused ? num(r.reused) : '–'), h('td', { class: 'num' }, r.read_tok_s ? num(r.read_tok_s) : '–'),
        h('td', { class: 'num' }, r.out === null ? '–' : num(r.out)), h('td', { class: 'num' }, h('strong', null, fmt1(r.tok_s))), h('td', { class: 'num' }, r.kept === null ? '–' : r.kept + '%'), h('td', { class: 'num' }, r.took === null ? '–' : r.took + ' s')))));
    };
    const load = async () => {
      const i = liveInst();
      const inst = T.inst;
      if (i && i.state === 'loaded') { try { const d = await call('GET', '/api/requests?instance=' + encodeURIComponent(inst)); if (inst === T.inst) T.req = d; } catch (e) { /* the next look tries again */ } }
      draw();
    };
    draw();
    liveFns.push(load);
    return card('Requests of your programs', 'from the running server, newest first', box);
  }

  function nowText(i) {
    if (!i.now) return '';
    if (i.now.state === 'reading') return 'reading a prompt' + (i.now.of ? ', ' + num(i.now.read || 0) + ' of ' + num(i.now.of) : '');
    if (i.now.running) return (i.now.tok_s ? fmt1(i.now.tok_s) + ' tok/s now' : 'writing') + (i.now.running > 1 ? ', ' + i.now.running + ' requests' : '');
    return i.now.last ? 'idle, last answer ' + fmt1(i.now.last) + ' tok/s' : 'idle';
  }

  let tuneBox = null;
  function drawTune() {                             // the page below the choice of the instance, from T
    if (view !== 'tune' || !tuneBox) return;
    const main = document.querySelector('.main');
    const at = main.scrollTop;
    liveFns = liveFns.filter((f) => f.stays);
    if (T.error) tuneBox.replaceChildren(card('Settings', null, errNote(T.error)));
    else if (!T.data) tuneBox.replaceChildren(card('Settings', null, h('p', { class: 'note' }, 'Loading…')));
    else tuneBox.replaceChildren(settingsCard(), testCard(), resultsCard(), requestsCard());
    main.scrollTop = at;
  }
  function vTune() {
    const insts = list(L.instances);
    const lead = head('Tune', 'Change how the engine works, test it, compare. A test of other settings never touches the config: at the end the instance runs as before. Keep what is faster.');
    if (!insts.length) return [lead, card('Instance', null, h('p', { class: 'note' }, 'No config yet. Write one under Serve.'))];
    if (!insts.some((i) => i.name === T.inst)) { T.inst = (insts.find((i) => i.state === 'loaded') || insts[0]).name; T.data = null; }
    const sel = h('select', { 'aria-label': 'Instance' }, insts.map((i) => h('option', { value: i.name }, i.name)));
    sel.value = T.inst;
    const pillBox = h('span');
    const line = h('div', { class: 'note' });
    const note = h('p', { class: 'note', hidden: true });
    const look = () => {
      const i = liveInst();
      if (!i) return;
      pillBox.replaceChildren(instPill(i), h('span', { class: 'muted' }, '  ' + nowText(i)));
      line.textContent = instLine(i);
      begin.textContent = i.state === 'none' ? 'Start' : 'Restart with its settings';
      note.hidden = !(i.stale || i.trial);
      note.textContent = i.trial ? 'It runs with settings on trial.' : 'Its settings were changed after it was started. They count after a restart.';
    };
    const now = () => liveInst() || {};
    const begin = button('Start', () => go('serve.start', { instance: T.inst, replace: true }, now().state === 'none' ? null
      : ['Restart ' + T.inst + '?', 'The engine loads the model again, and requests that are running are cut off.', 'Restart']));
    look.stays = true;
    look();
    tuneBox = h('div', { class: 'stack' });
    const pickInst = (n) => { T.inst = n; T.data = null; T.req = null; T.edits = {}; T.own = ''; T.tries = []; T.bad = ''; look(); drawTune(); refresh(); };
    const refresh = async () => { if (await loadTune()) drawTune(); tick(); };
    sel.onchange = () => pickInst(sel.value);
    liveFns.push(look);
    if (T.data) drawTune();                         // (at once, so that the page keeps its place)
    setTimeout(() => { if (!T.data) drawTune(); refresh(); }, 0);
    return [lead, card('Instance', null, h('div', { class: 'row' }, sel, pillBox), line, note,
      h('div', { class: 'row' }, begin,
        button('Plan', () => go('serve.plan', { instance: T.inst })), button('Go to Serve', () => show('serve')))), tuneBox];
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

  // ---------------------------------------------------------------- Share: one name for the team (./kit share)
  const SH = { data: null, error: '' };
  async function loadShare() {
    try { SH.data = await call('GET', '/api/share'); SH.error = ''; } catch (e) { SH.error = e.message; }
  }
  function vShare() {
    const lead = head('Share', 'One model name for your team, in front of the instance on this machine and the servers on other machines. '
      + 'A conversation\'s next turn goes back to the server that holds it in its cache. Details: docs/SHARE.md.');
    const box = h('div', { class: 'stack' }, card('The name', null, h('p', { class: 'note' }, 'Loading…')));
    // The forms are made once; every few seconds only the parts that show the router's state are drawn again,
    // so that what is being typed stays.
    let shape = null;                              // 'error', 'none' (no config), 'broken' or 'conf': what the box holds now
    const P = {};
    const initForm = () => card('The name', 'no config yet', h('p', { class: 'note' }, 'This writes the config file ', h('code', null, SH.data.path),
      '. You can edit it by hand afterwards; the notes in it say what each line does.'), h('div', { class: 'form' },
      field('The one name the team uses', h('input', { type: 'text', name: 'sh-model', value: 'hdx-fast' })),
      field('Port', h('input', { type: 'number', name: 'sh-port', value: '8100', min: '1024', max: '65535' })),
      h('div', { class: 'full row' }, button('Write the config', () => go('share.init', { model: val('sh-model'), port: val('sh-port') }), 'primary'))));
    const build = () => {
      const insts = list(L.instances);
      P.top = h('div');
      P.servers = h('div');
      P.mates = h('div');
      P.reqs = h('div');
      P.teamSub = h('span', { class: 'sub' });
      const instSel = h('select', { name: 'sh-inst' }, h('option', { value: '' }, 'an address (beside)'), insts.map((i) => h('option', { value: i.name }, i.name + ' (port ' + i.port + ')')));
      P.add = h('details', null, h('summary', null, 'Add a server'), h('div', { class: 'form' },
        field('Name', h('input', { type: 'text', name: 'sh-sname', placeholder: 'server1' })),
        field('An instance on this machine', instSel),
        field('Or its address', h('input', { type: 'text', name: 'sh-url', placeholder: 'http://10.0.0.2:8087' })),
        field('Its API key (if it wants one)', h('input', { type: 'password', name: 'sh-skey', autocomplete: 'off' })),
        field('Model name to send it (optional; a server with one model takes any name)', h('input', { type: 'text', name: 'sh-smodel', placeholder: 'the app\'s' })),
        field('Read speed to plan with, tok/s (optional)', h('input', { type: 'number', name: 'sh-pre', min: '1' })),
        field('Answer speed to plan with, tok/s (optional)', h('input', { type: 'number', name: 'sh-dec', min: '1' })),
        h('div', { class: 'full row' }, button('Add', () => go('share.server.add', { name: val('sh-sname'), instance: val('sh-inst'), url: val('sh-url'), key: val('sh-skey'), model: val('sh-smodel'), prefill: val('sh-pre'), decode: val('sh-dec') }), 'primary'),
          h('span', { class: 'note' }, 'Strata or llama-server. One address is one server, also a router of the kit with several engines (its engines are counted). The router takes a change within 2 s.'))));
      P.ask = h('div', { class: 'row' }, button('Ask the servers now', () => go('share.server.check', {}), 'small'),
        h('span', { class: 'note' }, 'What each server is, its context and its slots, asked now; works when the router is stopped too.'));
      const LIM = [['at_once', 'Requests at once'], ['max_prompt', 'Prompt, tokens at most'], ['max_output', 'Answer, tokens at most (thinking included)'],
        ['prefill_per_hour', 'Read in an hour, tokens'], ['decode_per_hour', 'Answered in an hour, tokens']];
      P.limWho = h('select', { name: 'sh-lwho' });
      const limFill = () => {                      // the form shows the limits of whom it is for
        const d = SH.data || {};
        const t = P.limWho.value === 'all' ? { own: d.limits || {} } : list(d.teammates).find((m) => m.name === P.limWho.value) || { own: {} };
        for (const [k] of LIM) { const el = document.querySelector('#view [name="sh-l-' + k + '"]'); if (el) el.value = t.own[k] || ''; }
      };
      P.limWho.addEventListener('change', limFill);
      P.lim = h('details', null, h('summary', null, 'Limits'), h('div', { class: 'form' },
        field('For', P.limWho),
        ...LIM.map(([k, label]) => field(label, h('input', { type: 'number', name: 'sh-l-' + k, min: '0', placeholder: 'no limit' }))),
        h('div', { class: 'full row' }, button('Set the limits', () => {
          const params = { name: P.limWho.value };
          for (const [k] of LIM) params[k] = val('sh-l-' + k);
          go('share.limit', params);
        }, 'primary'), h('span', { class: 'note' }, 'Empty: no limit. A teammate\'s own limits go over the ones for everyone. More requests than "at once" wait for one of theirs to end; over an hour\'s tokens, the router answers 429 until the hour has room.'))));
      P.limFill = limFill;
      const team = h('section', { class: 'card' }, h('header', null, h('h2', null, 'Teammates'), P.teamSub), P.mates, P.lim,
        h('div', { class: 'form' },
          field('A teammate', h('input', { type: 'text', name: 'sh-mate', placeholder: 'alice' })),
          field('This machine\'s address for them (for the Pi config)', h('input', { type: 'text', name: 'sh-addr', placeholder: 'its host name' })),
          h('div', { class: 'full row' }, button('Make a key', () => go('share.key.add', { name: val('sh-mate') }), 'primary'),
            h('span', { class: 'note' }, 'The key appears once in the output below the page, and in the Pi config. Pi reads it from ~/.pi/agent/models.json.'))));
      P.modes = h('div');
      P.mInsts = h('div', { class: 'row' });
      P.mSrvs = h('div', { class: 'row' });
      P.mKeys = ['', ''];
      P.mAdd = h('details', null, h('summary', null, 'Add a mode'), h('div', { class: 'form' },
        field('Name', h('input', { type: 'text', name: 'sh-mname', placeholder: 'mode1' })),
        field('A few words (optional)', h('input', { type: 'text', name: 'sh-mabout', placeholder: '2 + 2 cards here, and server2' })),
        h('div', { class: 'full' }, h('div', { class: 'note' }, 'The instances on this machine that run in this mode (make one on the Serve page: New config, Kind: Router, layout 2+2)'), P.mInsts),
        h('div', { class: 'full' }, h('div', { class: 'note' }, 'The router\'s servers in this mode. None ticked: they stay as they are.'), P.mSrvs),
        h('div', { class: 'full row' }, button('Add the mode', () => go('share.mode.add', {
          name: val('sh-mname'), about: val('sh-mabout'),
          instances: list(SH.data.instances).filter((i) => val('sh-mi-' + i)),
          servers: list(SH.data.servers).map((x) => x.name).filter((n) => val('sh-ms-' + n)) }), 'primary'),
          h('span', { class: 'note' }, 'A mode with the name of one that is there changes it.'))));
      return [card('The name', SH.data.path, P.top),
        card('Modes', 'which instances run here', h('p', { class: 'note' }, 'Switching stops the instances of the other modes and starts this one\'s. While they load, the router sends the requests to the other servers.'), P.modes,
          h('div', { class: 'row' }, check('sh-mmock', 'Mock engine: try a switch with no cards and no model')), P.mAdd),
        card('Servers', 'behind the name', P.servers, P.ask, P.add), team, card('Requests', 'newest first', P.reqs)];
    };
    const MSTATE = { loaded: INST.loaded, loading: INST.loading, starting: INST.starting, stopped: INST.stopped,
      'not running': ['idle', '', 'Not running'], 'no config': ['bad', '!', 'No config here'] };
    const fillModes = (d) => {
      const ik = list(d.instances).join(','), sk = list(d.servers).map((x) => x.name).join(',');
      if (ik !== P.mKeys[0]) {                     // the boxes are made again only when the names change: ticks stay
        P.mKeys[0] = ik;
        P.mInsts.replaceChildren(...(list(d.instances).length ? list(d.instances).map((i) => check('sh-mi-' + i, i)) : [h('span', { class: 'muted' }, 'No instance yet: make one on the Serve page.')]));
      }
      if (sk !== P.mKeys[1]) {
        P.mKeys[1] = sk;
        P.mSrvs.replaceChildren(...list(d.servers).map((x) => check('sh-ms-' + x.name, x.name)));
      }
      const modes = list(d.modes);
      if (modes.length && modes[0].error) { P.modes.replaceChildren(errNote(modes[0].error)); return; }
      const busyTask = list(L.tasks).some((t) => t.state === 'running' && t.group === 'mode');
      const rows = modes.map((m) => {
        const pl = m.plan || {};
        const insts = list(m.instances).map((i) => h('div', null, h('code', null, i), ' ', pill(...(MSTATE[(d.states || {})[i]] || MSTATE['not running']))));
        const srv = m.servers ? m.servers.join(', ') + (pl.servers_off && pl.servers_off.length ? ' (' + pl.servers_off.join(', ') + ' off)' : '') : 'as they are';
        const others = list(pl.blockers).map((b) => b[1]).filter((w, k, a) => a.indexOf(w) === k);
        const kitOthers = others.filter((w) => list(d.instances).includes(w));
        const what = (extra) => [(pl.stop.length || extra.length ? 'Stops ' + pl.stop.concat(extra).join(', ') + '; requests running there are cut off. ' : '')
          + (pl.start.length ? 'Starts ' + pl.start.join(', ') + '. Loading takes a few minutes; meanwhile the router sends the requests to the other servers. ' : 'Its instances run already. ')
          + (m.servers ? 'The router uses ' + m.servers.join(', ') + (pl.servers_off && pl.servers_off.length ? ', not ' + pl.servers_off.join(', ') : '') + '.' : '')];
        const state = pl.state === 'on' ? pill('good', 'check', 'On') : pl.state === 'starting' ? pill('warn', '…', 'Starting') : h('span', { class: 'muted' }, 'Off');
        const acts = [];
        if (pl.missing && pl.missing.length) acts.push(h('div', { class: 'note' }, 'Make ' + pl.missing.join(', ') + ' on the Serve page first.'));
        else if (others.length && kitOthers.length < others.length) acts.push(h('div', { class: 'note' }, 'The cards are held by ' + others.join(', ') + '.'));
        else if (pl.state !== 'on' || (m.servers && pl.servers_off && list(d.servers).some((x) => m.servers.includes(x.name) === !!x.off))) {
          if (kitOthers.length) {
            acts.push(h('div', { class: 'note' }, 'Its cards are held by ' + kitOthers.join(', ') + ', which is in no mode.'));
            acts.push(button('Switch, also stopping ' + kitOthers.join(', '), () => go('share.mode', { name: m.name, stop_others: true, mock: val('sh-mmock') },
              ['Switch to ' + m.name + '?', what(kitOthers)[0], 'Switch']), 'small'));
          } else {
            const b = button('Switch to ' + m.name, () => go('share.mode', { name: m.name, mock: val('sh-mmock') }, ['Switch to ' + m.name + '?', what([])[0], 'Switch']), 'small primary');
            if (busyTask) b.disabled = true;
            acts.push(b);
          }
        }
        acts.push(button('Remove', () => go('share.mode.remove', { name: m.name }, ['Remove the mode ' + m.name + '?', 'What runs keeps running. Only the mode goes from the file.', 'Remove']), 'small'));
        return h('tr', null, h('td', null, h('strong', null, m.name), d.mode === m.name ? h('div', { class: 'note' }, 'chosen last') : ''),
          h('td', null, m.about || ''), h('td', null, insts.length ? insts : h('span', { class: 'muted' }, '–')), h('td', null, srv), h('td', null, state),
          h('td', null, h('div', { class: 'row' }, acts)));
      });
      P.modes.replaceChildren(rows.length ? table(['Mode', 'About', 'Instances here', 'Servers', 'State', ''], rows)
        : h('p', { class: 'note' }, 'No mode yet. A mode names the instances that run on this machine, for example mode1 = qwen4-2-2 and mode2 = qwen4-1-3.'));
    };
    const fill = (d) => {
      fillModes(d);
      const st = d.status || {};
      const on = !!d.running;
      const live = {};
      for (const x of list(st.servers)) live[x.name] = x;
      const up = list(st.servers).filter((x) => x.alive).length;
      const dl = h('dl', { class: 'facts' });
      fact(dl, 'Model name', h('strong', null, d.model));
      fact(dl, 'Address', h('code', null, d.address), on ? '' : h('span', { class: 'muted' }, '  (when it runs)'));
      fact(dl, 'Context', st.context ? num(st.context) + ' tokens' + (d.context ? ' (set in the config)' : ' (the smallest server\'s)') : '–');
      if (st.totals) fact(dl, 'Requests', num(st.totals.requests) + (st.totals.retried ? ', ' + st.totals.retried + ' sent on to a second server' : '') + (st.totals.refused ? ', ' + st.totals.refused + ' with a wrong key' : ''));
      P.top.replaceChildren(dl, h('div', { class: 'row' },
        on ? pill(up ? 'good' : 'warn', up ? 'check' : '!', up ? 'Running, ' + up + ' of ' + list(d.servers).length + ' server(s) up' : 'Running, no server answers')
          : pill('idle', '', 'Not running'),
        on ? button('Stop', () => go('share.stop', {}, ['Stop the router?', 'Requests that are running through it are cut off. The servers behind it keep running.', 'Stop']))
          : button('Start', () => go('share.start', {}), 'primary'),
        on ? button('Send one request', () => go('share.check', {})) : null,
        button('Status as text', () => go('share.status', {})),
        button('Show the config file', () => go('share.config', {}))));
      const srvRows = list(d.servers).map((x) => {
        const v = live[x.name];
        const state = x.off ? h('span', { class: 'muted' }, 'off (in the file)') : !on ? h('span', { class: 'muted' }, '–') : !v ? h('span', { class: 'muted' }, 'not asked yet')
          : v.alive ? h('span', null, v.loaded === false ? pill('warn', '…', 'Up, model not loaded') : pill('good', 'check', 'Up'),
            v.kind ? h('span', { class: 'muted' }, '  ' + v.kind + (v.router_mode ? ', router mode' : '')) : '',
            v.router_mode ? h('div', { class: 'note' }, 'its model ' + v.model + (v.loaded === false ? ' (the first request loads it)' : '')
              + (list(v.others).length ? '; also: ' + list(v.others).join(', ') : '')) : '')
          : h('span', null, pill('bad', '!', 'Down'), h('div', { class: 'note' }, v.why));
        return h('tr', null, h('td', null, h('strong', null, x.name)), h('td', null, h('code', null, x.url), x.key ? h('span', { class: 'muted' }, '  with a key') : '',
            x.model || (v && v.sends_model) ? h('div', { class: 'note' }, 'sent as ' + (x.model || v.sends_model)) : ''),
          h('td', null, state), h('td', { class: 'num' }, v && v.context ? (v.context_guessed ? 'about ' : '') + ctxK(v.context) : '–'),
          h('td', { class: 'num' }, v && v.slots ? (v.busy === null ? '?' : v.busy) + ' of ' + v.slots : '–'), h('td', { class: 'num' }, v ? v.engines : '–'),
          h('td', { class: 'num' }, v ? num(v.prefill) + ' / ' + v.decode + (v.pinned ? ' (set)' : v.measured ? '' : ' (until measured)') : '–'),
          h('td', { class: 'num' }, v ? num(v.routed) : '–'),
          h('td', null, button('Remove', () => go('share.server.remove', { name: x.name }, ['Remove the server ' + x.name + '?', 'Requests running there finish. New ones go to the other servers.', 'Remove']), 'small')));
      });
      P.servers.replaceChildren(srvRows.length ? table(['Name', 'Address', 'State', 'Context', 'Busy', 'Engines', 'Plans with tok/s (read / answer)', 'Sent', ''], srvRows)
        : h('p', { class: 'note' }, 'No server yet. Add this machine\'s instance first, then the other server.'));
      if (!srvRows.length) P.add.open = true;
      const mates = list(d.teammates);
      P.teamSub.textContent = mates.length ? 'each with a key' : 'no keys: anyone on the network may use it';
      const whoKey = ['all'].concat(mates.map((m) => m.name)).join(',');
      if (P.limWho.dataset.names !== whoKey) {      // made again only when the names change: the choice stays
        const was = P.limWho.value;
        P.limWho.dataset.names = whoKey;
        P.limWho.replaceChildren(h('option', { value: 'all' }, 'Everyone'), ...mates.map((m) => h('option', { value: m.name }, m.name)));
        if (whoKey.split(',').includes(was)) P.limWho.value = was;
        P.limFill();
      }
      const users = st.users || {};
      const short = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e4 ? Math.round(n / 1e3) + 'K' : String(n));
      const limShort = (l) => [l.at_once ? l.at_once + ' at once' : '', l.max_prompt ? 'prompt ≤ ' + short(l.max_prompt) : '', l.max_output ? 'answer ≤ ' + short(l.max_output) : '',
        l.prefill_per_hour ? short(l.prefill_per_hour) + ' read/h' : '', l.decode_per_hour ? short(l.decode_per_hour) + ' answered/h' : ''].filter(Boolean).join(', ') || 'none';
      P.mates.replaceChildren(mates.length ? table(['Name', 'Key', 'Now', 'Last hour: read / answered', 'Limits', ''], mates.map((m) => { const u = users[m.name]; return h('tr', null, h('td', null, h('strong', null, m.name)), h('td', null, h('code', null, m.key)),
        h('td', { class: 'num' }, u ? u.running + ' running' + (u.waiting ? ', ' + u.waiting + ' waiting' : '') : '–'),
        h('td', { class: 'num' }, u ? short(u.read_hour) + ' / ' + short(u.out_hour) + (u.refused ? ' (' + u.refused + ' refused)' : '') : '–'),
        h('td', null, limShort(m.limits || {})),
        h('td', null, h('div', { class: 'row' }, button('Pi config', () => go('share.pi', { name: m.name, address: val('sh-addr') }), 'small'),
          button('Remove', () => go('share.key.remove', { name: m.name }, ['Remove the key of ' + m.name + '?', 'Their requests are refused within 2 s.', 'Remove']), 'small')))); }))
        : '');
      const recent = list(st.recent);
      P.reqs.replaceChildren(recent.length ? table(['Time', 'Who', 'API', 'Server', 'Status', 'Prompt, about', 'Cached', 'Answer', 'Took'], recent.slice(0, 25).map((r) => h('tr', null,
        h('td', { class: 'num' }, when(r.time)), h('td', null, r.who), h('td', null, h('code', null, r.path.replace('/v1/', ''))),
        h('td', null, r.server || '–', r.tried && r.tried.length > 1 ? h('span', { class: 'muted' }, ' (after ' + r.tried.slice(0, -1).join(', ') + ')') : ''),
        h('td', { class: 'num' }, r.status), h('td', { class: 'num' }, num(r.tokens)),
        h('td', { class: 'num' }, r.cached !== null && r.cached !== undefined && r.prompt ? Math.round(100 * r.cached / r.prompt) + '%' : '–'),
        h('td', { class: 'num' }, r.out === null || r.out === undefined ? '–' : num(r.out)), h('td', { class: 'num' }, r.took + ' s'))))
        : h('p', { class: 'note' }, on ? 'No request yet.' : 'Start the router to see its requests.'));
    };
    const draw = () => {
      if (view !== 'share') return;
      const d = SH.data;
      const want = SH.error ? 'error' : !d ? null : d.broken ? 'broken' : d.conf ? 'conf' : 'none';
      if (!want) return;
      if (want === 'broken') {                     // drawn again each time: the reason changes as the file is fixed
        shape = want;
        box.replaceChildren(card('The name', d.path, errNote(d.broken), h('p', { class: 'note' },
          'Fix the file and this page reads it again by itself. ' + (d.running ? 'The running router keeps the last config that read well.' : ''))));
        return;
      }
      if (want !== shape) {
        shape = want;
        if (want === 'error') box.replaceChildren(card('The name', null, errNote(SH.error)));
        else if (want === 'none') box.replaceChildren(initForm());
        else box.replaceChildren(...build());
      }
      if (want === 'conf') fill(d);
    };
    const refresh = async () => { await loadShare(); draw(); };
    liveFns.push(refresh);
    if (SH.data) { const was = view; view = 'share'; draw(); view = was; }   // at once: the page keeps what was typed (keep())
    setTimeout(refresh, 0);
    return [lead, box];
  }

  const RENDER = { overview: vOverview, serve: vServe, tune: vTune, share: vShare, models: vModels, build: vBuild, sync: vSync, measure: vMeasure, tasks: vTasks };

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
    $('view').replaceChildren(h('p', { class: 'note' }, 'Loading: asking podman, the cards and the releases…'));
    try { await Promise.all([loadState(), loadLive()]); } catch (e) { fail(e); return; }
    show(location.hash.slice(1) || 'overview');
    setInterval(loadLive, 4000);
  }
  begin();
})();
