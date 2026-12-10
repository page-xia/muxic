/* 内核能力检测（ES5 语法，能在最旧的 WebView 里跑）。
 *
 * 目的：老 WebView 解析不了 app.js（async/await、对象展开等）时会整页白屏，
 * 什么提示都没有。这里在加载 app.js 之前先探一下，不达标就换成一个说明页，
 * 而不是让用户面对一片黑。
 */
(function () {
  var need = [];
  try {
    // 语法级：async 函数（Chrome 55+）。new Function 里写非法语法会直接抛。
    new Function('return (async function () {})');
  } catch (e) {
    need.push('async/await');
  }
  if (!window.Promise) need.push('Promise');
  if (!window.fetch) need.push('fetch');
  if (!window.Symbol) need.push('Symbol');
  if (!window.WeakMap) need.push('WeakMap');
  if (!window.Map) need.push('Map');
  if (!Array.prototype.includes) need.push('Array.includes');
  if (!String.prototype.startsWith) need.push('String.startsWith');
  if (!Object.assign) need.push('Object.assign');

  window.__compatOk = need.length === 0;
  window.__compatMissing = need;

  // ?diag=1：在车机/老设备上不方便看控制台，把内核信息直接画出来，截图就能排查
  if (/[?&]diag\b/.test(location.search) || /#diag$/.test(location.hash)) {
    var ua0 = navigator.userAgent || '';
    var m0 = /Chrome\/(\d+)/.exec(ua0);
    var box = document.createElement('div');
    box.setAttribute('style', 'position:fixed;left:8px;right:8px;bottom:8px;z-index:9999;' +
      'padding:10px 12px;border-radius:10px;background:rgba(0,0,0,.86);color:#eef1f8;' +
      'font:12px/1.6 -apple-system,"PingFang SC",sans-serif;word-break:break-all');
    box.textContent = '内核检测 · Chrome ' + (m0 ? m0[1] : '?') +
      ' · 视口 ' + window.innerWidth + 'x' + window.innerHeight + ' @' + (window.devicePixelRatio || 1) + 'x' +
      ' · ' + (window.__compatOk ? '通过' : '缺少 ' + need.join('/')) + '\n' + ua0;
    (document.body || document.documentElement).appendChild(box);
  }

  if (window.__compatOk) return;

  function render() {
    var ua = navigator.userAgent || '';
    var m = /Chrome\/(\d+)/.exec(ua);
    var chrome = m ? m[1] : '?';
    var html =
      '<div style="max-width:520px;margin:0 auto;padding:28px 22px;font-family:-apple-system,' +
      "'PingFang SC','Microsoft YaHei',sans-serif;color:#eef1f8;background:#0b0d14;" +
      'min-height:100vh;box-sizing:border-box">' +
      '<div style="width:56px;height:56px;border-radius:16px;background:linear-gradient(135deg,#f5c84c,#ff8a5b);' +
      'display:flex;align-items:center;justify-content:center;font-size:26px;color:#1a1206;font-weight:700">拾</div>' +
      '<h1 style="font-size:19px;margin:18px 0 8px">浏览器内核版本太旧</h1>' +
      '<p style="color:#8b93ab;font-size:13px;line-height:1.7;margin:0 0 16px">' +
      '这个页面需要 Chromium 60 以上的内核才能运行。你当前的 WebView 版本是 Chrome ' + chrome +
      '，缺少：' + window.__compatMissing.join('、') + '。</p>' +
      '<p style="color:#8b93ab;font-size:13px;line-height:1.7;margin:0 0 16px">' +
      '在手机的应用商店里更新「Android System WebView」或「Chrome」，然后重新打开本页。' +
      '（国产 ROM 一般在「设置 → 应用管理 → 系统应用 → Android System WebView」里更新）</p>' +
      '<details style="color:#5f6780;font-size:11px;line-height:1.6;word-break:break-all">' +
      '<summary style="cursor:pointer">技术信息</summary><p style="margin:8px 0 0">' + ua + '</p></details>' +
      '</div>';
    document.body.innerHTML = html;
    document.body.style.margin = '0';
    document.body.style.background = '#0b0d14';
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', render);
  } else {
    render();
  }
})();
