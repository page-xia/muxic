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
console.log('player timing: prepare window, end fallback, resume, retry step, short-match tests passed');
