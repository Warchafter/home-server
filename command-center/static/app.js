// Command Center frontend: one SSE stream feeds three views.
//   01 topology  — canvas map, particles = real per-container traffic
//   02 requests  — pipeline cards (requested → searching → downloading → importing → ready)
//   03 event log — typewriter feed
// No dependencies, no build step.

const $ = (s, el = document) => el.querySelector(s);
const params = new URLSearchParams(location.search);
const VIEW = params.get('view');
const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
if (VIEW) document.body.classList.add(`view-${VIEW}`);

// ---------------------------------------------------------------- formatting
const fmtBits = (Bps) => {
  const b = (Bps || 0) * 8;
  if (b < 1e3) return `${b.toFixed(0)} b/s`;
  if (b < 1e6) return `${(b / 1e3).toFixed(b < 1e4 ? 1 : 0)} kb/s`;
  if (b < 1e9) return `${(b / 1e6).toFixed(b < 1e7 ? 1 : 0)} Mb/s`;
  return `${(b / 1e9).toFixed(2)} Gb/s`;
};
const fmtBytes = (n) => {
  if (n == null) return '–';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i ? 1 : 0)} ${u[i]}`;
};
const fmtEta = (s) => {
  if (s == null || !isFinite(s)) return '';
  if (s < 60) return `${Math.max(1, s | 0)}s`;
  if (s < 3600) return `${Math.round(s / 60)}m`;
  if (s < 86400) return `${(s / 3600) | 0}h ${Math.round((s % 3600) / 60)}m`;
  return `${(s / 86400) | 0}d ${Math.round((s % 86400) / 3600)}h`;
};
const pad2 = (n) => String(n).padStart(2, '0');
const fmtClock = (d) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
const fmtAgo = (ts) => {
  const s = Date.now() / 1000 - ts;
  if (s < 90) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
};
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// ---------------------------------------------------------------- shared state
const S = { containers: {}, host: {}, vpn: {}, qbit: {}, journeys: [], sources: {}, boot: null };

// ---------------------------------------------------------------- topology model
// Positions are hand-placed on a 0..1 grid (landscape); portrait screens transpose.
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
const VIRTUAL = { internet: 'INTERNET', lan: 'HOME LAN' };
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

// edge: a, b, driver (whose traffic animates it; null = static), kind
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

const COLORS = {
  ink: '#dcd6c4', ink2: '#a39d8b', dim: '#6d685b', faint: '#2a2824', line: '#36332d',
  amber: '#d8aa5e', rust: '#c85a40', sage: '#94b08d', steel: '#8ea3ad', bg: '#0a0908',
};
const KIND_COLOR = { web: COLORS.ink, api: COLORS.ink2, tunnel: COLORS.amber, dns: COLORS.steel, backup: COLORS.sage, netns: COLORS.amber, volume: COLORS.sage };

function hash(s) { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return h >>> 0; }

// ---------------------------------------------------------------- map renderer
const map = (() => {
  const wrap = $('#map-wrap'), cv = $('#map'), ctx = cv.getContext('2d'), tip = $('#tip');
  let W = 0, H = 0, dpr = 1, portrait = false, gridCache = null, hover = null, lastT = performance.now();
  const nodes = new Map();        // name -> node
  let edges = [];                 // resolved edges
  const particles = [];
  const MAX_PARTICLES = 900;

  function place(name, idx) {
    let p = LAYOUT[name];
    if (!p) p = [0.08 + (idx % 9) * 0.105, 0.985];  // unknown containers: bottom row
    let [x, y] = p;
    if (portrait) [x, y] = [y, x];
    const px = W < 560 ? 26 : 34, top = 18, bottom = 30;
    return [px + x * (W - 2 * px), top + y * (H - top - bottom)];
  }

  function layout() {
    let unknown = 0;
    for (const n of nodes.values()) {
      const idx = LAYOUT[n.name] ? 0 : unknown++;
      [n.x, n.y] = place(n.name, idx);
    }
    edges = EDGES.filter((e) => nodes.has(e.a) && nodes.has(e.b)).map((e) => {
      const A = nodes.get(e.a), B = nodes.get(e.b);
      const dx = B.x - A.x, dy = B.y - A.y, len = Math.hypot(dx, dy) || 1;
      const bend = (hash(e.a + e.b) % 2 ? 1 : -1) * (e.kind === 'netns' ? 0 : Math.min(0.16, 40 / len + 0.04));
      const cx = (A.x + B.x) / 2 - (dy / len) * len * bend, cy = (A.y + B.y) / 2 + (dx / len) * len * bend;
      return { ...e, A, B, cx, cy, len, acc: [0, 0] };
    });
    particles.length = 0;
  }

  function resize() {
    const r = wrap.getBoundingClientRect();
    if (!r.width || !r.height) return;
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = r.width; H = r.height;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
    portrait = H > W * 1.15;
    gridCache = null;
    layout();
  }
  new ResizeObserver(resize).observe(wrap);

  function ensure(name, virtual = false) {
    if (!nodes.has(name)) {
      nodes.set(name, { name, virtual, x: 0, y: 0, rx: 0, tx: 0, rxT: 0, txT: 0, cpu: 0, c: null, glitch: 0 });
      return true;
    }
    return false;
  }

  function update() {
    let changed = false;
    changed = ensure('internet', true) || changed;
    changed = ensure('lan', true) || changed;
    const live = new Set(['internet', 'lan']);
    for (const c of Object.values(S.containers)) {
      changed = ensure(c.name) || changed;
      const n = nodes.get(c.name);
      n.c = c;
      n.rxT = c.rx || 0; n.txT = c.tx || 0; n.cpu = c.cpu || 0;
      live.add(c.name);
    }
    for (const name of [...nodes.keys()]) if (!live.has(name)) { nodes.delete(name); changed = true; }
    if (changed && W) layout();
    const run = Object.values(S.containers).filter((c) => c.state === 'running').length;
    $('#map-meta').textContent = `${run}/${Object.keys(S.containers).length} UNITS ONLINE`;
  }

  const rate = (n, dir) => (n ? (dir === 'rx' ? n.rx : n.tx) : 0);
  // Bytes/s flowing a→b and b→a for an edge: the driver's rx flows toward it, tx away from it.
  function flows(e) {
    if (!e.driver) return [0, 0];
    const d = nodes.get(e.driver);
    if (!d) return [0, 0];
    return e.driver === e.b ? [rate(d, 'rx'), rate(d, 'tx')] : [rate(d, 'tx'), rate(d, 'rx')];
  }
  const spawnRate = (Bps) => (Bps * 8 < 4e3 ? 0 : Math.min(14, 0.55 * Math.log2((Bps * 8) / 4e3) + 0.35));
  const activity = (Bps) => Math.max(0, Math.min(1, Math.log10(1 + (Bps * 8) / 1e3) / 5.5));

  function bez(e, t) {
    const u = 1 - t;
    return [u * u * e.A.x + 2 * u * t * e.cx + t * t * e.B.x, u * u * e.A.y + 2 * u * t * e.cy + t * t * e.B.y];
  }

  function statusColor(n) {
    if (n.virtual) return COLORS.ink;
    const c = n.c || {};
    if (c.state !== 'running') return COLORS.rust;
    if (c.health === 'unhealthy') return COLORS.rust;
    if (c.health === 'starting') return COLORS.amber;
    return COLORS.ink;
  }
  const isDown = (n) => !n.virtual && n.c && (n.c.state !== 'running' || n.c.health === 'unhealthy');

  function drawGrid() {
    if (!gridCache) {
      gridCache = document.createElement('canvas');
      gridCache.width = cv.width; gridCache.height = cv.height;
      const g = gridCache.getContext('2d');
      g.scale(dpr, dpr);
      g.fillStyle = 'rgba(220,214,196,0.07)';
      for (let x = 12; x < W; x += 24) for (let y = 12; y < H; y += 24) g.fillRect(x, y, 1, 1);
      g.strokeStyle = 'rgba(220,214,196,0.07)';
      g.lineWidth = 1;
      for (let x = 12; x < W; x += 192) for (let y = 12; y < H; y += 192) {
        g.beginPath(); g.moveTo(x - 4, y + 0.5); g.lineTo(x + 5, y + 0.5); g.moveTo(x + 0.5, y - 4); g.lineTo(x + 0.5, y + 5); g.stroke();
      }
    }
    ctx.drawImage(gridCache, 0, 0, W, H);
  }

  function frame(now) {
    requestAnimationFrame(frame);
    if (!W) return;
    const dt = Math.min(0.1, (now - lastT) / 1000);
    lastT = now;
    const t = now / 1000;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    drawGrid();

    // smooth metrics toward targets (Prometheus updates in steps)
    const k = Math.min(1, dt * 1.5);
    for (const n of nodes.values()) { n.rx += (n.rxT - n.rx) * k; n.tx += (n.txT - n.tx) * k; }

    // sweep line: a thin scan with a short fading tail
    const sweep = (((t / 11) % 1) * 1.3 - 0.15) * (portrait ? H : W);
    if (!REDUCED) {
      const grd = portrait ? ctx.createLinearGradient(0, sweep - 36, 0, sweep) : ctx.createLinearGradient(sweep - 36, 0, sweep, 0);
      grd.addColorStop(0, 'rgba(220,214,196,0)'); grd.addColorStop(1, 'rgba(220,214,196,0.028)');
      ctx.fillStyle = grd;
      if (portrait) ctx.fillRect(0, sweep - 36, W, 36); else ctx.fillRect(sweep - 36, 0, 36, H);
      ctx.fillStyle = 'rgba(220,214,196,0.07)';
      if (portrait) ctx.fillRect(0, sweep, W, 1); else ctx.fillRect(sweep, 0, 1, H);
    }

    const hoverEdges = hover ? new Set(edges.filter((e) => e.a === hover.name || e.b === hover.name)) : null;

    // edges
    for (const e of edges) {
      const [ab, ba] = flows(e);
      const act = activity(ab + ba);
      const focus = hoverEdges ? (hoverEdges.has(e) ? 1 : 0.25) : 1;
      const broken = isDown(e.A) || isDown(e.B);
      const col = broken ? COLORS.rust : KIND_COLOR[e.kind];
      ctx.save();
      ctx.globalAlpha = (0.13 + act * 0.45) * focus * (e.kind === 'web' && !e.driver ? 0.7 : 1);
      ctx.strokeStyle = col;
      ctx.lineWidth = e.kind === 'netns' ? 2.5 : 1;
      if (e.kind === 'volume' || e.kind === 'backup') ctx.setLineDash([2, 4]);
      if (broken) ctx.setLineDash([3, 5]);
      if (e.kind === 'tunnel') {
        ctx.globalAlpha = (0.35 + act * 0.5) * focus;
        ctx.setLineDash([10, 6]);
        ctx.lineDashOffset = REDUCED ? 0 : -t * (8 + act * 50);
        const nx = -(e.B.y - e.A.y) / e.len, ny = (e.B.x - e.A.x) / e.len;
        for (const off of [-2.2, 2.2]) {
          ctx.beginPath(); ctx.moveTo(e.A.x + nx * off, e.A.y + ny * off);
          ctx.quadraticCurveTo(e.cx + nx * off, e.cy + ny * off, e.B.x + nx * off, e.B.y + ny * off); ctx.stroke();
        }
      } else {
        ctx.beginPath(); ctx.moveTo(e.A.x, e.A.y); ctx.quadraticCurveTo(e.cx, e.cy, e.B.x, e.B.y); ctx.stroke();
      }
      ctx.restore();

      // spawn particles
      if (!REDUCED) {
        [ab, ba].forEach((Bps, dir) => {
          e.acc[dir] += spawnRate(Bps) * dt;
          while (e.acc[dir] >= 1 && particles.length < MAX_PARTICLES) {
            e.acc[dir] -= 1;
            const b = Bps * 8;
            particles.push({ e, dir, t: 0, v: Math.min(320, 55 + 22 * Math.log10(1 + b / 1e3) * 2.2) / e.len, s: Math.min(3.6, 1.1 + Math.log10(1 + b / 1e3) * 0.42), col: broken ? COLORS.rust : (e.kind === 'web' ? COLORS.ink : KIND_COLOR[e.kind]) });
          }
          if (e.acc[dir] > 3) e.acc[dir] = 3;
        });
      }
    }

    // particles
    for (let i = particles.length - 1; i >= 0; i--) {
      const p = particles[i];
      p.t += p.v * dt;
      if (p.t >= 1) { particles.splice(i, 1); continue; }
      const tt = p.dir === 0 ? p.t : 1 - p.t;
      const [x, y] = bez(p.e, tt);
      const fade = Math.sin(Math.PI * p.t);
      const focus = hoverEdges ? (hoverEdges.has(p.e) ? 1 : 0.2) : 1;
      ctx.globalAlpha = 0.22 * fade * focus;
      ctx.fillStyle = p.col;
      ctx.fillRect(x - p.s * 1.6, y - p.s * 1.6, p.s * 3.2, p.s * 3.2);
      ctx.globalAlpha = 0.95 * fade * focus;
      ctx.fillRect(x - p.s / 2, y - p.s / 2, p.s, p.s);
    }
    ctx.globalAlpha = 1;

    // nodes
    const font = getComputedStyle(document.body).fontFamily;
    const small = W < 700;
    for (const n of nodes.values()) {
      const col = statusColor(n);
      const down = isDown(n);
      const bps = (n.rx + n.tx) * 8;
      const active = bps > 2e5;
      const focus = hover ? (hover === n || (hoverEdges && [...hoverEdges].some((e) => e.A === n || e.B === n)) ? 1 : 0.35) : 1;
      const near = !REDUCED && Math.abs((portrait ? n.y : n.x) - sweep) < 40 ? 1 - Math.abs((portrait ? n.y : n.x) - sweep) / 40 : 0;
      let { x, y } = n;
      if (down && !REDUCED) { if (Math.random() < 0.08) n.glitch = (Math.random() - 0.5) * 6; x += n.glitch; }
      const r = n.virtual ? 9 : GATEWAYS.has(n.name) ? 7 : INFRA.has(n.name) ? 4 : 6;
      ctx.globalAlpha = focus;

      if (active && !REDUCED) {
        ctx.strokeStyle = n.name === 'gluetun' || n.name === 'qbittorrent' ? COLORS.amber : COLORS.ink;
        ctx.globalAlpha = focus * (0.25 + 0.2 * Math.sin(t * 3 + hash(n.name)));
        ctx.beginPath(); ctx.arc(x, y, r + 7 + Math.sin(t * 2) * 1.5, 0, Math.PI * 2); ctx.stroke();
        ctx.globalAlpha = focus;
      }

      ctx.fillStyle = COLORS.bg;
      ctx.strokeStyle = col;
      ctx.lineWidth = hover === n ? 2 : 1.2;
      ctx.beginPath();
      if (n.virtual) {
        ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        ctx.beginPath(); ctx.arc(x, y, r - 4, 0, Math.PI * 2); ctx.stroke();
      } else if (GATEWAYS.has(n.name)) {
        ctx.moveTo(x, y - r - 1); ctx.lineTo(x + r + 1, y); ctx.lineTo(x, y + r + 1); ctx.lineTo(x - r - 1, y); ctx.closePath(); ctx.fill(); ctx.stroke();
      } else if (INFRA.has(n.name)) {
        ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      } else {
        ctx.rect(x - r, y - r, r * 2, r * 2); ctx.fill(); ctx.stroke();
      }
      // core: brightness = traffic, plus sweep highlight
      const core = Math.min(1, activity(n.rx + n.tx) * 1.3 + near * 0.5);
      if (core > 0.05) {
        ctx.globalAlpha = focus * core;
        ctx.fillStyle = down ? COLORS.rust : (n.name === 'gluetun' ? COLORS.amber : COLORS.ink);
        ctx.fillRect(x - r / 2.4, y - r / 2.4, r / 1.2, r / 1.2);
        ctx.globalAlpha = focus;
      }
      // cpu arc
      if (!n.virtual && n.cpu > 0.02) {
        ctx.strokeStyle = COLORS.amber; ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.arc(x, y, r + 4, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * Math.min(1, n.cpu)); ctx.stroke();
      }
      // health tick
      if (!n.virtual && n.c && n.c.health) {
        ctx.fillStyle = n.c.health === 'healthy' ? COLORS.sage : n.c.health === 'starting' ? COLORS.amber : COLORS.rust;
        ctx.fillRect(x + r + 1, y - r - 4, 3, 3);
      }
      // label
      const label = n.virtual ? VIRTUAL[n.name] : n.name;
      ctx.font = `${n.virtual ? 10.5 : small ? 9 : 10}px ${font}`;
      ctx.textAlign = 'center';
      ctx.fillStyle = down ? COLORS.rust : hover === n || active ? COLORS.ink : COLORS.ink2;
      if (!(small && INFRA.has(n.name) && hover !== n)) ctx.fillText(down ? `${label} ▲` : label, x, y + r + 13);
      if (n.name === 'internet') {
        ctx.fillStyle = S.vpn.country ? COLORS.amber : COLORS.rust;
        ctx.font = `9px ${font}`;
        ctx.fillText(S.vpn.country ? `VPN ▸ ${S.vpn.country.toUpperCase()}` : 'VPN DOWN', x, y + r + 24);
      } else if (active || hover === n) {
        ctx.fillStyle = n.name === 'gluetun' || n.name === 'qbittorrent' ? COLORS.amber : COLORS.dim;
        ctx.font = `9px ${font}`;
        ctx.fillText(`↓${fmtBits(n.rx)} ↑${fmtBits(n.tx)}`, x, y + r + 24);
      }
      ctx.textAlign = 'left';
      ctx.globalAlpha = 1;
    }
  }
  requestAnimationFrame(frame);

  // ---- hover / click
  function pick(ev) {
    const r = cv.getBoundingClientRect();
    const mx = ev.clientX - r.left, my = ev.clientY - r.top;
    let best = null, bd = 24;
    for (const n of nodes.values()) {
      const d = Math.hypot(n.x - mx, n.y - my);
      if (d < bd) { bd = d; best = n; }
    }
    return [best, mx, my];
  }
  cv.addEventListener('mousemove', (ev) => {
    const [n, mx, my] = pick(ev);
    hover = n;
    cv.style.cursor = n && linkFor(n.name) ? 'pointer' : 'crosshair';
    if (!n) { tip.hidden = true; return; }
    tip.innerHTML = tipHtml(n);
    tip.hidden = false;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    tip.style.left = `${Math.min(W - tw - 6, mx + 16)}px`;
    tip.style.top = `${Math.min(H - th - 6, Math.max(6, my - th / 2))}px`;
  });
  cv.addEventListener('mouseleave', () => { hover = null; tip.hidden = true; });
  cv.addEventListener('click', (ev) => {
    const [n] = pick(ev);
    const url = n && linkFor(n.name);
    if (url) window.open(url, '_blank', 'noopener');
  });

  function row(k, v) { return `<div class="tr"><span>${esc(k)}</span><b>${esc(v)}</b></div>`; }
  function tipHtml(n) {
    if (n.name === 'internet') {
      const g = nodes.get('gluetun');
      return `<div class="tt">INTERNET</div>${row('vpn exit', [S.vpn.country, S.vpn.region].filter(Boolean).join(', ') || '–')}${row('vpn ip', S.vpn.ip || '–')}${g ? row('tunnel', `↓${fmtBits(g.rx)} ↑${fmtBits(g.tx)}`) : ''}`;
    }
    if (n.name === 'lan') {
      const c = nodes.get('caddy'), a = nodes.get('adguard');
      return `<div class="tt">HOME LAN</div>${row('via caddy', c ? `↓${fmtBits(c.rx)} ↑${fmtBits(c.tx)}` : '–')}${row('dns (adguard)', a ? fmtBits(a.rx + a.tx) : '–')}`;
    }
    const c = n.c || {};
    const tag = (c.image || '').split(':').slice(1).join(':') || 'local build';
    const mem = c.mem != null ? `${fmtBytes(c.mem)}${c.lim && c.lim < 1e15 ? ` / ${fmtBytes(c.lim)}` : ''}` : '–';
    const url = linkFor(n.name);
    return `<div class="tt">${esc(n.name.toUpperCase())}</div>` +
      row('status', c.status || c.state || '–') + row('version', tag) +
      row('cpu', `${((c.cpu || 0) * 100).toFixed(1)}%`) + row('memory', mem) +
      row('network', `↓${fmtBits(n.rx)} ↑${fmtBits(n.tx)}`) +
      (url ? `<div class="go">▸ open ${esc(url.replace(/^https?:\/\//, ''))}</div>` : '');
  }

  return { update };
})();

// ---------------------------------------------------------------- request tracker
const STAGES = ['requested', 'searching', 'downloading', 'importing', 'ready'];
const STAGE_LABEL = { requested: 'REQUESTED', searching: 'SEARCHING', downloading: 'DOWNLOADING', importing: 'IMPORTING', ready: 'READY', failed: 'FAILED' };

const tracker = (() => {
  const root = $('#journeys');
  const cards = new Map();

  function initials(title) {
    return (title || '?').replace(/^(the|a|an)\s+/i, '').split(/\s+/).slice(0, 2).map((w) => w[0]).join('').toUpperCase();
  }

  function make(j) {
    const el = document.createElement('article');
    el.innerHTML = `
      <div class="poster"><span>${esc(initials(j.title))}</span></div>
      <div class="jb">
        <div class="jt"></div><div class="js"></div>
        <ol class="pipe">${STAGES.map(() => '<li></li>').join('')}</ol>
        <div class="jst"><span class="sname"></span><span class="num pct"></span><span class="spd"></span><span class="right eta"></span></div>
        <div class="bar"><i></i></div>
        <div class="note"></div>
      </div>`;
    if (j.poster) {
      const img = new Image();
      img.alt = '';
      img.loading = 'lazy';
      img.onload = () => el.querySelector('.poster').appendChild(img);
      img.src = j.poster;
    }
    return el;
  }

  function fill(el, j) {
    el.className = `jr ${j.stage}`;
    el.querySelector('.jt').textContent = j.title;
    el.querySelector('.jt').title = j.title;
    const sub = [j.subtitle, j.detail, j.requestedBy ? `for ${j.requestedBy}` : null].filter(Boolean).join(' · ');
    el.querySelector('.js').textContent = sub;
    const idx = j.stage === 'failed' ? 2 : STAGES.indexOf(j.stage);
    el.querySelectorAll('.pipe li').forEach((li, i) => { li.className = i < idx ? 'done' : i === idx ? 'now' : ''; });
    el.querySelector('.sname').textContent = STAGE_LABEL[j.stage] || j.stage;
    const dl = j.stage === 'downloading';
    el.querySelector('.pct').textContent = dl && j.progress != null ? `${(j.progress * 100).toFixed(1)}%` : '';
    el.querySelector('.spd').textContent = dl && j.speed > 0 ? `↓ ${fmtBytes(j.speed)}/s` : '';
    el.querySelector('.eta').textContent = dl && j.eta ? `ETA ${fmtEta(j.eta)}` : j.stage === 'ready' && j.updated ? fmtAgo(j.updated) : '';
    const bar = el.querySelector('.bar');
    bar.style.display = dl && j.progress != null ? '' : 'none';
    bar.firstElementChild.style.width = `${Math.max(0, Math.min(100, (j.progress || 0) * 100))}%`;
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
      empty.textContent = S.sources.sonarr?.ok || S.sources.radarr?.ok
        ? 'Nothing in flight. Request something in Seerr and it shows up here, from search to "ready to watch".'
        : 'Waiting for Sonarr / Radarr…';
    } else if (empty) empty.remove();
    const active = list.filter((j) => !['ready'].includes(j.stage)).length;
    const q = S.qbit || {};
    $('#req-meta').textContent = `${active} IN FLIGHT${q.dl ? ` · ↓ ${fmtBytes(q.dl)}/s` : ''}`;
  }
  return { update };
})();

// ---------------------------------------------------------------- event log
const TAG = { docker: 'DOCKER', sonarr: 'SONARR', radarr: 'RADARR', qbit: 'TORRENT', seerr: 'SEERR', vpn: 'VPN', system: 'SYSTEM' };

const feed = (() => {
  const root = $('#feed');
  let seen = new Set(), typing = Promise.resolve(), lastDay = null, count = 0;

  function reset() { root.innerHTML = ''; seen = new Set(); lastDay = null; count = 0; }

  function line(ev) {
    const d = new Date(ev.ts * 1000);
    const day = d.toDateString();
    if (day !== lastDay) {
      lastDay = day;
      const sep = document.createElement('li');
      sep.className = 'day';
      sep.textContent = `── ${d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }).toUpperCase()} ──`;
      root.appendChild(sep);
    }
    const li = document.createElement('li');
    li.className = ev.level;
    li.innerHTML = `<time>${fmtClock(d)}</time><span class="tag">${esc(TAG[ev.src] || ev.src.toUpperCase())}</span><span class="msg"></span>`;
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
    const stick = atBottom();
    const li = line(ev);
    const msg = li.querySelector('.msg');
    if (!live || REDUCED) {
      msg.textContent = ev.text;
    } else {
      li.classList.add('live');
      typing = typing.then(() => new Promise((done) => {
        const caret = document.createElement('span');
        caret.className = 'caret';
        let i = 0;
        const step = () => {
          i = Math.min(ev.text.length, i + 2);
          msg.textContent = ev.text.slice(0, i);
          msg.appendChild(caret);
          if (stick) root.scrollTop = root.scrollHeight;
          if (i < ev.text.length) setTimeout(step, 14);
          else { setTimeout(() => caret.remove(), 600); done(); }
        };
        step();
      }));
    }
    if (stick) root.scrollTop = root.scrollHeight;
    $('#feed-meta').textContent = `${count} EVENTS · LIVE`;
  }

  function backfill(list) { list.forEach((ev) => push(ev, false)); root.scrollTop = root.scrollHeight; }
  return { push, backfill, reset };
})();

// ---------------------------------------------------------------- header + footer
function header() {
  const h = S.host || {}, v = S.vpn || {}, q = S.qbit || {};
  const g = S.containers.gluetun || {};
  const all = Object.values(S.containers);
  const down = all.filter((c) => c.state !== 'running' || c.health === 'unhealthy');
  const chip = (label, value, cls = '') => `<span class="chip ${cls}">${label} <b>${esc(value)}</b></span>`;
  const lvl = (x, warn, err) => (x == null ? '' : x >= err ? 'err' : x >= warn ? 'warn' : '');
  $('#chips').innerHTML = [
    chip('CPU', h.cpu != null ? `${h.cpu.toFixed(0)}%` : '–', lvl(h.cpu, 70, 90)),
    chip('MEM', h.mem != null ? `${h.mem.toFixed(0)}%` : '–', lvl(h.mem, 80, 92)),
    chip('NVMe', h.nvme != null ? `${h.nvme.toFixed(0)}°C` : '–', lvl(h.nvme, 65, 75)),
    chip('LOAD', h.load != null ? h.load.toFixed(2) : '–', lvl(h.load, 4, 7)),
    chip('VPN', v.country ? `${v.country.toUpperCase()} ↓${fmtBits(g.rx)}` : 'DOWN', v.country ? '' : 'err'),
    chip('TORRENT', `↓${fmtBytes(q.dl || 0)}/s ↑${fmtBytes(q.up || 0)}/s`),
    chip('UNITS', `${all.length - down.length}/${all.length}`, down.length ? 'err' : ''),
  ].join('');
  if (h.boot) $('#host').textContent = `wachacha-server · up ${fmtEta(Date.now() / 1000 - h.boot)}`;
}

const SOURCE_ORDER = ['docker', 'events', 'prometheus', 'vpn', 'qbittorrent', 'sonarr', 'sonarr-history', 'radarr', 'radarr-history', 'seerr'];
function footer() {
  const s = S.sources || {};
  const names = [...SOURCE_ORDER.filter((n) => s[n]), ...Object.keys(s).filter((n) => !SOURCE_ORDER.includes(n))];
  $('#sources').innerHTML = names.map((n) => {
    const x = s[n];
    const off = !x.ok && /not set/.test(x.error || '');
    const cls = x.ok ? '' : off ? 'off' : 'bad';
    const label = n.replace('-history', ' hist');
    const title = x.ok ? (x.note || 'ok') : x.error;
    return `<span class="src ${cls}" title="${esc(title)}"><i></i>${esc(label)}${off ? ' · no key' : ''}</span>`;
  }).join('') + '<span class="ver">READ-ONLY · v1</span>';
}

setInterval(() => { $('#clock').textContent = fmtClock(new Date()); }, 1000);
$('#clock').textContent = fmtClock(new Date());

// ---------------------------------------------------------------- boot sequence
const boot = (() => {
  const el = $('#boot'), log = $('#boot-log');
  let finished = false;
  const skip = REDUCED || params.has('noboot') || VIEW === 'requests';
  if (skip) { el.classList.add('gone'); finished = true; }
  else log.innerHTML = '<span class="dim">◢ COMMAND CENTER // establishing link</span>\n';
  setTimeout(() => done(null), 6000);  // never block the UI on a slow link

  async function type(html) {
    if (finished) return;
    log.insertAdjacentHTML('beforeend', html + '\n');
    await new Promise((r) => setTimeout(r, 70));
  }
  async function done(snap) {
    if (finished) return;
    if (snap) {
      const names = { docker: 'docker', prometheus: 'prometheus', vpn: 'vpn tunnel', qbittorrent: 'qbittorrent', sonarr: 'sonarr', radarr: 'radarr', seerr: 'seerr' };
      for (const [k, label] of Object.entries(names)) {
        const s = snap.sources?.[k];
        const dots = '.'.repeat(Math.max(2, 16 - label.length));
        const st = !s ? '<span class="dim">pending</span>' : s.ok ? `<span class="ok">OK</span>${s.note ? ` <span class="dim">${esc(s.note)}</span>` : ''}` : /not set/.test(s.error || '') ? '<span class="dim">no key</span>' : '<span class="bad">FAIL</span>';
        await type(`  ${label} <span class="dim">${dots}</span> ${st}`);
      }
      await type('<span class="dim">  rendering topology</span>');
      await new Promise((r) => setTimeout(r, 450));
    }
    finished = true;
    el.classList.add('gone');
  }
  return { done };
})();

// ---------------------------------------------------------------- stream
function apply(d) {
  S.containers = Object.fromEntries((d.containers || []).map((c) => [c.name, c]));
  S.host = d.host || {}; S.vpn = d.vpn || {}; S.qbit = d.qbit || {};
  S.journeys = d.journeys || []; S.sources = d.sources || {};
  map.update(); tracker.update(); header(); footer();
}

function connect() {
  const es = new EventSource('/api/stream');
  const link = $('#link');
  let lost = null;
  es.addEventListener('hello', (e) => {
    const d = JSON.parse(e.data);
    if (S.boot !== null && S.boot !== d.boot) feed.reset();  // server restarted: ids start over
    S.boot = d.boot;
    apply(d);
    feed.backfill(d.events || []);
    boot.done(d);
    clearTimeout(lost); link.hidden = true;
  });
  es.addEventListener('state', (e) => apply(JSON.parse(e.data)));
  es.addEventListener('event', (e) => feed.push(JSON.parse(e.data), true));
  es.onerror = () => { clearTimeout(lost); lost = setTimeout(() => { link.hidden = false; }, 4000); };
  es.onopen = () => { clearTimeout(lost); link.hidden = true; };
}
connect();
