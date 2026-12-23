/* 原生播放器适配层：App 内把 <audio> 换成原生 MediaPlayer。
 *
 * 只做一件事：提供一个和 HTMLMediaElement 形状相同的对象，让 app.js 里那几十处
 * audio.xxx 调用点一行都不用改。属性读原生回推的快照（250ms 一次），方法调
 * MusicHost.player*。浏览器里没有 MusicHost，不会走到这里，仍然用真的 <audio>。
 *
 * 为什么换：WebView 会把 shouldInterceptRequest 返回的流按 Range 再 seek 一次，
 * 206 切片被二次跳过 → 音频错位成持续噪声，而且 <audio> 不抛 error，页面无法自愈。
 */
(function (root) {
  'use strict';

  function create() {
    var host = root.MusicHost;
    var st = { state: 'idle', pos: 0, dur: 0, err: 0 };
    var prev = 'idle';
    var srcUrl = '';
    var loadedUrl = '';
    var pos = 0;
    var lastVolume = 1;
    var prepTimer = 0;
    var prepWatch = 0;
    var lastAdvanceAt = 0;
    var lastAdvancePos = -1;

    var el = {};

    function fire(name) {
      var fn = el[name];
      if (typeof fn !== 'function') return;
      try {
        fn();
      } catch (e) {
        // 回调里的异常不要吞掉，但也不能打断播放器状态机
        root.setTimeout(function () { throw e; }, 0);
      }
    }

    function sync() {
      pos = st.pos > 0 ? st.pos / 1000 : 0;
      el.duration = st.dur > 0 ? st.dur / 1000 : 0;
      el.paused = st.state !== 'playing';
      el.ended = st.state === 'ended';
      el.seeking = st.state === 'preparing';
      el.readyState = (st.state === 'idle' || st.state === 'error') ? 0
        : st.state === 'preparing' ? 1
        : st.state === 'playing' ? 4 : 3;
      el.error = st.err ? { code: st.err, message: 'native media error' } : null;
    }

    function dispatch() {
      var s = st.state;
      sync();
      if (s === 'ready' && prev !== 'ready') { fire('onloadedmetadata'); fire('oncanplay'); }
      if (s === 'playing' && prev !== 'playing') { fire('onplay'); fire('onplaying'); }
      if ((s === 'paused' || s === 'ended') && prev === 'playing') fire('onpause');
      if (s === 'ended' && prev !== 'ended') fire('onended');
      if (s === 'error' && prev !== 'error') fire('onerror');
      if (s === 'playing' || s === 'paused') fire('ontimeupdate');
      prev = s;
    }

    root.__nativePlayerEvent = function (e) {
      if (!e || typeof e.state !== 'string') return;
      st.state = e.state;
      st.pos = Number(e.pos) || 0;
      st.dur = Number(e.dur) || 0;
      st.err = Number(e.err) || 0;

      // prepareAsync 卡死时原生不会回调 onError，页面就一直停在 preparing；
      // 这里超时后当成网络错误抛给 JS，走它现有的重试/换源链路。
      if (st.state === 'preparing') {
        lastAdvancePos = -1;
        lastAdvanceAt = 0;
        if (!prepTimer) {
          prepTimer = root.setTimeout(function () {
            prepTimer = 0;
            if (st.state !== 'preparing') return;
            st.state = 'error';
            st.err = 2;
            dispatch();
          }, 15000);
        }
      } else if (prepTimer) {
        root.clearTimeout(prepTimer);
        prepTimer = 0;
      }

      // 播放中进度长时间不动（缓冲死住）同样要能自愈，不然整页就停在那儿
      if (st.state === 'playing') {
        var now = Date.now();
        if (lastAdvancePos < 0 || st.pos > lastAdvancePos + 0.05) {
          lastAdvancePos = st.pos;
          lastAdvanceAt = now;
        }
        if (!prepWatch) {
          prepWatch = root.setInterval(function () {
            if (st.state !== 'playing' || lastAdvancePos < 0) return;
            var stalled = Date.now() - lastAdvanceAt;
            if (st.dur > 0 && st.pos >= st.dur - 2000) {
              // 到尾巴了（st.pos/dur 都是毫秒）：正常马上会有 onCompletion；卡在这里
              // 超过 20 秒就当播完，别永远停住不切歌
              if (stalled > 20000) { st.pos = st.dur; st.state = 'ended'; dispatch(); }
              return;
            }
            if (stalled <= 20000) return;
            st.state = 'error';
            st.err = 2;
            dispatch();
          }, 4000);
        }
      }

      dispatch();
    };

    function load(autoplay) {
      if (!srcUrl) return;
      loadedUrl = srcUrl;
      host.playerLoad(srcUrl, !!autoplay);
    }

    el.play = function () {
      if (!srcUrl) return Promise.resolve();
      if (loadedUrl !== srcUrl) { load(true); return Promise.resolve(); }
      host.playerPlay();
      return Promise.resolve();
    };
    el.pause = function () { host.playerPause(); };
    el.load = function () { load(false); };
    el.canPlayType = function () { return 'maybe'; };

    Object.defineProperty(el, 'src', {
      get: function () { return srcUrl; },
      set: function (v) { srcUrl = v || ''; }
    });
    Object.defineProperty(el, 'currentTime', {
      get: function () { return pos; },
      set: function (v) {
        var n = Number(v);
        if (!isFinite(n) || n < 0) return;
        pos = n;
        host.playerSeekTo(Math.round(n * 1000));
      }
    });
    Object.defineProperty(el, 'volume', {
      get: function () { return lastVolume; },
      set: function (v) {
        var n = Number(v);
        if (!isFinite(n)) return;
        lastVolume = Math.max(0, Math.min(1, n));
        host.playerSetVolume(el._muted ? 0 : lastVolume);
      }
    });
    Object.defineProperty(el, 'muted', {
      get: function () { return !!el._muted; },
      set: function (v) {
        el._muted = !!v;
        host.playerSetVolume(el._muted ? 0 : lastVolume);
      }
    });

    el.crossOrigin = '';
    el.preload = 'none';
    el._muted = false;
    el.onloadedmetadata = null;
    el.oncanplay = null;
    el.ontimeupdate = null;
    el.onplay = null;
    el.onpause = null;
    el.onended = null;
    el.onerror = null;
    el.onplaying = null;

    sync();
    try { host.playerSetVolume(lastVolume); } catch (e) { /* 老版本壳没有这个桥 */ }

    return el;
  }

  root.musicCreateNativePlayer = create;
})(window);
