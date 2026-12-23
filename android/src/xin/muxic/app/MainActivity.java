package xin.muxic.app;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

public class MainActivity extends Activity {

    static final String HOST = "music.example.com";   // 改成你自己的域名
    static final String HOME = "https://" + HOST + "/";
    static MainActivity INSTANCE;
    private WebView web;
    private NativePlayer nativePlayer;
    private boolean destroyed = false;
    private boolean playing = false;
    private boolean serviceStarted = false;
    private int autoRetry = 0;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        INSTANCE = this;
        Window w = getWindow();
        w.setStatusBarColor(Color.parseColor("#080a11"));
        w.setNavigationBarColor(Color.parseColor("#080a11"));

        web = new WebView(this);
        web.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        web.setBackgroundColor(Color.parseColor("#080a11"));

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setSupportZoom(false);
        s.setAllowFileAccess(false);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                // 播放音频命中本地缓存就直接回文件；未命中则边播边写缓存
                return AudioCache.intercept(MainActivity.this, r);
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, android.webkit.WebResourceError e) {
                if (r != null && r.isForMainFrame()) {
                    showOffline(v);
                }
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                String host = u.getHost();
                if (host != null && (host.equals(HOST) || host.endsWith("." + HOST))) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                } catch (Exception ignored) { }
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        web.addJavascriptInterface(new HostBridge(), "MusicHost");
        nativePlayer = new NativePlayer(this);

        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String ua, String cd, String mime, long len) {
                try {
                    DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
                    r.addRequestHeader("User-Agent", ua);
                    String cookie = CookieManager.getInstance().getCookie(url);
                    if (cookie != null) r.addRequestHeader("Cookie", cookie);
                    if (cd != null) r.addRequestHeader("Content-Disposition", cd);
                    r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS,
                            android.webkit.URLUtil.guessFileName(url, cd, mime));
                    DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                    if (dm != null) dm.enqueue(r);
                    toast("已加入下载队列");
                } catch (Exception e) {
                    toast("下载失败：" + e.getMessage());
                }
            }
        });

        setContentView(web);
        AudioCache.init(this);
        askNotificationPermission();
        web.loadUrl(HOME);
    }

    /** DNS/网络抖动时给一个友好页 + 3 秒自动重试，而不是甩一张 Chromium 错误页 */
    private void showOffline(WebView v) {
        autoRetry = Math.min(autoRetry + 1, 4);
        int delay = autoRetry >= 4 ? 0 : (autoRetry == 1 ? 3 : autoRetry == 2 ? 6 : 12);
        String hint = delay == 0 ? "网络好像不太稳定，可以手动重试" : delay + " 秒后自动重试…";
        String script = delay == 0 ? ""
                : "<script>var n=" + delay + ";setInterval(function(){n--;var e=document.getElementById('s');"
                  + "if(n<=0){location.replace('" + HOME + "?r='+Date.now());return;}"
                  + "e.textContent=n+' 秒后自动重试…';},1000);</script>";
        String html = "<!doctype html><html><head><meta charset='utf-8'>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                + "<style>body{margin:0;height:100vh;display:grid;place-items:center;background:#080a11;"
                + "color:#eef1f8;font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif}"
                + ".b{text-align:center;padding:24px}.i{font-size:54px;color:#f5c84c}"
                + "h2{font-size:17px;margin:14px 0 6px}p{color:#8b93ab;font-size:13px;margin:0 0 18px}"
                + "a{display:inline-block;padding:10px 22px;border-radius:10px;color:#1a1206;font-weight:600;"
                + "text-decoration:none;background:linear-gradient(135deg,#f5c84c,#ff8a5b)}</style></head>"
                + "<body><div class='b'><div class='i'>♪</div><h2>连不上服务器</h2>"
                + "<p id='s'>" + hint + "</p>"
                + "<a href='" + HOME + "?r=" + System.currentTimeMillis() + "'>立即重试</a></div>"
                + script + "</body></html>";
        v.loadDataWithBaseURL(HOME, html, "text/html", "utf-8", null);
    }

    private void askNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            if (checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 1);
            }
        }
    }

    void toast(String msg) {
        runOnUiThread(new Runnable() {
            public void run() {
                Toast.makeText(MainActivity.this, msg, Toast.LENGTH_SHORT).show();
            }
        });
    }

    void setPlaying(boolean on) {
        if (on == playing) return;
        playing = on;
        Intent i = new Intent(this, PlaybackService.class);
        if (on && !serviceStarted) {
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(i);
            else startService(i);
            serviceStarted = true;
        }
        PlaybackService.setPlayingState(on);
    }

    /** 锁屏/通知栏按下的动作，转发给 WebView 里的播放器 */
    static void sendCmd(final String cmd) {
        final MainActivity a = INSTANCE;
        if (a == null || a.web == null) return;
        a.runOnUiThread(new Runnable() {
            public void run() {
                try {
                    a.web.evaluateJavascript(
                            "window.__hostCmd&&window.__hostCmd('" + cmd + "')", null);
                } catch (Exception ignored) { }
            }
        });
    }

    public class HostBridge {
        @JavascriptInterface
        public void setPlaying(final boolean on) {
            runOnUiThread(new Runnable() {
                public void run() { MainActivity.this.setPlaying(on); }
            });
        }

        @JavascriptInterface
        public void setMeta(final String title, final String artist, final String cover, final int duration) {
            runOnUiThread(new Runnable() {
                public void run() { PlaybackService.setMeta(title, artist, cover, duration); }
            });
        }

        @JavascriptInterface
        public void setProgress(final int position, final int duration) {
            runOnUiThread(new Runnable() {
                public void run() { PlaybackService.setProgress(position, duration); }
            });
        }

        @JavascriptInterface
        public void prefetch(final String url) {
            AudioCache.prefetch(MainActivity.this, url);
        }

        @JavascriptInterface
        public String cacheInfo() {
            return AudioCache.cacheInfo();
        }

        @JavascriptInterface
        public void clearCache() {
            AudioCache.clear();
        }

        @JavascriptInterface
        public void toastMsg(final String msg) {
            toast(msg);
        }

        @JavascriptInterface
        public void playerLoad(final String url, final boolean autoplay) {
            runOnUiThread(new Runnable() {
                public void run() { if (nativePlayer != null) nativePlayer.load(url, autoplay); }
            });
        }

        @JavascriptInterface
        public void playerPlay() {
            runOnUiThread(new Runnable() {
                public void run() { if (nativePlayer != null) nativePlayer.play(); }
            });
        }

        @JavascriptInterface
        public void playerPause() {
            runOnUiThread(new Runnable() {
                public void run() { if (nativePlayer != null) nativePlayer.pause(); }
            });
        }

        @JavascriptInterface
        public void playerSeekTo(final int ms) {
            runOnUiThread(new Runnable() {
                public void run() { if (nativePlayer != null) nativePlayer.seekTo(ms); }
            });
        }

        @JavascriptInterface
        public void playerSetVolume(final float volume) {
            runOnUiThread(new Runnable() {
                public void run() { if (nativePlayer != null) nativePlayer.setVolume(volume); }
            });
        }

        @JavascriptInterface
        public void playerStop() {
            runOnUiThread(new Runnable() {
                public void run() { if (nativePlayer != null) nativePlayer.stop(); }
            });
        }

        @JavascriptInterface
        public String playerState() {
            return nativePlayer == null ? "{}" : nativePlayer.stateJson();
        }

        @JavascriptInterface
        public String deviceKey() {
            // ANDROID_ID：卸载重装不变（Android 8+ 按签名+用户+设备派生），
            // 且别的应用读不到我们这个值，可以当设备凭据用。
            try {
                String id = Settings.Secure.getString(getContentResolver(), Settings.Secure.ANDROID_ID);
                return id == null ? "" : id;
            } catch (Exception e) {
                return "";
            }
        }

        @JavascriptInterface
        public boolean isWifi() {
            // 「连着 Wi-Fi 打开 App 就自动开播」用：活动网络必须是 Wi-Fi 且能上网，不认蜂窝数据
            try {
                android.net.ConnectivityManager cm =
                        (android.net.ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
                if (cm == null) return false;
                android.net.Network net = cm.getActiveNetwork();
                if (net == null) return false;
                android.net.NetworkCapabilities cap = cm.getNetworkCapabilities(net);
                return cap != null
                        && cap.hasTransport(android.net.NetworkCapabilities.TRANSPORT_WIFI)
                        && cap.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_INTERNET);
            } catch (Exception e) {
                return false;
            }
        }

        @JavascriptInterface
        public String version() {
            return "1.11.4";
        }
    }

    @Override
    public boolean onKeyDown(int code, KeyEvent e) {
        if (code == KeyEvent.KEYCODE_BACK && web != null && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(code, e);
    }

    @Override
    protected void onPause() {
        super.onPause();
        // 播放中不冻结 WebView：onPause() 会停掉 JS 计时器，自动切歌/兜底逻辑就断了
        if (web != null && !playing) web.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) {
            web.onResume();
            web.resumeTimers();
        }
    }

    /** 原生播放器把状态推回页面；调用点都在主线程。 */
    void emitPlayerEvent(String json) {
        if (destroyed || web == null) return;
        web.evaluateJavascript("window.__nativePlayerEvent&&window.__nativePlayerEvent(" + json + ")", null);
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        if (nativePlayer != null) nativePlayer.release();
        stopService(new Intent(this, PlaybackService.class));
        serviceStarted = false;
        if (INSTANCE == this) INSTANCE = null;
        if (web != null) {
            web.loadUrl("about:blank");
            web.destroy();
        }
        super.onDestroy();
    }
}
