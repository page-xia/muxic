'use strict';
const $ = (s) => document.querySelector(s);
const audio = $('#audio');
const AUDIO_PREFS_KEY = 'maudiofx';
function readAudioPrefs() {
  try {
    const value = JSON.parse(localStorage.getItem(AUDIO_PREFS_KEY) || '{}');
    const profile = value.profile && /^[0-9a-f]{16}$/.test(value.profile.id || '') && Array.isArray(value.profile.filters)
      ? value.profile : null;
    return { r128: value.r128 === true, profile };
  } catch (e) { return { r128: false, profile: null }; }
}
const audioPrefs = readAudioPrefs();
const audioFx = window.musicAudioFx ? window.musicAudioFx.createAudioGraph(audio) : null;
let r128RequestToken = 0;
let r128Timer = 0;
let profileSearchTimer = 0;
let profileSearchToken = 0;
function audioStreamUrl(sid, cacheBust = false) {
  const query = [];
  if ((audioFx && audioFx.hasContext())) query.push('audiofx=1');
  if (cacheBust) query.push('r=' + Date.now());
  return `/api/stream/${encodeURIComponent(sid)}${query.length ? '?' + query.join('&') : ''}`;
}
const state = {
  sources: [], picked: new Set(), queue: [], idx: -1,
  results: [], playlists: [], psongs: [], view: 'search', plid: null,
  likes: new Set(), likesId: null,
  batch: false, sel: new Set(), tab: 'home', plView: 'grid', likesSongs: [],
  stayOnSearch: false, lyrics: [], lyricIdx: -2, lyricSid: '', playerView: 'lyrics',
  origin: 0,   // 当前队列来自哪个歌单（0 = 搜索结果/临时列表），刷新恢复用
};

const normKey = (t, a) => ((t || '') + (a || '')).replace(/[^\w一-鿿]/g, '').toLowerCase();

const ICON = {
  play: 'M8 5v14l11-7z',
  pause: 'M6 5h4v14H6zm8 0h4v14h-4z',
  dl: 'M5 20h14v-2H5v2zM12 3v10.6l3.7-3.7 1.4 1.4L12 17.4l-5.1-5.1 1.4-1.4L12 13.6V3z',
  plus: 'M11 5h2v6h6v2h-6v6h-2v-6H5v-2h6z',
  trash: 'M6 19a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z',
  heart: 'M12 21s-7.2-4.4-9.5-8.1C.6 10.2 1.9 6.4 5.4 6.4c1.9 0 3.2 1.1 4 2.2.8-1.1 2.1-2.2 4-2.2 3.5 0 4.8 3.8 2.9 6.5C19.2 16.6 12 21 12 21z',
};

function toast(msg, ms = 2200) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._t);
  t._t = setTimeout(() => t.classList.remove('show'), ms);
}
const fmt = (s) => {
  s = Math.max(0, Math.floor(s || 0));
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
};
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function api(url, opts = {}) {
  const r = await fetch(url, { credentials: 'same-origin', ...opts });
  if (r.status === 401) { showLogin(); throw new Error('未登录'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const err = new Error(data.error || ('HTTP ' + r.status));
    err.status = r.status;
    throw err;
  }
  return data;
}

/* ---------------- 登录 ---------------- */
function showLogin() {
  setAuthMode('login');
  document.body.classList.add('locked');
  $('#login').classList.add('show');
  setTimeout(() => $('#phone').focus(), 60);
}

let authMode = 'login';
function setAuthMode(mode) {
  authMode = mode;
  const reg = mode === 'register';
  $('#password2').hidden = !reg;
  $('#password').setAttribute('autocomplete', reg ? 'new-password' : 'current-password');
  $('#loginbtn').textContent = reg ? '注册并登录' : '登录';
  $('#loginsub').textContent = reg ? '注册后就能收藏自己的歌单' : '登录后使用账号里的歌单';
  $('#switchnote').textContent = reg ? '已经有账号了？' : '还没有账号？';
  $('#switchmode').textContent = reg ? '去登录' : '注册一个';
  $('#loginerr').textContent = '';
}
$('#switchmode').onclick = () => {
  setAuthMode(authMode === 'login' ? 'register' : 'login');
  (authMode === 'register' ? $('#password2') : $('#phone')).focus();
};

$('#loginform').onsubmit = async (e) => {
  e.preventDefault();
  const btn = $('#loginbtn');
  const phone = $('#phone').value.trim();
  const password = $('#password').value;
  if (authMode === 'register') {
    if (!/^1[3-9]\d{9}$/.test(phone)) { $('#loginerr').textContent = '手机号格式不对'; return; }
    if (password.length < 6) { $('#loginerr').textContent = '密码至少 6 位'; return; }
    if (password !== $('#password2').value) { $('#loginerr').textContent = '两次输入的密码不一致'; return; }
  }
  btn.disabled = true;
  $('#loginerr').textContent = '';
  try {
    const r = await fetch(authMode === 'register' ? '/api/register' : '/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone, password }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || (authMode === 'register' ? '注册失败' : '登录失败'));
    $('#password').value = '';
    $('#password2').value = '';
    if (authMode === 'register') toast('注册成功，已登录');
    enterApp(await api('/api/me'));
  } catch (err) {
    $('#loginerr').textContent = err.message;
  } finally {
    btn.disabled = false;
  }
};

$('#logout').onclick = async () => {
  await fetch('/api/logout', { method: 'POST' });
  location.reload();
};

/* ---------------- 启动 ---------------- */
async function boot() {
  try {
    enterApp(await api('/api/me'));
  } catch (e) { /* 401 已在 api() 里弹登录 */ }
}

async function enterApp(me) {
  document.body.classList.remove('locked');
  $('#login').classList.remove('show');
  $('#user').hidden = false;
  $('#who').textContent = me.phone;
  state.playlists = me.playlists || [];
  renderPlbar();
  loadSources();
  await loadLikes();
  setTab('home');
  if (!state.restored) { state.restored = true; await restorePlayer(); }   // 只在首次进入时恢复，别把队列冲掉
}

async function loadLikes() {
  const pl = state.playlists.find((p) => p.name === '我的喜欢');
  if (!pl) { state.likesId = null; state.likes = new Set(); return; }
  state.likesId = pl.id;
  try {
    const d = await api('/api/playlists/' + pl.id);
    state.likesSongs = d.songs || [];
    state.likes = new Set(state.likesSongs.map((s) => normKey(s.name, s.singers)));
  } catch (e) {
    state.likes = new Set();
  }
}

function renderPlbar() {
  const wrap = $('#plwrap');
  const bar = $('#plbar');
  if (!state.playlists.length) { wrap.hidden = true; return; }
  wrap.hidden = !(state.tab === 'pl' && state.plView === 'detail');
  bar.innerHTML = state.playlists.map((p) =>
    `<button class="pl" data-pl="${p.id}" aria-pressed="${state.view === 'pl' && state.plid === p.id}">
       ${esc(p.name)} <b>${p.count}</b></button>`).join('');
}

async function toggleLike(item, btn) {
  const key = normKey(item.name, item.singers);
  const wasLiked = state.likes.has(key);
  if (wasLiked) state.likes.delete(key); else state.likes.add(key);
  btn.classList.toggle('on', !wasLiked);
  btn.querySelector('path').setAttribute('fill', !wasLiked ? 'currentColor' : 'none');
  btn.title = !wasLiked ? '取消喜欢' : '加入我的喜欢';
  try {
    const d = await api('/api/likes/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...item, name: item.name, singers: item.singers, sid: item.id }),
    });
    if (d.liked) state.likes.add(key); else state.likes.delete(key);
    btn.classList.toggle('on', d.liked);
    btn.querySelector('path').setAttribute('fill', d.liked ? 'currentColor' : 'none');
    toast(d.liked ? '已加入我的喜欢' : '已取消喜欢', 1200);
    if (state.view === 'pl' && state.plid === state.likesId) openPlaylist(state.likesId);
    const me = await api('/api/me');
    state.playlists = me.playlists || [];
    renderPlbar();
  } catch (err) {
    if (wasLiked) state.likes.add(key); else state.likes.delete(key);
    btn.classList.toggle('on', wasLiked);
    toast(err.message);
  }
}

async function openPlaylist(pid) {
  state.tab = 'pl';
  state.plView = 'detail';
  document.body.dataset.tab = 'pl';
  document.querySelectorAll('.tabbar button').forEach((b) => b.classList.toggle('on', b.dataset.tab === 'pl'));
  $('#view-home').classList.add('hidden');
  $('#view-playlists').classList.add('hidden');
  $('#view-me').classList.add('hidden');
  $('#empty').classList.add('hidden');
  $('#loading').classList.add('hidden');
  $('#plback').hidden = false;
  $('#plwrap').hidden = false;
  const d = await api('/api/playlists/' + pid);
  state.view = 'pl';
  state.plid = pid;
  state.psongs = d.songs || [];
  state.pshown = 200;
  renderPlbar();
  $('#empty').classList.add('hidden');
  $('#loading').classList.add('hidden');
  renderPlaylist(d.name);
}

/* ---------------- 搜索源 ---------------- */
async function loadSources() {
  try {
    const h = await api('/api/health');
    state.sources = h.sources || [];
  } catch (e) {
    state.sources = ['kuwo', 'qq', 'migu'];
  }
  state.sources.forEach((s) => state.picked.add(s));
  renderSources();
  const hints = ['周杰伦', '陈奕迅', 'Bandari', '周深', '纯音乐', '邓紫棋'];
  $('#hints').innerHTML = hints.map((h) => `<button data-k="${h}">${h}</button>`).join('');
  $('#hints').onclick = (e) => {
    const b = e.target.closest('button');
    if (b) { $('#q').value = b.dataset.k; doSearch(); }
  };
}

const SEARCH_HISTORY_KEY = 'msearch-history';

function searchHistory() {
  try { return JSON.parse(localStorage.getItem(SEARCH_HISTORY_KEY) || '[]').filter((x) => typeof x === 'string'); }
  catch (e) { return []; }
}

function rememberSearch(term) {
  const q = (term || '').trim();
  if (!q) return;
  const next = [q, ...searchHistory().filter((x) => x !== q)].slice(0, 8);
  try { localStorage.setItem(SEARCH_HISTORY_KEY, JSON.stringify(next)); } catch (e) { /* ignore */ }
  renderSearchExtras();
}

function renderSearchExtras() {
  const history = searchHistory();
  const section = $('#search-history-section');
  if (section) section.hidden = history.length === 0;
  if ($('#search-history')) {
    $('#search-history').innerHTML = history.map((h) => `<button data-history="${esc(h)}">${esc(h)}</button>`).join('');
  }
  if ($('#search-picks')) {
    $('#search-picks').innerHTML = (state.likesSongs || []).slice(0, 6).map((song, i) => `
      <button class="search-pick" data-pick="${i}">
        ${song.cover ? `<img src="${esc(song.cover)}" alt="" loading="lazy">` : ''}
        <span><span>${esc(song.name)}</span><em>${esc(song.singers || '未知歌手')}</em></span>
      </button>`).join('');
  }
}

function openSearchLayer() {
  $('#searchlayer').classList.add('open');
  $('#searchlayer').setAttribute('aria-hidden', 'false');
  document.body.classList.add('search-open');
  renderSearchExtras();
  setTimeout(() => $('#q').focus(), 60);
}

function closeSearchLayer() {
  $('#searchlayer').classList.remove('open');
  $('#searchlayer').setAttribute('aria-hidden', 'true');
  document.body.classList.remove('search-open');
}

function applySrcVisible() {
  const on = localStorage.getItem('msrc') === '1';
  $('#sources').style.display = on ? 'flex' : 'none';
  $('#srcbtn').classList.toggle('on', on);
}
$('#srcbtn').onclick = () => {
  const on = localStorage.getItem('msrc') === '1';
  localStorage.setItem('msrc', on ? '0' : '1');
  applySrcVisible();
};

function renderSources() {
  const label = { netease: '网易云', kuwo: '酷我', qq: 'QQ音乐', migu: '咪咕', kugou: '酷狗', qianqian: '千千', bodian: '波点', fivesing: '5sing' };
  $('#sources').innerHTML = state.sources.map((s) =>
    `<button class="chip" data-s="${s}" aria-pressed="${state.picked.has(s)}">${label[s] || s}</button>`).join('');
  $('#sources').onclick = (e) => {
    const b = e.target.closest('.chip');
    if (!b) return;
    const s = b.dataset.s;
    if (state.picked.has(s)) { if (state.picked.size === 1) return toast('至少保留一个源'); state.picked.delete(s); }
    else state.picked.add(s);
    b.setAttribute('aria-pressed', state.picked.has(s));
  };
}

function audioFxStatus(text) {
  $('#audiofxStatus').textContent = text || '';
}

function saveAudioPrefs() {
  try { localStorage.setItem(AUDIO_PREFS_KEY, JSON.stringify(audioPrefs)); } catch (e) { /* local-only preference */ }
}

function renderAudioFxPrefs() {
  $('#r128Enabled').checked = audioPrefs.r128;
  const selected = $('#autoeqSelected');
  selected.hidden = !audioPrefs.profile;
  selected.textContent = audioPrefs.profile
    ? `${audioPrefs.profile.name} · ${audioPrefs.profile.source}` : '';
  $('#autoeqClear').disabled = !audioPrefs.profile;
}

function openAudioFxModal() {
  renderAudioFxPrefs();
  $('#audiofxModal').classList.add('show');
  $('#audiofxModal').setAttribute('aria-hidden', 'false');
  setTimeout(() => $('#autoeqSearch').focus(), 60);
}

function closeAudioFxModal() {
  $('#audiofxModal').classList.remove('show');
  $('#audiofxModal').setAttribute('aria-hidden', 'true');
}

$('#audiofxOpen').onclick = openAudioFxModal;
$('#audiofxClose').onclick = closeAudioFxModal;
$('#audiofxModal').onclick = (e) => { if (e.target.id === 'audiofxModal') closeAudioFxModal(); };

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && $('#audiofxModal').classList.contains('show')) closeAudioFxModal();
});

function renderAutoEqResults(items) {
  const box = $('#autoeqResults');
  if (!items.length) {
    box.innerHTML = $('#autoeqSearch').value.trim().length >= 2
      ? '<div class="audiofx-status">没有匹配的耳机型号</div>' : '';
    return;
  }
  box.innerHTML = items.map((item) =>
    `<button class="audiofx-result" type="button" role="option" data-profile-id="${item.id}" aria-selected="${(audioPrefs.profile || {}).id === item.id}"><span>${esc(item.name)}</span><small>${esc(item.source)}</small></button>`
  ).join('');
}

async function searchAutoEqProfiles() {
  clearTimeout(profileSearchTimer);
  const query = $('#autoeqSearch').value.trim();
  const token = ++profileSearchToken;
  if (query.length < 2) { renderAutoEqResults([]); return; }
  profileSearchTimer = setTimeout(async () => {
    try {
      const result = await api(`/api/audio-profiles?q=${encodeURIComponent(query)}&limit=30`);
      if (token === profileSearchToken) renderAutoEqResults(result.items || []);
    } catch (e) {
      if (token === profileSearchToken) audioFxStatus(e.message);
    }
  }, 180);
}
$('#autoeqSearch').addEventListener('input', searchAutoEqProfiles);
$('#autoeqResults').onclick = async (e) => {
  const button = e.target.closest('[data-profile-id]');
  if (!button) return;
  const id = button.dataset.profileId;
  audioFxStatus('正在加载耳机校正…');
  try {
    const profile = await api(`/api/audio-profile/${encodeURIComponent(id)}`);
    if (profile.id !== id) throw new Error('AutoEq 配置不匹配');
    await selectAutoEqProfile(profile);
    if (audioPrefs.r128 && (state.queue[state.idx] || {}).sid) startR128Analysis(state.queue[state.idx]);
  } catch (err) { audioFxStatus(err.message); }
};

function audioProcessingEnabled() {
  return !!audioPrefs.profile || audioPrefs.r128;
}

function switchCurrentToAudioFx() {
  const t = state.queue[state.idx];
  if (!t || !t.sid || !audioFx) {
    audioFxStatus('当前设备不支持 Web Audio');
    return false;
  }
  const wasPlaying = !!audio.src && !audio.paused;
  const position = Number(audio.currentTime) || restorePos || 0;
  pendingResume = position;
  audio.pause();
  if (!audioFx.ensure()) {
    pendingResume = 0;
    if (wasPlaying) audio.play().catch(() => {});
    audioFxStatus('当前设备不支持 Web Audio');
    return false;
  }
  audioFx.applyProfile(audioPrefs.profile);
  if (!audioPrefs.r128) audioFx.applyNormalization(null);
  startTrack(state.idx, wasPlaying);
  return true;
}

async function selectAutoEqProfile(profile) {
  audioPrefs.profile = profile;
  saveAudioPrefs();
  renderAudioFxPrefs();
  if ((audioFx && audioFx.hasContext())) {
    if (!audioFx.applyProfile(profile)) return audioFxStatus('此耳机配置无法应用');
    audioFxStatus(`已应用 ${profile.name}`);
  } else if (state.idx >= 0 && audio.src) {
    if (!switchCurrentToAudioFx()) return;
    audioFxStatus(`已应用 ${profile.name}`);
  } else {
    audioFxStatus(`已选择 ${profile.name}`);
  }
}

$('#autoeqClear').onclick = () => {
  audioPrefs.profile = null;
  saveAudioPrefs();
  renderAudioFxPrefs();
  if ((audioFx && audioFx.hasContext())) audioFx.applyProfile(null);
  audioFxStatus('耳机校正已关闭');
};

function requestNextAudioMetrics(sid) {
  if (!audioPrefs.r128 || !sid) return;
  api(`/api/audio-metrics/${encodeURIComponent(sid)}`, { method: 'POST' }).catch(() => {});
}

function startR128Analysis(track) {
  clearTimeout(r128Timer);
  const token = ++r128RequestToken;
  if (!audioPrefs.r128 || !(track && track.sid) || !(audioFx && audioFx.hasContext())) {
    (audioFx && audioFx.applyNormalization(null));
    return;
  }
  audioFx.applyNormalization(null);
  const poll = async () => {
    if (token !== r128RequestToken || state.queue[state.idx] !== track || !audioPrefs.r128) return;
    try {
      const result = await api(`/api/audio-metrics/${encodeURIComponent(track.sid)}`, { method: 'POST' });
      if (token !== r128RequestToken || state.queue[state.idx] !== track) return;
      if (result.status === 'ready') {
        const gain = audioFx.applyNormalization(result);
        audioFxStatus(`R128 已应用 · ${gain.toFixed(1)} dB`);
      } else if (result.status === 'pending' || result.status === 'busy') {
        audioFxStatus(result.status === 'busy' ? 'R128 分析队列繁忙' : 'R128 正在分析此曲');
        r128Timer = setTimeout(poll, result.status === 'busy' ? 10000 : 5000);
      } else {
        audioFxStatus('此曲暂时无法进行 R128 分析');
      }
    } catch (e) {
      if (token === r128RequestToken) audioFxStatus(e.message);
    }
  };
  poll();
}

$('#r128Enabled').onchange = () => {
  audioPrefs.r128 = $('#r128Enabled').checked;
  saveAudioPrefs();
  if (!audioPrefs.r128) {
    clearTimeout(r128Timer);
    r128RequestToken++;
    (audioFx && audioFx.applyNormalization(null));
    audioFxStatus('R128 音量平衡已关闭');
    return;
  }
  if (state.idx >= 0 && audio.src) {
    if (!(audioFx && audioFx.hasContext()) && !switchCurrentToAudioFx()) return;
    startR128Analysis(state.queue[state.idx]);
  } else {
    audioFxStatus('播放时会自动测量并均衡音量');
  }
  requestNextAudioMetrics((state.queue[state.idx + 1] || {}).sid);
};

/* ---------------- 搜索 ---------------- */
async function doSearch() {
  const q = $('#q').value.trim();
  if (!q) return toast('先输入关键词');
  rememberSearch(q);
  state.view = 'search';
  $('#empty').classList.add('hidden');
  $('#empty').hidden = true;
  $('#results').classList.add('hidden');
  $('#results').hidden = true;
  $('#loading').classList.remove('hidden');
  $('#loading').hidden = false;
  const t0 = Date.now();
  try {
    const d = await api(`/api/search?q=${encodeURIComponent(q)}&sources=${[...state.picked].join(',')}`);
    state.results = d.items || [];
    renderResults();
    const fail = Object.keys(d.errors || {});
    toast(`找到 ${state.results.length} 首 · ${((Date.now() - t0) / 1000).toFixed(1)}s` + (fail.length ? ` · ${fail.join('/')} 超时` : ''));
  } catch (e) {
    toast(e.message);
    $('#empty').hidden = false;
    $('#empty').classList.remove('hidden');
  } finally {
    $('#loading').hidden = true;
    $('#loading').classList.add('hidden');
  }
}

function hueOf(str) {
  let h = 0;
  for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) % 360;
  return h;
}

function trackRow(r, i, kind) {
  const h = hueOf((r.name || '') + (r.singers || ''));
  const img = r.cover
    ? `<img loading="lazy" src="${esc(r.cover)}" alt="" onerror="this.style.display='none'">`
    : '';
  const tags = kind === 's'
    ? `<span class="tag q">${esc(r.quality || '')}</span><span class="tag src">${esc(r.source_label || '')}</span>`
    : (r.duration ? `<span class="tag">${fmt(r.duration)}</span>` : '');
  const liked = kind === 's' && state.likes.has(normKey(r.name, r.singers));
  const acts = kind === 's'
    ? `<button class="p" data-act="play" title="播放"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 9 6-9 6z"/></svg></button>
       <button class="like ${liked ? 'on' : ''}" data-act="like" title="${liked ? '取消喜欢' : '加入我的喜欢'}"><svg viewBox="0 0 24 24" width="18" height="18" fill="${liked ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20.8 8.8c0 5.1-8.8 10.2-8.8 10.2S3.2 13.9 3.2 8.8A4.3 4.3 0 0 1 12 7.4a4.3 4.3 0 0 1 8.8 1.4z"/></svg></button>
       <button data-act="add" title="加入其他歌单"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6h10M4 11h10M4 16h6M18 13v8M14 17h8"/></svg></button>
       <a class="ghost" data-act="dl" href="/api/download/${r.id}" title="下载"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0 4-4m-4 4-4-4M5 17v2a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-2"/></svg></a>`
    : `<button class="p" data-act="play" title="播放"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 9 6-9 6z"/></svg></button>
       <button data-act="del" title="从歌单移除"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M10 11v6m4-6v6M5 7l1 13h12l1-13M9 7V4h6v3"/></svg></button>`;
  const rowKey = kind === 's' ? 's' + r.id : r.id;
  const on = state.batch && state.sel.has(rowKey);
  return `<div class="row${on ? ' sel' : ''}" data-kind="${kind}" data-i="${i}" data-key="${rowKey}" data-id="${kind === 's' ? 's' : 'r'}${r.id}">
    <div class="idx">${state.batch ? `<span class="chk${on ? ' on' : ''}"></span>` : i + 1}</div>
    <div class="cov" style="background:linear-gradient(135deg,hsl(${h} 42% 25%),hsl(${(h + 48) % 360} 46% 14%))">
      <span class="ph"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/></svg></span>${img}
      <span class="eq"><i></i><i></i><i></i></span>
    </div>
    <div class="t"><b>${esc(r.name)}</b><span>${esc(r.singers || '未知歌手')}</span></div>
    <div class="alb">${esc(r.album || '')}</div>
    <div class="tags">${tags}</div>
    <div class="acts">${acts}</div>
  </div>`;
}

function trackHead(kind) {
  return `<div class="track-head">
    <span></span><span></span><span>歌曲</span><span>专辑</span>
    <span class="right">${kind === 's' ? '音质' : '时长'}</span><span></span>
  </div>`;
}

function showResbar(title, count, opts = {}) {
  $('#resbar').hidden = false;
  $('#restitle').textContent = `${title} · ${count} 首`;
  $('#playall').hidden = !opts.playAll || !count;
  $('#batbtn').hidden = !count;
  $('#playall').onclick = opts.playAll ? () => playListItems(state.psongs, 0, 'p', state.plid) : null;
}

function renderResults() {
  const box = $('#results');
  if (!state.results.length) {
    $('#empty').hidden = true;
    $('#empty').classList.add('hidden');
    $('#resbar').hidden = true;
    box.innerHTML = '<div class="empty" style="padding:10vh 0"><div class="empty-art"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.2"/><path d="m15.5 15.5 4 4"/></svg></div><p>没有结果，换个关键词试试</p></div>';
    box.hidden = false; box.classList.remove('hidden');
    return;
  }
  if (state.stayOnSearch) {
    closeSearchLayer();
    $('#view-home').classList.add('hidden');
    $('#view-playlists').classList.add('hidden');
    $('#view-me').classList.add('hidden');
    $('#empty').classList.add('hidden');
    $('#plback').hidden = true;
    $('#plwrap').hidden = true;
  } else {
    state.tab = 'search';
    document.body.dataset.tab = 'search';
    document.querySelectorAll('.tabbar button').forEach((b) => b.classList.toggle('on', b.dataset.tab === 'search'));
    $('#view-home').classList.add('hidden');
    $('#view-playlists').classList.add('hidden');
    $('#view-me').classList.add('hidden');
    $('#empty').classList.add('hidden');
    $('#plback').hidden = true;
  }
  showResbar('搜索结果', state.results.length);
  box.innerHTML = trackHead('s') + state.results.map((r, i) => trackRow(r, i, 's')).join('');
  box.hidden = false; box.classList.remove('hidden');
}

function renderPlaylist(title) {
  const box = $('#results');
  $('#plback').hidden = false;
  const cur = state.playlists.find((p) => p.id === state.plid);
  $('#plrename').hidden = !cur || cur.name === '我的喜欢';
  showResbar(title, state.psongs.length, { playAll: true });
  if (!state.psongs.length) {
    const tip = state.plid === state.likesId
      ? '还没有喜欢的歌 · 搜索后点行尾的 ❤ 收藏'
      : '这个歌单还是空的';
    box.innerHTML = `<div class="empty" style="padding:8vh 0"><div class="empty-art"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.8 8.8c0 5.1-8.8 10.2-8.8 10.2S3.2 13.9 3.2 8.8A4.3 4.3 0 0 1 12 7.4a4.3 4.3 0 0 1 8.8 1.4z"/></svg></div><p>${tip}</p></div>`;
    box.hidden = false; box.classList.remove('hidden');
    return;
  }
  const shown = state.psongs.slice(0, state.pshown || 200);
  const more = state.psongs.length > shown.length
    ? `<button class="more" id="more">显示更多（还有 ${state.psongs.length - shown.length} 首）</button>` : '';
  box.innerHTML = trackHead('p') + shown.map((r, i) => trackRow(r, i, 'p')).join('') + more;
  box.hidden = false; box.classList.remove('hidden');
  const mb = $('#more');
  if (mb) mb.onclick = () => { state.pshown = (state.pshown || 200) + 400; renderPlaylist(title); };
}

/* ---------------- 行内交互 ---------------- */
$('#results').addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-act]');
  const row = e.target.closest('.row');
  if (!row) return;
  const kind = row.dataset.kind;
  const idx = +row.dataset.i;
  const item = kind === 's' ? state.results[idx] : state.psongs[idx];
  if (!item) return;
  if (state.batch) { toggleSel(row.dataset.key); return; }
  const act = btn ? btn.dataset.act : 'play';

  if (act === 'dl') return;
  if (act === 'like') { toggleLike(item, btn); return; }
  if (act === 'add') { openAddMenu(btn, item); return; }
  if (act === 'del' && kind === 'p') {
    await api(`/api/playlists/${state.plid}/songs/${item.id}`, { method: 'DELETE' });
    await openPlaylist(state.plid);
    toast('已移除');
    return;
  }
  if (kind === 's') { playListItems(state.results, idx, 's'); return; }
  playListItems(state.psongs, idx, 'p', state.plid);
});

function openAddMenu(anchor, items) {
  const list = Array.isArray(items) ? items : [items];
  const m = $('#menu');
  const r = anchor.getBoundingClientRect();
  m.innerHTML = '<div class="hint">加入歌单</div>' + state.playlists.map((p) =>
    `<button data-add="${p.id}">${esc(p.name)}</button>`).join('');
  m.hidden = false;
  m.style.left = Math.min(r.left, window.innerWidth - 190) + 'px';
  m.style.top = (r.bottom + 6) + 'px';
  m.onclick = async (ev) => {
    const b = ev.target.closest('[data-add]');
    if (!b) return;
    m.hidden = true;
    try {
      const d = await api(`/api/playlists/${b.dataset.add}/add`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          items: list.map((x) => ({
            sid: x.id || x.sid, name: x.name, singers: x.singers, album: x.album,
            cover: x.cover, duration: x.duration, ext: x.ext,
          })),
        }),
      });
      toast(d.added ? `已加入 ${d.added} 首` : '歌单里已经有这些歌');
      enterApp(await api('/api/me'));
    } catch (err) { toast(err.message); }
  };
  setTimeout(() => document.addEventListener('click', () => { m.hidden = true; }, { once: true }), 0);
}

/* ---------------- 播放队列 ---------------- */
let stallTimer = null;
let pendingResume = 0;   // 断流重试后要恢复的播放位置（秒）
let restorePos = 0;      // 刷新页面恢复的进度，第一次点播放时用
let quietPlayUntil = 0;  // 这段窗口内的自动播放失败不弹 toast（刷新后自动续播被浏览器拦是正常的）

/* ---------------- 播放状态持久化（刷新后接着听） ---------------- */
// 只存「哪个歌单 + 哪首歌 + 进度」，队列刷新时按歌单重建，不存整条队列
const PLAYER_KEY = 'mplayer';
let playerSavedAt = 0;

function savePlayer(force, posOverride, durOverride) {
  const now = Date.now();
  if (!force && now - playerSavedAt < 5000) return;   // timeupdate 很密，5 秒存一次就够
  playerSavedAt = now;
  const t = state.queue[state.idx];
  if (!t) return;
  try {
    const pos = Number.isFinite(posOverride) ? posOverride : Math.max(0, audio.currentTime || 0);
    const dur = Number.isFinite(durOverride) && durOverride > 0
      ? durOverride : (Number(audio.duration) || Number(t.duration) || 0);
    localStorage.setItem(PLAYER_KEY, JSON.stringify({
      v: 2,
      plid: Number(state.origin) || 0,          // 队列来自哪个歌单；0 = 搜索结果/临时列表
      row: Number(t.row) || 0,                  // 歌单里的行 id，用来定位
      sid: t.sid || '', name: t.name || '', singers: t.singers || '',
      album: t.album || '', cover: t.cover || '', duration: Number(t.duration) || 0,
      pos: Math.max(0, pos), dur, playing: !audio.paused, at: now,
    }));
  } catch (e) { /* 存不下就算了 */ }
}

function paintMiniPlayer(t, pos, dur) {
  if (!t) return;
  $('#nptitle').textContent = t.name;
  $('#npsub').textContent = `${t.singers || ''}${t.source_label ? ' · ' + t.source_label : ''}`;
  if (t.cover) $('#npcover').src = t.cover;
  document.title = `${t.name} - ${t.singers || ''}`;
  const pct = dur > 0 ? Math.min(100, (pos / dur) * 100) : 0;
  $('#fill').style.width = pct + '%';
  $('#npfill').style.width = pct + '%';
  $('#dot').style.left = pct + '%';
  $('#npdot').style.left = pct + '%';
  $('#cur').textContent = fmt(pos);
  $('#dur').textContent = fmt(dur);
  $('#npcur').textContent = fmt(pos);
  $('#npdur').textContent = fmt(dur);
  setPlayRing(pct);
  syncNp(t);
  updateNpFav();
  if (t.sid) $('#dltrack').href = `/api/download/${t.sid}`;
}

async function restorePlayer() {
  let d = null;
  try { d = JSON.parse(localStorage.getItem(PLAYER_KEY) || 'null'); } catch (e) { d = null; }
  try { localStorage.removeItem('mq'); } catch (e) { /* 老格式清掉 */ }
  if (!d) return;

  let idx = -1;
  if (d.plid) {
    try {
      const pl = await api('/api/playlists/' + d.plid);
      const songs = pl.songs || [];
      idx = d.row ? songs.findIndex((s) => s.id === d.row) : -1;
      if (idx < 0 && d.name) {   // 行 id 变了（歌单重排/导入）就按歌名+歌手找
        idx = songs.findIndex((s) => s.name === d.name && (s.singers || '') === (d.singers || ''));
      }
      if (idx >= 0) {
        state.queue = songs.map((x) => toQueueItem(x, 'p'));
        state.idx = idx;
        state.origin = d.plid;
      }
    } catch (e) { idx = -1; }   // 歌单删了/网络断了，退化成单曲恢复
  }
  if (idx < 0) {
    const t0 = d.sid ? d : (Array.isArray(d.queue) && d.queue[d.idx] ? d.queue[d.idx] : null);
    if (!t0 || !t0.sid) return;
    state.queue = [toQueueItem({
      id: t0.sid, sid: t0.sid, name: t0.name, singers: t0.singers,
      album: t0.album || '', cover: t0.cover || '', duration: t0.duration || 0,
    }, 's')];
    state.idx = 0;
    state.origin = 0;
  }
  renderQueue();
  const t = state.queue[state.idx];
  const dur = Number(d.dur) || Number(t.duration) || 0;
  restorePos = window.musicResumePosition(dur, Number(d.pos) || 0);
  paintMiniPlayer(t, restorePos, dur);
  // 上次是在播的、而且是最近（6 小时内）才尝试自动接着放；被浏览器拦下就安静停在暂停态
  if (d.playing && Date.now() - (Number(d.at) || 0) < 6 * 3600 * 1000) {
    quietPlayUntil = Date.now() + 2000;
    playAt(state.idx, restorePos);
  }
}
function armStall(ms = 20000) {
  clearTimeout(stallTimer);
  stallTimer = setTimeout(() => {
    if (audio.readyState >= 2 || audio.paused) return;
    const t = state.queue[state.idx];
    if (!t) return;
    if (!t._retried) {
      t._retried = true;
      audio.src = audioStreamUrl(t.sid, true);
      audio.play().catch(() => {});
      armStall();
    } else {
      toast('这个源太慢，自动下一首', 1600);
      const n = nextIndex();
      if (n >= 0) playAt(n);
    }
  }, ms);
}

function toQueueItem(x, kind) {
  return {
    key: kind === 'p' ? 'r' + x.id : 's' + x.id,
    sid: kind === 'p' ? (x.sid || '') : x.id,
    row: kind === 'p' ? x.id : 0,
    name: x.name, singers: x.singers || '', album: x.album || '', cover: x.cover || '',
    source_label: x.source_label || '', duration: x.duration || 0, lyric: x.lyric || '',
  };
}

// 从某个列表点播放：整个列表变成队列，当前位置指向点的那首
function playListItems(items, index, kind, origin = 0) {
  state.queue = items.map((x) => toQueueItem(x, kind));
  state.origin = Number(origin) || 0;   // 记下歌单来源，刷新后才能重建队列
  state.idx = -1;
  renderQueue();
  playAt(index);
}

function playAt(i, resumeAt = 0) {
  if (i < 0 || i >= state.queue.length) return;
  clearTimeout(nextPrepareTimer);
  nextPrepareTimer = 0;
  nextPreparedPair = '';
  pendingResume = resumeAt > 0 ? resumeAt : 0;
  restorePos = 0;
  state.idx = i;
  const t = state.queue[i];
  if (t) t._short = 0;
  clearTimeout(stallTimer);
  if (!t.sid) return resolveThenPlay(i);
  startTrack(i);
}

let resolveSeq = 0;
async function resolveThenPlay(i) {
  const t = state.queue[i];
  const seq = ++resolveSeq;
  $('#nptitle').textContent = t.name;
  $('#npsub').textContent = '正在匹配音源…';
  if (t.cover) $('#npcover').src = t.cover;
  toast('正在匹配音源…', 1500);
  try {
    const got = await api('/api/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ row: t.row || 0, name: t.name, singers: t.singers,
                             duration: Number(t.duration) || 0 }),
    });
    if (seq !== resolveSeq) return;         // 用户已经切走了
    t.sid = got.id;
    t.srcKey = got.source || '';
    t.source_label = got.source_label || '';
    t.name = got.name || t.name;
    t.lyric = got.lyric || t.lyric || '';
    if (got.singers) t.singers = got.singers;
    renderQueue();
    startTrack(i);
  } catch (err) {
    if (seq === resolveSeq) {
      toast(err.message);
      setTimeout(() => { if (state.idx === i && state.idx < state.queue.length - 1) playAt(state.idx + 1); }, 1200);
    }
  }
}

const NEXT_PREPARE_SECONDS = 30;
let nextPrepareTimer = 0;
let nextPreparePair = '';
let nextPreparedPair = '';

function queuePair(i) {
  const current = state.queue[i];
  const next = state.queue[i + 1];
  return current && next ? `${current.key || current.sid || i}:${next.key || next.sid || i + 1}` : '';
}

async function prepareNext(i, pair = queuePair(i)) {
  const n = state.queue[i + 1];
  if (!n || !pair || pair !== queuePair(i) || nextPreparedPair === pair || nextPreparePair === pair) return;
  if (n._resolving) return;
  if (n._lastPrepAttemptAt && Date.now() - n._lastPrepAttemptAt < 5000) return;
  n._lastPrepAttemptAt = Date.now();
  n._resolving = true;
  nextPreparePair = pair;
  try {
    if (n.sid) {
      try {
        await api(`/api/warm/${encodeURIComponent(n.sid)}`, { method: 'POST' });
        requestNextAudioMetrics(n.sid);
        nextPreparedPair = pair;
        return;
      } catch (e) {
        if (e.status !== 410) throw e;
        n.sid = '';
      }
    }
    const got = await api('/api/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ row: n.row || 0, name: n.name, singers: n.singers,
                             duration: Number(n.duration) || 0 }),
    });
    if (pair !== queuePair(i)) return;
    n.sid = got.id;
    n.srcKey = got.source || '';
    n.source_label = got.source_label || '';
    n.name = got.name || n.name;
    n.singers = got.singers || n.singers;
    n.duration = Number(got.duration) || n.duration;
    n.lyric = got.lyric || n.lyric || '';
    renderQueue();
    await api(`/api/warm/${encodeURIComponent(n.sid)}`, { method: 'POST' });
    requestNextAudioMetrics(n.sid);
    nextPreparedPair = pair;
  } catch (e) {
    // Keep playback uninterrupted; time updates retry with a five-second cooldown.
  } finally {
    n._resolving = false;
    if (nextPreparePair === pair) nextPreparePair = '';
  }
}

function scheduleNextPreparation(i, useMediaTime = false) {
  clearTimeout(nextPrepareTimer);
  nextPrepareTimer = 0;
  const current = state.queue[i];
  const pair = queuePair(i);
  if (!current || !pair || pair === nextPreparedPair) return;
  const duration = useMediaTime && Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : Number(current.duration);
  const position = useMediaTime ? (audio.currentTime || 0) : 0;
  const delay = window.musicNextPrepareDelayMs(duration, position, NEXT_PREPARE_SECONDS);
  if (delay === null) return;
  if (delay === 0) {
    prepareNext(i, pair);
    return;
  }
  nextPrepareTimer = setTimeout(() => {
    nextPrepareTimer = 0;
    if (state.idx === i && queuePair(i) === pair) prepareNext(i, pair);
  }, delay);
}

function maybePrepareNext(i) {
  const duration = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : Number((state.queue[i] || {}).duration);
  if (!duration) return;
  if (duration - (audio.currentTime || 0) <= NEXT_PREPARE_SECONDS) prepareNext(i);
}

function startTrack(i, shouldPlay = true) {
  const t = state.queue[i];
  state.idx = i;
  clearTimeout(r128Timer);
  r128RequestToken++;
  const wantsAudioGraph = audioProcessingEnabled() || !!(audioFx && audioFx.hasContext());
  let usingAudioGraph = false;
  if (wantsAudioGraph && audioFx) {
    usingAudioGraph = audioFx.ensure();
    if (usingAudioGraph) {
      audioFx.applyProfile(audioPrefs.profile);
      if (!audioPrefs.r128) audioFx.applyNormalization(null);
      audio.crossOrigin = 'anonymous';
    } else {
      audio.crossOrigin = '';
      audioFxStatus('当前设备不支持 Web Audio；保持原音播放');
    }
  } else {
    audio.crossOrigin = '';
  }
  audio.src = audioStreamUrl(t.sid);
  if (shouldPlay) audio.play().catch((e) => { if (Date.now() >= quietPlayUntil) toast('播放失败：' + e.message); });
  else audio.load();
  if (shouldPlay) scheduleNextPreparation(i, false);
  clearTimeout(stallTimer);
  if (shouldPlay) armStall();
  $('#nptitle').textContent = t.name;
  $('#npsub').textContent = `${t.singers || ''}${t.source_label ? ' · ' + t.source_label : ''}`;
  if (t.cover) $('#npcover').src = t.cover;
  syncNp(t);
  loadLyrics(t);
  setPlayRing(0);
  $('#dltrack').href = `/api/download/${t.sid}`;
  document.title = `${t.name} - ${t.singers || ''}`;
  hostMeta(t);
  document.querySelectorAll('.row').forEach((r) => r.classList.toggle('playing', r.dataset.id === t.key));
  renderQueue();
  try { savePlayer(true, pendingResume > 0 ? pendingResume : 0, Number(t.duration) || 0); } catch (e) { /* ignore */ }
  if (audioPrefs.r128 && usingAudioGraph) startR128Analysis(t);
  else (audioFx && audioFx.applyNormalization(null));
  markRecent(t);
}

function renderQueue() {
  $('#qcount').textContent = state.queue.length;
  $('#qlist').innerHTML = state.queue.map((t, i) =>
    `<li data-i="${i}" class="${i === state.idx ? 'playing' : ''}">
       <span class="ix">${i + 1}</span>
       <span class="n">${esc(t.name)}<em>${esc(t.singers || '')}</em></span>
       ${t.sid ? '' : '<span class="pend">待匹配</span>'}
     </li>`).join('');
  const cur = $('#qlist').querySelector('.playing');
  if (cur) cur.scrollIntoView({ block: 'nearest' });
}

function nextIndex() {
  const n = state.queue.length;
  if (!n) return -1;
  if (state.loop === 'shuffle') {
    if (n === 1) return 0;
    let r = state.idx;
    while (r === state.idx) r = Math.floor(Math.random() * n);
    return r;
  }
  return state.idx + 1 >= n ? 0 : state.idx + 1;   // 列表循环：到底回到第一首
}

$('#qlist').addEventListener('click', (e) => {
  const li = e.target.closest('li');
  if (li) playAt(+li.dataset.i);
});
function setQueue(open) {
  $('#queue').classList.toggle('open', open);
  $('#qscrim').classList.toggle('show', open);
}
$('#qclose').onclick = () => setQueue(false);
$('#qscrim').onclick = () => setQueue(false);
$('#qtoggle').onclick = () => setQueue(!$('#queue').classList.contains('open'));

/* 循环模式 */
const LOOP_NEXT = { list: 'one', one: 'shuffle', shuffle: 'list' };
function applyLoop() {
  const b = $('#loop');
  const label = { list: '列表循环', one: '单曲循环', shuffle: '随机播放' }[state.loop];
  b.dataset.mode = state.loop;
  b.title = label;
  b.setAttribute('aria-label', label);
  const d = {
    list: 'm17 2 4 4-4 4M3 11V9a4 4 0 0 1 4-4h14m-14 17-4-4 4-4m14-1v2a4 4 0 0 1-4 4H3',
    one: 'm17 2 4 4-4 4M3 11V9a4 4 0 0 1 4-4h14m-14 17-4-4 4-4m14-1v2a4 4 0 0 1-4 4H3M11 10l2-2v6',
    shuffle: 'M16 3h5v5M4 20 21 3M16 16h5v5M4 4l5 5',
  }[state.loop];
  for (const p of [document.querySelector('#loop path'), $('#nplooppath')]) {
    p.setAttribute('d', d);
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '1.7');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
  }
  const nl = $('#nploop');
  if (nl) { nl.dataset.mode = state.loop; nl.title = label; }
  localStorage.setItem('mloop', state.loop);
}
$('#loop').onclick = () => {
  state.loop = LOOP_NEXT[state.loop] || 'list';
  applyLoop();
  toast({ list: '列表循环', one: '单曲循环', shuffle: '随机播放' }[state.loop], 1100);
};

/* ---------------- 首页 & 底部 Tab ---------------- */
function dailySeed() { const d = new Date(); return d.getFullYear() * 10000 + (d.getMonth() + 1) * 100 + d.getDate(); }

function seededShuffle(arr, seed) {
  let s = seed >>> 0;
  const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
  const a = arr.slice();
  for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
  return a;
}

const dailyList = () => seededShuffle(state.likesSongs || [], dailySeed()).slice(0, 30);

function getRecent() {
  try { return JSON.parse(localStorage.getItem('mrecent') || '[]'); } catch (e) { return []; }
}
function markRecent(t) {
  if (!t || !t.sid) return;
  const list = getRecent().filter((x) => x.id !== t.sid);
  list.unshift({ id: t.sid, name: t.name, singers: t.singers, cover: t.cover });
  try { localStorage.setItem('mrecent', JSON.stringify(list.slice(0, 30))); } catch (e) { /* ignore */ }
}

function renderHome() {
  const h = new Date().getHours();
  $('#greet').textContent = h < 6 ? '夜深了' : h < 11 ? '早上好' : h < 14 ? '中午好' : h < 18 ? '下午好' : '晚上好';
  const likes = state.playlists.find((p) => p.id === state.likesId);
  const picks = dailyList();
  $('#homeCards').innerHTML = `
    <button class="hcard daily" data-card="daily"><span class="hcard-mark"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/></svg></span><span class="hcard-copy"><b>每日推荐</b><span class="hcard-meta">${picks.length} 首 · 为你挑选</span></span><span class="hcard-preview">${picks.slice(0,3).map((x) => x.cover ? `<img src="${esc(x.cover)}" alt="" loading="lazy">` : '<span class="preview-fallback"></span>').join('')}<span>${esc((picks[0] && picks[0].name) || '开始听歌')}</span></span></button>
    <button class="hcard likes" data-card="likes"><span class="hcard-mark"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.8 8.8c0 5.1-8.8 10.2-8.8 10.2S3.2 13.9 3.2 8.8A4.3 4.3 0 0 1 12 7.4a4.3 4.3 0 0 1 8.8 1.4z"/></svg></span><b>我的喜欢</b><span class="hcard-meta">${likes ? likes.count : 0} 首</span></button>
    <button class="hcard shuffle" data-card="shuffle"><span class="hcard-mark"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m17 3 4 4-4 4M3 7h2.5a6 6 0 0 1 4.2 1.7l4.6 4.6a6 6 0 0 0 4.2 1.7H21"/><path d="m17 13 4 4-4 4M3 17h2.5a6 6 0 0 0 4.2-1.7l1-1"/></svg></span><b>心动模式</b><span class="hcard-meta">随机播放</span></button>`;

  const pls = state.playlists || [];
  $('#homePlaylists').innerHTML = pls.slice(0, 6).map((p) => `
    <button class="pcard" data-pl="${p.id}">
      <div class="cov">${p.cover ? `<img src="${esc(p.cover)}" alt="" loading="lazy">` : ''}<b>${p.count}</b></div>
      <p>${esc(p.name)}</p>
    </button>`).join('') || '<div class="empty" style="padding:20px 0;color:var(--sub);font-size:12.5px">还没有歌单</div>';

  const rec = getRecent();
  $('#homeRecent').innerHTML = rec.length ? rec.map((x) => `
    <button class="rrow" data-sid="${esc(x.id)}">
      <span class="c">${x.cover ? `<img src="${esc(x.cover)}" alt="" loading="lazy">` : ''}</span>
      <span><b>${esc(x.name)}</b><span>${esc(x.singers || '')}</span></span>
      <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>
    </button>`).join('')
    : '<div style="padding:14px 4px;color:var(--sub);font-size:12.5px">还没听过歌</div>';
}

$('#homeCards').onclick = (e) => {
  const b = e.target.closest('[data-card]');
  if (!b) return;
  const kind = b.dataset.card;
  if (kind === 'daily') {
    const list = dailyList();
    if (!list.length) return toast('先去喜欢几首歌吧');
    playListItems(list, 0, 'p', state.likesId);
    toast('每日推荐已开播');
  } else if (kind === 'likes') {
    if (state.likesId) openPlaylist(state.likesId);
  } else {
    const pool = state.likesSongs.length ? state.likesSongs : state.psongs;
    if (!pool.length) return toast('还没有可播的歌');
    const list = seededShuffle(pool, Date.now() >>> 0);
    playListItems(list, 0, 'p', state.likesId);
    toast('心动模式：随机播放');
  }
};
$('#plgridAll').onclick = (e) => {
  const b = e.target.closest('[data-pl]');
  if (b) openPlaylist(+b.dataset.pl);
};
$('#homePlaylists').onclick = (e) => {
  const b = e.target.closest('[data-pl]');
  if (b) openPlaylist(+b.dataset.pl);
};
$('#homeRecent').onclick = (e) => {
  const b = e.target.closest('[data-sid]');
  if (!b) return;
  const sid = b.dataset.sid;
  const x = getRecent().find((r) => r.id === sid);
  if (x) playListItems([{ id: x.id, sid: x.id, name: x.name, singers: x.singers, cover: x.cover }], 0, 's');
};
$('#homeAll').onclick = openPlBox;
$('#homeClearRecent').onclick = () => { localStorage.removeItem('mrecent'); renderHome(); toast('已清空'); };

function renderPlGrid() {
  const pls = state.playlists || [];
  $('#plcount').textContent = pls.length;
  $('#plgridAll').innerHTML = pls.map((p) => `
    <button class="pcard" data-pl="${p.id}">
      <div class="cov">${p.cover ? `<img src="${esc(p.cover)}" alt="" loading="lazy">` : ''}<b>${p.count}</b></div>
      <p>${esc(p.name)}</p>
    </button>`).join('') || '<div style="color:var(--sub);font-size:12.5px;padding:10px 2px">还没有歌单</div>';
}

function setTab(t) {
  if (state.tab !== t && state.batch) {
    state.batch = false;
    state.sel.clear();
    $('#batchbar').hidden = true;
  }
  state.tab = t;
  if (t !== 'search') state.stayOnSearch = false;
  if (t === 'pl') state.plView = 'grid';
  document.querySelectorAll('.tabbar button').forEach((b) => b.classList.toggle('on', b.dataset.tab === t));
  document.body.dataset.tab = t;
  const home = t === 'home';
  $('#view-home').classList.toggle('hidden', !home);
  $('#view-playlists').classList.toggle('hidden', !(t === 'pl' && state.plView === 'grid'));
  $('#view-me').classList.toggle('hidden', t !== 'me');
  if (home) {
    $('#plwrap').hidden = true;
    $('#resbar').hidden = true;
    $('#results').hidden = true;
    $('#empty').hidden = true;
    $('#loading').hidden = true;
    $('#empty').classList.add('hidden');
    $('#loading').classList.add('hidden');
    renderHome();
  } else if (t === 'search') {
    $('#plwrap').hidden = true;
    $('#empty').hidden = !state.results.length;
    $('#empty').classList.toggle('hidden', !!state.results.length);
    $('#loading').hidden = true;
    $('#q').focus();
    state.view = 'search';
    if (state.results.length) renderResults();
    else { $('#resbar').hidden = true; $('#results').hidden = true; }
  } else if (t === 'pl') {
    $('#plwrap').hidden = true;
    $('#resbar').hidden = true;
    $('#results').hidden = true;
    $('#empty').hidden = true;
    $('#loading').hidden = true;
    $('#empty').classList.add('hidden');
    renderPlGrid();
  } else if (t === 'me') {
    $('#plwrap').hidden = true;
    $('#resbar').hidden = true;
    $('#results').hidden = true;
    $('#empty').hidden = true;
    $('#loading').hidden = true;
    openMe();
  }
}

$('#searchpill').onclick = () => { state.stayOnSearch = true; openSearchLayer(); };
$('#searchclose').onclick = closeSearchLayer;
$('#searchlayer').onclick = (e) => { if (e.target.id === 'searchlayer') closeSearchLayer(); };
$('#search-history-clear').onclick = () => {
  try { localStorage.removeItem(SEARCH_HISTORY_KEY); } catch (e) { /* ignore */ }
  renderSearchExtras();
};
$('#search-history').onclick = (e) => {
  const b = e.target.closest('[data-history]');
  if (!b) return;
  $('#q').value = b.dataset.history;
  doSearch();
};
$('#search-picks').onclick = (e) => {
  const b = e.target.closest('[data-pick]');
  if (!b) return;
  const song = state.likesSongs[+b.dataset.pick];
  closeSearchLayer();
  if (song) playListItems([song], 0, 'p', state.likesId);
};
$('#newpl').onclick = openPlBox;
$('#plback').onclick = () => { state.plView = 'grid'; setTab('pl'); };
$('#plrename').onclick = () => {
  if (!state.plid) return;
  const cur = state.playlists.find((p) => p.id === state.plid);
  if (!cur) return;
  if (cur.name === '我的喜欢') return toast('默认歌单不能改名');
  openRename(state.plid, cur.name);
};
document.querySelector('.tabbar').onclick = (e) => {
  const b = e.target.closest('[data-tab]');
  if (!b) return;
  if (b.dataset.tab === 'search') {
    state.stayOnSearch = true;
    openSearchLayer();
    return;
  }
  setTab(b.dataset.tab);
};

function openMe() {
  $('#mephone').textContent = $('#who').textContent || '';
  const likes = state.playlists.find((p) => p.id === state.likesId);
  $('#mestats').innerHTML = `<span>${state.playlists.length} 个歌单</span><span>${likes ? likes.count : 0} 首喜欢的歌曲</span>`;
}
$('#meimport').onclick = () => openImport();
$('#mecreate').onclick = () => openPlBox();
$('#melogout').onclick = async () => { await fetch('/api/logout', { method: 'POST' }); location.reload(); };

/* ---------------- 批量管理 ---------------- */
function toggleSel(key) {
  if (!key) return;
  if (state.sel.has(key)) state.sel.delete(key); else state.sel.add(key);
  const row = document.querySelector(`.row[data-key="${key}"]`);
  if (row) {
    row.classList.toggle('sel', state.sel.has(key));
    const c = row.querySelector('.chk');
    if (c) c.classList.toggle('on', state.sel.has(key));
  }
  updateBatchBar();
}

function setBatch(on) {
  state.batch = on;
  if (!on) state.sel.clear();
  $('#batchbar').hidden = !on;
  $('#batbtn').textContent = on ? '退出批量' : '批量';
  rerenderList();
  updateBatchBar();
}

function rerenderList() {
  if (state.view === 'pl') renderPlaylist($('#restitle').textContent.split(' · ')[0]);
  else if (state.results.length) renderResults();
}

function updateBatchBar() {
  $('#batchcnt').textContent = `已选 ${state.sel.size} 首`;
  $('#batchadd').disabled = !state.sel.size;
  const del = $('#batchdel');
  del.hidden = state.view !== 'pl';
  del.disabled = !state.sel.size;
}

function currentSourceItems() {
  const all = state.view === 'pl' ? state.psongs : state.results;
  return [...state.sel].map((k) => {
    if (k.startsWith('s')) return state.results.find((x) => 's' + x.id === k);
    return state.psongs.find((x) => String(x.id) === String(k));
  }).filter(Boolean);
}

$('#batbtn').onclick = () => setBatch(!state.batch);
$('#batchcancel').onclick = () => setBatch(false);
$('#batchall').onclick = () => {
  const all = state.view === 'pl' ? state.psongs : state.results;
  const keys = all.map((x) => (state.view === 'pl' ? x.id : 's' + x.id));
  if (state.sel.size === keys.length) state.sel.clear();
  else keys.forEach((k) => state.sel.add(k));
  rerenderList();
  updateBatchBar();
};
$('#batchadd').onclick = (e) => {
  const items = currentSourceItems();
  if (!items.length) return;
  openAddMenu(e.currentTarget, items);
};
$('#batchdel').onclick = async () => {
  if (state.view !== 'pl' || !state.sel.size) return;
  try {
    const d = await api(`/api/playlists/${state.plid}/remove`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rows: [...state.sel] }),
    });
    toast(`已移除 ${d.removed} 首`);
    setBatch(false);
    await openPlaylist(state.plid);
    const me = await api('/api/me');
    state.playlists = me.playlists || [];
    renderPlbar();
    await loadLikes();
  } catch (err) { toast(err.message); }
};

/* ---------------- 歌单面板（全部歌单 + 新建） ---------------- */
function openPlBox() {
  const box = $('#plbox');
  box.classList.add('show');
  $('#pllist').innerHTML = state.playlists.map((p) => `
    <div class="pl-row">
      <button class="pl-item" data-open="${p.id}">
        <span>${esc(p.name)}</span><i>${p.count} 首</i>
      </button>
      ${p.name === '我的喜欢' ? '' : `<button class="pl-ren" data-ren="${p.id}" data-name="${esc(p.name)}" title="重命名">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14 5l4 4"/></svg>
      </button>`}
      ${p.name === '我的喜欢' ? '' : `<button class="pl-del" data-del="${p.id}" title="删除歌单">
        <svg viewBox="0 0 24 24" width="15" height="15"><path fill="currentColor" d="M6 19a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z"/></svg>
      </button>`}
    </div>`).join('');
  $('#plname').value = '';
}
let renPid = 0;
function openRename(pid, name) {
  renPid = pid;
  $('#renbox').classList.add('show');
  $('#renmsg').textContent = '';
  $('#renmsg').className = 'modal-msg';
  $('#renname').value = name || '';
  setTimeout(() => { $('#renname').focus(); $('#renname').select(); }, 60);
}
$('#renclose').onclick = () => $('#renbox').classList.remove('show');
$('#renbox').onclick = (e) => { if (e.target.id === 'renbox') $('#renbox').classList.remove('show'); };
$('#rengo').onclick = async () => {
  const name = $('#renname').value.trim();
  const msg = $('#renmsg');
  if (!name) { msg.className = 'modal-msg err'; msg.textContent = '名字不能为空'; return; }
  try {
    await api(`/api/playlists/${renPid}/rename`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
    });
    const me = await api('/api/me');
    state.playlists = me.playlists || [];
    renderPlbar();
    renderPlGrid();
    if (state.tab === 'pl' && state.plView === 'detail' && state.plid) openPlaylist(state.plid);
    $('#renbox').classList.remove('show');
    toast('已改名为「' + name + '」');
  } catch (e) {
    msg.className = 'modal-msg err';
    msg.textContent = e.message;
  }
};
$('#renname').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#rengo').click(); });

$('#plexpand').onclick = openPlBox;
let delArm = 0;
$('#plclose').onclick = () => $('#plbox').classList.remove('show');
$('#plbox').onclick = (e) => { if (e.target.id === 'plbox') $('#plbox').classList.remove('show'); };
$('#pllist').onclick = async (e) => {
  const ren = e.target.closest('[data-ren]');
  if (ren) {
    openRename(+ren.dataset.ren, ren.dataset.name || '');
    return;
  }
  const del = e.target.closest('[data-del]');
  if (del) {
    const id = +del.dataset.del;
    if (delArm !== id) {
      // 两段式确认：WebView 里 confirm() 不可靠，先点亮再点一次
      delArm = id;
      del.classList.add('armed');
      toast('再点一次确认删除歌单', 2000);
      setTimeout(() => { if (delArm === id) { delArm = 0; del.classList.remove('armed'); } }, 3000);
      return;
    }
    delArm = 0;
    try {
      await api('/api/playlists/' + id, { method: 'DELETE' });
      const me = await api('/api/me');
      state.playlists = me.playlists || [];
      renderPlbar();
      openPlBox();
      if (state.plid === id) { state.plid = state.likesId; if (state.likesId) openPlaylist(state.likesId); }
      toast('歌单已删除');
    } catch (err) { toast(err.message); }
    return;
  }
  const b = e.target.closest('[data-open]');
  if (!b) return;
  $('#plbox').classList.remove('show');
  const pid = +b.dataset.open;
  if (pid === state.likesId) loadLikes();
  openPlaylist(pid);
};
$('#plcreate').onclick = async () => {
  const name = $('#plname').value.trim();
  if (!name) { toast('先输入歌单名'); return; }
  try {
    await api('/api/playlists', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
    });
    const me = await api('/api/me');
    state.playlists = me.playlists || [];
    renderPlbar();
    openPlBox();
    toast('歌单已创建');
  } catch (e) { toast(e.message); }
};
$('#plname').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#plcreate').click(); });

/* ---------------- 全屏播放页 ---------------- */
const lyricCache = new Map();

async function loadLyrics(t) {
  if (!t) return;
  const sid = t.sid || '';
  $('#lyricStatus').hidden = false;
  $('#lyricStatus').textContent = '正在获取歌词…';
  $('#lyricLines').innerHTML = '';
  state.lyrics = [];
  state.lyricIdx = -2;
  if (sid && lyricCache.has(sid)) {
    applyLyrics(lyricCache.get(sid));
    return;
  }
  const own = parseLyricText(t.lyric || '');
  if (own.length) {
    if (sid) lyricCache.set(sid, own);
    applyLyrics(own);
    return;
  }
  if (!sid) { applyLyrics([]); return; }
  try {
    const d = await api('/api/lyrics/' + encodeURIComponent(sid));
    const lines = parseLyricText(d.lyric || '');
    lyricCache.set(sid, lines);
    if (state.queue[state.idx] && state.queue[state.idx].sid === sid) applyLyrics(lines);
  } catch (e) {
    if (state.queue[state.idx] && state.queue[state.idx].sid === sid) applyLyrics([]);
  }
}

function parseLyricText(text) {
  if (!text) return [];
  const tag = /\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]/g;
  const groups = new Map();
  for (const raw of String(text).replace(/\r\n?/g, '\n').split('\n')) {
    const matches = [...raw.matchAll(tag)];
    if (!matches.length) continue;
    const line = raw.slice(matches[matches.length - 1].index + matches[matches.length - 1][0].length).trim();
    if (!line) continue;
    for (const m of matches) {
      const frac = m[3] ? Number('0.' + m[3]) : 0;
      const time = Number(m[1]) * 60 + Number(m[2]) + frac;
      const list = groups.get(time) || [];
      if (!list.includes(line)) list.push(line);
      groups.set(time, list);
    }
  }
  return [...groups.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([time, lines]) => ({ time, text: lines.join(' / ') }));
}

function applyLyrics(lines) {
  const box = $('#lyricLines');
  state.lyrics = lines;
  state.lyricIdx = -2;
  if (!lines.length) {
    $('#lyricStatus').hidden = false;
    $('#lyricStatus').textContent = '这首歌还没有歌词';
    return;
  }
  $('#lyricStatus').hidden = false;
  $('#lyricStatus').textContent = '';
  box.innerHTML = lines.map((l, i) => `<div class="lyric-line" data-i="${i}">${esc(l.text)}</div>`).join('');
  highlightLyric(audio.currentTime || 0);
}

function highlightLyric(now) {
  const lines = state.lyrics;
  if (!lines.length) return;
  let lo = 0, hi = lines.length - 1, idx = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].time <= now) { idx = mid; lo = mid + 1; } else { hi = mid - 1; }
  }
  if (idx === state.lyricIdx) return;
  state.lyricIdx = idx;
  const box = $('#lyricLines');
  box.querySelectorAll('.lyric-line').forEach((el, i) => el.classList.toggle('active', i === idx));
  const el = box.querySelector(`.lyric-line[data-i="${idx}"]`);
  if (el && $('#np').classList.contains('open')) {
    const scroll = $('#lyricScroll');
    scroll.scrollTo({ top: el.offsetTop - scroll.clientHeight / 2 + el.offsetHeight / 2, behavior: 'smooth' });
  }
}

function syncNp(t) {
  if (!t) return;
  $('#nptitle2').textContent = t.name;
  $('#npsub2').textContent = `${t.singers || ''}${t.source_label ? ' · ' + t.source_label : ''}`;
  const im = $('#npbig');
  if (t.cover) {
    im.src = t.cover;
    im.onload = () => im.classList.add('ready');
  } else {
    im.removeAttribute('src');
    im.classList.remove('ready');
  }
  updateNpFav();
}

function currentKey() {
  const t = state.queue[state.idx];
  return t ? normKey(t.name, t.singers) : '';
}

function updateNpFav() {
  const on = state.likes.has(currentKey());
  $('#npfav').classList.toggle('on', on);
  $('#npfavpath').setAttribute('fill', on ? 'currentColor' : 'none');
}

function openNp() {
  $('#np').classList.add('open');
  syncNp(state.queue[state.idx]);
  applyPlayerView(state.playerView);
  loadLyrics(state.queue[state.idx]);
}
function closeNp() { $('#np').classList.remove('open'); }

$('#npclose').onclick = closeNp;
$('#lyricToggle').onclick = () => applyPlayerView(state.playerView === 'lyrics' ? 'cover' : 'lyrics');
$('#detailMode').onclick = (e) => {
  const b = e.target.closest('[data-player-view]');
  if (b) applyPlayerView(b.dataset.playerView);
};
$('#npqueue').onclick = () => { closeNp(); setQueue(true); };
$('#npprev').onclick = () => $('#prev').click();
$('#npnext').onclick = () => $('#next').click();
$('#npplay').onclick = () => $('#play').click();
$('#nploop').onclick = () => $('#loop').click();
$('#npfav').onclick = async () => {
  const t = state.queue[state.idx];
  if (!t) return;
  try {
    const d = await api('/api/likes/toggle', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...t, name: t.name, singers: t.singers, sid: t.sid }),
    });
    if (d.liked) state.likes.add(normKey(t.name, t.singers)); else state.likes.delete(normKey(t.name, t.singers));
    updateNpFav();
    toast(d.liked ? '已加入我的喜欢' : '已取消喜欢', 1200);
    const me = await api('/api/me');
    state.playlists = me.playlists || [];
    renderPlbar();
    document.querySelectorAll('.row').forEach((r) => {
      const b = r.querySelector('[data-act=like]');
      if (!b) return;
      const item = r.dataset.kind === 's' ? state.results[+r.dataset.i] : null;
      if (item) {
        const on = state.likes.has(normKey(item.name, item.singers));
        b.classList.toggle('on', on);
        b.querySelector('path').setAttribute('fill', on ? 'currentColor' : 'none');
      }
    });
  } catch (e) { toast(e.message); }
};

$('#lyricLines').onclick = (e) => {
  const line = e.target.closest('.lyric-line');
  if (!line || !audio.duration) return;
  const item = state.lyrics[+line.dataset.i];
  if (item) audio.currentTime = item.time;
};

// 点击迷你播放器打开（按钮区域除外）
document.querySelector('.np').onclick = openNp;

// 下拉收起
(() => {
  const el = $('#np');
  let y0 = null;
  el.addEventListener('touchstart', (e) => { y0 = e.touches[0].clientY; }, { passive: true });
  el.addEventListener('touchend', (e) => {
    if (y0 === null) return;
    const dy = e.changedTouches[0].clientY - y0;
    if (dy > 70) closeNp();
    y0 = null;
  }, { passive: true });
})();

/* ---------------- 播放器控件 ---------------- */
const hostPlay = (on) => {
  try { window.MusicHost && MusicHost.setPlaying(on); } catch (e) { /* 浏览器里没有桥 */ }
  if ('mediaSession' in navigator) { try { navigator.mediaSession.playbackState = on ? 'playing' : 'paused'; } catch (e) { /* ignore */ } }
};
const hostMeta = (t) => {
  // 桥是 int 参数：浮点数（210.674）在部分 WebView 上会转换失败，先取整
  try {
    window.MusicHost && MusicHost.setMeta(t.name || '', t.singers || '', t.cover || '',
      Math.round(Number(t.duration) || 0) | 0);
  } catch (e) { /* ignore */ }
  if ('mediaSession' in navigator && window.MediaMetadata) {
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: t.name || '', artist: t.singers || '', album: t.album || '',
        artwork: t.cover ? [{ src: t.cover, sizes: '500x500', type: 'image/jpeg' }] : [],
      });
    } catch (e) { /* ignore */ }
  }
};

function setPlayRing(percent) {
  const ring = $('#playring');
  if (!ring) return;
  const value = Math.max(0, Math.min(100, percent || 0));
  ring.style.strokeDashoffset = String(100 - value);
  ring.parentElement.setAttribute('aria-valuenow', value.toFixed(0));
}

function applyPlayerView(view) {
  state.playerView = view === 'cover' ? 'cover' : 'lyrics';
  $('#np').classList.toggle('cover-mode', state.playerView === 'cover');
  document.querySelectorAll('#detailMode button').forEach((b) => {
    const on = b.dataset.playerView === state.playerView;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
}

const hostProgress = (() => {
  let last = 0;
  return (position, duration) => {
    if (!duration) return;
    const now = Date.now();
    if (now - last < 900) return;
    last = now;
    try { window.MusicHost && MusicHost.setProgress(Math.floor(position) | 0, Math.round(duration) | 0); } catch (e) { /* browser */ }
  };
})();

audio.onloadedmetadata = () => {
  scheduleNextPreparation(state.idx, true);
  if (audioPrefs.r128) requestNextAudioMetrics((state.queue[state.idx + 1] || {}).sid);
  if (rejectShortMatch()) return;      // 短片段：换源去，别再定位
  // 断流换源后回到原来的进度，别从头再放一遍
  const at = window.musicResumePosition(audio.duration, pendingResume);
  if (at > 0) audio.currentTime = at;
  pendingResume = 0;
};

// 解析到的文件和标称时长差太多就换源：试听片段、别的版本都算坏匹配
function rejectShortMatch() {
  const t = state.queue[state.idx];
  if (!t || !window.musicIsShortMatch(t.duration, audio.duration)) {
    if (t) t._short = 0;
    return false;
  }
  const expected = Number(t.duration) || 0;
  const real = Number(audio.duration) || 0;
  t._short = (t._short || 0) + 1;
  if (t._short > 2) {
    toast('几个源时长都对不上，跳下一首', 1800);
    const n = nextIndex();
    if (n >= 0) setTimeout(() => playAt(n), 300);
    return true;
  }
  toast(expected > 0
    ? `这个源只有 ${fmt(real)}（标称 ${fmt(expected)}），换源重试…`
    : `这个源只有 ${fmt(real)}，换源重试…`, 2000);
  pendingResume = 0;
  audio.pause();                 // 别让错的片段继续放，换到正确版本再出声
  t._badSid = t.sid;             // 只排除这一个文件，同源的其他版本还能用
  retryWithOtherSource(t, true);
  return true;
}

/* 锁屏 / 通知栏按钮 → 播放器 */
window.__hostCmd = (a) => {
  if (a === 'next') $('#next').click();
  else if (a === 'prev') $('#prev').click();
  else $('#play').click();
};
if ('mediaSession' in navigator) {
  const bind = (name, fn) => { try { navigator.mediaSession.setActionHandler(name, fn); } catch (e) { /* 不支持就跳过 */ } };
  bind('play', () => $('#play').click());
  bind('pause', () => $('#play').click());
  bind('previoustrack', () => $('#prev').click());
  bind('nexttrack', () => $('#next').click());
  bind('stop', () => { if (!audio.paused) audio.pause(); });
}
$('#play').onclick = () => {
  if (!audio.src) {
    if (!state.queue.length) return;
    const i = state.idx >= 0 ? state.idx : 0;
    const pos = restorePos;    // 刷新后第一次点播放：从上次的进度接着听
    playAt(i, pos);
    return;
  }
  audio.paused ? audio.play() : audio.pause();
};
$('#prev').onclick = () => playAt(state.idx > 0 ? state.idx - 1 : Math.max(0, state.queue.length - 1));
$('#next').onclick = () => { const n = nextIndex(); if (n >= 0) playAt(n); };
let lastAdvanceFrom = null;
function onTrackEnd() {
  const t = state.queue[state.idx];
  const key = t ? t.key : 'none';
  if (lastAdvanceFrom === key) return;   // ended 和兜底只处理一次
  lastAdvanceFrom = key;
  if (state.loop === 'one') { audio.currentTime = 0; audio.play().catch(() => {}); return; }
  const n = nextIndex();
  if (n >= 0) playAt(n);
}
audio.onended = onTrackEnd;

// Some media engines omit `ended`; only use the fallback after playback has stopped at the very end.
let endCandidateAt = 0;
let endCandidatePosition = 0;
setInterval(() => {
  const duration = audio.duration;
  const position = audio.currentTime;
  const remaining = duration - position;
  if (!Number.isFinite(duration) || audio.paused || audio.seeking || remaining < 0 || remaining > 0.15) {
    endCandidateAt = 0;
    return;
  }
  const now = Date.now();
  if (!endCandidateAt || Math.abs(position - endCandidatePosition) >= 0.05) {
    endCandidateAt = now;
    endCandidatePosition = position;
    return;
  }
  if (window.musicShouldFallbackEnd(duration, position, endCandidatePosition, now - endCandidateAt,
      audio.paused, audio.seeking)) {
    endCandidateAt = 0;
    onTrackEnd();
  }
}, 700);
audio.onpause = () => {
  $('#playpath').setAttribute('d', ICON.play);
  $('#npplaypath').setAttribute('d', ICON.play);
  hostPlay(false);
  updateNpFav();
  savePlayer(true);
};
audio.onplay = () => {
  $('#playpath').setAttribute('d', ICON.pause);
  $('#npplaypath').setAttribute('d', ICON.pause);
  hostPlay(true);
  updateNpFav();
  savePlayer(true);
};
audio.oncanplay = () => clearTimeout(stallTimer);
audio.onplaying = () => {
  clearTimeout(stallTimer);
  const t = state.queue[state.idx];
  if (t) t._tries = 0;   // 真的放出声了才算重试成功，别让几次抖动把重试次数耗光
};
async function retryWithOtherSource(t, keepSource) {
  const step = window.musicRetryStep(t._retrying, t._tries);
  if (step === 'busy') return;   // 同一次故障可能连发多个 error，只处理一个
  t._retrying = true;
  try {
    t._tries = (t._tries || 0) + 1;
    if (step === 'skip') {
      toast('换了几个源都不行，跳下一首', 1600);
      const n = nextIndex();
      if (n >= 0) setTimeout(() => playAt(n), 400);
      return;
    }
    // 只是这个文件不对（试听片段/时长差太多）就别封整个源，只排除这一条
    if (!keepSource) t._exclude = [...new Set([...(t._exclude || []), t.srcKey].filter(Boolean))];
    toast(keepSource ? '换同一个源的其他版本…' : `这个源放不了，换源重试（${t._tries}/2）…`, 1600);
    pendingResume = window.musicResumePosition(audio.duration, audio.currentTime) || pendingResume;
    const got = await api('/api/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ row: t.row || 0, name: t.name, singers: t.singers, exclude: t._exclude,
                             duration: Number(t.duration) || 0,
                             exclude_sids: [t._badSid, t.sid].filter(Boolean) }),
    });
    t.sid = got.id;
    t.srcKey = got.source || '';
    t.source_label = got.source_label || '';
    t.duration = Number(got.duration) || t.duration;   // 换了源，标称时长也跟着换
    t.lyric = got.lyric || t.lyric || '';
    if (state.queue[state.idx] === t) startTrack(state.idx);
  } catch (e) {
    toast(e.message);
  } finally {
    t._retrying = false;
  }
}

audio.onerror = () => {
  if (!audio.src) return;
  const t = state.queue[state.idx];
  if (t) retryWithOtherSource(t);
};
audio.ontimeupdate = () => {
  const p = audio.duration ? (audio.currentTime / audio.duration) * 100 : 0;
  $('#fill').style.width = p + '%';
  $('#dot').style.left = p + '%';
  $('#cur').textContent = fmt(audio.currentTime);
  $('#dur').textContent = fmt(audio.duration);
  $('#npfill').style.width = p + '%';
  $('#npdot').style.left = p + '%';
  $('#npcur').textContent = fmt(audio.currentTime);
  $('#npdur').textContent = fmt(audio.duration);
  // 更新播放进度环和当前歌词
  setPlayRing(p);
  highlightLyric(audio.currentTime);
  if (audio.duration) hostProgress(audio.currentTime, audio.duration);
  maybePrepareNext(state.idx);
  savePlayer();
};

function seekTo(fraction) {
  const f = Math.max(0, Math.min(1, fraction));
  if (Number.isFinite(audio.duration) && audio.duration > 0) {
    audio.currentTime = f * audio.duration;
    savePlayer(true);
    return;
  }
  // 刷新后还没起播：从恢复的位置起播，并按点击比例定位
  const t = state.queue[state.idx];
  if (!audio.src && t) playAt(state.idx, f * (Number(t.duration) || 0));
}

$('#nptrack').addEventListener('click', (e) => {
  const r = e.currentTarget.getBoundingClientRect();
  seekTo((e.clientX - r.left) / r.width);
});
$('#track').addEventListener('click', (e) => {
  const r = e.currentTarget.getBoundingClientRect();
  seekTo((e.clientX - r.left) / r.width);
});
$('#vol').oninput = (e) => { audio.volume = e.target.value / 100; };
$('#volbtn').onclick = () => { audio.muted = !audio.muted; toast(audio.muted ? '已静音' : '取消静音', 1000); };
audio.volume = 0.85;

/* ---------------- 导入歌单 ---------------- */
function openImport() {
  $('#importbox').classList.add('show');
  $('#importmsg').textContent = '';
  $('#importmsg').className = 'modal-msg';
  $('#importgo').disabled = false;
  setTimeout(() => $('#importurl').focus(), 60);
}
function closeImport() { $('#importbox').classList.remove('show'); }

$('#importbtn').onclick = openImport;
$('#importclose').onclick = closeImport;
$('#importbox').onclick = (e) => { if (e.target.id === 'importbox') closeImport(); };

const IMPORT_CHANNEL = { netease: '网易云 · ', kuwo: '酷我 · ', qq: 'QQ 音乐 · ', kugou: '酷狗 · ', text: '文本 · ' };

async function pollImport(job) {
  const msg = $('#importmsg');
  for (let i = 0; i < 200; i++) {
    await new Promise((r) => setTimeout(r, 1200));
    let d;
    try { d = await api('/api/import/' + job); } catch (e) { msg.className = 'modal-msg err'; msg.textContent = e.message; return null; }
    if (d.status === 'running') {
      msg.className = 'modal-msg';
      msg.textContent = `${IMPORT_CHANNEL[d.channel] || ''}正在导入「${d.name || '…'}」 ${d.added}/${d.total || '?'}`;
      continue;
    }
    if (d.status === 'error') { msg.className = 'modal-msg err'; msg.textContent = '导入失败：' + (d.error || '未知错误'); return null; }
    msg.className = 'modal-msg ok';
    msg.textContent = d.error ? d.error
      : `导入完成：新建歌单「${d.name}」· ${d.added} 首（共 ${d.total} 首，重复的已跳过）`;
    return d;
  }
  return null;
}

$('#importgo').onclick = async () => {
  const url = $('#importurl').value.trim();
  const msg = $('#importmsg');
  if (!url) { msg.className = 'modal-msg err'; msg.textContent = '先粘贴歌单链接或歌曲列表'; return; }
  $('#importgo').disabled = true;
  msg.className = 'modal-msg';
  msg.textContent = '开始导入…';
  try {
    const d = await api('/api/import', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url }),
    });
    const done = await pollImport(d.job);
    $('#importgo').disabled = false;
    if (done) {
      const me = await api('/api/me');
      state.playlists = me.playlists || [];
      renderPlbar();
      await loadLikes();
      setTimeout(closeImport, 900);
      if (done.playlist) openPlaylist(done.playlist);
      else toast('没有导入到新歌（可能都是重复的）');
    }
  } catch (e) {
    $('#importgo').disabled = false;
    msg.className = 'modal-msg err';
    msg.textContent = e.message;
  }
};
$('#importurl').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) $('#importgo').click();   // 多行输入：Enter 换行，Ctrl+Enter 提交
});

$('#go').onclick = doSearch;
$('#q').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') doSearch();
  else if (e.key === 'Escape') closeSearchLayer();
});
$('#q').addEventListener('input', () => {
  if (!$('#q').value.trim()) renderSearchExtras();
});
document.addEventListener('keydown', (e) => {
  if (e.key === '/' && document.activeElement !== $('#q')) { e.preventDefault(); $('#q').focus(); }
  if (e.key === ' ' && document.activeElement.tagName !== 'INPUT') { e.preventDefault(); $('#play').click(); }
});

$('#plbar').onclick = (e) => {
  const b = e.target.closest('[data-pl]');
  if (b) openPlaylist(+b.dataset.pl);
};

try {
  state.loop = localStorage.getItem('mloop') || 'list';
  applyLoop();
  applySrcVisible();
} catch (e) { /* ignore */ }

document.addEventListener('pagehide', () => savePlayer(true));
document.addEventListener('visibilitychange', () => { if (document.hidden) savePlayer(true); });

boot();
