package xin.muxic.app;

import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.webkit.CookieManager;

import java.io.File;
import java.util.HashMap;
import java.util.Map;

/**
 * 原生播放器：WebView 页面里 &lt;audio&gt; 的替身。
 *
 * 换掉 WebView 播放的两个原因：
 *  1) Chromium 会把 shouldInterceptRequest 返回的流按请求 Range 再 seek 一次，
 *     206 切片于是被二次跳过，音频错位成持续噪声（见 AudioCache.serve 注释）；
 *  2) &lt;audio&gt; 进坏状态时不抛 error，页面没有任何自愈入口。
 * 原生 MediaPlayer 有 onError/onCompletion，也能自己管音频焦点。
 *
 * 页面侧用 MusicHost.player* 控制本类，本类用 window.__nativePlayerEvent(json) 回推状态。
 */
final class NativePlayer {

    private static final String TAG = "MusicNativePlayer";
    private static final int IDLE = 0, PREPARING = 1, READY = 2, PLAYING = 3, PAUSED = 4, ENDED = 5, ERROR = 6;

    private final Context app;
    private final Handler main = new Handler(Looper.getMainLooper());
    private MediaPlayer mp;
    private AudioManager am;
    private String srcUrl = "";
    private long durationMs = 0;
    private long lastPos = 0;
    private int state = IDLE;
    private int errorCode = 0;
    private float baseVolume = 1f;
    private float duck = 1f;
    private boolean pendingPlay = false;
    private boolean resumeOnGain = false;

    /** 250ms 推一次进度：页面用它走进度条和歌词，锁屏/通知栏仍由页面每秒上报。 */
    private final Runnable ticker = new Runnable() {
        @Override public void run() {
            if (state != PLAYING) return;
            if (mp != null) {
                try { lastPos = mp.getCurrentPosition(); } catch (Exception ignored) { }
            }
            emit();
            main.postDelayed(this, 250);
        }
    };

    private final AudioManager.OnAudioFocusChangeListener focus = new AudioManager.OnAudioFocusChangeListener() {
        @Override public void onAudioFocusChange(int change) {
            if (change == AudioManager.AUDIOFOCUS_LOSS) {
                resumeOnGain = false;
                pause();
                abandonFocus();
            } else if (change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) {
                resumeOnGain = state == PLAYING;
                pause();
            } else if (change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK) {
                // 导航播报：只压音量，不暂停，也不改状态
                duck = 0.2f;
                applyVolume();
            } else if (change == AudioManager.AUDIOFOCUS_GAIN) {
                duck = 1f;
                applyVolume();
                if (resumeOnGain) { resumeOnGain = false; play(); }
            }
        }
    };

    NativePlayer(Context ctx) {
        app = ctx.getApplicationContext();
    }

    /* ---------------- 页面调用 ---------------- */

    void load(String url, boolean autoplay) {
        srcUrl = url == null ? "" : url;
        pendingPlay = autoplay;
        dropPlayer();
        errorCode = 0;
        lastPos = 0;
        durationMs = 0;
        if (srcUrl.isEmpty()) { setState(IDLE); return; }
        setState(PREPARING);
        try {
            MediaPlayer p = new MediaPlayer();
            p.setAudioAttributes(new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build());
            File local = localFile(srcUrl);
            if (local != null) {
                try { local.setLastModified(System.currentTimeMillis()); } catch (Exception ignored) { }
                Log.i(TAG, "load local " + local.getName());
                p.setDataSource(local.getAbsolutePath());
            } else {
                String abs = AudioCache.absolute(srcUrl);
                Log.i(TAG, "load http " + abs);
                p.setDataSource(app, Uri.parse(abs), headers(abs));
            }
            p.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                @Override public void onPrepared(MediaPlayer player) {
                    durationMs = Math.max(0, player.getDuration());
                    setState(READY);
                    if (pendingPlay) play();
                }
            });
            p.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                @Override public void onCompletion(MediaPlayer player) {
                    lastPos = durationMs;
                    setState(ENDED);
                }
            });
            p.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                @Override public boolean onError(MediaPlayer player, int what, int extra) {
                    Log.w(TAG, "media error what=" + what + " extra=" + extra + " url=" + srcUrl);
                    // 页面把 code=2 当网络抖动先原地重试一次，其余走换源
                    errorCode = (extra == MediaPlayer.MEDIA_ERROR_IO
                            || extra == MediaPlayer.MEDIA_ERROR_TIMED_OUT) ? 2 : 4;
                    setState(ERROR);
                    return true;
                }
            });
            mp = p;
            applyVolume();
            p.prepareAsync();
        } catch (Exception e) {
            Log.w(TAG, "load failed: " + e);
            errorCode = 4;
            setState(ERROR);
        }
    }

    void play() {
        if (state == PREPARING) { pendingPlay = true; return; }
        if (mp == null) return;
        if (!requestFocus()) return;
        try {
            mp.start();
            pendingPlay = false;
            setState(PLAYING);
        } catch (Exception e) {
            Log.w(TAG, "start failed: " + e);
            errorCode = 4;
            setState(ERROR);
        }
    }

    void pause() {
        pendingPlay = false;
        if (mp == null || state != PLAYING) return;
        try { mp.pause(); lastPos = mp.getCurrentPosition(); } catch (Exception ignored) { }
        setState(PAUSED);
    }

    void seekTo(int ms) {
        if (mp == null) return;
        long target = Math.max(0, ms);
        if (durationMs > 0 && target > durationMs) target = durationMs;
        try { mp.seekTo((int) target); } catch (Exception ignored) { }
        lastPos = target;
        emit();
    }

    void setVolume(float v) {
        baseVolume = Math.max(0f, Math.min(1f, v));
        applyVolume();
    }

    void stop() {
        pendingPlay = false;
        dropPlayer();
        abandonFocus();
        lastPos = 0;
        durationMs = 0;
        errorCode = 0;
        setState(IDLE);
    }

    void release() {
        pendingPlay = false;
        main.removeCallbacks(ticker);
        dropPlayer();
        abandonFocus();
    }

    /** 任意线程可调：只读缓存字段，不碰 MediaPlayer。 */
    String stateJson() {
        return "{\"state\":\"" + stateName() + "\",\"pos\":" + lastPos
                + ",\"dur\":" + durationMs + ",\"err\":" + errorCode + "}";
    }

    /* ---------------- 内部 ---------------- */

    private void dropPlayer() {
        main.removeCallbacks(ticker);
        if (mp != null) {
            try { mp.reset(); } catch (Exception ignored) { }
            try { mp.release(); } catch (Exception ignored) { }
            mp = null;
        }
    }

    private void setState(int s) {
        state = s;
        main.removeCallbacks(ticker);
        if (s == PLAYING) main.postDelayed(ticker, 250);
        emit();
    }

    private void emit() {
        MainActivity a = MainActivity.INSTANCE;
        if (a != null) a.emitPlayerEvent(stateJson());
    }

    private String stateName() {
        switch (state) {
            case PREPARING: return "preparing";
            case READY: return "ready";
            case PLAYING: return "playing";
            case PAUSED: return "paused";
            case ENDED: return "ended";
            case ERROR: return "error";
            default: return "idle";
        }
    }

    private static File localFile(String url) {
        String sid = AudioCache.sidFromUrl(url);
        if (sid == null) return null;
        return AudioCache.find(sid);
    }

    private static Map<String, String> headers(String abs) {
        Map<String, String> h = new HashMap<>();
        h.put("User-Agent", "Mozilla/5.0");
        h.put("Referer", MainActivity.HOME);
        try {
            String ck = CookieManager.getInstance().getCookie(abs);
            if (ck != null && !ck.isEmpty()) h.put("Cookie", ck);
        } catch (Exception ignored) { }
        return h;
    }

    private AudioManager audioManager() {
        if (am == null) am = (AudioManager) app.getSystemService(Context.AUDIO_SERVICE);
        return am;
    }

    @SuppressWarnings("deprecation")
    private boolean requestFocus() {
        AudioManager m = audioManager();
        if (m == null) return true;
        int r = m.requestAudioFocus(focus, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN);
        return r == AudioManager.AUDIOFOCUS_REQUEST_GRANTED;
    }

    @SuppressWarnings("deprecation")
    private void abandonFocus() {
        AudioManager m = audioManager();
        if (m != null) m.abandonAudioFocus(focus);
    }

    private void applyVolume() {
        float v = baseVolume * duck;
        if (mp != null) {
            try { mp.setVolume(v, v); } catch (Exception ignored) { }
        }
    }
}
