'use strict';

/* ================================================================== constants */

const XKEY = new TextEncoder().encode('maddy-tv-feed-v1-2026');

// Curated "Premium" channels (same set as the Android app). Each one also stays
// in its original category.
const PREMIUM = new Set([
  'kollywood-plus', 'kollywood-tv', 'colors-tamil-hd', 'tamil-thirai',
  'jaya-tv-hd', 'kalaignar-tv', 'raj-digital-plus', 'polimer-tv',
  'discovery-channel', 'discovery-hd', 'discovery-tamil', 'discovery-tamil-2',
  'investigation-discovery-hd', 'discovery-science', 'discovery-turbo',
  'discovery-turbo-tv', 'discovery-kids',
  'animal-planet', 'animal-planet-hd',
  'history', 'history-2', 'history-tv18-hd', 'history-warfare', 'history-connect',
  'history-hunters', 'modern-marvels', 'alone-by-history',
  'modern-innovations-by-history', 'xtreme-outdoor-by-history',
  'tlc', 'tlc-hd', 'national-geographic', 'food-network',
  'ae-crime-360', 'crime-investigation', 'travelxp-hd-eng', 'travelxp-4k-hdr',
  'hallmark-channel', 'hallmark-family', 'hallmark-mystery', 'lifetime',
]);

const CDN = {
  hls: 'https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js',
  shaka: 'https://cdn.jsdelivr.net/npm/shaka-player@4/dist/shaka-player.compiled.js',
  pako: 'https://cdn.jsdelivr.net/npm/pako@2/dist/pako.min.js',
};

const LS_FAVS = 'maddytv_favs_v1';
const LS_RECENT = 'maddytv_recent_v1';
const MAX_RECENT = 30;

/* ================================================================== state */

const state = {
  feed: null,
  channels: [],
  bySlug: new Map(),
  groups: [],          // category order (includes '__premium')
  category: 'all',
  query: '',
  favs: new Set(),
  recent: [],
  epg: null,           // Map<channelId, [{start, stop, title, desc}]>
  epgReady: false,
};

let epgTimer = 0;

/* ================================================================== dom */

const $ = (id) => document.getElementById(id);
const el = {
  subtitle: $('subtitle'),
  reloadBtn: $('reloadBtn'),
  search: $('search'),
  chips: $('chips'),
  loadError: $('loadError'),
  loadErrorMsg: $('loadErrorMsg'),
  loadRetryBtn: $('loadRetryBtn'),
  list: $('list'),
  empty: $('empty'),
  foot: $('foot'),
  player: $('player'),
  videoWrap: $('videoWrap'),
  video: $('video'),
  backBtn: $('backBtn'),
  fsBtn: $('fsBtn'),
  spinner: $('spinner'),
  npThumb: $('npThumb'),
  npName: $('npName'),
  npEpg: $('npEpg'),
  npFav: $('npFav'),
  playerError: $('playerError'),
  playerErrorMsg: $('playerErrorMsg'),
  retryBtn: $('retryBtn'),
};

/* ================================================================== helpers */

function esc(v) {
  return String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

const scripts = new Map();
function loadScript(src) {
  if (scripts.has(src)) return scripts.get(src);
  const p = new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = src;
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => { scripts.delete(src); reject(new Error('Could not load ' + src)); };
    document.head.appendChild(s);
  });
  scripts.set(src, p);
  return p;
}

function loadStored() {
  try {
    const f = JSON.parse(localStorage.getItem(LS_FAVS) || '[]');
    state.favs = new Set(Array.isArray(f) ? f.filter((x) => typeof x === 'string') : []);
  } catch (_) { state.favs = new Set(); }
  try {
    const r = JSON.parse(localStorage.getItem(LS_RECENT) || '[]');
    state.recent = Array.isArray(r) ? r.filter((x) => typeof x === 'string').slice(0, MAX_RECENT) : [];
  } catch (_) { state.recent = []; }
}

function persistFavs() {
  try { localStorage.setItem(LS_FAVS, JSON.stringify([...state.favs])); } catch (_) {}
}

function persistRecent() {
  try { localStorage.setItem(LS_RECENT, JSON.stringify(state.recent)); } catch (_) {}
}

/* ================================================================== feed decoding */

async function decodeFeed(b64) {
  const raw = atob(String(b64).replace(/\s+/g, ''));
  const bin = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) {
    bin[i] = raw.charCodeAt(i) ^ XKEY[i % XKEY.length];
  }
  let jsonText;
  if (typeof DecompressionStream === 'function') {
    const stream = new Blob([bin]).stream().pipeThrough(new DecompressionStream('gzip'));
    jsonText = await new Response(stream).text();
  } else {
    await loadScript(CDN.pako);
    jsonText = new TextDecoder().decode(window.pako.inflate(bin));
  }
  return JSON.parse(jsonText);
}

let feedRequest = 0;

async function loadFeed() {
  const req = ++feedRequest;
  showLoadError(false);
  el.subtitle.textContent = 'Loading channels…';
  try {
    const res = await fetch('./feed.b64', { cache: 'no-store' });
    if (!res.ok) throw new Error('feed.b64 returned HTTP ' + res.status);
    const b64 = await res.text();
    const feed = await decodeFeed(b64);
    if (req !== feedRequest) return;
    applyFeed(feed);
  } catch (err) {
    if (req !== feedRequest) return;
    console.error('Feed load failed:', err);
    el.subtitle.textContent = 'Could not load channels';
    showLoadError(true, 'Could not load the channel feed. ' + (err && err.message ? err.message : ''));
  }
}

function applyFeed(feed) {
  const channels = (feed.channels || []).filter((c) => c && c.slug && c.url);
  for (const c of channels) {
    if (!c.name) c.name = c.slug;
  }
  state.feed = feed;
  state.channels = channels;
  state.bySlug = new Map(channels.map((c) => [c.slug, c]));
  state.epg = null;
  state.epgReady = false;

  // Category order: feed groups, with "Premium" inserted right after Tamil (like the app).
  const groups = Array.isArray(feed.groups) ? feed.groups.slice() : [];
  const order = [];
  for (const g of groups) {
    order.push(g);
    if (g === 'Tamil') order.push('__premium');
  }
  if (!order.includes('__premium')) order.unshift('__premium');
  state.groups = order;

  const valid = new Set(['all', '__fav', '__recent', ...order]);
  if (!valid.has(state.category)) state.category = 'all';

  const premCount = channels.filter(isPremium).length;
  el.subtitle.textContent = `${channels.length} channels · ${premCount} Premium`;

  const gen = feed.generated ? new Date(feed.generated) : null;
  const genTxt = gen && !isNaN(gen)
    ? gen.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
    : '';
  el.foot.textContent = (genTxt ? `Feed updated ${genTxt} · ` : '') + 'Personal use only';

  showLoadError(false);
  renderChips();
  renderList();

  if (feed.epg) {
    clearTimeout(epgTimer);
    epgTimer = setTimeout(() => parseEpg(feed.epg), 200);
  }
}

function showLoadError(show, msg) {
  el.loadError.classList.toggle('hidden', !show);
  if (msg) el.loadErrorMsg.textContent = msg;
}

/* ================================================================== categories */

function isPremium(ch) {
  return PREMIUM.has(ch.slug);
}

function inCategory(ch, catId) {
  switch (catId) {
    case 'all': return true;
    case '__fav': return state.favs.has(ch.slug);
    case '__recent': return state.recent.includes(ch.slug);
    case '__premium': return isPremium(ch);
    default: return ch.group === catId;
  }
}

function channelCountFor(catId) {
  switch (catId) {
    case 'all': return state.channels.length;
    case '__fav': return state.channels.filter((c) => state.favs.has(c.slug)).length;
    case '__recent': return state.recent.filter((s) => state.bySlug.has(s)).length;
    case '__premium': return state.channels.filter(isPremium).length;
    default: return state.channels.filter((c) => c.group === catId).length;
  }
}

function renderChips() {
  if (!state.channels.length) { el.chips.innerHTML = ''; return; }
  const defs = [
    { id: 'all', label: 'All Channels' },
    { id: '__fav', label: 'Favorites' },
    { id: '__recent', label: 'Recent' },
    ...state.groups.map((g) => (g === '__premium'
      ? { id: '__premium', label: 'Premium' }
      : { id: g, label: g })),
  ];
  el.chips.innerHTML = defs.map((d) => {
    const count = channelCountFor(d.id);
    const active = d.id === state.category ? ' active' : '';
    return `<button type="button" class="chip${active}" data-cat="${esc(d.id)}">${esc(d.label)}<span class="count">${count}</span></button>`;
  }).join('');
}

/* ================================================================== epg */

let epgUnavailableWarned = false;

function parseEpgTime(s) {
  if (!s) return NaN;
  const m = /^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\s*([+-])(\d{2})(\d{2}))?$/.exec(String(s).trim());
  if (!m) return NaN;
  const utc = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]);
  if (!m[7]) return utc;
  const offMin = (m[7] === '-' ? -1 : 1) * (+m[8] * 60 + +m[9]);
  return utc - offMin * 60000;
}

function parseEpg(xml) {
  let map;
  try {
    const doc = new DOMParser().parseFromString(xml, 'text/xml');
    if (doc.getElementsByTagName('parsererror').length) throw new Error('XML parse error');
    const progs = doc.getElementsByTagName('programme');
    map = new Map();
    for (let i = 0; i < progs.length; i++) {
      const p = progs[i];
      const id = p.getAttribute('channel');
      const start = parseEpgTime(p.getAttribute('start'));
      const stop = parseEpgTime(p.getAttribute('stop'));
      if (!id || !isFinite(start) || !isFinite(stop)) continue;
      const titleEl = p.getElementsByTagName('title')[0];
      const descEl = p.getElementsByTagName('desc')[0];
      let arr = map.get(id);
      if (!arr) { arr = []; map.set(id, arr); }
      arr.push({
        start,
        stop,
        title: titleEl ? titleEl.textContent.trim() : '',
        desc: descEl ? descEl.textContent.trim() : '',
      });
    }
    for (const arr of map.values()) arr.sort((a, b) => a.start - b.start);
  } catch (err) {
    if (!epgUnavailableWarned) {
      epgUnavailableWarned = true;
      console.warn('EPG unavailable:', err);
    }
    return;
  }
  state.epg = map;
  state.epgReady = true;
  renderList();
  updatePlayerEpg();
}

/** Returns { now, next } programmes for a channel at the current time. */
function epgFor(ch) {
  const none = { now: null, next: null };
  if (!state.epg || !ch) return none;
  const arr = state.epg.get(ch.tvg_id || ('bh.' + ch.slug));
  if (!arr || !arr.length) return none;
  const at = Date.now();
  let lo = 0;
  let hi = arr.length - 1;
  let idx = -1;
  // First programme that hasn't ended yet.
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid].stop > at) { idx = mid; hi = mid - 1; } else { lo = mid + 1; }
  }
  if (idx < 0) return none;
  const p = arr[idx];
  if (p.start <= at) return { now: p, next: arr[idx + 1] || null };
  return { now: null, next: p };
}

/* ================================================================== list */

function visibleChannels() {
  const q = state.query.trim().toLowerCase();
  let list;
  if (q) {
    // Search across all channels, regardless of the selected category.
    list = state.channels.filter((c) =>
      (c.name || '').toLowerCase().includes(q) ||
      (c.slug || '').toLowerCase().includes(q));
  } else {
    list = state.channels.filter((c) => inCategory(c, state.category));
  }
  list = list.slice();
  if (state.category === '__recent' && !q) {
    const pos = new Map(state.recent.map((s, i) => [s, i]));
    list.sort((a, b) => (pos.get(a.slug) ?? 1e9) - (pos.get(b.slug) ?? 1e9));
  } else {
    list.sort((a, b) => String(a.name).localeCompare(String(b.name), undefined, { sensitivity: 'base' }));
  }
  return list;
}

function cardHtml(ch) {
  const fav = state.favs.has(ch.slug);
  const prog = epgFor(ch).now;
  const parts = [];
  if (ch.quality) parts.push(esc(ch.quality + 'p'));
  if (prog && prog.title) parts.push('<b>Now:</b> ' + esc(prog.title));
  const metaHtml = parts.length
    ? parts.join(' &middot; ')
    : (state.epgReady ? 'No programme info' : '&nbsp;');

  const letter = esc(((ch.name || '?').trim().charAt(0) || '?').toUpperCase());
  const img = ch.logo ? `<img src="${esc(ch.logo)}" alt="" loading="lazy" decoding="async">` : '';
  return `<article class="card" data-slug="${esc(ch.slug)}" role="button" tabindex="0">
    <div class="row1">
      <div class="thumb"><span class="letter">${letter}</span>${img}</div>
      <button type="button" class="fav${fav ? ' on' : ''}" data-fav="${esc(ch.slug)}" aria-label="${fav ? 'Remove from favorites' : 'Add to favorites'}">${fav ? '&#9733;' : '&#9734;'}</button>
    </div>
    <h3 class="name">${esc(ch.name)}</h3>
    <div class="meta">${metaHtml}</div>
  </article>`;
}

function renderList() {
  if (!state.channels.length) { el.list.innerHTML = ''; el.empty.classList.add('hidden'); return; }
  const list = visibleChannels();
  el.list.innerHTML = list.map(cardHtml).join('');
  const isEmpty = list.length === 0;
  el.empty.classList.toggle('hidden', !isEmpty);
  if (isEmpty) {
    if (state.query.trim()) el.empty.textContent = 'No channels match your search.';
    else if (state.category === '__fav') el.empty.textContent = 'No favorites yet — tap the star on a channel to add one.';
    else if (state.category === '__recent') el.empty.textContent = 'Recently played channels will show up here.';
    else el.empty.textContent = 'No channels here yet.';
  }
}

/* ================================================================== favorites / recent */

function toggleFav(slug) {
  if (!slug) return;
  if (state.favs.has(slug)) state.favs.delete(slug); else state.favs.add(slug);
  persistFavs();
  renderChips();
  renderList();
  if (currentChannel && currentChannel.slug === slug) updateNpFav();
}

function rememberRecent(slug) {
  state.recent = [slug, ...state.recent.filter((s) => s !== slug)].slice(0, MAX_RECENT);
  persistRecent();
  renderChips();
  if (state.category === '__recent') renderList();
}

/* ================================================================== player */

let hlsPlayer = null;
let shakaPlayer = null;
let currentChannel = null;
let playToken = 0;
let playerTimer = 0;

function openChannel(slug) {
  const ch = state.bySlug.get(slug);
  if (!ch) return;

  const wasHidden = el.player.classList.contains('hidden');
  if (wasHidden) {
    try { history.pushState({ maddytvPlayer: 1 }, ''); } catch (_) {}
  }

  rememberRecent(slug);
  currentChannel = ch;
  const token = ++playToken;

  el.npName.textContent = ch.name + (ch.quality ? ` (${ch.quality}p)` : '');
  renderNpThumb(ch);
  updateNpFav();
  updatePlayerEpg();
  el.playerError.classList.add('hidden');
  el.player.classList.remove('hidden');
  document.body.classList.add('playing');

  startPlay(ch, token);

  if (playerTimer) clearInterval(playerTimer);
  playerTimer = setInterval(updatePlayerEpg, 30000);
}

function requestClosePlayer() {
  if (history.state && history.state.maddytvPlayer) {
    try { history.back(); return; } catch (_) {}
  }
  doClosePlayer();
}

function doClosePlayer() {
  playToken++;
  currentChannel = null;
  if (playerTimer) { clearInterval(playerTimer); playerTimer = 0; }
  cleanupPlayers();
  el.player.classList.add('hidden');
  el.playerError.classList.add('hidden');
  document.body.classList.remove('playing');
  if (document.fullscreenElement) {
    try { document.exitFullscreen().catch(() => {}); } catch (_) {}
  }
  if (state.category === '__recent' || state.category === '__fav') renderList();
}

function renderNpThumb(ch) {
  const letter = esc(((ch.name || '?').trim().charAt(0) || '?').toUpperCase());
  const img = ch.logo ? `<img src="${esc(ch.logo)}" alt="">` : '';
  el.npThumb.innerHTML = `<span class="letter">${letter}</span>${img}`;
}

function updateNpFav() {
  if (!currentChannel) return;
  const on = state.favs.has(currentChannel.slug);
  el.npFav.textContent = on ? '\u2605' : '\u2606';
  el.npFav.classList.toggle('on', on);
}

function updatePlayerEpg() {
  if (!currentChannel) return;
  const { now, next } = epgFor(currentChannel);
  const bits = [];
  if (now && now.title) bits.push('Now: ' + now.title);
  if (next && next.title) bits.push('Next: ' + next.title);
  if (!bits.length && currentChannel.quality) bits.push(currentChannel.quality + 'p');
  el.npEpg.textContent = bits.join('  \u00b7  ');
}

function cleanupPlayers() {
  if (hlsPlayer) {
    try { hlsPlayer.destroy(); } catch (_) {}
    hlsPlayer = null;
  }
  if (shakaPlayer) {
    try { shakaPlayer.destroy(); } catch (_) {}
    shakaPlayer = null;
  }
  try {
    el.video.pause();
    el.video.removeAttribute('src');
    el.video.load();
  } catch (_) {}
  el.spinner.classList.add('hidden');
}

async function startPlay(ch, token) {
  cleanupPlayers();
  el.playerError.classList.add('hidden');
  el.spinner.classList.remove('hidden');
  if (ch.type === 'dash') await playDash(ch, token);
  else await playHls(ch, token);
}

async function playHls(ch, token) {
  try {
    if (!window.Hls) await loadScript(CDN.hls);
  } catch (_) {}
  if (token !== playToken) return;

  if (window.Hls && window.Hls.isSupported()) {
    const hls = new window.Hls({ enableWorker: true, backBufferLength: 30 });
    hlsPlayer = hls;
    let networkRetried = false;
    let mediaRecovered = false;
    hls.on(window.Hls.Events.ERROR, (_evt, data) => {
      if (token !== playToken || !data) return;
      if (!data.fatal) return;
      if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR && !networkRetried) {
        networkRetried = true;
        hls.startLoad();
        return;
      }
      if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR && !mediaRecovered) {
        mediaRecovered = true;
        hls.recoverMediaError();
        return;
      }
      showPlayerError(describeHlsError(data));
    });
    hls.loadSource(ch.url);
    hls.attachMedia(el.video);
    const p = el.video.play();
    if (p && p.catch) p.catch(() => {});
  } else if (el.video.canPlayType('application/vnd.apple.mpegurl')) {
    el.video.src = ch.url;
    const p = el.video.play();
    if (p && p.catch) p.catch(() => {});
  } else {
    showPlayerError('This browser cannot play HLS streams.');
  }
}

function describeHlsError(data) {
  const d = String((data && data.details) || '');
  let msg = 'Playback failed.';
  if (/manifestload/i.test(d)) msg = 'Couldn\u2019t load the channel playlist. It may be offline, or blocked in this browser (network/CORS).';
  else if (/manifestparsing/i.test(d)) msg = 'The channel playlist is invalid or unsupported.';
  else if (/levelload/i.test(d)) msg = 'Couldn\u2019t load the stream quality level.';
  else if (/fragload/i.test(d)) msg = 'Stream segments failed to load (network issue or blocked).';
  else if (/keyload/i.test(d)) msg = 'Couldn\u2019t load the stream decryption key.';
  else if (/manifestincompatiblecodecs/i.test(d)) msg = 'This stream uses a video codec this browser can\u2019t decode.';
  return msg + (d ? ` (${d})` : '');
}

async function playDash(ch, token) {
  try {
    if (!window.shaka) await loadScript(CDN.shaka);
  } catch (_) {}
  if (token !== playToken) return;
  if (!window.shaka) {
    showPlayerError('Could not load the DASH player library. Check your internet connection and try again.');
    return;
  }

  const shaka = window.shaka;
  try {
    shaka.polyfill.installAll();
    if (!shaka.Player.isBrowserSupported()) {
      showPlayerError('This browser does not support DASH playback.');
      return;
    }
    const player = new shaka.Player();
    shakaPlayer = player;
    player.addEventListener('error', (e) => {
      if (token !== playToken) return;
      showPlayerError(describeShakaError(e.detail, ch));
    });
    await player.attach(el.video);
    if (token !== playToken) return;

    if (ch.key && ch.key.indexOf(':') > 0) {
      const parts = ch.key.split(':');
      const kid = parts[0].trim().toLowerCase();
      const key = parts[1].trim().toLowerCase();
      player.configure({ drm: { clearKeys: { [kid]: key } } });
    }
    await player.load(ch.url);
    if (token !== playToken) return;
    const p = el.video.play();
    if (p && p.catch) p.catch(() => {});
  } catch (err) {
    if (token !== playToken) return;
    showPlayerError(describeShakaError(err && err.detail ? err.detail : err, ch));
  }
}

function describeShakaError(detail, ch) {
  const code = detail && typeof detail.code === 'number' ? detail.code : 0;
  let msg = 'Playback failed' + (code ? ` (error ${code})` : '') + '.';
  if (code >= 6000 && code < 7000) {
    msg = 'This stream is DRM-protected and the browser couldn\u2019t unlock it.';
  } else if (code >= 4000 && code < 5000) {
    msg = 'Couldn\u2019t load the stream manifest. It may be offline or blocked in this browser (network/CORS).';
  } else if (code >= 3000 && code < 4000) {
    msg = 'This stream uses a media format or codec this browser can\u2019t decode.';
  } else if (code >= 1000 && code < 2000) {
    msg = 'Network error: the stream didn\u2019t load. It may be offline or blocked in this browser (network/CORS).';
  }
  if (ch && ch.type === 'dash' && !ch.key) {
    msg += ' This channel appears to be DRM-locked (Widevine).';
  }
  return msg;
}

function showPlayerError(message) {
  el.spinner.classList.add('hidden');
  el.playerErrorMsg.textContent = message;
  el.playerError.classList.remove('hidden');
}

/* ================================================================== events */

function bindEvents() {
  el.search.addEventListener('input', () => {
    state.query = el.search.value || '';
    renderList();
  });

  el.chips.addEventListener('click', (e) => {
    const chip = e.target.closest('.chip');
    if (!chip) return;
    state.category = chip.getAttribute('data-cat');
    state.query = '';
    el.search.value = '';
    renderChips();
    renderList();
    const active = el.chips.querySelector('.chip.active');
    if (active) {
      try { active.scrollIntoView({ inline: 'center', block: 'nearest' }); } catch (_) {}
    }
    window.scrollTo({ top: 0 });
  });

  el.list.addEventListener('click', (e) => {
    const fav = e.target.closest('[data-fav]');
    if (fav) {
      e.preventDefault();
      toggleFav(fav.getAttribute('data-fav'));
      return;
    }
    const card = e.target.closest('.card');
    if (card) openChannel(card.getAttribute('data-slug'));
  });

  el.list.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const card = e.target.closest('.card');
    if (card) {
      e.preventDefault();
      openChannel(card.getAttribute('data-slug'));
    }
  });

  // Hide broken channel logos so the letter fallback shows.
  el.list.addEventListener('error', (e) => {
    if (e.target && e.target.tagName === 'IMG') e.target.remove();
  }, true);
  el.npThumb.addEventListener('error', (e) => {
    if (e.target && e.target.tagName === 'IMG') e.target.remove();
  }, true);

  el.reloadBtn.addEventListener('click', () => { loadFeed(); });
  el.loadRetryBtn.addEventListener('click', () => { loadFeed(); });

  el.backBtn.addEventListener('click', requestClosePlayer);

  el.retryBtn.addEventListener('click', () => {
    if (!currentChannel) return;
    const ch = currentChannel;
    const token = ++playToken;
    el.playerError.classList.add('hidden');
    el.spinner.classList.remove('hidden');
    startPlay(ch, token);
  });

  el.npFav.addEventListener('click', () => {
    if (currentChannel) toggleFav(currentChannel.slug);
  });

  el.fsBtn.addEventListener('click', () => {
    if (document.fullscreenElement) {
      try { document.exitFullscreen().catch(() => {}); } catch (_) {}
      return;
    }
    const fn = el.videoWrap.requestFullscreen || el.videoWrap.webkitRequestFullscreen;
    if (fn) {
      try {
        const p = fn.call(el.videoWrap);
        if (p && p.catch) p.catch(() => {});
      } catch (_) {}
    }
  });

  el.video.addEventListener('playing', () => {
    if (currentChannel) el.spinner.classList.add('hidden');
  });
  el.video.addEventListener('canplay', () => {
    if (currentChannel) el.spinner.classList.add('hidden');
  });
  el.video.addEventListener('waiting', () => {
    if (currentChannel) el.spinner.classList.remove('hidden');
  });
  el.video.addEventListener('error', () => {
    if (!currentChannel) return;
    if (hlsPlayer || shakaPlayer) return; // their own error handlers report
    if (!el.video.getAttribute('src')) return;
    showPlayerError('Playback failed. The channel may be offline or blocked in this browser.');
  });

  window.addEventListener('popstate', () => {
    if (!el.player.classList.contains('hidden')) doClosePlayer();
  });
}

/* ================================================================== start */

loadStored();
bindEvents();
loadFeed();
