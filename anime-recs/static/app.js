// Anime Recs page: season tabs, ranked picks, Sonarr buttons. Polls /api/state
// while a refresh runs so the progress bar and results update by themselves.

const $ = (s) => document.querySelector(s);
const STRONG = 75, DECENT = 55, WEAK_CUTOFF = 45;
const TYPE_LABEL = { tv: "TV", ona: "ONA", ova: "OVA", movie: "Movie", special: "Special", tv_special: "TV special" };
const SOURCE_LABEL = { manga: "Manga", light_novel: "Light novel", web_manga: "Web manga", original: "Original",
  novel: "Novel", web_novel: "Web novel", visual_novel: "Visual novel", game: "Game", "4_koma_manga": "4-koma",
  other: "Other", unknown: "", music: "Music", picture_book: "Picture book", radio: "Radio", card_game: "Card game",
  book: "Book", mixed_media: "Mixed media" };
const LIST_LABEL = { watching: "Watching", plan_to_watch: "Plan to Watch", on_hold: "On hold" };

let state = null;
let season = null;            // current season payload
let current = null;           // selected season key
let pollTimer = null;

const prefs = (() => {
  const d = { type: "all", low: true, mine: false };
  try { return { ...d, ...JSON.parse(localStorage.getItem("anime-recs") || "{}") }; } catch { return d; }
})();
const savePrefs = () => { try { localStorage.setItem("anime-recs", JSON.stringify(prefs)); } catch {} };

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error || `HTTP ${r.status}`);
  return body;
}
const post = (path) => api(path, { method: "POST", headers: { "X-Anime-Recs": "1" } });

function ago(ts) {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400 * 2) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

function fmtDate(d) {
  if (!d) return "";
  const [y, m, day] = d.split("-").map(Number);
  if (!m) return String(y);
  const dt = new Date(y, m - 1, day || 1);
  return dt.toLocaleDateString(undefined, day ? { month: "short", day: "numeric" } : { month: "short", year: "numeric" });
}

// ---- state + seasons --------------------------------------------------------

async function loadState() {
  state = await api("/api/state");
  $("#who").textContent = state.demo ? "Demo data" :
    state.user ? `Ranked against ${state.user}'s MyAnimeList` : "MyAnimeList not configured";
  $("#sync-text").textContent = state.list.count
    ? `${state.list.count} list entries · synced ${ago(state.list.at)}` : "";
  $("#refresh").disabled = state.refreshing || !state.configured.mal;

  renderAlerts();
  renderProgress();
  renderTabs();

  if (!current || !state.seasons.some((s) => s.key === current)) {
    const fromHash = location.hash.slice(1);
    current = state.seasons.some((s) => s.key === fromHash) ? fromHash
      : state.seasons.some((s) => s.key === state.current) ? state.current
      : state.seasons[0]?.key ?? null;
    if (current) await loadSeason(current);
    else renderPicks();
  }
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (state?.refreshing) pollTimer = setTimeout(async () => {
    const before = JSON.stringify(state.seasons.map((s) => [s.key, s.at]));
    await loadState().catch(() => {});
    const after = JSON.stringify(state.seasons.map((s) => [s.key, s.at]));
    if (before !== after && current) loadSeason(current, { keepScroll: true });
  }, 2500);
}

function renderAlerts() {
  const box = $("#alerts");
  box.replaceChildren();
  const msgs = [];
  if (!state.configured.mal) msgs.push(["Not set up yet.", "Add MAL_CLIENT_ID and MAL_USERNAME to the server's .env and restart the container (docs/anime.md)."]);
  for (const [k, v] of Object.entries(state.errors || {})) {
    if (k === "config" && !state.configured.mal) continue;
    msgs.push([{ mal: "MyAnimeList:", mapping: "ID mapping:", refresh: "Refresh failed:", storage: "Storage:" }[k] || `${k}:`, v]);
  }
  if (season?.sonarr_error) msgs.push(["Sonarr:", season.sonarr_error]);
  for (const [b, t] of msgs) {
    const d = document.createElement("div");
    d.className = "alert";
    d.append(Object.assign(document.createElement("b"), { textContent: b }), " ", t);
    box.append(d);
  }
}

function renderProgress() {
  const p = state.progress;
  const el = $("#progress");
  el.hidden = !p;
  if (!p) return;
  el.classList.toggle("indet", !p.total);
  $("#progress-text").textContent = p.total ? `${p.stage}: ${p.done} of ${p.total}` : `${p.stage}…`;
  $("#progress-bar").style.width = p.total ? `${Math.round((100 * p.done) / p.total)}%` : "";
}

function renderTabs() {
  const nav = $("#seasons");
  nav.replaceChildren();
  for (const s of state.seasons) {
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("aria-current", String(s.key === current));
    const role = { current: "airing now", next: "next season", previous: "last season" }[s.role] || "";
    b.append(s.label, Object.assign(document.createElement("small"), { textContent: role }));
    b.onclick = () => { if (s.key !== current) { current = s.key; location.hash = s.key; renderTabs(); loadSeason(s.key); } };
    nav.append(b);
  }
}

async function loadSeason(key, { keepScroll = false } = {}) {
  try {
    season = await api(`/api/season/${key}`);
  } catch (e) {
    season = null;
  }
  renderAlerts();
  renderPicks();
  if (!keepScroll) window.scrollTo({ top: 0 });
}

// ---- picks ------------------------------------------------------------------

function visible() {
  if (!season) return [];
  return season.items.filter((it) => {
    const isMovie = it.anime.media_type === "movie";
    if (prefs.type === "series" && isMovie) return false;
    if (prefs.type === "movie" && !isMovie) return false;
    if (prefs.low && it.match < WEAK_CUTOFF && !it.on_list) return false;
    if (prefs.mine && it.on_list) return false;
    return true;
  });
}

function renderSummary() {
  const box = $("#summary");
  box.replaceChildren();
  if (!season) return;
  const items = season.items;
  const stats = [
    [items.length, "shows this season"],
    [items.filter((i) => i.match >= STRONG).length, "strong matches"],
    [items.filter((i) => i.relation?.kind === "continues" && ["completed", "watching"].includes(i.relation.status)).length,
      "continue shows you finished"],
  ];
  for (const [n, t] of stats) {
    const d = document.createElement("div");
    d.className = "stat";
    d.append(Object.assign(document.createElement("b"), { textContent: n }), Object.assign(document.createElement("span"), { textContent: t }));
    box.append(d);
  }
}

function renderPicks() {
  renderSummary();
  const list = $("#picks");
  list.replaceChildren();
  const items = visible();
  const empty = $("#empty");
  empty.hidden = items.length > 0;
  if (!items.length) {
    empty.textContent = !state?.configured.mal ? "Picks appear here once MyAnimeList is connected."
      : state.refreshing ? "Building this season's picks. This takes a few minutes the first time."
      : season ? "Nothing matches these filters." : "No picks yet. Press Refresh to build them.";
  }
  const tpl = $("#tpl-pick");
  items.forEach((it, i) => list.append(pickNode(tpl, it, i + 1)));
}

function pickNode(tpl, it, rank) {
  const a = it.anime;
  const node = tpl.content.firstElementChild.cloneNode(true);
  const q = (s) => node.querySelector(s);

  const img = q(".poster img");
  q(".poster-fallback").textContent = a.title;
  if (a.picture) {
    img.src = a.picture;
    img.onerror = () => img.removeAttribute("src");
  }
  q(".rank").textContent = String(rank).padStart(2, "0");
  const link = q(".title a");
  link.href = `https://myanimelist.net/anime/${a.id}`;
  link.textContent = a.title;
  q(".alt").textContent = a.title_en && a.title_en !== a.title ? a.title_en : "";

  const seal = q(".seal");
  seal.classList.add(it.match >= STRONG ? "strong" : it.match >= DECENT ? "decent" : "weak");
  seal.setAttribute("aria-label", `${it.match}% match`);
  q(".seal-n").textContent = it.match;

  const meta = [
    TYPE_LABEL[a.media_type] || a.media_type,
    a.studios.join(", "),
    SOURCE_LABEL[a.source] ?? a.source,
    a.episodes ? `${a.episodes} eps` : "",
    a.start_date ? (a.status === "not_yet_aired" ? `starts ${fmtDate(a.start_date)}` : `aired ${fmtDate(a.start_date)}`) : "",
    a.mean ? `MAL ${a.mean.toFixed(2)}` : "",
  ].filter(Boolean);
  const metaEl = q(".meta");
  meta.forEach((m, i) => {
    if (i) metaEl.append(Object.assign(document.createElement("span"), { className: "dot", textContent: "·" }));
    metaEl.append(m);
  });

  const reasons = q(".reasons");
  for (const r of it.reasons) {
    reasons.append(Object.assign(document.createElement("li"), { className: r.sign === "+" ? "plus" : "minus", textContent: r.text }));
  }
  if (!it.reasons.length) reasons.append(Object.assign(document.createElement("li"), { className: "minus", textContent: "Nothing on your list says much about this one" }));

  const tags = q(".tags");
  for (const g of a.genres) tags.append(Object.assign(document.createElement("span"), { textContent: g }));

  if (a.synopsis) q(".syn p").textContent = a.synopsis; else q(".syn").remove();

  renderActions(q(".actions"), it);
  return node;
}

function renderActions(box, it) {
  box.replaceChildren();
  if (it.on_list) box.append(Object.assign(document.createElement("span"), { className: "badge", textContent: `On MAL: ${LIST_LABEL[it.on_list] || it.on_list}` }));
  const s = it.sonarr || {};
  const seasonTxt = s.season != null ? ` S${s.season}` : "";
  if (s.kind === "add" || s.kind === "monitor") {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn";
    b.textContent = s.kind === "monitor" ? `Monitor${seasonTxt} in Sonarr` : `Add${s.season != null ? seasonTxt + " only" : ""} to Sonarr`;
    b.title = s.kind === "add" && s.season != null
      ? "Adds just this season, since you've finished the earlier ones. Sonarr starts searching right away."
      : "Sonarr adds it as an anime series and starts searching right away.";
    const note = document.createElement("span");
    note.className = "state";
    b.onclick = async () => {
      b.disabled = true;
      b.textContent = "Adding…";
      note.className = "state"; note.textContent = "";
      try {
        const res = await post(`/api/sonarr/${it.anime.id}`);
        it.sonarr = res.sonarr;
        renderActions(box, it);
        const done = box.querySelector(".state.ok");
        if (done) done.textContent = res.result === "monitored" ? `Monitoring S${res.season}, searching` : "Added, searching now";
      } catch (e) {
        b.disabled = false;
        b.textContent = "Try again";
        note.className = "state err";
        note.textContent = e.message;
      }
    };
    box.append(b, note);
  } else if (s.kind === "in_sonarr") {
    box.append(Object.assign(document.createElement("span"), { className: "state ok", textContent: `In Sonarr${seasonTxt}` }));
  } else if (s.kind === "movie") {
    if (s.tmdb) {
      const a = Object.assign(document.createElement("a"), { className: "btn secondary", textContent: "Request in Seerr", target: "_blank", rel: "noopener" });
      a.href = `${location.protocol}//${location.hostname}:8108/movie/${s.tmdb}`;
      box.append(a);
    } else box.append(Object.assign(document.createElement("span"), { className: "state", textContent: "Movie · not on TMDB yet" }));
  } else if (s.kind === "unmapped") {
    box.append(Object.assign(document.createElement("span"), { className: "state", textContent: "Not on TVDB yet, so Sonarr can't add it" }));
  }
  const mal = Object.assign(document.createElement("a"), { className: "btn secondary", textContent: "MyAnimeList", target: "_blank", rel: "noopener" });
  mal.href = `https://myanimelist.net/anime/${it.anime.id}`;
  box.append(mal);
}

// ---- filters + refresh ------------------------------------------------------

function bindFilters() {
  const seg = $("#f-type");
  const sync = () => seg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === prefs.type)));
  seg.querySelectorAll("button").forEach((b) => (b.onclick = () => { prefs.type = b.dataset.v; sync(); savePrefs(); renderPicks(); }));
  sync();
  const low = $("#f-low"), mine = $("#f-mine");
  low.checked = prefs.low; mine.checked = prefs.mine;
  low.onchange = () => { prefs.low = low.checked; savePrefs(); renderPicks(); };
  mine.onchange = () => { prefs.mine = mine.checked; savePrefs(); renderPicks(); };

  $("#refresh").onclick = async () => {
    $("#refresh").disabled = true;
    try { await post("/api/refresh"); } catch (e) { /* already running shows in state */ }
    setTimeout(() => loadState().catch(() => {}), 600);
  };
  window.addEventListener("hashchange", () => {
    const k = location.hash.slice(1);
    if (k && k !== current && state?.seasons.some((s) => s.key === k)) { current = k; renderTabs(); loadSeason(k); }
  });
}

bindFilters();
loadState().catch((e) => {
  $("#alerts").replaceChildren(Object.assign(document.createElement("div"), { className: "alert", textContent: `Can't reach the server: ${e.message}` }));
});
setInterval(() => { if (!state?.refreshing) loadState().catch(() => {}); }, 5 * 60 * 1000);
