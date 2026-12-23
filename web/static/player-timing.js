(function (root) {
  root.musicNextPrepareDelayMs = function (duration, currentTime, leadSeconds = 30) {
    const total = Number(duration);
    const current = Number(currentTime);
    const lead = Number(leadSeconds);
    if (!Number.isFinite(total) || total <= 0 || !Number.isFinite(current) || !Number.isFinite(lead) || lead < 0) return null;
    return Math.max(0, Math.ceil((total - current - lead) * 1000));
  };

  root.musicShouldFallbackEnd = function (duration, currentTime, previousTime, stalledMs, paused, seeking) {
    const total = Number(duration);
    const current = Number(currentTime);
    const previous = Number(previousTime);
    const stalled = Number(stalledMs);
    return !paused && !seeking && Number.isFinite(total) && total > 0 &&
      Number.isFinite(current) && Number.isFinite(previous) && Number.isFinite(stalled) &&
      total - current <= 0.15 && total - current >= 0 &&
      Math.abs(current - previous) < 0.05 && stalled >= 1500;
  };

  // 换源重试时从哪儿接着放：太靠近结尾（<3 秒）就当作已放完，从头开始
  root.musicResumePosition = function (duration, currentTime) {
    const total = Number(duration);
    const current = Number(currentTime);
    if (!Number.isFinite(total) || total <= 0 || !Number.isFinite(current) || current <= 0) return 0;
    return current < total - 3 ? current : 0;
  };

  // 出错重试的决策：正在重试就忽略重复 error；连续两次换源都失败才跳下一首
  root.musicRetryStep = function (retrying, tries) {
    if (retrying) return 'busy';
    return (Number(tries) || 0) + 1 > 2 ? 'skip' : 'retry';
  };

  // 连续自动跳下一首的上限：不超过 min(队列长度, cap)，整轮都失败就停，避免整列表坏掉时无限空转
  root.musicSkipExceeded = function (streak, total, cap) {
    const n = Number(total) || 0;
    const limit = Math.min(n, Math.max(1, Number(cap) || 5));
    return n > 0 && (Number(streak) || 0) > limit;
  };

  // 预取窗口：当前曲之后最多 ahead 首（不跨队列尾部）
  root.musicPrefetchWindow = function (idx, length, ahead) {
    const out = [];
    const n = Number(length) || 0;
    const start = Number(idx);
    const requested = Number(ahead);
    const limit = requested > 0 ? Math.floor(requested) : 3;
    if (!Number.isFinite(start) || start < 0) return out;
    for (let d = 1; d <= limit; d++) {
      const i = start + d;
      if (i >= n) break;
      out.push(i);
    }
    return out;
  };

  // 伪随机洗牌：同一个 seed 一定得到同一个排列（首页「心动模式」也用这个）
  root.musicSeededShuffle = function (arr, seed) {
    let s = Number(seed) >>> 0;
    const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
    const a = (Array.isArray(arr) ? arr : []).slice();
    for (let i = a.length - 1; i > 0; i--) {
      const j = Math.floor(rnd() * (i + 1));
      const t = a[i]; a[i] = a[j]; a[j] = t;
    }
    return a;
  };

  // 随机播放的整轮顺序：keepIdx（当前这首）排最前，后面就是真正会播到的次序。
  // 以前每首都是播放时才 Math.random()，预取无从下手；固定成一条排列后
  // 后面 N 首提前知道是哪几首，才能边播边缓存。
  root.musicShuffleOrder = function (length, seed, keepIdx) {
    const n = Math.floor(Number(length) || 0);
    if (n <= 0) return [];
    const idx = [];
    for (let i = 0; i < n; i++) idx.push(i);
    const out = root.musicSeededShuffle(idx, seed);
    const keep = Math.floor(Number(keepIdx));
    const at = Number.isFinite(keep) && keep >= 0 && keep < n ? out.indexOf(keep) : -1;
    if (at > 0) { out.splice(at, 1); out.unshift(keep); }
    return out;
  };

  // 按播放顺序取当前曲之后的 ahead 首（不跨尾部；pos < 0 = 还没开播，从头算）
  root.musicOrderAhead = function (order, pos, ahead) {
    const out = [];
    if (!Array.isArray(order)) return out;
    const requested = Number(ahead);
    const limit = requested > 0 ? Math.floor(requested) : 3;
    const start = Number.isFinite(Number(pos)) && Number(pos) >= 0 ? Number(pos) : -1;
    for (let d = 1; d <= limit; d++) {
      const i = start + d;
      if (i >= order.length) break;
      out.push(order[i]);
    }
    return out;
  };

  // play() 被拒时怎么处理：AbortError 是切歌打断，NotAllowedError 是自动播放策略，
  // NotSupportedError 多半是源失效（410/404/CORS），先按 sid 重建一次，再换源
  root.musicPlayErrorAction = function (name, rebuildTried) {
    if (name === 'AbortError' || name === 'NotAllowedError') return 'none';
    if (name === 'NotSupportedError') return rebuildTried ? 'switch' : 'rebuild';
    return 'toast';
  };

  // 切后台/来电回来要不要自动续播：只有「系统暂停、不是用户暂停」才续
  root.musicShouldResume = function (state) {
    const s = state || {};
    return !!s.hasSrc && !!s.paused && !s.ended && !s.userPaused && !!s.hasQueue;
  };

  // 打开 App / 刷新页面初始化完成后要不要自动开播：
  // 连着 Wi-Fi 一律开播；否则只有上次离开时正在放、且是 6 小时内才续上
  root.musicShouldAutoStart = function (state) {
    const s = state || {};
    if (s.offline) return false;
    if (s.wifi === true) return true;
    const at = Number(s.savedAt);
    const now = Number(s.now);
    return !!s.wasPlaying && Number.isFinite(at) && Number.isFinite(now) && now - at < 6 * 3600 * 1000;
  };

  // 匹配到的是不是短片段：试听片段 / 13 秒剪辑 / 别的短版本
  // 规则一（绝对）：实际不到 30 秒，而标称是整首（或没有标称）→ 一定是片段
  // 规则二（相对）：实际不到标称的 60%，且差了 20 秒以上
  root.musicIsShortMatch = function (expected, actual) {
    const e = Number(expected);
    const a = Number(actual);
    if (!Number.isFinite(a) || a <= 0) return false;
    if (a < 30) {
      const known = Number.isFinite(e) && e > 0;
      if (!known || e >= 60) return true;    // 标称未知，或标称是整首
      return false;                          // 标称本来就短（25 秒的间奏之类），放过
    }
    if (!Number.isFinite(e) || e < 60) return false;
    return a < e * 0.6 && e - a >= 20;
  };
})(typeof globalThis !== 'undefined' ? globalThis : window);
