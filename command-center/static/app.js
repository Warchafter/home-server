// Command Center frontend: one SSE stream drives an amber phosphor instrument.
//   top band   three lines of readouts (brightness = severity; one hot value at most)
//   field      SPEC: waterfall, x = containers, time flows down, brightness = traffic
//              MAP:  topology, particles = real per-container traffic
//   CH list    one pill per container; the tracked one gets a leader line into the field
//   REQ / LOG  request pipeline and typewriter event log
//   ruler      waterfall window + host uptime timecode
// Alerts and live events become callouts with a single-elbow leader line.
// No dependencies, no build step.

const $ = (s, el = document) => el.querySelector(s);
const params = new URLSearchParams(location.search);
const VIEW = params.get('view');
const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
if (VIEW) document.body.classList.add(`view-${VIEW}`);
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};

// ---------------------------------------------------------------- formatting
const pad2 = (n) => String(n).padStart(2, '0');
const fmtR = (Bps) => {  // bits/s, unit implied
  const b = (Bps || 0) * 8;
  if (b < 1e3) return `${b | 0}`;
  if (b < 1e6) return `${(b / 1e3).toFixed(b < 1e4 ? 1 : 0)}K`;
  if (b < 1e9) return `${(b / 1e6).toFixed(b < 1e7 ? 1 : 0)}M`;
  return `${(b / 1e9).toFixed(2)}G`;
};
const fmtSz = (n) => {
  if (n == null) return '-';
  const u = ['B', 'K', 'M', 'G', 'T'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i ? 1 : 0)}${u[i]}`;
};
const fmtDur = (s) => {
  if (s == null || !isFinite(s)) return '-';
  s = Math.max(0, s | 0);
  if (s < 60) return `${s}S`;
  if (s < 3600) return `${(s / 60) | 0}M${pad2(s % 60)}S`;
  if (s < 86400) return `${(s / 3600) | 0}H${pad2(((s % 3600) / 60) | 0)}M`;
  return `${(s / 86400) | 0}D${pad2(((s % 86400) / 3600) | 0)}H`;
};
const fmtTC = (s) => `${pad2((s / 3600) | 0)}:${pad2(((s % 3600) / 60) | 0)}:${pad2((s % 60) | 0)}`;
const fmtClock = (d) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const clamp = (x, a = 0, b = 1) => Math.max(a, Math.min(b, x));
function hash(s) { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return h >>> 0; }

// ---------------------------------------------------------------- palette (one hue)
const C = { k: '#000', g0: '#120a00', g1: '#2a1800', g2: '#4a2a00', g3: '#7a4700', p0: '#c27600', p: '#ff9d00', b: '#ffc95e', h: '#fff3c4' };
const STOPS = [[0, [0, 0, 0]], [0.08, [42, 24, 0]], [0.3, [107, 62, 0]], [0.6, [255, 157, 0]], [0.85, [255, 201, 94]], [1, [255, 243, 196]]];
const LUT = Array.from({ length: 256 }, (_, i) => {
  const t = i / 255;
  let j = 0;
  while (j < STOPS.length - 2 && t > STOPS[j + 1][0]) j++;
  const [t0, c0] = STOPS[j], [t1, c1] = STOPS[j + 1];
  const u = (t - t0) / (t1 - t0);
  return `rgb(${c0.map((c, k) => Math.round(c + (c1[k] - c) * u)).join(',')})`;
});
const ramp = (x) => LUT[Math.round(clamp(x) * 255)];
const level = (Bps) => clamp(Math.log10(((Bps || 0) * 8) / 2e4 + 1e-9) / 4);  // ≤20 Kb/s idle chatter → 0, 2 Mb/s → .5, 200 Mb/s → 1

function hatch(ctx, color, gap = 5) {
  const t = document.createElement('canvas');
  t.width = t.height = gap;
  const g = t.getContext('2d');
  g.strokeStyle = color; g.lineWidth = 1;
  g.beginPath();
  for (const o of [-gap, 0, gap]) { g.moveTo(o, gap); g.lineTo(o + gap, 0); }
  g.stroke();
  return ctx.createPattern(t, 'repeat');
}

// ---------------------------------------------------------------- model
const S = { containers: {}, host: {}, vpn: {}, qbit: {}, journeys: [], sources: {}, boot: null, skew: 0, events: [], linkOk: false };
const nowS = () => Date.now() / 1000 + S.skew;   // server clock
const WF = { step: 5, rows: [] };                // rows: {ts, v: {name: bytes/s}}
const WINDOW_S = 20 * 60;                        // waterfall height covers 20 min

const GROUPS = [
  ['NET', ['gluetun', 'qbittorrent', 'adguard', 'caddy', 'vaultwarden', 'syncthing']],
  ['ARR', ['seerr', 'sonarr', 'radarr', 'prowlarr', 'flaresolverr', 'bazarr', 'profilarr', 'cleanuparr']],
  ['MEDIA', ['jellyfin', 'kavita', 'calibre-web', 'storyteller', 'homeassistant']],
  ['OBS', ['homepage', 'uptime-kuma', 'grafana', 'prometheus', 'cadvisor', 'node-exporter', 'mcp', 'command-center']],
  ['SYS', ['dockerproxy', 'autoheal', 'autoheal-proxy', 'diun', 'backrest', 'vaultwarden-backup']],
];
const ABBR = {
  'vaultwarden-backup': 'VW-BACKUP', 'autoheal-proxy': 'AH-PROXY', 'command-center': 'CMD-CTR', 'node-exporter': 'NODE-EXP',
  homeassistant: 'HOME-ASST', 'uptime-kuma': 'UPTIME-K', flaresolverr: 'FLARESOLV', 'calibre-web': 'CALIBRE',
  storyteller: 'STORYTLR', vaultwarden: 'VAULTWRDN', qbittorrent: 'QBITTORR', dockerproxy: 'DOCKERPRX',
};
const ab = (n) => (ABBR[n] || n).toUpperCase();

const PORTS = {
  homepage: 80, 'uptime-kuma': 8090, adguard: 8091, jellyfin: 8093, sonarr: 8094, radarr: 8095,
  prowlarr: 8096, qbittorrent: 8097, homeassistant: 8098, syncthing: 8099, grafana: 8100, kavita: 8101, 'calibre-web': 8102,
  profilarr: 8103, bazarr: 8104, cleanuparr: 8107, seerr: 8108, storyteller: 8109, 'command-center': 8110,
};
const linkFor = (name) => {
  if (name === 'vaultwarden') return `https://${location.hostname}:8092`;
  const p = PORTS[name];
  return p ? `${location.protocol}//${location.hostname}${p === 80 ? '' : `:${p}`}` : null;
};

// Columns: grouped order shared by the waterfall and the CH list.
let COLS = [], COLKEY = '';
function columns() {
  const names = Object.keys(S.containers);
  const key = names.slice().sort().join(',');
  if (key === COLKEY) return false;
  COLKEY = key;
  const have = new Set(names), used = new Set();
  COLS = [];
  for (const [g, list] of GROUPS) for (const n of list) if (have.has(n)) { COLS.push({ name: n, group: g }); used.add(n); }
  for (const n of names.filter((x) => !used.has(x)).sort()) COLS.push({ name: n, group: 'ETC' });
  return true;
}

// ---------------------------------------------------------------- alerts + callouts
const alertSince = new Map();
let ALERTS = [];
function computeAlerts() {
  const out = [];
  for (const c of Object.values(S.containers)) {
    if (c.state !== 'running') out.push({ key: `down:${c.name}`, col: c.name, sev: 2, kind: 'DOWN', obj: ab(c.name) });
    else if (c.health === 'unhealthy') out.push({ key: `unh:${c.name}`, col: c.name, sev: 2, kind: 'UNHLTH', obj: ab(c.name) });
  }
  const h = S.host || {};
  if (h.nvme != null && h.nvme >= 70) out.push({ key: 'nvme', col: 'node-exporter', sev: 1, kind: 'TEMP', obj: `NVME ${h.nvme.toFixed(0)}C` });
  if (S.sources.vpn?.ok && !S.vpn.country && S.containers.gluetun) out.push({ key: 'vpn', col: 'gluetun', sev: 2, kind: 'NO EXIT', obj: 'VPN TUNNEL' });
  const keys = new Set(out.map((a) => a.key));
  for (const k of [...alertSince.keys()]) if (!keys.has(k)) alertSince.delete(k);
  for (const a of out) { if (!alertSince.has(a.key)) alertSince.set(a.key, { ts: nowS(), born: performance.now() }); Object.assign(a, alertSince.get(a.key)); }
  ALERTS = out.sort((a, b) => b.sev - a.sev || a.ts - b.ts);
}
const alertFor = (name) => ALERTS.find((a) => a.col === name);

// Event → instrument vocabulary
const TAG = { docker: 'DKR', sonarr: 'SON', radarr: 'RAD', qbit: 'TOR', seerr: 'REQ', vpn: 'VPN', system: 'SYS' };
const KINDS = [
  [/^grabbed /i, 'GRAB'], [/^imported /i, 'IMPORT'], [/failed/i, 'FAIL'], [/^finished downloading/i, 'DONE'],
  [/ requested /i, 'NEW'], [/approved/i, 'APPR'], [/VPN exit/i, 'MOVE'], [/ started$/i, 'START'], [/ exited/i, 'EXIT'],
  [/out of memory/i, 'OOM'], [/UNHEALTHY/, 'UNHLTH'], [/recovered/i, 'RECOV'], [/hotspot/i, 'HOT'], [/cooled/i, 'COOL'],
];
function parseEvent(ev) {
  const t = ev.text || '';
  const kind = (KINDS.find(([re]) => re.test(t)) || [null, 'EVT'])[1];
  let obj = t;
  let m;
  if ((m = t.match(/^grabbed (.+?)( · |$)/i))) obj = m[1];
  else if ((m = t.match(/^imported (.+?) into/i))) obj = m[1];
  else if ((m = t.match(/^download failed: (.+?)( \(|$)/i))) obj = m[1];
  else if ((m = t.match(/^finished downloading (.+)$/i))) obj = m[1];
  else if ((m = t.match(/ requested (.+)$/i))) obj = m[1];
  else if ((m = t.match(/approved: (.+)$/i))) obj = m[1];
  else if ((m = t.match(/moved to (.+)$/i))) obj = m[1];
  else if ((m = t.match(/(\d+) °C/))) obj = `NVME ${m[1]}C`;
  else if (ev.src === 'docker') obj = t.split(' ')[0];
  let col = { sonarr: 'sonarr', radarr: 'radarr', qbit: 'qbittorrent', seerr: 'seerr', vpn: 'gluetun', system: 'node-exporter' }[ev.src];
  if (ev.src === 'docker') col = t.split(' ')[0];
  const sev = ev.level === 'err' ? 2 : ev.level === 'warn' ? 1 : 0;
  return { kind, obj: obj.toUpperCase(), col, sev, tag: TAG[ev.src] || ev.src.toUpperCase().slice(0, 3) };
}

const CALLOUTS = [];  // transient, from live events
function calloutFromEvent(ev) {
  const p = parseEvent(ev);
  if (!p.col) return;
  CALLOUTS.push({ ...p, ts: ev.ts, born: performance.now(), until: performance.now() + (p.sev ? 40000 : 24000) });
  while (CALLOUTS.length > 4) CALLOUTS.shift();
}

// Draw alert + event callouts. anchor(name, ts) → [x, y] | null in canvas coords.
function drawCallouts(ctx, anchor, W, H, font, pat) {
  const nowP = performance.now();
  for (let i = CALLOUTS.length - 1; i >= 0; i--) if (CALLOUTS[i].until < nowP) CALLOUTS.splice(i, 1);
  const items = [
    ...ALERTS.slice(0, 3).map((a) => ({ ...a, tag: a.sev === 2 ? 'ALRT' : 'WARN', persistent: true })),
    ...CALLOUTS,
  ];
  const placed = [];
  ctx.font = `16px ${font}`;
  ctx.textBaseline = 'top';
  for (const it of items) {
    const at = anchor(it.col, it.ts);
    if (!at) continue;
    const [x, y] = at;
    const age = nowS() - it.ts;
    const lines = [`${it.kind} ${it.tag}`, it.obj.length > 22 ? `${it.obj.slice(0, 21)}~` : it.obj, `${it.persistent ? 'DUR' : 'AGE'} ${fmtDur(age)}`];
    const bw = Math.ceil(Math.max(...lines.map((l) => ctx.measureText(l).width))) + 14, bh = 3 * 15 + 8;
    const right = x < W * 0.55;
    let bx = right ? x + 30 : x - 30 - bw;
    bx = clamp(bx, 4, W - bw - 4);
    let by = clamp(y - bh - 16, 4, H - bh - 4);
    for (let guard = 0; guard < 8; guard++) {
      const hit = placed.find((p) => bx < p.x + p.w + 4 && bx + bw + 4 > p.x && by < p.y + p.h + 5 && by + bh + 5 > p.y);
      if (!hit) break;
      by = hit.y + hit.h + 6;
      if (by > H - bh - 4) { by = clamp(y - bh - 16, 4, H - bh - 4); bx = right ? Math.min(W - bw - 4, hit.x + hit.w + 8) : Math.max(4, hit.x - bw - 8); }
    }
    placed.push({ x: bx, y: by, w: bw, h: bh });

    const grow = REDUCED ? 1 : clamp((nowP - it.born) / 450);
    const fade = it.persistent ? 1 : clamp((it.until - nowP) / 1500);
    const col = it.sev === 2 ? C.h : it.sev === 1 ? C.b : C.p;
    ctx.save();
    ctx.globalAlpha = fade;
    ctx.strokeStyle = col; ctx.lineWidth = 1;
    ctx.shadowColor = C.p; ctx.shadowBlur = 6;
    // leader: anchor → vertical → horizontal into the box (one 90° elbow)
    const my = by + bh / 2, ex = x <= bx ? bx : bx + bw;
    const L1 = Math.abs(my - y), L2 = Math.abs(ex - x), L = L1 + L2;
    const d = grow * L;
    ctx.beginPath();
    ctx.moveTo(Math.round(x) + 0.5, Math.round(y) + 0.5);
    const vy = y + Math.sign(my - y) * Math.min(d, L1);
    ctx.lineTo(Math.round(x) + 0.5, Math.round(vy) + 0.5);
    if (d > L1) ctx.lineTo(Math.round(x + Math.sign(ex - x) * (d - L1)) + 0.5, Math.round(my) + 0.5);
    ctx.stroke();
    ctx.strokeRect(Math.round(x) - 3.5, Math.round(y) - 3.5, 7, 7);
    const show = REDUCED ? 1 : clamp((nowP - it.born - 380) / 260);
    if (show > 0) {
      ctx.globalAlpha = fade * show;
      ctx.shadowBlur = 0;
      ctx.fillStyle = C.k;
      ctx.fillRect(bx, by, bw, bh);
      if (it.sev === 2) { ctx.fillStyle = pat; ctx.fillRect(bx + 1, by + 1, bw - 2, 17); ctx.fillStyle = C.k; ctx.fillRect(bx + 4, by + 3, ctx.measureText(lines[0]).width + 6, 15); }
      ctx.strokeRect(Math.round(bx) + 0.5, Math.round(by) + 0.5, bw - 1, bh - 1);
      ctx.shadowColor = C.p; ctx.shadowBlur = 4;
      lines.forEach((l, i) => {
        ctx.fillStyle = i === 0 ? col : i === 1 ? C.p : C.p0;
        ctx.fillText(l, bx + 7, by + 5 + i * 15);
      });
    }
    ctx.restore();
  }
}

// ---------------------------------------------------------------- tracked channel
// One channel is "on" at a time: hover wins, then the worst alert, then the busiest.
let HOVER = null, AUTO = null, autoAt = 0, TRACK = null, trackAt = 0;
function latestRow() { return WF.rows[WF.rows.length - 1]?.v || {}; }
function pickTrack() {
  const nowP = performance.now();
  if (nowP - autoAt > 20000 || !S.containers[AUTO]) {
    const v = latestRow();
    let best = null, bv = -1;
    for (const c of COLS) if ((v[c.name] || 0) > bv) { bv = v[c.name] || 0; best = c.name; }
    AUTO = best; autoAt = nowP;
  }
  const t = HOVER || ALERTS.find((a) => a.sev === 2 && S.containers[a.col])?.col || AUTO;
  if (t !== TRACK) { TRACK = t; trackAt = nowP; }
}

// ---------------------------------------------------------------- topology model (MAP)
const LAYOUT = {
  internet: [0.02, 0.28], lan: [0.02, 0.74],
  gluetun: [0.165, 0.13], adguard: [0.165, 0.42], caddy: [0.165, 0.63], vaultwarden: [0.165, 0.9],
  qbittorrent: [0.31, 0.07], cleanuparr: [0.31, 0.25], profilarr: [0.31, 0.43], syncthing: [0.31, 0.64], 'vaultwarden-backup': [0.31, 0.92],
  sonarr: [0.45, 0.06], radarr: [0.45, 0.23], seerr: [0.45, 0.41], jellyfin: [0.45, 0.59], storyteller: [0.45, 0.77], homeassistant: [0.45, 0.94],
  prowlarr: [0.59, 0.08], bazarr: [0.59, 0.27], kavita: [0.59, 0.58], 'calibre-web': [0.59, 0.75], backrest: [0.59, 0.93],
  flaresolverr: [0.73, 0.06], homepage: [0.73, 0.39], 'uptime-kuma': [0.73, 0.55], mcp: [0.73, 0.73], autoheal: [0.73, 0.92],
  grafana: [0.86, 0.25], prometheus: [0.86, 0.43], 'command-center': [0.86, 0.61], dockerproxy: [0.86, 0.79], 'autoheal-proxy': [0.86, 0.95],
  'node-exporter': [0.975, 0.33], cadvisor: [0.975, 0.53], diun: [0.975, 0.86],
};
const GATEWAYS = new Set(['gluetun', 'adguard', 'caddy']);
const INFRA = new Set(['flaresolverr', 'prometheus', 'node-exporter', 'cadvisor', 'dockerproxy', 'autoheal', 'autoheal-proxy', 'diun', 'vaultwarden-backup', 'mcp', 'command-center']);
const VIRTUAL = { internet: 'WAN', lan: 'LAN' };
const E = (a, b, driver, kind = 'web') => ({ a, b, driver, kind });
const WEB_VIA_CADDY = ['jellyfin', 'seerr', 'sonarr', 'radarr', 'prowlarr', 'homeassistant', 'syncthing', 'grafana', 'kavita', 'calibre-web',
  'profilarr', 'bazarr', 'cleanuparr', 'storyteller', 'uptime-kuma', 'homepage', 'mcp', 'command-center'];
const EDGES = [
  E('internet', 'gluetun', 'gluetun', 'tunnel'),
  E('gluetun', 'qbittorrent', null, 'netns'),
  E('lan', 'caddy', 'caddy'),
  E('lan', 'adguard', 'adguard', 'dns'),
  E('adguard', 'internet', 'adguard', 'dns'),
  E('lan', 'vaultwarden', 'vaultwarden'),
  E('lan', 'syncthing', 'syncthing'),
  E('backrest', 'internet', 'backrest', 'backup'),
  ...WEB_VIA_CADDY.map((t) => E('caddy', t, t)),
  E('caddy', 'qbittorrent', null), E('caddy', 'adguard', null),
  E('sonarr', 'prowlarr', 'prowlarr', 'api'), E('radarr', 'prowlarr', 'prowlarr', 'api'), E('prowlarr', 'flaresolverr', 'flaresolverr', 'api'),
  E('sonarr', 'qbittorrent', 'sonarr', 'api'), E('radarr', 'qbittorrent', 'radarr', 'api'),
  E('seerr', 'sonarr', 'seerr', 'api'), E('seerr', 'radarr', 'seerr', 'api'), E('seerr', 'jellyfin', 'seerr', 'api'),
  E('bazarr', 'sonarr', 'bazarr', 'api'), E('bazarr', 'radarr', 'bazarr', 'api'),
  E('profilarr', 'sonarr', 'profilarr', 'api'), E('profilarr', 'radarr', 'profilarr', 'api'),
  E('cleanuparr', 'qbittorrent', 'cleanuparr', 'api'), E('cleanuparr', 'sonarr', 'cleanuparr', 'api'), E('cleanuparr', 'radarr', 'cleanuparr', 'api'),
  E('prometheus', 'node-exporter', 'node-exporter', 'api'), E('prometheus', 'cadvisor', 'cadvisor', 'api'), E('grafana', 'prometheus', 'grafana', 'api'),
  E('mcp', 'prometheus', 'mcp', 'api'), E('mcp', 'dockerproxy', 'mcp', 'api'),
  E('command-center', 'prometheus', 'command-center', 'api'), E('command-center', 'dockerproxy', 'command-center', 'api'),
  E('homepage', 'dockerproxy', 'homepage', 'api'), E('diun', 'dockerproxy', 'diun', 'api'), E('autoheal', 'autoheal-proxy', 'autoheal', 'api'),
  E('vaultwarden-backup', 'vaultwarden', null, 'volume'),
];
const DASH = { dns: [1, 3], backup: [6, 3, 1, 3], volume: [1, 4], tunnel: [8, 5] };

// ---------------------------------------------------------------- the field (SPEC | MAP)
const field = (() => {
  const wrap = $('#fwrap'), cv = $('#fcv'), ctx = cv.getContext('2d'), tip = $('#tip');
  const mk = () => { const c = document.createElement('canvas'); return [c, c.getContext('2d')]; };
  const [wfL, wctx] = mk(), [mapL, mctx] = mk(), [blurC, bctx] = mk();
  let wfRef = 0, wfDirty = true, mapDirty = true, mapKey = '';
  let W = 0, H = 0, dpr = 1, portrait = false, lastT = performance.now(), font = '"VT323", monospace';
  let mode = ['spec', 'map'].includes(params.get('field')) ? params.get('field') : (store.get('cc.field') === 'map' ? 'map' : 'spec');
  let pat = null, patDim = null, patM = null, noise = null;
  let mouse = null;  // [x, y] while hovering

  // --- spec geometry: one horizontal lane per container, lined up with its
  // pill in the CH list; time runs left to right, NOW at the right edge.
  const G = { top: 6, bottom: 6, left: 8, right: 10, lanes: new Map(), groups: [], pps: 1, gutter: false };
  function specLayout() {
    if (!W) return;
    G.lanes.clear(); G.groups = [];
    const first = COLS.length ? pills.el(COLS[0].name) : null;
    G.gutter = !(first && first.offsetParent);   // CH list hidden (phone): labels go in a left gutter
    G.left = G.gutter ? 78 : 8;
    let prev = null, prevY = 0;
    if (!G.gutter) {
      const wr = wrap.getBoundingClientRect();
      for (const c of COLS) {
        const li = pills.el(c.name).parentElement.getBoundingClientRect();
        const y = li.top + li.height / 2 - wr.top;
        if (prev && c.group !== prev) G.groups.push((prevY + y) / 2);
        G.lanes.set(c.name, { y, h: Math.max(4, li.height - 6) });
        prev = c.group; prevY = y;
      }
    } else {
      const n = COLS.length || 1, ng = new Set(COLS.map((c) => c.group)).size;
      const lh = (H - G.top - G.bottom) / (n + 0.7 * Math.max(0, ng - 1));
      let y = G.top;
      for (const c of COLS) {
        if (prev && c.group !== prev) { G.groups.push(y + lh * 0.35); y += 0.7 * lh; }
        G.lanes.set(c.name, { y: y + lh / 2, h: Math.max(3, lh - 4) });
        y += lh; prev = c.group;
      }
    }
    G.pps = (W - G.left - G.right) / WINDOW_S;
    wfDirty = true;
    ruler.build({ left: G.left, right: W - G.right, width: W });
  }
  const xOf = (ts) => W - G.right - (nowS() - ts) * G.pps;
  new ResizeObserver(() => specLayout()).observe($('#pills'));

  // --- map model
  const nodes = new Map();
  let edges = [];
  const particles = [];
  function place(name, idx) {
    let p = LAYOUT[name];
    if (!p) p = [0.08 + (idx % 9) * 0.105, 0.985];
    let [x, y] = p;
    if (portrait) [x, y] = [y, x];
    const px = W < 560 ? 30 : 40, top = 22, bottom = 34;
    return [px + x * (W - 2 * px), top + y * (H - top - bottom)];
  }
  function route(A, B, key) {
    const f = 0.38 + (hash(key) % 25) / 100;
    if (!portrait) {
      if (Math.abs(B.x - A.x) < 12) { const dx = 22; return [[A.x, A.y], [A.x + dx, A.y], [A.x + dx, B.y], [B.x, B.y]]; }
      const mx = Math.round(A.x + (B.x - A.x) * f);
      return [[A.x, A.y], [mx, A.y], [mx, B.y], [B.x, B.y]];
    }
    if (Math.abs(B.y - A.y) < 12) { const dy = 22; return [[A.x, A.y], [A.x, A.y + dy], [B.x, A.y + dy], [B.x, B.y]]; }
    const my = Math.round(A.y + (B.y - A.y) * f);
    return [[A.x, A.y], [A.x, my], [B.x, my], [B.x, B.y]];
  }
  function mapLayout() {
    let unknown = 0;
    for (const n of nodes.values()) {
      const idx = LAYOUT[n.name] ? 0 : unknown++;
      [n.x, n.y] = place(n.name, idx);
      n.x = Math.round(n.x); n.y = Math.round(n.y);
    }
    edges = EDGES.filter((e) => nodes.has(e.a) && nodes.has(e.b)).map((e) => {
      const A = nodes.get(e.a), B = nodes.get(e.b);
      const pts = route(A, B, e.a + e.b);
      const seg = [];
      let len = 0;
      for (let i = 1; i < pts.length; i++) { const l = Math.abs(pts[i][0] - pts[i - 1][0]) + Math.abs(pts[i][1] - pts[i - 1][1]); seg.push(l); len += l; }
      return { ...e, A, B, pts, seg, len: len || 1, acc: [0, 0] };
    });
    particles.length = 0;
  }
  function at(e, t) {
    let d = t * e.len;
    for (let i = 0; i < e.seg.length; i++) {
      if (d <= e.seg[i] || i === e.seg.length - 1) {
        const u = e.seg[i] ? d / e.seg[i] : 0, [x0, y0] = e.pts[i], [x1, y1] = e.pts[i + 1];
        return [x0 + (x1 - x0) * u, y0 + (y1 - y0) * u];
      }
      d -= e.seg[i];
    }
    return e.pts[e.pts.length - 1];
  }
  function ensure(name, virtual = false) {
    if (nodes.has(name)) return false;
    nodes.set(name, { name, virtual, x: 0, y: 0, rx: 0, tx: 0, rxT: 0, txT: 0, cpu: 0, c: null });
    return true;
  }

  function resize() {
    const r = wrap.getBoundingClientRect();
    if (!r.width || !r.height) return;
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = r.width; H = r.height;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
    for (const c of [wfL, mapL]) { c.width = cv.width; c.height = cv.height; }
    wfDirty = mapDirty = true;
    font = getComputedStyle(document.body).fontFamily;
    portrait = H > W * 1.15;
    pat = hatch(ctx, 'rgba(255,243,196,0.8)', 5);
    patM = hatch(mctx, 'rgba(255,243,196,0.8)', 5);
    patDim = hatch(ctx, 'rgba(255,201,94,0.22)', 6);
    noise = (() => {  // sparse dim speckle that scrolls with the data: the noise floor
      const t = document.createElement('canvas');
      t.width = 256; t.height = 256;
      const g = t.getContext('2d');
      for (let i = 0; i < 900; i++) {
        g.fillStyle = Math.random() < 0.85 ? C.g0 : C.g1;
        g.fillRect((Math.random() * 256) | 0, (Math.random() * 256) | 0, Math.random() < 0.7 ? 1 : 2, 1);
      }
      return wctx.createPattern(t, 'repeat');
    })();
    specLayout(); mapLayout();
  }
  new ResizeObserver(resize).observe(wrap);
  document.fonts?.ready.then(() => { font = getComputedStyle(document.body).fontFamily; mapDirty = true; });

  function update() {
    if (columns()) { pills.build(); specLayout(); }
    let changed = ensure('internet', true);
    changed = ensure('lan', true) || changed;
    const live = new Set(['internet', 'lan']);
    for (const c of Object.values(S.containers)) {
      changed = ensure(c.name) || changed;
      const n = nodes.get(c.name);
      n.c = c; n.rxT = c.rx || 0; n.txT = c.tx || 0; n.cpu = c.cpu || 0;
      live.add(c.name);
    }
    for (const name of [...nodes.keys()]) if (!live.has(name)) { nodes.delete(name); changed = true; }
    if (changed && W) mapLayout();
    mapDirty = true;
    meta();
  }
  function meta() {
    const all = Object.values(S.containers);
    const run = all.filter((c) => c.state === 'running').length;
    $('#fmeta').textContent = mode === 'spec'
      ? `ROW = CONTAINER / TIME > NOW / BRIGHT+THICK = TRAFFIC / ${WINDOW_S / 60}M`
      : `${run}/${all.length} UNITS / ${edges.length} LINKS`;
    document.querySelectorAll('.mode').forEach((b) => b.classList.toggle('on', b.dataset.mode === mode));
  }
  function setMode(m) {
    mode = m; store.set('cc.field', m);
    wfDirty = mapDirty = true;
    hideTip(); meta();
  }
  document.querySelectorAll('.mode').forEach((b) => b.addEventListener('click', () => setMode(b.dataset.mode)));
  addEventListener('keydown', (e) => {
    if (e.target.closest?.('input,textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === 'm' || e.key === 'M') setMode(mode === 'map' ? 'spec' : 'map');
  });

  // anchor of a channel at a time: SPEC = (column, row of ts); MAP = node
  function anchor(name, ts) {
    if (mode === 'spec') {
      const L = G.lanes.get(name);
      if (!L) return null;
      return [ts == null ? W - G.right : clamp(xOf(ts), G.left, W - G.right), L.y];
    }
    const n = nodes.get(name);
    return n ? [n.x, n.y] : null;
  }

  // ------------------------------------------------ cached layers
  // Glow is the expensive part (a blur of the whole field). It's baked into
  // cached layers that only rebuild when data changes; each frame just slides
  // or blits them and draws the few moving things (particles, callouts) on top.
  function bake(c, g, alpha) {
    const sw = Math.max(1, (c.width / 4) | 0), sh = Math.max(1, (c.height / 4) | 0);
    blurC.width = sw; blurC.height = sh;
    bctx.imageSmoothingEnabled = true; bctx.imageSmoothingQuality = 'high';
    if ('filter' in bctx) bctx.filter = 'blur(1.5px)';
    bctx.drawImage(c, 0, 0, sw, sh);
    g.save();
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.globalCompositeOperation = 'lighter';
    g.globalAlpha = alpha;
    g.imageSmoothingEnabled = true; g.imageSmoothingQuality = 'high';
    g.drawImage(blurC, 0, 0, c.width, c.height);
    g.restore();
  }

  // ------------------------------------------------ SPEC renderer
  // The waterfall layer is drawn relative to wfRef (its build time) and slid
  // down by (now - wfRef) * pps each frame: smooth sub-pixel scroll for free.
  function buildSpec() {
    wfDirty = false;
    wfRef = nowS();
    const g = wctx, R = W - G.right;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    const lx = (ts) => R - (wfRef - ts) * G.pps;
    g.save();  // noise floor, anchored to absolute time so it scrolls with the data
    g.translate(-((wfRef * G.pps) % 256), 0);
    g.fillStyle = noise;
    g.fillRect(0, 0, W + 512, H);
    g.restore();
    const rows = WF.rows, w = Math.max(1, WF.step * G.pps + 0.6);
    for (let i = rows.length - 1; i >= 0; i--) {
      const r = rows[i];
      const x1 = lx(r.ts);
      if (x1 < G.left - w) break;
      for (const c of COLS) {
        const L = G.lanes.get(c.name);
        if (!L) continue;
        const lv = level(r.v[c.name]);
        if (lv <= 0) continue;
        const bh = Math.max(1, L.h * (0.1 + 0.9 * lv));
        g.fillStyle = ramp(0.14 + 0.86 * lv);
        g.fillRect(x1 - w, Math.round(L.y - bh / 2), w, Math.ceil(bh));
      }
    }
    bake(wfL, g, 0.45);
  }

  function drawSpec() {
    const now = nowS(), R = W - G.right, fh = H - G.top - G.bottom;
    // grid: a vertical line per minute (brighter every 5), lane centre hairlines, group separators
    const m0 = Math.floor(now / 60) * 60;
    for (let t = m0; t > now - WINDOW_S - 60; t -= 60) {
      const x = Math.round(xOf(t));
      if (x < G.left || x > R) continue;
      ctx.fillStyle = Math.round(t / 60) % 5 === 0 ? C.g1 : C.g0;
      ctx.fillRect(x, G.top, 1, fh);
    }
    ctx.fillStyle = C.g0;
    for (const L of G.lanes.values()) ctx.fillRect(G.left, Math.round(L.y), R - G.left, 1);
    ctx.fillStyle = C.g1;
    for (const y of G.groups) ctx.fillRect(G.left, Math.round(y), R - G.left, 1);
    if (wfDirty || (now - wfRef) * G.pps > 8) buildSpec();
    ctx.save();
    ctx.beginPath(); ctx.rect(G.left, 0, R - G.left, H); ctx.clip();
    ctx.drawImage(wfL, -(now - wfRef) * G.pps, 0, W, H);
    ctx.restore();
    // attention: hatched along the lane from the alert's onset to now
    for (const a of ALERTS) {
      const L = G.lanes.get(a.col);
      if (!L) continue;
      const x0 = clamp(xOf(a.ts), G.left, R);
      ctx.fillStyle = a.sev === 2 ? pat : patDim;
      ctx.globalAlpha = a.sev === 2 ? 0.35 : 0.5;
      ctx.fillRect(x0, L.y - L.h / 2, R - x0, L.h);
      ctx.globalAlpha = 1;
    }
    // events: a tick across the lane at the moment it happened
    for (const ev of S.events) {
      const x = xOf(ev.ts);
      if (x < G.left || x > R) continue;
      const p = ev._p || (ev._p = parseEvent(ev));
      const L = G.lanes.get(p.col);
      if (!L) continue;
      ctx.fillStyle = p.sev === 2 ? C.h : p.sev === 1 ? C.b : C.p;
      ctx.fillRect(Math.round(x), Math.round(L.y - L.h / 2) - 1, 1, Math.round(L.h) + 2);
      ctx.fillRect(Math.round(x) - 1, Math.round(L.y) - 1, 3, 3);
    }
    // NOW edge
    ctx.fillStyle = C.g3; ctx.fillRect(R, G.top, 1, fh);
    // tracked lane: thin rails above and below
    const T = G.lanes.get(TRACK);
    if (T) {
      ctx.fillStyle = HOVER ? C.p : C.g3;
      ctx.fillRect(G.left, Math.round(T.y - T.h / 2) - 2, R - G.left, 1);
      ctx.fillRect(G.left, Math.round(T.y + T.h / 2) + 2, R - G.left, 1);
    }
    if (G.gutter) {  // phone: no CH list, so label the lanes here
      ctx.textBaseline = 'middle'; ctx.textAlign = 'left';
      for (const c of COLS) {
        const L = G.lanes.get(c.name);
        ctx.font = `${Math.min(14, Math.max(10, L.h + 4)) | 0}px ${font}`;
        ctx.fillStyle = c.name === TRACK ? C.b : alertFor(c.name) ? C.h : C.g3;
        ctx.fillText(ab(c.name), 4, L.y + 1);
      }
      ctx.textBaseline = 'alphabetic';
    }
    if (mouse && HOVER) {  // crosshair at the hovered moment
      ctx.fillStyle = C.g2;
      ctx.fillRect(Math.round(clamp(mouse[0], G.left, R)), G.top, 1, fh);
    }
  }

  // ------------------------------------------------ MAP renderer
  const rate = (n, dir, target) => (n ? (dir === 'rx' ? (target ? n.rxT : n.rx) : (target ? n.txT : n.tx)) : 0);
  function flows(e, target = false) {
    if (!e.driver) return [0, 0];
    const d = nodes.get(e.driver);
    if (!d) return [0, 0];
    return e.driver === e.b ? [rate(d, 'rx', target), rate(d, 'tx', target)] : [rate(d, 'tx', target), rate(d, 'rx', target)];
  }
  const spawnRate = (Bps) => (Bps * 8 < 4e3 ? 0 : Math.min(14, 0.55 * Math.log2((Bps * 8) / 4e3) + 0.35));
  const isDown = (n) => !n.virtual && n.c && (n.c.state !== 'running' || n.c.health === 'unhealthy');
  function path(g, e, off = 0) {
    g.beginPath();
    e.pts.forEach(([x, y], i) => (i ? g.lineTo(x + 0.5 + off, y + 0.5 + off) : g.moveTo(x + 0.5 + off, y + 0.5 + off)));
  }
  const related = (e) => !HOVER || e.a === HOVER || e.b === HOVER;
  const nodeRelated = (n) => !HOVER || n.name === HOVER || edges.some((e) => (e.a === HOVER || e.b === HOVER) && (e.A === n || e.B === n));

  // static part: links (minus the animated tunnel), nodes, labels
  function buildMap() {
    mapDirty = false;
    const g = mctx;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    for (const e of edges) {
      if (e.kind === 'tunnel') continue;
      const [abR, baR] = flows(e, true);
      const act = level(abR + baR);
      const broken = isDown(e.A) || isDown(e.B);
      g.save();
      g.globalAlpha = related(e) ? 1 : 0.3;
      g.lineWidth = 1;
      g.strokeStyle = broken ? C.h : ramp((e.kind === 'api' || e.kind === 'volume' ? 0.18 : 0.26) + act * 0.55);
      if (DASH[e.kind]) g.setLineDash(DASH[e.kind]);
      if (broken) g.setLineDash([3, 4]);
      if (e.kind === 'netns') {
        g.lineWidth = 3; g.strokeStyle = C.p; path(g, e); g.stroke();
        g.lineWidth = 1; g.strokeStyle = C.k; path(g, e); g.stroke();
      } else { path(g, e); g.stroke(); }
      g.restore();
    }
    const tiny = W < 700;
    g.textAlign = 'center'; g.textBaseline = 'alphabetic';
    for (const n of nodes.values()) {
      const down = isDown(n);
      const lv = level(n.rxT + n.txT);
      const isOn = n.name === TRACK;
      const r = n.virtual ? 9 : GATEWAYS.has(n.name) ? 7 : INFRA.has(n.name) ? 4 : 6;
      const { x, y } = n;
      g.globalAlpha = nodeRelated(n) ? 1 : 0.35;
      g.fillStyle = C.k;
      g.strokeStyle = down ? C.h : isOn ? C.b : ramp(0.32 + lv * 0.6);
      g.lineWidth = 1;
      g.beginPath();
      if (GATEWAYS.has(n.name)) { g.moveTo(x + 0.5, y - r - 0.5); g.lineTo(x + r + 1.5, y + 0.5); g.lineTo(x + 0.5, y + r + 1.5); g.lineTo(x - r - 0.5, y + 0.5); g.closePath(); }
      else g.rect(x - r + 0.5, y - r + 0.5, r * 2, r * 2);
      g.fill(); g.stroke();
      if (n.virtual) g.strokeRect(x - r + 4.5, y - r + 4.5, r * 2 - 8, r * 2 - 8);
      if (down) { g.fillStyle = patM; g.fill(); }
      else if (lv > 0.15) {  // core brightness = traffic
        g.fillStyle = ramp(0.2 + lv * 0.8);
        const c = Math.max(2, Math.round(r * 0.9));
        g.fillRect(x - c / 2 + 0.5, y - c / 2 + 0.5, c, c);
      }
      if (!n.virtual && n.cpu > 0.02) {  // cpu: a short bar above the node
        g.fillStyle = ramp(0.45 + Math.min(1, n.cpu) * 0.55);
        g.fillRect(x - r, y - r - 4, Math.max(1, Math.round(Math.min(1, n.cpu) * (r * 2 + 1))), 1);
      }
      const label = n.virtual ? VIRTUAL[n.name] : ab(n.name);
      g.font = `${n.virtual ? 17 : tiny ? 14 : 15}px ${font}`;
      g.fillStyle = down ? C.h : isOn ? C.b : lv > 0.45 ? C.p : C.g3;
      if (!(tiny && INFRA.has(n.name) && !isOn)) g.fillText(label, x, y + r + 14);
      if (n.name === 'internet') {
        g.font = `14px ${font}`;
        g.fillStyle = S.vpn.country ? C.p0 : C.h;
        g.fillText(S.vpn.country ? `VPN ${S.vpn.country.toUpperCase()}` : 'VPN DOWN', x, y + r + 27);
      } else if (isOn || (!tiny && lv > 0.55)) {
        g.font = `14px ${font}`;
        g.fillStyle = C.p0;
        g.fillText(`RX ${fmtR(n.rxT)} TX ${fmtR(n.txT)}`, x, y + r + 27);
      }
      g.globalAlpha = 1;
    }
    bake(mapL, g, 0.4);
  }

  function drawMap(dt, t) {
    const k = Math.min(1, dt * 1.5);
    for (const n of nodes.values()) { n.rx += (n.rxT - n.rx) * k; n.tx += (n.txT - n.tx) * k; }
    const key = `${HOVER}|${TRACK}`;
    if (key !== mapKey) { mapKey = key; mapDirty = true; }
    if (mapDirty) buildMap();
    ctx.drawImage(mapL, 0, 0, W, H);

    for (const e of edges) {
      const [abR, baR] = flows(e);
      const broken = isDown(e.A) || isDown(e.B);
      if (e.kind === 'tunnel') {  // the one animated link
        const act = level(abR + baR);
        ctx.save();
        ctx.globalAlpha = related(e) ? 1 : 0.3;
        ctx.setLineDash(DASH.tunnel);
        ctx.lineDashOffset = REDUCED ? 0 : -t * (6 + act * 40);
        ctx.strokeStyle = broken ? C.h : ramp(0.55 + act * 0.4);
        path(ctx, e, -1.5); ctx.stroke(); path(ctx, e, 1.5); ctx.stroke();
        ctx.restore();
      }
      if (!REDUCED) {
        [abR, baR].forEach((Bps, dir) => {
          e.acc[dir] += spawnRate(Bps) * dt;
          while (e.acc[dir] >= 1 && particles.length < 900) {
            e.acc[dir] -= 1;
            const lv = level(Bps);
            particles.push({ e, dir, t: 0, v: (60 + 200 * lv) / e.len, s: lv > 0.6 ? 3 : 2, c: broken ? C.h : ramp(0.55 + lv * 0.45) });
          }
          if (e.acc[dir] > 3) e.acc[dir] = 3;
        });
      }
    }
    for (let i = particles.length - 1; i >= 0; i--) {
      const p = particles[i];
      p.t += p.v * dt;
      if (p.t >= 1) { particles.splice(i, 1); continue; }
      const [x, y] = at(p.e, p.dir === 0 ? p.t : 1 - p.t);
      const a = (related(p.e) ? 1 : 0.25) * Math.min(1, Math.sin(Math.PI * p.t) * 2.5);
      ctx.fillStyle = p.c;
      ctx.globalAlpha = a * 0.16;  // cheap glow: a soft square under the pixel
      ctx.fillRect(Math.round(x) - p.s, Math.round(y) - p.s, p.s * 2, p.s * 2);
      ctx.globalAlpha = a;
      ctx.fillRect(Math.round(x - p.s / 2), Math.round(y - p.s / 2), p.s, p.s);
    }
    ctx.globalAlpha = 1;
  }

  function frame(now) {
    requestAnimationFrame(frame);
    if (!W) return;
    const dt = Math.min(0.1, (now - lastT) / 1000);
    lastT = now;
    pickTrack();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = C.k;
    ctx.fillRect(0, 0, W, H);
    if (mode === 'spec') drawSpec(); else drawMap(dt, now / 1000);
    drawCallouts(ctx, anchor, W, H, font, pat);
    overlay.draw();
  }
  requestAnimationFrame(frame);
  setInterval(() => { if (mouse && HOVER) showTip(HOVER, mouse); }, 500);  // refresh tooltip values

  // ------------------------------------------------ hover / click
  function pick(mx, my) {
    if (mode === 'spec') {
      if (mx > W - G.right + 6) return null;
      let best = null, bd = 1e9;
      for (const [name, L] of G.lanes) { const d = Math.abs(L.y - my); if (d < bd && d <= Math.max(6, L.h / 2 + 3)) { bd = d; best = name; } }
      return best;
    }
    let best = null, bd = 24;
    for (const n of nodes.values()) { const d = Math.hypot(n.x - mx, n.y - my); if (d < bd) { bd = d; best = n.name; } }
    return best;
  }
  cv.addEventListener('mousemove', (ev) => {
    const r = cv.getBoundingClientRect();
    mouse = [ev.clientX - r.left, ev.clientY - r.top];
    HOVER = pick(...mouse);
    cv.style.cursor = HOVER && linkFor(HOVER) ? 'pointer' : 'crosshair';
    if (HOVER) showTip(HOVER, mouse); else hideTip();
  });
  cv.addEventListener('mouseleave', () => { mouse = null; HOVER = null; hideTip(); });
  cv.addEventListener('click', (ev) => {
    const r = cv.getBoundingClientRect();
    const name = pick(ev.clientX - r.left, ev.clientY - r.top);
    const url = name && linkFor(name);
    if (url) window.open(url, '_blank', 'noopener');
  });

  const row = (k, v) => `<div class="tr"><span>${esc(k)}</span><b>${esc(v)}</b></div>`;
  function tipHtml(name, at) {
    if (name === 'internet') {
      const g = S.containers.gluetun || {};
      return `<div class="tt">WAN</div>${row('VPN EXIT', [S.vpn.country, S.vpn.region].filter(Boolean).join(' / ').toUpperCase() || '-')}${row('VPN IP', S.vpn.ip || '-')}${row('TUN', `RX ${fmtR(g.rx)} TX ${fmtR(g.tx)}`)}`;
    }
    if (name === 'lan') {
      const c = S.containers.caddy || {}, a = S.containers.adguard || {};
      return `<div class="tt">LAN</div>${row('PROXY', `RX ${fmtR(c.rx)} TX ${fmtR(c.tx)}`)}${row('DNS', fmtR((a.rx || 0) + (a.tx || 0)))}`;
    }
    const c = S.containers[name] || {};
    const tag = (c.image || '').split(':').slice(1).join(':') || 'LOCAL';
    const mem = c.mem != null ? `${fmtSz(c.mem)}${c.lim && c.lim < 1e15 ? ` / ${fmtSz(c.lim)}` : ''}` : '-';
    let past = '';
    if (mode === 'spec' && at) {
      const ts = nowS() - (W - G.right - at[0]) / G.pps;
      let best = null;
      for (const r of WF.rows) if (!best || Math.abs(r.ts - ts) < Math.abs(best.ts - ts)) best = r;
      if (at[0] >= G.left && best && Math.abs(best.ts - ts) < WF.step * 2) past = row(`T-${fmtDur(nowS() - best.ts)}`, `${fmtR(best.v[name])}`);
    }
    const url = linkFor(name);
    return `<div class="tt">${esc(ab(name))}</div>` +
      row('STAT', (c.health || c.state || '-').toUpperCase()) + row('UP', (c.status || '-').replace(/^Up /, '').replace(/ \(.*\)$/, '').toUpperCase()) +
      row('VER', tag.toUpperCase()) + row('CPU', `${((c.cpu || 0) * 100).toFixed(1)}%`) + row('MEM', mem) +
      row('NOW', `RX ${fmtR(c.rx)} TX ${fmtR(c.tx)}`) + past +
      (url ? `<div class="go">> OPEN ${esc(url.replace(/^https?:\/\//, ''))}</div>` : '');
  }
  function showTip(name, at) {
    tip.innerHTML = tipHtml(name, at);
    tip.hidden = false;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    const left = at[0] + 18 + tw > W ? at[0] - 18 - tw : at[0] + 18;
    tip.style.left = `${clamp(left, 4, W - tw - 4)}px`;
    tip.style.top = `${clamp(at[1] - th / 2, 4, H - th - 4)}px`;
  }
  function hideTip() { tip.hidden = true; }

  return { update, anchor, meta, el: wrap, newRow: () => { wfDirty = true; } };
})();

// ---------------------------------------------------------------- CH list (pills) + leader overlay
const pills = (() => {
  const root = $('#pills');
  const els = new Map();
  function build() {
    root.innerHTML = '';
    els.clear();
    let prev = null;
    for (const c of COLS) {
      if (c.group !== prev) {
        const g = document.createElement('li');
        g.className = 'grp'; g.textContent = `[${c.group}]`;
        root.appendChild(g);
        prev = c.group;
      }
      const li = document.createElement('li');
      const p = document.createElement('div');
      p.className = 'pill';
      p.innerHTML = `<span class="n">${esc(ab(c.name))}</span><span class="val"></span><span class="side"></span>`;
      p.addEventListener('mouseenter', () => { HOVER = c.name; });
      p.addEventListener('mouseleave', () => { if (HOVER === c.name) HOVER = null; });
      p.addEventListener('click', () => { const u = linkFor(c.name); if (u) window.open(u, '_blank', 'noopener'); });
      li.appendChild(p);
      root.appendChild(li);
      els.set(c.name, p);
    }
  }
  function update() {
    const v = latestRow();
    let busy = 0;
    for (const c of COLS) {
      const el = els.get(c.name);
      if (!el) continue;
      const k = S.containers[c.name] || {};
      const val = v[c.name] ?? ((k.rx || 0) + (k.tx || 0));
      const lv = level(val);
      const a = alertFor(c.name);
      const cls = ['pill'];
      if (lv > 0.2) cls.push('live');
      if (lv > 0.5) { cls.push('busy'); busy++; }
      if (c.name === TRACK) cls.push('on');
      if (a) cls.push(a.sev === 2 ? 'err' : 'warn');
      else if (k.health === 'starting') cls.push('warn');
      const next = cls.join(' ');
      if (el.className !== next) el.className = next;
      el.children[1].textContent = fmtR(val);
      el.children[2].textContent = `RX${fmtR(k.rx)} TX${fmtR(k.tx)}`;
    }
    $('#lmeta').textContent = `${COLS.length} / ${busy} HOT`;
  }
  return { build, update, el: (n) => els.get(n) };
})();

const overlay = (() => {
  const cv = $('#ov'), ctx = cv.getContext('2d'), main = $('#main');
  let W = 0, H = 0, dpr = 1;
  new ResizeObserver(() => {
    const r = main.getBoundingClientRect();
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = r.width; H = r.height;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
  }).observe(main);
  // Redraw only while the leader is growing or something moved; layout is
  // read at most twice a second (reading it every frame forces reflow).
  let key = '', geo = null, geoAt = 0, drawn = false;
  function draw() {
    if (!W || !cv.offsetParent) return;
    const nowP = performance.now();
    const grow = REDUCED ? 1 : clamp((nowP - trackAt) / 500);
    const k = `${TRACK}|${HOVER ? 1 : 0}|${W}x${H}`;
    if (k !== key || nowP - geoAt > 500) {
      const pill = pills.el(TRACK);
      const a = field.anchor(TRACK, null);
      const pr = pill?.getBoundingClientRect();
      if (!pill || !a || !pr.height) geo = null;
      else {
        const mr = main.getBoundingClientRect(), fr = field.el.getBoundingClientRect();
        geo = {
          x0: pr.left - mr.left - 2, y0: Math.round(pr.top + pr.height / 2 - mr.top) + 0.5,
          ax: Math.round(a[0] + fr.left - mr.left) + 0.5, ay: Math.round(a[1] + fr.top - mr.top) + 0.5,
        };
      }
      const sig = JSON.stringify(geo);
      if (k !== key || sig !== draw.sig) drawn = false;
      draw.sig = sig; key = k; geoAt = nowP;
    }
    if (drawn && grow >= 1) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    drawn = grow >= 1;
    if (!geo) return;
    const { x0, y0, ax, ay } = geo;
    const L1 = Math.abs(x0 - ax), L2 = Math.abs(y0 - ay);
    const d = grow * (L1 + L2);
    ctx.strokeStyle = HOVER ? C.b : C.p; ctx.lineWidth = 1;
    ctx.shadowColor = C.p; ctx.shadowBlur = 5;
    ctx.globalAlpha = HOVER ? 0.95 : 0.6;
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    ctx.lineTo(x0 - Math.min(d, L1), y0);
    if (d > L1) ctx.lineTo(ax, y0 + Math.sign(ay - y0) * (d - L1));
    ctx.stroke();
    if (d >= L1 + L2 - 0.5) ctx.strokeRect(ax - 3, ay - 3, 6, 6);
  }
  return { draw };
})();

// ---------------------------------------------------------------- requests
const STAGES = ['requested', 'searching', 'downloading', 'importing', 'ready'];
const STAGE_LABEL = { requested: 'REQ', searching: 'SRCH', downloading: 'DL', importing: 'IMPORT', ready: 'READY', failed: 'FAIL' };

const tracker = (() => {
  const root = $('#journeys');
  const cards = new Map();
  const initials = (title) => (title || '?').replace(/^(the|a|an)\s+/i, '').split(/\s+/).slice(0, 2).map((w) => w[0]).join('').toUpperCase();

  function make(j) {
    const el = document.createElement('article');
    el.innerHTML = `
      <div class="poster"><span>${esc(initials(j.title))}</span></div>
      <div class="jb">
        <div class="jt"></div><div class="js"></div>
        <ol class="pipe">${STAGES.map(() => '<li></li>').join('')}</ol>
        <div class="jst"><span class="sname"></span><span class="num pct"></span><span class="spd"></span><span class="right eta"></span></div>
        <div class="bar2"><i></i></div>
        <div class="note"></div>
      </div>`;
    if (j.poster) {
      const img = new Image();
      img.alt = '';
      img.loading = 'lazy';
      img.onload = () => { const p = el.querySelector('.poster'); p.textContent = ''; p.classList.add('img'); p.appendChild(img); };
      img.src = j.poster;
    }
    return el;
  }
  function fill(el, j) {
    el.className = `jr ${j.stage}`;
    el.querySelector('.jt').textContent = j.title;
    el.querySelector('.jt').title = j.title;
    el.querySelector('.js').textContent = [j.subtitle, j.detail, j.requestedBy ? `FOR ${j.requestedBy}` : null].filter(Boolean).join(' / ');
    const idx = j.stage === 'failed' ? 2 : STAGES.indexOf(j.stage);
    el.querySelectorAll('.pipe li').forEach((li, i) => { li.className = i < idx ? 'done' : i === idx ? 'now' : ''; });
    el.querySelector('.sname').textContent = STAGE_LABEL[j.stage] || j.stage;
    const dl = j.stage === 'downloading';
    el.querySelector('.pct').textContent = dl && j.progress != null ? `${(j.progress * 100).toFixed(1)}%` : '';
    el.querySelector('.spd').textContent = dl && j.speed > 0 ? `${fmtR(j.speed)}` : '';
    el.querySelector('.eta').textContent = dl && j.eta ? `ETA ${fmtDur(j.eta)}` : j.stage === 'ready' && j.updated ? `T-${fmtDur(nowS() - j.updated)}` : '';
    const bar = el.querySelector('.bar2');
    bar.style.display = dl && j.progress != null ? '' : 'none';
    bar.firstElementChild.style.width = `${clamp((j.progress || 0) * 100, 0, 100)}%`;
    const note = el.querySelector('.note');
    note.textContent = j.note || '';
    note.style.display = j.note ? '' : 'none';
  }
  function update() {
    const list = S.journeys || [];
    const keep = new Set(list.map((j) => j.key));
    for (const [k, el] of cards) if (!keep.has(k)) { el.remove(); cards.delete(k); }
    list.forEach((j, i) => {
      let el = cards.get(j.key);
      if (!el) { el = make(j); cards.set(j.key, el); }
      fill(el, j);
      if (root.children[i] !== el) root.insertBefore(el, root.children[i] || null);
    });
    let empty = root.querySelector('.empty');
    if (!list.length) {
      if (!empty) { empty = document.createElement('div'); empty.className = 'empty'; root.appendChild(empty); }
      empty.textContent = S.sources.sonarr?.ok || S.sources.radarr?.ok ? 'NO SIGNAL / QUEUE EMPTY' : 'AWAITING SON / RAD';
    } else if (empty) empty.remove();
    const active = list.filter((j) => j.stage !== 'ready').length;
    $('#req-meta').textContent = `${active} ACT / ${list.length - active} RDY`;
  }
  return { update };
})();

// ---------------------------------------------------------------- event log
const feed = (() => {
  const root = $('#feed');
  let seen = new Set(), typing = Promise.resolve(), lastDay = null, count = 0;
  function reset() { root.innerHTML = ''; seen = new Set(); lastDay = null; count = 0; S.events = []; }
  function line(ev) {
    const d = new Date(ev.ts * 1000);
    const day = d.toDateString();
    if (day !== lastDay) {
      lastDay = day;
      const sep = document.createElement('li');
      sep.className = 'day';
      sep.textContent = `-- ${d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }).toUpperCase()} --`;
      root.appendChild(sep);
    }
    const li = document.createElement('li');
    li.className = ev.level;
    li.innerHTML = `<time>${fmtClock(d)}</time><span class="tag">${esc(TAG[ev.src] || ev.src.toUpperCase().slice(0, 3))}</span><span class="msg"></span>`;
    li.querySelector('.msg').title = ev.text;
    root.appendChild(li);
    while (root.children.length > 260) root.firstElementChild.remove();
    count++;
    return li;
  }
  const atBottom = () => root.scrollHeight - root.scrollTop - root.clientHeight < 40;
  function push(ev, live) {
    if (seen.has(ev.id)) return;
    seen.add(ev.id);
    S.events.push(ev);
    if (S.events.length > 400) S.events.shift();
    if (live) calloutFromEvent(ev);
    const stick = atBottom();
    const li = line(ev);
    const msg = li.querySelector('.msg');
    if (!live || REDUCED) msg.textContent = ev.text;
    else {
      li.classList.add('live');
      setTimeout(() => li.classList.remove('live'), 8000);
      typing = typing.then(() => new Promise((done) => {
        const caret = document.createElement('span');
        caret.className = 'caret';
        let i = 0;
        const step = () => {
          i = Math.min(ev.text.length, i + 2);
          msg.textContent = ev.text.slice(0, i);
          msg.appendChild(caret);
          if (stick) root.scrollTop = root.scrollHeight;
          if (i < ev.text.length) setTimeout(step, 16);
          else { setTimeout(() => caret.remove(), 600); done(); }
        };
        step();
      }));
    }
    if (stick) root.scrollTop = root.scrollHeight;
    $('#feed-meta').textContent = `${count} EVT / LIVE`;
  }
  function backfill(list) { list.forEach((ev) => push(ev, false)); root.scrollTop = root.scrollHeight; }
  return { push, backfill, reset, count: () => count };
})();

// ---------------------------------------------------------------- top band
function bar() {
  const h = S.host || {}, v = S.vpn || {}, q = S.qbit || {};
  const ct = (n) => S.containers[n] || {};
  const all = Object.values(S.containers);
  const down = all.filter((c) => c.state !== 'running' || c.health === 'unhealthy').length;
  const srcs = Object.values(S.sources);
  const srcOk = srcs.filter((s) => s.ok).length;
  const srcBad = srcs.filter((s) => !s.ok && !/not set/.test(s.error || '')).length;
  const sev = (x, warn, err) => (x == null ? 0 : x >= err ? 2 : x >= warn ? 1 : 0);
  const active = (S.journeys || []).filter((j) => j.stage !== 'ready').length;
  const cells = [
    // line 1: identity + link
    { k: '', v: 'CMD/CTR', cls: 'id' }, { k: 'HOST', v: 'WACHACHA-SRV', wide: 1 },
    { k: 'UP', v: h.boot ? fmtDur(nowS() - h.boot) : '-', id: 'up' }, { k: 'LINK', v: S.linkOk ? 'OK' : 'LOST', s: S.linkOk ? 0 : 2, wide: 1 },
    { k: 'SRC', v: `${srcOk}/${srcs.length}`, s: srcBad ? 1 : 0, wide: 1 }, { k: 'ALRT', v: String(ALERTS.length), s: ALERTS.some((a) => a.sev === 2) ? 2 : ALERTS.length ? 1 : 0, dimIf0: 1 },
    { k: 'MODE', v: 'R/O', wide: 1 }, { k: 'CLK', v: fmtClock(new Date()), id: 'clk' },
    // line 2: host vitals
    { k: 'CPU', v: h.cpu != null ? `${h.cpu.toFixed(0)}%` : '-', s: sev(h.cpu, 70, 90) },
    { k: 'MEM', v: h.mem != null ? `${h.mem.toFixed(0)}%` : '-', s: sev(h.mem, 80, 92) },
    { k: 'LOAD', v: h.load != null ? h.load.toFixed(2) : '-', s: sev(h.load, 4, 7) },
    { k: 'NVME', v: h.nvme != null ? `${h.nvme.toFixed(0)}C` : '-', s: sev(h.nvme, 65, 75) },
    { k: 'LAN RX', v: fmtR(ct('caddy').rx), wide: 1 }, { k: 'LAN TX', v: fmtR(ct('caddy').tx), wide: 1 },
    { k: 'UNITS', v: `${all.length - down}/${all.length}`, s: down ? 2 : 0 }, { k: 'EVT', v: String(feed.count()), wide: 1 },
    // line 3: tunnel, torrents, streams
    { k: 'VPN', v: v.country ? v.country.toUpperCase() : 'DOWN', s: v.country ? 0 : 2 },
    { k: 'TUN', v: fmtR((ct('gluetun').rx || 0) + (ct('gluetun').tx || 0)), wide: 1 },
    { k: 'TOR DL', v: fmtR(q.dl) }, { k: 'TOR UL', v: fmtR(q.up), wide: 1 },
    { k: 'TOR ACT', v: String(q.downloading || 0), dimIf0: 1, wide: 1 }, { k: 'JF TX', v: fmtR(ct('jellyfin').tx), wide: 1 },
    { k: 'DNS', v: fmtR((ct('adguard').rx || 0) + (ct('adguard').tx || 0)), wide: 1 }, { k: 'REQ', v: `${active} ACT`, dimIf0: active === 0 },
  ];
  // one hot value at most: the first cell at severity 2; others at 2 drop to bright
  let hotUsed = false;
  $('#bar').innerHTML = cells.map((c) => {
    const cls = ['cell'];
    if (c.cls) cls.push(c.cls);
    if (c.wide) cls.push('wide');
    if (c.s === 2 && !hotUsed) { cls.push('hot'); hotUsed = true; } else if (c.s >= 1) cls.push('br');
    else if (c.dimIf0 && (c.v === '0' || c.dimIf0 === true)) cls.push('dim');
    return `<div class="${cls.join(' ')}">${c.k ? `<span class="k">${esc(c.k)}</span>` : ''}<span class="v"${c.id ? ` id="b-${c.id}"` : ''}>${esc(c.v)}</span></div>`;
  }).join('');
}

// ---------------------------------------------------------------- bottom band: time ruler
const SRC_ABBR = { docker: 'DKR', events: 'EVT', prometheus: 'PRM', vpn: 'VPN', qbittorrent: 'QBT', sonarr: 'SON', 'sonarr-history': 'SNH', radarr: 'RAD', 'radarr-history': 'RDH', seerr: 'SER', ticker: 'TCK' };
const SRC_ORDER = Object.keys(SRC_ABBR);
const ruler = (() => {
  const root = $('#ruler');
  root.innerHTML = '<div class="tape" id="tape"></div><div class="srcs" id="srcs"></div><div class="tc"><span class="dim">T+</span> <span id="tc">--:--:--</span></div>';
  // Ticks sit exactly under the SPEC field's time axis (same x as the lanes).
  function build(ax) {
    if (ax) build.ax = ax;
    const { left, right, width } = build.ax || { left: 0, right: 1, width: 1 };
    document.documentElement.style.setProperty('--fw', `${width}px`);
    const tape = $('#tape');
    const mins = WINDOW_S / 60;
    const pct = (m) => ((left + (1 - m / mins) * (right - left)) / width) * 100;
    let html = '';
    for (let m = 0; m <= mins; m++) html += `<i class="${m % 5 ? 'minor' : ''}" style="left:${pct(m)}%"></i>`;
    for (const m of [20, 15, 10, 5, 1]) if (m <= mins) html += `<b class="${m === mins ? 'first' : ''}" style="left:${pct(m)}%">-${m}M</b>`;
    html += `<b class="now" style="left:${pct(0)}%">NOW</b>`;
    tape.innerHTML = html;
  }
  function update() {
    const s = S.sources || {};
    const names = [...SRC_ORDER.filter((n) => s[n]), ...Object.keys(s).filter((n) => !SRC_ORDER.includes(n))];
    $('#srcs').innerHTML = names.map((n) => {
      const x = s[n];
      const off = !x.ok && /not set/.test(x.error || '');
      return `<span class="${x.ok ? 'ok' : off ? 'off' : 'bad'}" title="${esc(x.ok ? (x.note || 'ok') : x.error)}">${esc(SRC_ABBR[n] || n.slice(0, 3).toUpperCase())}</span>`;
    }).join('');
  }
  return { build, update };
})();

setInterval(() => {
  const c = $('#b-clk'); if (c) c.textContent = fmtClock(new Date());
  const boot = S.host?.boot;
  if (boot) {
    $('#tc').textContent = fmtTC(nowS() - boot);
    const u = $('#b-up'); if (u) u.textContent = fmtDur(nowS() - boot);
  }
}, 1000);

// ---------------------------------------------------------------- boot sequence
const boot = (() => {
  const el = $('#boot'), log = $('#boot-log');
  let finished = false;
  const skip = REDUCED || params.has('noboot') || VIEW === 'requests';
  if (skip) { el.classList.add('gone'); finished = true; } else log.innerHTML = '<span class="dim">CMD/CTR // ESTABLISHING LINK</span>\n';
  setTimeout(() => done(null), 6000);
  async function type(html) {
    if (finished) return;
    log.insertAdjacentHTML('beforeend', `${html}\n`);
    await new Promise((r) => setTimeout(r, 70));
  }
  async function done(snap) {
    if (finished) return;
    if (snap) {
      for (const k of ['docker', 'prometheus', 'vpn', 'qbittorrent', 'sonarr', 'radarr', 'seerr']) {
        const s = snap.sources?.[k];
        const label = SRC_ABBR[k] || k;
        const st = !s ? '<span class="dim">PEND</span>' : s.ok ? '<span class="ok">OK</span>' : /not set/.test(s.error || '') ? '<span class="dim">NO KEY</span>' : '<span class="bad">FAIL</span>';
        await type(`  ${label} <span class="dim">..........</span> ${st}`);
      }
      await type(`<span class="dim">  WF ${(snap.wf?.rows || []).length} ROWS / EVT ${(snap.events || []).length}</span>`);
      await new Promise((r) => setTimeout(r, 450));
    }
    finished = true;
    el.classList.add('gone');
  }
  return { done };
})();

// ---------------------------------------------------------------- stream
function apply(d) {
  if (d.ts) S.skew = d.ts - Date.now() / 1000;
  S.containers = Object.fromEntries((d.containers || []).map((c) => [c.name, c]));
  S.host = d.host || {}; S.vpn = d.vpn || {}; S.qbit = d.qbit || {};
  S.journeys = d.journeys || []; S.sources = d.sources || {};
  computeAlerts();
  field.update(); pills.update(); tracker.update(); bar(); ruler.update();
}
function loadWf(c) {
  if (!c) return;
  WF.step = c.step || 5;
  WF.rows = (c.rows || []).map((r) => { const v = {}; c.names.forEach((n, i) => { v[n] = r[i + 1]; }); return { ts: r[0], v }; });
}

function connect() {
  const es = new EventSource('/api/stream');
  const link = $('#link');
  let lost = null;
  es.addEventListener('hello', (e) => {
    const d = JSON.parse(e.data);
    if (S.boot !== null && S.boot !== d.boot) feed.reset();
    S.boot = d.boot;
    S.linkOk = true;
    loadWf(d.wf);
    field.newRow();
    apply(d);
    feed.backfill(d.events || []);
    boot.done(d);
    clearTimeout(lost); link.hidden = true;
  });
  es.addEventListener('state', (e) => apply(JSON.parse(e.data)));
  es.addEventListener('wf', (e) => {
    WF.rows.push(JSON.parse(e.data));
    const cut = nowS() - 3600;
    while (WF.rows.length && WF.rows[0].ts < cut) WF.rows.shift();
    field.newRow();
    pills.update();
  });
  es.addEventListener('event', (e) => feed.push(JSON.parse(e.data), true));
  es.onerror = () => { clearTimeout(lost); lost = setTimeout(() => { link.hidden = false; S.linkOk = false; bar(); }, 4000); };
  es.onopen = () => { clearTimeout(lost); link.hidden = true; S.linkOk = true; };
}
connect();
