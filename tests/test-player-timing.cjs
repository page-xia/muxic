const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'web', 'static', 'player-timing.js'), 'utf8');
const context = { globalThis: {} };
vm.runInNewContext(source, context);
const delay = context.globalThis.musicNextPrepareDelayMs;

assert.equal(delay(90, 0), 60_000);
assert.equal(delay(90, 59.99), 10);
assert.equal(delay(90, 60), 0);
assert.equal(delay(90, 61), 0);
assert.equal(delay(0, 0), null);
assert.equal(delay(Number.NaN, 0), null);

const shouldFallbackEnd = context.globalThis.musicShouldFallbackEnd;
assert.equal(typeof shouldFallbackEnd, 'function');
assert.equal(shouldFallbackEnd(180, 179.7, 178.9, 2000, false, false), false);
assert.equal(shouldFallbackEnd(180, 179.7, 179.7, 2000, false, false), false);
assert.equal(shouldFallbackEnd(180, 179.95, 179.95, 1500, false, false), true);
assert.equal(shouldFallbackEnd(180, 179.95, 179.95, 1499, false, false), false);
assert.equal(shouldFallbackEnd(180, 179.95, 179.95, 2000, true, false), false);
assert.equal(shouldFallbackEnd(180, 179.95, 179.95, 2000, false, true), false);

const resumeAt = context.globalThis.musicResumePosition;
assert.equal(typeof resumeAt, 'function');
assert.equal(resumeAt(180, 0), 0);
assert.equal(resumeAt(180, 120.5), 120.5);
assert.equal(resumeAt(180, 176.5), 176.5);
assert.equal(resumeAt(180, 177.5), 0);        // 离结尾不足 3 秒就从头
assert.equal(resumeAt(180, 179.9), 0);
assert.equal(resumeAt(180, 181), 0);
assert.equal(resumeAt(0, 30), 0);
assert.equal(resumeAt(Number.NaN, 30), 0);

const step = context.globalThis.musicRetryStep;
assert.equal(typeof step, 'function');
assert.equal(step(false, 0), 'retry');
assert.equal(step(false, 1), 'retry');
assert.equal(step(false, 2), 'skip');       // 连续两次换源都失败才放弃
assert.equal(step(true, 0), 'busy');        // 重试进行中，重复的 error 直接忽略
assert.equal(step(true, 9), 'busy');

const shortMatch = context.globalThis.musicIsShortMatch;
assert.equal(typeof shortMatch, 'function');
assert.equal(shortMatch(134, 12.8), true);      // 13 秒抖音剪辑当 134 秒的歌
assert.equal(shortMatch(300, 150), true);
assert.equal(shortMatch(258, 168.5), false);    // 65%：超过 60% 阈值，按约定放过
assert.equal(shortMatch(258, 154), true);       // 59.7%：触发
assert.equal(shortMatch(300, 200), false);      // 差 100 秒但还有 2/3，不算坏匹配
assert.equal(shortMatch(134, 134), false);
assert.equal(shortMatch(134, 180), false);      // 比标称长，不是坏匹配
assert.equal(shortMatch(45, 12), false);        // 标称本来就短（间奏/小段），不判
assert.equal(shortMatch(300, 0), false);        // 真实时长还没拿到
// 绝对规则：实际 <30 秒，标称未知或是整首
assert.equal(shortMatch(0, 25), true);          // 没标称，实际 25 秒 → 疑似试听
assert.equal(shortMatch(Number.NaN, 25), true);
assert.equal(shortMatch(240, 25), true);        // 标称整首，实际 25 秒 → 片段
assert.equal(shortMatch(25, 25), false);        // 标称也短，放过
assert.equal(shortMatch(25, 18), false);
assert.equal(shortMatch(30, 30), false);        // 标称也短，30 秒不算片段
assert.equal(shortMatch(45, 30), false);        // 30 秒但标称也才 45 秒
assert.equal(shortMatch(120, 30), true);        // 30 秒配 120 秒的歌 → 相对规则也会抓
// 连续自动跳过上限：一首坏歌不拖停列表，整轮都失败才停
const skipExceeded = context.globalThis.musicSkipExceeded;
assert.equal(typeof skipExceeded, 'function');
assert.equal(skipExceeded(1, 10), false);
assert.equal(skipExceeded(5, 10), false);    // 连续 5 首还在容忍范围内
assert.equal(skipExceeded(6, 10), true);     // 连续第 6 首仍失败 → 停，别把整张歌单空转
assert.equal(skipExceeded(2, 1), true);      // 单曲列表失败后再试一次仍失败 → 停
assert.equal(skipExceeded(0, 0), false);     // 空队列由调用方直接返回
assert.equal(skipExceeded(Number.NaN, 5), false);
assert.equal(skipExceeded(3, 10, 2), true);  // 显式传入更小的上限
assert.equal(skipExceeded(2, 10, 2), false);
// 切后台/来电回来：只有系统暂停才自动续播，用户自己暂停的不动
const shouldResume = context.globalThis.musicShouldResume;
assert.equal(typeof shouldResume, 'function');
assert.equal(shouldResume({ hasSrc: true, paused: true, ended: false, userPaused: false, hasQueue: true }), true);
assert.equal(shouldResume({ hasSrc: true, paused: false, ended: false, userPaused: false, hasQueue: true }), false);
assert.equal(shouldResume({ hasSrc: true, paused: true, ended: false, userPaused: true, hasQueue: true }), false);
assert.equal(shouldResume({ hasSrc: true, paused: true, ended: true, userPaused: false, hasQueue: true }), false);
assert.equal(shouldResume({ hasSrc: false, paused: true, ended: false, userPaused: false, hasQueue: true }), false);
assert.equal(shouldResume({ hasSrc: true, paused: true, ended: false, userPaused: false, hasQueue: false }), false);
assert.equal(shouldResume(null), false);
// 打开 App 初始化完成后要不要自动开播：Wi-Fi 一律开播；否则只有上次在放且 6 小时内
const shouldAutoStart = context.globalThis.musicShouldAutoStart;
assert.equal(typeof shouldAutoStart, 'function');
const NOW = 1_800_000_000_000;
assert.equal(shouldAutoStart({ wifi: true, offline: false, wasPlaying: false, savedAt: 0, now: NOW }), true);       // Wi-Fi：没存档也开播
assert.equal(shouldAutoStart({ wifi: true, offline: false, wasPlaying: true, savedAt: NOW - 10 * 3600e3, now: NOW }), true);   // Wi-Fi：超过 6 小时也开播
assert.equal(shouldAutoStart({ wifi: true, offline: true, wasPlaying: true, savedAt: NOW, now: NOW }), false);   // 断网不自动放
assert.equal(shouldAutoStart({ wifi: false, offline: false, wasPlaying: true, savedAt: NOW - 3600e3, now: NOW }), true);  // 蜂窝/非 Wi-Fi：沿用旧规则
assert.equal(shouldAutoStart({ wifi: false, offline: false, wasPlaying: true, savedAt: NOW - 6 * 3600e3, now: NOW }), false);  // 恰好 6 小时不算「最近」
assert.equal(shouldAutoStart({ wifi: false, offline: false, wasPlaying: true, savedAt: NOW - 6 * 3600e3 + 1, now: NOW }), true);
assert.equal(shouldAutoStart({ wifi: false, offline: false, wasPlaying: false, savedAt: NOW, now: NOW }), false);
assert.equal(shouldAutoStart({ wifi: false, offline: false, wasPlaying: true, savedAt: 0, now: NOW }), false);   // 没存过时间
assert.equal(shouldAutoStart(null), false);
assert.equal(shouldAutoStart({ wifi: 'wifi', offline: false }), false);   // 只认严格 true，桥返回怪值别乱开播
// play() 被拒：源失效先重建一次，再换源；打断/自动播放策略不处理
const playError = context.globalThis.musicPlayErrorAction;
assert.equal(typeof playError, 'function');
assert.equal(playError('AbortError', false), 'none');
assert.equal(playError('NotAllowedError', false), 'none');
assert.equal(playError('NotSupportedError', false), 'rebuild');
assert.equal(playError('NotSupportedError', true), 'switch');
assert.equal(playError('TypeError', false), 'toast');
assert.equal(playError(undefined, false), 'toast');
// 预热窗口：最多 ahead 首，不越过队列尾部
const prefetchWindow = context.globalThis.musicPrefetchWindow;
assert.equal(typeof prefetchWindow, 'function');
const win = (i, n, a) => prefetchWindow(i, n, a).join(',');
assert.equal(win(0, 10, 3), '1,2,3');
assert.equal(win(7, 10, 3), '8,9');
assert.equal(win(8, 10, 3), '9');
assert.equal(win(9, 10, 3), '');
assert.equal(win(0, 2, 3), '1');
assert.equal(win(-1, 10, 3), '');
assert.equal(win(0, 10, 1), '1');
assert.equal(win(0, 10, 0), '1,2,3');   // 非法/缺省回退到 3

// 随机播放：整轮一条伪随机顺序（同一 seed 同一排列），预取才能按真实顺序算。
// 注意：vm 里造出来的数组原型和主上下文不同，这里统一用 join 比较
const shuffleOrder = context.globalThis.musicShuffleOrder;
assert.equal(typeof shuffleOrder, 'function');
const ordA = shuffleOrder(10, 12345);
const ordB = shuffleOrder(10, 12345);
assert.equal(ordA.join(','), ordB.join(','));                    // 确定性
assert.equal(ordA.length, 10);
assert.equal([...ordA].sort((a, b) => a - b).join(','), '0,1,2,3,4,5,6,7,8,9');   // 不重不漏
assert.notEqual(shuffleOrder(10, 12345).join(','), shuffleOrder(10, 999).join(','));   // 换 seed 换排列
const kept = shuffleOrder(10, 12345, 7);
assert.equal(kept[0], 7);                                       // 当前这首排最前
assert.equal([...kept].sort((a, b) => a - b).join(','), '0,1,2,3,4,5,6,7,8,9');
assert.equal(shuffleOrder(0, 1).join(','), '');
assert.equal(shuffleOrder(1, 1, 0).join(','), '0');             // 单曲队列
assert.equal(shuffleOrder(5, 1, -1).length, 5);                 // keepIdx 越界不炸
assert.equal(shuffleOrder(5, 1, 99).length, 5);

// 按播放顺序取后面几首（不跨尾部）
const orderAhead = context.globalThis.musicOrderAhead;
assert.equal(typeof orderAhead, 'function');
assert.equal(orderAhead([5, 2, 9, 1], 0, 3).join(','), '2,9,1');
assert.equal(orderAhead([5, 2, 9, 1], 2, 3).join(','), '1');
assert.equal(orderAhead([5, 2, 9, 1], -1, 2).join(','), '5,2'); // 还没开播：从头算
assert.equal(orderAhead([5, 2, 9, 1], 3, 3).join(','), '');
assert.equal(orderAhead([], 0, 3).join(','), '');
assert.equal(orderAhead(null, 0, 3).join(','), '');

// 洗牌用的 PRNG 与首页「心动模式」共用：同一 seed 结果稳定
const seeded = context.globalThis.musicSeededShuffle;
assert.equal(typeof seeded, 'function');
assert.equal(seeded([1, 2, 3, 4, 5], 42).join(','), seeded([1, 2, 3, 4, 5], 42).join(','));
assert.equal(seeded([1, 2, 3], 1).length, 3);
assert.equal(seeded(null, 1).join(','), '');

console.log('player timing: prepare window, end fallback, resume, retry step, short-match tests passed');
