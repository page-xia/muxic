package xin.muxic.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.drawable.Icon;
import android.media.MediaMetadata;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * 前台服务：让 WebView 里的音频在息屏/后台继续播放。
 *
 * 播放器实体在 WebView，这里负责四件事：
 *  1) 前台服务 + 常驻通知，避免进程被系统回收；
 *  2) PARTIAL_WAKE_LOCK：息屏后 CPU 不休眠，JS 计时器和自动切歌才跑得动；
 *  3) WifiLock(high perf)：息屏后 Wi-Fi 不掉速/断流；
 *  4) MediaSession + MediaStyle 通知：锁屏/通知栏可上一首、播放暂停、下一首。
 */
public class PlaybackService extends Service {

    private static final String CHANNEL = "playback";
    private static final String TAG = "MusicPlayback";
    private static final int NOTIFY_ID = 1001;
    private static final String CMD = "xin.muxic.app.CMD";

    static PlaybackService INSTANCE;
    private static String pendingTitle = "";
    private static String pendingArtist = "";
    private static String pendingCover = "";
    private static long pendingDurationMs = 0;
    private static long pendingPositionMs = 0;
    private static boolean pendingPlaying = false;

    private PowerManager.WakeLock wake;
    private WifiManager.WifiLock wifi;
    private MediaSession session;
    private String title = "";
    private String artist = "";
    private String coverUrl = "";
    private long durationMs = 0;
    private long positionMs = 0;
    private Bitmap artwork;
    private boolean playing = true;
    private final ExecutorService coverLoader = Executors.newSingleThreadExecutor();

    /* ---------------- 供 Activity / JS 桥调用 ---------------- */

    /** JS 报告播放状态。暂停时保留服务（可从通知栏恢复），只释放唤醒锁。 */
    static void setPlayingState(boolean on) {
        pendingPlaying = on;
        PlaybackService s = INSTANCE;
        if (s == null) return;
        s.playing = on;
        if (on) s.acquireLocks(); else s.releaseLocks();
        s.refreshNotification();
    }

    /** JS 报告当前曲目，用于锁屏/通知栏显示（标题、歌手、封面、总时长）。 */
    static void setMeta(String t, String a, String cover, int durationSeconds) {
        if (t != null && t.length() > 0) pendingTitle = t;
        pendingArtist = a == null ? "" : a;
        pendingCover = cover == null ? "" : cover;
        pendingDurationMs = Math.max(0, durationSeconds) * 1000L;
        pendingPositionMs = 0;
        PlaybackService s = INSTANCE;
        if (s == null) return;
        if (t != null && t.length() > 0) s.title = t;
        s.artist = a == null ? "" : a;
        s.durationMs = Math.max(0, durationSeconds) * 1000L;
        s.positionMs = 0;
        String next = cover == null ? "" : cover;
        if (!next.equals(s.coverUrl)) {
            s.coverUrl = next;
            s.artwork = null;
            s.loadArtwork(next);
        }
        s.refreshNotification();
    }

    /** JS 每秒上报一次播放进度，通知栏/锁屏进度条靠它走。 */
    static void setProgress(int positionSeconds, int durationSeconds) {
        pendingPositionMs = Math.max(0, positionSeconds) * 1000L;
        if (durationSeconds > 0) pendingDurationMs = durationSeconds * 1000L;
        PlaybackService s = INSTANCE;
        if (s == null) return;
        s.positionMs = Math.max(0, positionSeconds) * 1000L;
        if (durationSeconds > 0) s.durationMs = durationSeconds * 1000L;
        s.refreshNotification();
    }

    private void loadArtwork(final String url) {
        if (url == null || url.isEmpty()) return;
        coverLoader.execute(new Runnable() {
            public void run() {
                HttpURLConnection conn = null;
                InputStream in = null;
                try {
                    // 相对/协议相对封面都要能解析，否则 new URL 直接抛，通知栏永远没图
                    String u = url.startsWith("//") ? "https:" + url
                            : url.startsWith("/") ? MainActivity.HOME + url.substring(1) : url;
                    conn = (HttpURLConnection) new URL(u).openConnection();
                    conn.setConnectTimeout(8000);
                    conn.setReadTimeout(8000);
                    conn.setRequestProperty("User-Agent", "Mozilla/5.0");
                    conn.setRequestProperty("Referer", MainActivity.HOME.substring(0, MainActivity.HOME.length() - 1) + "/");
                    in = conn.getInputStream();
                    Bitmap bmp = BitmapFactory.decodeStream(in);
                    if (bmp != null && coverUrl.equals(url)) {
                        artwork = bmp;
                        refreshNotification();
                    } else if (bmp == null) {
                        Log.w(TAG, "cover decode failed: " + u);
                    }
                } catch (Exception e) {
                    Log.w(TAG, "cover load failed: " + url + " (" + e + ")");
                } finally {
                    try { if (in != null) in.close(); } catch (Exception ignored) { }
                    if (conn != null) conn.disconnect();
                }
            }
        });
    }

    /* ---------------- 生命周期 ---------------- */

    @Override
    public void onCreate() {
        super.onCreate();
        INSTANCE = this;
        title = pendingTitle;
        artist = pendingArtist;
        coverUrl = pendingCover;
        durationMs = pendingDurationMs;
        positionMs = pendingPositionMs;
        playing = pendingPlaying;

        PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
        wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "music:playback");
        wake.setReferenceCounted(false);

        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wm != null) {
            wifi = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "music:wifi");
            wifi.setReferenceCounted(false);
        }

        session = new MediaSession(this, "music");
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { MainActivity.sendCmd("toggle"); }
            @Override public void onPause() { MainActivity.sendCmd("toggle"); }
            @Override public void onSkipToNext() { MainActivity.sendCmd("next"); }
            @Override public void onSkipToPrevious() { MainActivity.sendCmd("prev"); }
            @Override public void onStop() { MainActivity.sendCmd("toggle"); }
        });
        session.setActive(true);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && CMD.equals(intent.getAction())) {
            MainActivity.sendCmd(intent.getStringExtra("cmd"));
        }
        if (playing) acquireLocks(); else releaseLocks();
        startForeground(NOTIFY_ID, buildNotification());
        updateSession();
        if (coverUrl.length() > 0 && artwork == null) loadArtwork(coverUrl);
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        releaseLocks();
        coverLoader.shutdownNow();
        if (session != null) {
            session.setActive(false);
            session.release();
            session = null;
        }
        stopForeground(true);
        INSTANCE = null;
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    /* ---------------- 锁 ---------------- */

    private void acquireLocks() {
        try { if (wake != null && !wake.isHeld()) wake.acquire(); } catch (Exception ignored) { }
        try { if (wifi != null && !wifi.isHeld()) wifi.acquire(); } catch (Exception ignored) { }
    }

    private void releaseLocks() {
        try { if (wake != null && wake.isHeld()) wake.release(); } catch (Exception ignored) { }
        try { if (wifi != null && wifi.isHeld()) wifi.release(); } catch (Exception ignored) { }
    }

    /* ---------------- 通知 ---------------- */

    private PendingIntent cmdIntent(String cmd) {
        Intent i = new Intent(this, PlaybackService.class).setAction(CMD).putExtra("cmd", cmd);
        return PendingIntent.getService(this, cmd.hashCode(), i,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    private Notification buildNotification() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm != null && Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, "播放状态", NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            ch.setSound(null, null);
            nm.createNotificationChannel(ch);
        }

        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        Notification.Action prev = new Notification.Action.Builder(
                Icon.createWithResource(this, android.R.drawable.ic_media_previous), "上一首", cmdIntent("prev")).build();
        Notification.Action toggle = new Notification.Action.Builder(
                Icon.createWithResource(this, playing ? android.R.drawable.ic_media_pause : android.R.drawable.ic_media_play),
                playing ? "暂停" : "播放", cmdIntent("toggle")).build();
        Notification.Action next = new Notification.Action.Builder(
                Icon.createWithResource(this, android.R.drawable.ic_media_next), "下一首", cmdIntent("next")).build();

        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL)
                : new Notification.Builder(this);

        b.setContentTitle(title)
                .setContentText(durationMs > 0 ? formatTime(positionMs) + " / " + formatTime(durationMs) : (playing ? "正在播放" : "已暂停"))
                .setSubText(artist)
                .setSmallIcon(android.R.drawable.ic_media_play)
                .setOngoing(playing)
                .setShowWhen(false)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setContentIntent(open)
                .addAction(prev)
                .addAction(toggle)
                .addAction(next);

        if (artwork != null) b.setLargeIcon(artwork);
        if (durationMs > 0) {
            int max = 1000;
            int value = (int) Math.min(max, Math.max(0, positionMs * max / durationMs));
            b.setProgress(max, value, false);
            b.setWhen(System.currentTimeMillis() - positionMs).setUsesChronometer(playing);
        }

        if (session != null) {
            b.setStyle(new Notification.MediaStyle()
                    .setMediaSession(session.getSessionToken())
                    .setShowActionsInCompactView(0, 1, 2));
        }
        return b.build();
    }

    private String formatTime(long millis) {
        long seconds = Math.max(0, millis / 1000L);
        return String.format(java.util.Locale.US, "%d:%02d", seconds / 60, seconds % 60);
    }

    private void updateSession() {
        if (session == null) return;
        MediaMetadata.Builder meta = new MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE, title)
                .putString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE, title)
                .putString(MediaMetadata.METADATA_KEY_ARTIST, artist)
                .putString(MediaMetadata.METADATA_KEY_ALBUM, artist);
        if (durationMs > 0) meta.putLong(MediaMetadata.METADATA_KEY_DURATION, durationMs);
        if (artwork != null) {
            // 各家 ROM 读的键不一样，两个都塞，封面才不会时有时无
            meta.putBitmap(MediaMetadata.METADATA_KEY_ART, artwork);
            meta.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, artwork);
        }
        session.setMetadata(meta.build());
        session.setPlaybackState(new PlaybackState.Builder()
                .setActions(PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE
                        | PlaybackState.ACTION_PLAY_PAUSE | PlaybackState.ACTION_SKIP_TO_NEXT
                        | PlaybackState.ACTION_SKIP_TO_PREVIOUS | PlaybackState.ACTION_SEEK_TO)
                .setState(playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED,
                        positionMs, playing ? 1f : 0f)
                .build());
    }

    private void refreshNotification() {
        updateSession();
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm != null) nm.notify(NOTIFY_ID, buildNotification());
    }
}
