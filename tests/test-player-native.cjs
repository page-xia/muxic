// 原生播放器适配层（web/static/player-native.js）状态机测试。
// 用假定时器 + 假 MusicHost 在 node 里跑：验证「一首放完能触发 onended，并且能一首接一首」，
// 以及末尾缓冲卡死（最后 2 秒永远等不到 onCompletion）20 秒后按播完处理，不再永远停住不切歌。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'web', 'static', 'player-native.js'), 'utf8');

function makeTimers() {
  let now = 1_800_000_000_000;
  let nextId = 1;
  const timers = new Map();
  function add(fn, ms, every) {
    const id = nextId++;
    timers.set(id, { at: now + Math.max(0, Number(ms) || 0), fn, every });
    return id;
  }
  return {
    setTimeout: (fn, ms) => add(fn, ms, 0),
    clearTimeout: (id) => { timers.delete(id); },
    setInterval: (fn, ms) => add(fn, ms, Math.max(1, Number(ms) || 0)),
    clearInterval: (id) => { timers.delete(id); },
    now: () => now,
    tick(ms) {
      const end = now + ms;
      for (;;) {
        let best = null;
        for (const [id, t] of timers) {
          if (t.at <= end && (!best || t.at < best.t.at)) best = { id, t };
        }
        if (!best) break;
        now = best.t.at;
        if (best.t.every) best.t.at = now + best.t.every;
        else timers.delete(best.id);
        best.t.fn();
      }
      now = end;
    },
  };
}

function setup() {
  const calls = [];
  const host = {
    playerLoad: (url, autoplay) => calls.push(['load', url, !!autoplay]),
    playerPlay: () => calls.push(['play']),
    playerPause: () => calls.push(['pause']),
    playerSeekTo: (ms) => calls.push(['seek', ms]),
    playerSetVolume: (v) => calls.push(['volume', v]),
  };
  const timers = makeTimers();
  const ctx = {
    MusicHost: host,
    setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout,
    setInterval: timers.setInterval,
    clearInterval: timers.clearInterval,
    Date: { now: timers.now },
  };
  ctx.window = ctx;
  vm.runInNewContext(source, ctx);
  const el = ctx.musicCreateNativePlayer();
  const events = [];
  el.onloadedmetadata = () => events.push('meta');
  el.oncanplay = () => events.push('canplay');
  el.onplay = () => events.push('play');
  el.onplaying = () => events.push('playing');
  el.onpause = () => events.push('pause');
  el.onended = () => events.push('ended');
  el.onerror = () => events.push('error');
  const feed = (state, pos = 0, dur = 0, err = 0) => ctx.__nativePlayerEvent({ state, pos, dur, err });
  const last = (name) => calls.filter((c) => c[0] === name).slice(-1)[0];
  return { el, events, calls, last, feed, timers, ctx };
}

// ---- 1) 正常一首接一首：每首都能触发 onended（原生端连续切歌）----
{
  const t = setup();
  t.el.src = '/api/stream/aaaa1111bbbb2222';
  t.el.play();
  assert.deepEqual(t.last('load'), ['load', '/api/stream/aaaa1111bbbb2222', true]);
  t.feed('preparing');
  t.feed('ready', 0, 180000);
  assert.deepEqual(t.events, ['meta', 'canplay']);
  t.feed('playing', 0, 180000);
  assert.deepEqual(t.events.slice(2), ['play', 'playing']);
  t.feed('playing', 1000, 180000);
  t.feed('ended', 180000, 180000);
  assert.equal(t.events.filter((e) => e === 'ended').length, 1);
  assert.equal(t.el.ended, true);
  const pauseCount = t.events.filter((e) => e === 'pause').length;
  t.feed('ended', 180000, 180000);          // 同一首重复上报 ended 不重复触发
  assert.equal(t.events.filter((e) => e === 'ended').length, 1);

  // 下一首（不同地址）：要能再次触发 play / ended
  t.el.src = '/api/stream/cccc3333dddd4444';
  t.el.play();
  assert.deepEqual(t.last('load'), ['load', '/api/stream/cccc3333dddd4444', true]);
  t.feed('preparing');
  t.feed('ready', 0, 200000);
  t.feed('playing', 0, 200000);
  assert.equal(t.events.filter((e) => e === 'play').length, 2);
  t.feed('ended', 200000, 200000);
  assert.equal(t.events.filter((e) => e === 'ended').length, 2, '连续两首都要各自触发 onended');
  assert.equal(t.events.filter((e) => e === 'pause').length, pauseCount + 1);

  // 同一首重播（单曲循环：src 没变，原生直接 play）：再放完一次也要触发 onended
  t.el.play();
  assert.deepEqual(t.last('play'), ['play']);
  t.feed('playing', 0, 200000);
  t.feed('ended', 200000, 200000);
  assert.equal(t.events.filter((e) => e === 'ended').length, 3, '同一首重播后结束仍要触发 onended');
}

// ---- 2) 末段缓冲卡死：最后 2 秒内位置不动，20 秒后按播完处理 ----
{
  const t = setup();
  t.el.src = '/api/stream/1111222233334444';
  t.el.play();
  t.feed('preparing');
  t.feed('ready', 0, 200000);
  t.feed('playing', 0, 200000);
  t.feed('playing', 198500, 200000);        // 停在离结尾 1.5 秒的位置，之后 onCompletion 一直不来
  t.timers.tick(8000);
  assert.equal(t.events.includes('ended'), false, '刚卡 8 秒还没到阈值');
  assert.equal(t.events.includes('error'), false);
  t.timers.tick(16500);
  assert.equal(t.events.filter((e) => e === 'ended').length, 1, '末段卡死超过 20 秒要当播完，触发 onended');
  assert.equal(t.events.includes('error'), false, '末段卡死不该当网络错误去换源');
  assert.equal(t.el.ended, true);
}

// ---- 3) 曲子中段缓冲卡死：仍然走 error 自愈（原有行为别被改坏）----
{
  const t = setup();
  t.el.src = '/api/stream/5555666677778888';
  t.el.play();
  t.feed('preparing');
  t.feed('ready', 0, 200000);
  t.feed('playing', 0, 200000);
  t.feed('playing', 50000, 200000);
  t.timers.tick(25000);
  assert.equal(t.events.filter((e) => e === 'error').length, 1);
  assert.equal(t.events.includes('ended'), false);
  assert.equal(t.el.error && t.el.error.code, 2);
}

// ---- 4) prepareAsync 卡死 15 秒仍按网络错误报上去（不回归）----
{
  const t = setup();
  t.el.src = '/api/stream/9999aaaabbbbcccc';
  t.el.play();
  t.feed('preparing');
  t.timers.tick(16000);
  assert.equal(t.events.filter((e) => e === 'error').length, 1);
  assert.equal(t.el.error && t.el.error.code, 2);
}

console.log('player native: event sequencing, end-of-track stall fallback tests passed');
