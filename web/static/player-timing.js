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
