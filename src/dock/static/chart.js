// Stock detail screen: quote header, canvas candle / time-sharing chart, indicators, key stats.
(() => {
  const UP = '#30d158', DN = '#ff453a', MUT = '#6f7681', GRID = '#1a1d23', FG = '#f2f3f5';
  const COLORS = ['#ffcc00', '#bf5af2', '#40c8e0', '#ff9f0a'];
  const TABS = [['time', 'Time'], ['5d', '5D'], ['day', 'Day'], ['week', 'Week'], ['month', 'Month'], ['year', 'Year']];
  const MINS = ['1m', '5m', '15m', '30m', '60m'];

  // ---------- indicators (each returns arrays aligned with the bars; null = not enough history) ----------
  const sma = (a, n) => { let s = 0; return a.map((v, i) => { s += v; if (i >= n) s -= a[i - n]; return i >= n - 1 ? s / n : null; }); };
  const ema = (a, n) => { let p; return a.map(v => p = p === undefined ? v : p + (v - p) * 2 / (n + 1)); };
  const boll = (c, n = 20, k = 2) => {
    const mid = sma(c, n), dev = mid.map((m, i) => m === null ? null : Math.sqrt(c.slice(i - n + 1, i + 1).reduce((s, v) => s + (v - m) ** 2, 0) / n));
    return [mid, mid.map((m, i) => m === null ? null : m + k * dev[i]), mid.map((m, i) => m === null ? null : m - k * dev[i])];
  };
  const macd = c => { const f = ema(c, 12), s = ema(c, 26), dif = f.map((v, i) => v - s[i]), dea = ema(dif, 9); return [dif, dea, dif.map((v, i) => 2 * (v - dea[i]))]; };
  const kdj = bars => {
    let k = 50, d = 50; const K = [], D = [], J = [];
    bars.forEach((b, i) => {
      const w = bars.slice(Math.max(0, i - 8), i + 1), hi = Math.max(...w.map(x => x[2])), lo = Math.min(...w.map(x => x[3]));
      const r = hi === lo ? 50 : (b[4] - lo) / (hi - lo) * 100;
      k = (2 * k + r) / 3; d = (2 * d + k) / 3; K.push(k); D.push(d); J.push(3 * k - 2 * d);
    });
    return [K, D, J];
  };
  const rsi = (c, n) => { let up = 0, all = 0; return c.map((v, i) => { if (!i) return null; const x = v - c[i - 1]; up = (up * (n - 1) + Math.max(x, 0)) / n; all = (all * (n - 1) + Math.abs(x)) / n; return all ? up / all * 100 : 50; }); };

  const f2 = v => v == null ? '--' : Math.abs(v) < 1 ? v.toFixed(4) : v.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const big = v => { if (v == null) return '--'; for (const [n, s] of [[1e12, 'T'], [1e9, 'B'], [1e6, 'M'], [1e3, 'K']]) if (Math.abs(v) >= n) return (v / n).toFixed(2) + s; return String(Math.round(v * 100) / 100); };
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));

  let el, cv, ctx, sym, list = [], tf = localStorage.stTf || 'day', main = localStorage.stMain || 'MA', sub = localStorage.stSub || 'MACD';
  let data = null, stats = null, pos = null, count = 70, offset = 0, cross = null, timer = 0, statTimer = 0, gen = 0, series = null;
  const $ = id => document.getElementById(id);
  const intraday = () => tf === 'time';
  const get = async url => {
    const r = await fetch(url, {headers: {'x-token': localStorage.dockToken}}), d = await r.json();
    if (!r.ok) throw new Error(d.detail === 'Not Found' ? 'Dock on the PC is running old code. Restart it.' : d.detail || r.status);
    return d;
  };

  function build() {
    el = document.createElement('div'); el.id = 'stk';
    el.innerHTML = `<div class="sth"><button id="stback" aria-label="Back">‹</button><div><b id="stname"></b><span id="stcode"></span></div><button id="stprev" aria-label="Previous stock">◂</button><button id="stnext" aria-label="Next stock">▸</button></div>
      <div id="stbody"><div class="stq"><div><div id="stpx">--</div><div id="stchg"></div><div id="stext"></div></div><div id="stmini"></div></div>
      <div class="sttabs">${TABS.map(([k, n]) => `<button data-tf="${k}">${n}</button>`).join('')}<select id="stmin" aria-label="Minute candles"><option value="" disabled>Min ▾</option>${MINS.map(m => `<option value="${m}">${m}</option>`).join('')}</select></div>
      <div id="stlegend"></div><div id="stwrap"><canvas id="stcv"></canvas><div id="stmsg"></div></div>
      <div class="stind">${['MA', 'EMA', 'BOLL'].map(n => `<button data-main="${n}">${n}</button>`).join('')}<hr>${['MACD', 'KDJ', 'RSI'].map(n => `<button data-sub="${n}">${n}</button>`).join('')}</div>
      <div id="stpos"></div><div id="stgrid"></div><div id="stsrc"></div></div>`;
    document.body.appendChild(el);
    cv = $('stcv'); ctx = cv.getContext('2d');
    $('stback').onclick = close;
    $('stprev').onclick = () => step(-1); $('stnext').onclick = () => step(1);
    el.querySelectorAll('[data-tf]').forEach(b => b.onclick = () => setTf(b.dataset.tf));
    $('stmin').onchange = e => { e.target.blur(); setTf(e.target.value); };
    el.querySelectorAll('[data-main]').forEach(b => b.onclick = () => { main = localStorage.stMain = main === b.dataset.main ? 'none' : b.dataset.main; marks(); prepare(); draw(); });
    el.querySelectorAll('[data-sub]').forEach(b => b.onclick = () => { sub = localStorage.stSub = sub === b.dataset.sub ? 'none' : b.dataset.sub; marks(); prepare(); draw(); });
    gestures();
    new ResizeObserver(draw).observe($('stwrap'));
  }
  function marks() {
    el.querySelectorAll('[data-tf]').forEach(b => b.classList.toggle('on', b.dataset.tf === tf));
    const m = MINS.includes(tf); $('stmin').value = m ? tf : ''; $('stmin').classList.toggle('on', m);
    el.querySelectorAll('[data-main]').forEach(b => { b.classList.toggle('on', b.dataset.main === main); b.disabled = intraday(); b.style.opacity = intraday() ? .4 : 1; });
    el.querySelectorAll('[data-sub]').forEach(b => b.classList.toggle('on', b.dataset.sub === sub));
  }

  window.openStock = (s, all) => { if (!el) build(); list = all || [s]; el.classList.add('show'); show(s); };
  function close() { el.classList.remove('show'); gen++; clearTimeout(timer); clearTimeout(statTimer); }
  function step(d) { const i = list.indexOf(sym); if (list.length > 1) show(list[(i + d + list.length) % list.length]); }
  function show(s) {
    sym = s; stats = pos = null; $('stbody').scrollTop = 0;
    $('stcode').textContent = s; $('stname').textContent = s.replace(/^[A-Z]{2}\./, '');
    $('stpx').textContent = '--'; for (const id of ['stchg', 'stext', 'stmini', 'stgrid', 'stpos']) $(id).innerHTML = '';
    $('stpx').className = ''; $('stprev').style.visibility = $('stnext').style.visibility = list.length > 1 ? 'visible' : 'hidden';
    setTf(tf);
    get('/api/portfolio').then(d => { if (sym !== s) return; pos = (d.positions || []).find(p => p.symbol === s); header(); }).catch(() => {});
  }
  function setTf(t) {
    tf = localStorage.stTf = t; data = series = null; cross = null; offset = 0; count = 70; gen++;
    marks(); $('stlegend').textContent = ''; $('stmsg').textContent = 'Loading…'; draw();
    clearTimeout(timer); clearTimeout(statTimer); loadChart(gen); loadStats(gen);
  }
  async function loadChart(g) {
    try {
      const d = document.hidden && data ? data : await get(`/api/chart/${encodeURIComponent(sym)}?tf=${tf}`);
      if (g !== gen) return;
      if (data && offset > 0) offset += Math.max(0, d.bars.length - data.bars.length);  // stay put while looking at history
      data = d; $('stmsg').textContent = d.bars.length ? '' : 'No data for this timeframe';
      prepare(); draw(); header();
    } catch (e) { if (g !== gen) return; if (!data) $('stmsg').textContent = 'Couldn’t load the chart. ' + e.message; }
    timer = setTimeout(() => loadChart(g), data && data.source === 'futu' ? 3000 : 20000);
  }
  async function loadStats(g) {
    try { if (!document.hidden || !stats) { const s = await get('/api/stock/' + encodeURIComponent(sym)); if (g !== gen) return; stats = s; header(); draw(); } } catch (e) {}
    if (g === gen) statTimer = setTimeout(() => loadStats(g), stats && stats.source === 'futu' ? 3000 : 30000);
  }

  function header() {
    const s = stats || {}, lastBar = data && data.bars[data.bars.length - 1];
    const px = s.price ?? (lastBar && lastBar[4]), prev = s.prev_close;
    if (s.name) $('stname').textContent = s.name;
    if (px != null) {
      const chg = prev ? px - prev : null, cls = chg == null ? '' : chg >= 0 ? 'up' : 'dn', sign = chg >= 0 ? '+' : '';
      $('stpx').textContent = f2(px); $('stpx').className = cls;
      $('stchg').className = cls; $('stchg').textContent = chg == null ? '' : `${sign}${f2(chg)}  ${sign}${(chg / prev * 100).toFixed(2)}%`;
      $('stext').textContent = [['Pre', s.pre_price], ['After', s.after_price]].filter(x => x[1]).map(([n, v]) => `${n} ${f2(v)} (${v >= px ? '+' : ''}${((v / px - 1) * 100).toFixed(2)}%)`).join(' · ');
    }
    if (!stats) return;
    const vs = v => v == null || !prev ? '' : v >= prev ? 'up' : 'dn';
    $('stmini').innerHTML = [['High', f2(s.high), vs(s.high)], ['Open', f2(s.open), vs(s.open)], ['Low', f2(s.low), vs(s.low)], ['Prev', f2(prev), ''], ['Vol', big(s.volume), ''], ['Mkt cap', big(s.market_cap), ''], ['P/E', f2(s.pe_ttm), ''], ['52w high', f2(s.high52), '']]
      .map(([n, v, c]) => `<div><i>${n}</i><span class="${c}">${v}</span></div>`).join('');
    const pct = v => v == null ? null : v.toFixed(2) + '%';
    const rows = [['Open', s.open, f2], ['Prev close', prev, f2], ['High', s.high, f2], ['Low', s.low, f2], ['Volume', s.volume, big], ['Turnover', s.turnover, big], ['Turnover rate', pct(s.turnover_rate)], ['Amplitude', pct(s.amplitude)], ['Avg price', s.avg_price, f2], ['Volume ratio', s.volume_ratio, f2], ['Avg volume', s.avg_volume, big], ['Market cap', s.market_cap, big], ['Float cap', s.float_cap, big], ['Shares', s.shares, big], ['P/E (TTM)', s.pe_ttm, f2], [s.source === 'futu' ? 'P/E (static)' : 'P/E (fwd)', s.pe, f2], ['P/B', s.pb, f2], ['EPS (TTM)', s.eps, f2], ['Div yield', pct(s.div_yield)], ['Beta', s.beta, f2], ['52w high', s.high52, f2], ['52w low', s.low52, f2], ['Bid', s.bid == null ? null : f2(s.bid) + (s.bid_size ? ' × ' + big(s.bid_size) : '')], ['Ask', s.ask == null ? null : f2(s.ask) + (s.ask_size ? ' × ' + big(s.ask_size) : '')], ['Lot size', s.lot, big]];
    $('stgrid').innerHTML = rows.filter(r => r[1] != null).map(([n, v, f]) => `<div><i>${n}</i><span>${esc(f ? f(v) : v)}</span></div>`).join('');
    $('stpos').innerHTML = pos ? `<b>Your position</b><br>${pos.qty} @ ${f2(pos.cost)} · value ${big(pos.market_val)}<br><span class="${pos.pl_val >= 0 ? 'up' : 'dn'}">P/L ${pos.pl_val >= 0 ? '+' : ''}${f2(pos.pl_val)} (${pos.pl_pct.toFixed(2)}%)</span>` : '';
    $('stsrc').textContent = s.source === 'futu' ? 'Live from Futu OpenD' : 'From Yahoo Finance (may be delayed). Start Futu OpenD for live Futu data.';
  }

  // ---------- chart ----------
  function prepare() {
    if (!data) return;
    const b = data.bars, c = b.map(x => x[4]);
    let over = [];
    if (intraday()) {
      let pv = 0, v = 0;
      over = b.some(x => x[5]) ? [['Avg', b.map(x => { pv += (x[2] + x[3] + x[4]) / 3 * x[5]; v += x[5]; return v ? pv / v : null; }), COLORS[0]]] : [];
    } else if (main === 'MA' || main === 'EMA') over = [5, 10, 20, 60].map((n, i) => [main + n, (main === 'MA' ? sma : ema)(c, n), COLORS[i]]);
    else if (main === 'BOLL') over = boll(c).map((a, i) => [['MID', 'UP', 'LOW'][i], a, COLORS[i]]);
    let ind = [];
    if (sub === 'MACD') { const [d, e, h] = macd(c); ind = [['DIF', d, COLORS[0]], ['DEA', e, COLORS[1]], ['MACD', h, 'hist']]; }
    else if (sub === 'KDJ') ind = kdj(b).map((a, i) => ['KDJ'[i], a, COLORS[i]]);
    else if (sub === 'RSI') ind = [6, 12, 24].map((n, i) => ['RSI' + n, rsi(c, n), COLORS[i]]);
    series = {over, ind};
  }
  function view() {
    const n = data.bars.length;
    if (intraday() || tf === '5d') return {from: 0, to: n, slots: Math.max(n, data.slots || 0)};
    count = Math.max(Math.min(20, n), Math.min(count, n, 400));
    offset = Math.max(0, Math.min(offset, n - count));
    const to = n - Math.round(offset), size = Math.round(count);
    return {from: Math.max(0, to - size), to, slots: size};
  }
  function draw() {
    if (!el || !el.classList.contains('show')) return;
    const W = cv.clientWidth, H = cv.clientHeight, r = devicePixelRatio || 1;
    if (!W || !H) return;
    if (cv.width !== Math.round(W * r) || cv.height !== Math.round(H * r)) { cv.width = Math.round(W * r); cv.height = Math.round(H * r); }
    ctx.setTransform(r, 0, 0, r, 0, 0); ctx.clearRect(0, 0, W, H);
    if (!data || !data.bars.length || !series) return;
    const b = data.bars, {from, to, slots} = view(), step = W / slots, line = intraday() || tf === '5d';
    const x = i => (i - from + .5) * step, hasSub = series.ind.length > 0;
    const axisH = 16, volH = (H - axisH) * (hasSub ? .18 : .24), indH = hasSub ? (H - axisH) * .2 : 0, mainH = H - axisH - volH - indH;
    const idx = Array.from({length: to - from}, (_, i) => from + i);

    // price range
    let vals = idx.flatMap(i => line ? [b[i][4]] : [b[i][2], b[i][3]]);
    series.over.forEach(([, a]) => idx.forEach(i => a[i] != null && vals.push(a[i])));
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const prev = intraday() && stats && stats.prev_close;
    if (prev) { const d = Math.max(hi - prev, prev - lo, prev * .002); lo = prev - d; hi = prev + d; }  // centred on yesterday's close, like Futu
    const pad = (hi - lo) * Math.max(.06, 13 / mainH) || hi * .01 || 1; lo -= pad; hi += pad;
    const y = v => (hi - v) / (hi - lo) * mainH;

    ctx.lineWidth = 1; ctx.font = '10px -apple-system,system-ui,sans-serif';
    const hline = (yy, color = GRID, dash = []) => { ctx.strokeStyle = color; ctx.setLineDash(dash); ctx.beginPath(); ctx.moveTo(0, Math.round(yy) + .5); ctx.lineTo(W, Math.round(yy) + .5); ctx.stroke(); ctx.setLineDash([]); };
    const text = (s, xx, yy, color = MUT, align = 'left') => { ctx.fillStyle = color; ctx.textAlign = align; ctx.fillText(s, xx, yy); };
    for (let k = 0; k <= 4; k++) hline(mainH * k / 4);
    if (prev) hline(y(prev), '#4a4f58', [4, 4]);

    const path = (a, color, yf, width = 1) => {
      ctx.strokeStyle = color; ctx.lineWidth = width; ctx.beginPath(); let pen = false;
      idx.forEach(i => { if (a[i] == null) { pen = false; return; } pen ? ctx.lineTo(x(i), yf(a[i])) : ctx.moveTo(x(i), yf(a[i])); pen = true; });
      ctx.stroke(); ctx.lineWidth = 1;
    };
    const body = Math.max(1, step * .68);
    const rising = i => line ? b[i][4] >= (i ? b[i - 1][4] : b[i][1]) : b[i][4] >= b[i][1];
    if (line) {
      const close = b.map(v => v[4]), g = ctx.createLinearGradient(0, 0, 0, mainH);
      g.addColorStop(0, 'rgba(10,132,255,.35)'); g.addColorStop(1, 'rgba(10,132,255,0)');
      ctx.beginPath(); ctx.moveTo(x(from), mainH); idx.forEach(i => ctx.lineTo(x(i), y(close[i]))); ctx.lineTo(x(to - 1), mainH); ctx.fillStyle = g; ctx.fill();
      path(close, '#0a84ff', y, 1.5);
    } else idx.forEach(i => {
      const [, o, h, l, c] = b[i]; ctx.strokeStyle = ctx.fillStyle = c >= o ? UP : DN;
      ctx.beginPath(); ctx.moveTo(x(i), y(h)); ctx.lineTo(x(i), y(l)); ctx.stroke();
      ctx.fillRect(x(i) - body / 2, y(Math.max(o, c)), body, Math.max(1, Math.abs(y(o) - y(c))));
    });
    series.over.forEach(([, a, color]) => path(a, color, y));
    // axis labels: price on the left, % from previous close on the right for the time chart
    for (let k = 0; k <= 4; k++) {
      const v = hi - (hi - lo) * k / 4, yy = Math.min(mainH - 3, Math.max(10, mainH * k / 4 - 3));
      text(f2(v), 4, yy, prev ? (v >= prev ? UP : DN) : MUT);
      if (prev) text(((v / prev - 1) * 100).toFixed(2) + '%', W - 4, yy, v >= prev ? UP : DN, 'right');
    }
    if (!line) {  // flag the highest and lowest candle on screen
      for (const [col, pick] of [[2, Math.max], [3, Math.min]]) {
        const v = pick(...idx.map(i => b[i][col])), i = idx.find(i => b[i][col] === v), right = x(i) < W / 2;
        text(right ? '← ' + f2(v) : f2(v) + ' →', x(i), y(v) + (col === 2 ? -2 : 10), FG, right ? 'left' : 'right');
      }
    }
    // volume
    const vTop = mainH, vMax = Math.max(1, ...idx.map(i => b[i][5]));
    hline(vTop, '#2a2d34');
    idx.forEach(i => { const h = b[i][5] ? Math.max(1.5, b[i][5] / vMax * (volH - 14)) : 0; ctx.fillStyle = rising(i) ? UP : DN; ctx.fillRect(x(i) - body / 2, vTop + volH - h, body, h); });
    text('VOL ' + big(b[cross ?? to - 1]?.[5]), 4, vTop + 11);
    // sub indicator
    if (hasSub) {
      const top = vTop + volH, all = series.ind.flatMap(([, a]) => idx.map(i => a[i]).filter(v => v != null));
      let a0 = Math.min(...all), a1 = Math.max(...all);
      if (sub === 'MACD') { a1 = Math.max(Math.abs(a0), Math.abs(a1)) || 1; a0 = -a1; }
      const yi = v => top + 14 + (a1 - v) / ((a1 - a0) || 1) * (indH - 17);
      hline(top, '#2a2d34');
      series.ind.forEach(([, a, color]) => {
        if (color === 'hist') idx.forEach(i => { ctx.fillStyle = a[i] >= 0 ? UP : DN; ctx.fillRect(x(i) - Math.max(1, body / 3) / 2, Math.min(yi(0), yi(a[i])), Math.max(1, body / 3), Math.abs(yi(a[i]) - yi(0))); });
        else path(a, color, yi);
      });
      let lx = 4;
      series.ind.forEach(([n, a, color]) => { const v = a[cross ?? to - 1], s = `${n} ${v == null ? '--' : v.toFixed(2)}`; text(s, lx, top + 11, color === 'hist' ? FG : color); lx += ctx.measureText(s).width + 10; });
    }
    // time axis
    const label = t => intraday() ? t.slice(11) : tf === '5d' ? t.slice(5, 10) : t.length > 10 ? t.slice(5) : tf === 'day' ? t : tf === 'year' ? t.slice(0, 4) : t.slice(0, 7);
    text(label(b[from][0]), 4, H - 4);
    if (to - from > 2) { const mid = from + Math.floor((to - from) / 2); text(label(b[mid][0]), x(mid), H - 4, MUT, 'center'); text(label(b[to - 1][0]), Math.min(W - 4, x(to - 1)), H - 4, MUT, 'right'); }
    // crosshair
    if (cross != null && cross >= from && cross < to) {
      const cx = x(cross), cy = y(b[cross][4]);
      ctx.strokeStyle = '#9aa1ac'; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(cx, 0); ctx.lineTo(cx, H - axisH); ctx.stroke(); ctx.setLineDash([]);
      hline(cy, '#9aa1ac', [3, 3]);
      const tag = (s, xx, yy) => { const w = ctx.measureText(s).width + 8; xx = Math.max(0, Math.min(W - w, xx)); ctx.fillStyle = '#2a2d34'; ctx.fillRect(xx, yy - 8, w, 15); text(s, xx + 4, yy + 3, FG); };
      tag(f2(b[cross][4]), cx < W / 2 ? W : 0, cy); tag(b[cross][0], cx - 45, H - 8);
    }
    legend(cross ?? to - 1);
  }
  function legend(i) {
    const b = data.bars[i]; if (!b) return;
    const ref = i ? data.bars[i - 1][4] : b[1], base = intraday() && stats && stats.prev_close || ref, chg = (b[4] / base - 1) * 100;
    const span = (s, c) => `<span${c ? ` style="color:${c}"` : ''}>${s}</span>`;
    const top = cross == null ? '' : (intraday() ? span(b[0].slice(11)) + span('Price ' + f2(b[4]), chg >= 0 ? UP : DN) : span(b[0]) + span('O ' + f2(b[1])) + span('H ' + f2(b[2])) + span('L ' + f2(b[3])) + span('C ' + f2(b[4]), b[4] >= b[1] ? UP : DN)) + span(`${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%`, chg >= 0 ? UP : DN) + '<br>';
    const html = top + series.over.map(([n, a, c]) => span(`${n} ${f2(a[i])}`, c)).join('');
    if (html !== legend.html || !$('stlegend').innerHTML) $('stlegend').innerHTML = legend.html = html;
  }

  // drag = pan, pinch / wheel = zoom, tap or hold = crosshair
  function gestures() {
    const pts = new Map(); let start = null, hold = 0;
    const at = px => { const {from, to, slots} = view(); return Math.max(from, Math.min(to - 1, from + Math.floor((px - cv.getBoundingClientRect().left) / (cv.clientWidth / slots)))); };
    const gap = () => { const [a, b] = [...pts.values()]; return Math.abs(a.x - b.x) || 1; };
    cv.addEventListener('pointerdown', e => {
      if (!data || !data.bars.length) return;
      cv.setPointerCapture(e.pointerId); pts.set(e.pointerId, {x: e.clientX});
      clearTimeout(hold);
      if (pts.size === 2) { start = {pinch: gap(), count}; cross = null; draw(); return; }
      start = {x: e.clientX, offset, mode: cross != null ? 'cross' : null, had: cross != null};
      hold = setTimeout(() => { if (start && !start.mode) { start.mode = 'cross'; cross = at(e.clientX); draw(); } }, 250);
    });
    cv.addEventListener('pointermove', e => {
      if (!pts.has(e.pointerId) || !start) return;
      pts.set(e.pointerId, {x: e.clientX});
      if (start.pinch) { if (pts.size === 2) { count = start.count * start.pinch / gap(); draw(); } return; }
      const dx = e.clientX - start.x;
      if (!start.mode && Math.abs(dx) > 8) { clearTimeout(hold); start.mode = intraday() || tf === '5d' ? 'cross' : 'pan'; }
      if (start.mode === 'pan') offset = start.offset + dx / (cv.clientWidth / view().slots);
      else if (start.mode === 'cross') { cross = at(e.clientX); start.moved = start.moved || Math.abs(dx) > 8; }
      if (start.mode) draw();
    });
    const end = e => {
      if (!pts.delete(e.pointerId)) return;
      clearTimeout(hold);
      if (start && !start.pinch && e.type === 'pointerup') {
        if (!start.mode) { cross = at(e.clientX); draw(); }                   // tap: show
        else if (start.had && !start.moved) { cross = null; legend.html = ''; draw(); }  // tap again: hide
      }
      if (!pts.size) start = null;
    };
    cv.addEventListener('pointerup', end); cv.addEventListener('pointercancel', end);
    cv.addEventListener('wheel', e => { e.preventDefault(); count *= e.deltaY > 0 ? 1.15 : .87; draw(); }, {passive: false});
    addEventListener('keydown', e => e.key === 'Escape' && el.classList.contains('show') && close());
  }
})();
