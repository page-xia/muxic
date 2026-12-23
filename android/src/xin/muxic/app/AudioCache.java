package xin.muxic.app;

import android.content.Context;
import android.net.Uri;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.MimeTypeMap;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * 播放音频本地缓存：边播边写，第二次播放直接读本地文件。
 *
 * 只缓存完整音频；Range 从非 0 开始、或上游返回部分片段时不缓存，避免存半首歌。
 * 目录在应用私有外部存储（卸载即清理，不需要存储权限）。
 */
final class AudioCache {
    static final long MAX_BYTES = 8L * 1024 * 1024 * 1024;   // 8GB
    private static final String[] AUDIO_EXTS = {"flac", "mp3", "m4a", "aac", "wav", "ogg", "ape", "wma"};

    private static File dir;
    private static final Map<String, File> index = new ConcurrentHashMap<>();
    private static final Set<String> active = Collections.synchronizedSet(new HashSet<String>());
    private static final Set<String> queued = Collections.synchronizedSet(new HashSet<String>());
    private static final ExecutorService prefetchPool = Executors.newSingleThreadExecutor();

    private AudioCache() { }

    static void init(Context ctx) {
        File base = ctx.getExternalFilesDir(null);
        if (base == null) base = ctx.getFilesDir();
        if (base == null) return;
        dir = new File(base, "audio-v3");
        if (!dir.exists()) dir.mkdirs();
        // 旧版播放缓存可能混进过只下到几秒就转正的文件；新版本换目录，旧目录后台清理
        for (String oldName : new String[]{"audio", "audio-v2"}) {
            File legacy = new File(base, oldName);
            if (legacy.exists()) {
                final File oldDir = legacy;
                new Thread(new Runnable() {
                    @Override public void run() { deleteTree(oldDir); }
                }, "audio-cache-cleanup").start();
            }
        }
        index.clear();
        File[] files = dir.listFiles();
        if (files != null) {
            for (File f : files) {
                String sid = sidOf(f.getName());
                if (sid != null) index.put(sid, f);
            }
        }
        trim();
    }

    static String mimeOf(String ext) {
        if (ext == null) return "application/octet-stream";
        String e = ext.toLowerCase(Locale.US);
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(e);
        if (mime != null) return mime;
        if ("flac".equals(e)) return "audio/flac";
        if ("mp3".equals(e)) return "audio/mpeg";
        if ("m4a".equals(e)) return "audio/mp4";
        if ("aac".equals(e)) return "audio/aac";
        if ("wav".equals(e)) return "audio/wav";
        if ("ogg".equals(e)) return "audio/ogg";
        return "application/octet-stream";
    }

    private static boolean isAudioExt(String ext) {
        if (ext == null) return false;
        for (String e : AUDIO_EXTS) if (e.equalsIgnoreCase(ext)) return true;
        return false;
    }

    private static String sidOf(String name) {
        int dot = name.lastIndexOf('.');
        if (dot <= 0) return null;
        String sid = name.substring(0, dot);
        String ext = name.substring(dot + 1);
        if (!isAudioExt(ext)) return null;
        if (sid.length() < 8 || sid.length() > 64) return null;
        for (int i = 0; i < sid.length(); i++) {
            char c = sid.charAt(i);
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'))) return null;
        }
        return sid;
    }

    static File find(String sid) {
        File f = index.get(sid);
        if (f != null && f.exists() && f.length() > 0 && looksAudio(f)) return f;
        if (f != null) {
            index.remove(sid);
            f.delete();
        }
        return null;
    }

    /** 本地文件头必须是浏览器能放的音频；旧版本可能把加密容器/坏文件缓存下来。 */
    private static boolean looksAudio(File f) {
        if (f == null || !f.isFile() || f.length() < 4) return false;
        byte[] h = new byte[8];
        int n;
        try (FileInputStream in = new FileInputStream(f)) {
            n = in.read(h);
        } catch (IOException e) {
            return false;
        }
        if (n < 4) return false;
        if (h[0] == 'I' && h[1] == 'D' && h[2] == '3') return true;
        if ((h[0] == 'f' && h[1] == 'L' && h[2] == 'a' && h[3] == 'C')
                || (h[0] == 'O' && h[1] == 'g' && h[2] == 'g' && h[3] == 'S')
                || (h[0] == 'R' && h[1] == 'I' && h[2] == 'F' && h[3] == 'F')
                || (h[0] == 'M' && h[1] == 'A' && h[2] == 'C' && h[3] == ' ')
                || (h[0] == 'F' && h[1] == 'O' && h[2] == 'R' && h[3] == 'M')) return true;
        if (n >= 8 && h[4] == 'f' && h[5] == 't' && h[6] == 'y' && h[7] == 'p') return true;
        return (h[0] & 0xFF) == 0xFF && ((h[1] & 0xE0) == 0xE0);
    }

    static String cacheInfo() {
        long used = 0;
        File[] files = dir == null ? null : dir.listFiles();
        if (files != null) for (File f : files) used += f.length();
        return used + "/" + MAX_BYTES;
    }

    static void clear() {
        File[] files = dir == null ? null : dir.listFiles();
        if (files != null) for (File f : files) f.delete();
        index.clear();
    }

    /** shouldInterceptRequest 的入口；返回 null 表示交给 WebView 正常走网络。 */
    static WebResourceResponse intercept(Context ctx, WebResourceRequest request) {
        if (request == null || !"GET".equalsIgnoreCase(request.getMethod())) return null;
        Uri uri = request.getUrl();
        if (uri == null) return null;
        String host = uri.getHost();
        String path = uri.getPath();
        if (host == null || path == null) return null;

        String sid = null;
        String ext = null;
        if (path.startsWith("/api/stream/") && host.equals(MainActivity.HOST)) {
            sid = path.substring("/api/stream/".length());
            int slash = sid.indexOf('/');
            if (slash >= 0) sid = sid.substring(0, slash);
        } else if (path.startsWith("/audio/") || path.startsWith("/audio-eq/")) {
            String name = path.substring(path.lastIndexOf('/') + 1);
            int dot = name.lastIndexOf('.');
            if (dot > 0) {
                sid = name.substring(0, dot);
                ext = name.substring(dot + 1);
            }
        }
        if (sid == null || !isHex(sid)) return null;

        File cached = find(sid);
        if (cached != null) return serve(cached);

        // 未缓存时交给 WebView 直连网络。旧版在这里包一层 Tee 边播边写，
        // 部分机型/FLAC 会在几秒后断流并触发“这个源放不了”；缓存改由 prefetch 后台整首下载。
        return null;
    }

    /** JS 预热下一首时调用：单线程慢慢下到本地，不和当前播放抢并发。 */
    static void prefetch(Context ctx, String url) {
        if (ctx == null || url == null || dir == null) return;
        // 页面传进来的是 /api/stream/xxx 相对路径，HttpURLConnection 要求绝对 URL，
        // 不补协议前缀会直接 MalformedURLException 且被 catch 吞掉 —— 预热永远不生效。
        final String abs = absolute(url);
        final String sid = sidFromUrl(abs);
        if (sid == null || find(sid) != null) return;
        if (!queued.add(sid)) return;
        final Context app = ctx.getApplicationContext();
        prefetchPool.execute(new Runnable() {
            @Override public void run() {
                try { prefetchNow(app, abs, sid); } finally { queued.remove(sid); }
            }
        });
    }

    /** 把页面给的相对路径补成绝对 URL（同 NativePlayer 共用）。 */
    static String absolute(String url) {
        if (url == null || url.isEmpty()) return "";
        if (url.startsWith("//")) return "https:" + url;
        if (url.startsWith("/")) {
            String home = MainActivity.HOME;
            return home.substring(0, home.length() - 1) + url;
        }
        return url;
    }

    static String sidFromUrl(String url) {
        try {
            Uri u = Uri.parse(url);
            String path = u.getPath();
            if (path == null) return null;
            String sid = null;
            if (path.startsWith("/api/stream/")) {
                sid = path.substring("/api/stream/".length());
                int slash = sid.indexOf('/');
                if (slash >= 0) sid = sid.substring(0, slash);
            } else if (path.startsWith("/audio/") || path.startsWith("/audio-eq/")) {
                String name = path.substring(path.lastIndexOf('/') + 1);
                int dot = name.lastIndexOf('.');
                if (dot > 0) sid = name.substring(0, dot);
            }
            return isHex(sid) ? sid : null;
        } catch (Exception e) {
            return null;
        }
    }

    private static void prefetchNow(Context ctx, String url, String sid) {
        if (find(sid) != null) return;
        if (!active.add(sid)) return;
        HttpURLConnection conn = null;
        File part = null;
        try {
            conn = open(url, ctx);
            if (conn.getResponseCode() != 200) return;
            String ctype = conn.getContentType();
            // CDN 对部分对象回 application/octet-stream，不能因此放弃；真正的内容校验靠 looksAudio
            if (ctype != null) {
                String ct = ctype.toLowerCase(Locale.US);
                if (!ct.startsWith("audio/") && !ct.startsWith("application/octet-stream")
                        && !ct.startsWith("binary/")) return;
            }
            String ext = extOf(conn.getURL() == null ? null : conn.getURL().getPath());
            if (ext == null || !isAudioExt(ext)) ext = extFromMime(ctype);
            if (ext == null) return;
            long total = conn.getContentLengthLong();
            if (total <= 0 || total > MAX_BYTES / 2) return;
            File dest = new File(dir, sid + "." + ext);
            if (dest.exists() && dest.length() > 0) { index.put(sid, dest); return; }
            part = new File(dir, sid + "." + ext + ".part");
            InputStream in = conn.getInputStream();
            OutputStream out = new FileOutputStream(part);
            byte[] buf = new byte[64 * 1024];
            long written = 0;
            int n;
            while ((n = in.read(buf)) > 0) {
                out.write(buf, 0, n);
                written += n;
            }
            out.close();
            in.close();
            if (written == total) {
                if (dest.exists()) dest.delete();
                if (part.renameTo(dest)) {
                    if (looksAudio(dest)) {
                        dest.setLastModified(System.currentTimeMillis());
                        index.put(sid, dest);
                        trim();
                    } else {
                        dest.delete();
                    }
                } else {
                    part.delete();
                }
            } else {
                part.delete();
            }
        } catch (Exception e) {
            Log.w("MusicAudioCache", "prefetch failed " + sid + ": " + e);
            if (part != null) part.delete();
        } finally {
            if (conn != null) conn.disconnect();
            active.remove(sid);
        }
    }

    private static boolean isHex(String s) {
        if (s == null || s.length() < 8 || s.length() > 64) return false;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'))) return false;
        }
        return true;
    }

    private static HttpURLConnection open(String url, Context ctx) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(10000);
        c.setReadTimeout(30000);
        c.setInstanceFollowRedirects(true);
        c.setRequestProperty("Accept-Encoding", "identity");
        String cookie = CookieManager.getInstance().getCookie(url);
        if (cookie != null) c.setRequestProperty("Cookie", cookie);
        c.connect();
        return c;
    }

    /**
     * 本地文件直接回给媒体元素。
     *
     * 不能返回 206 切片：WebView 的 AndroidStreamReaderURLLoader 会把请求的 Range
     * 再交给 InputStreamReader::Seek 跳一次（components/embedder_support/android/util/
     * input_stream_reader.cc），它不看响应状态码也不看 Content-Range，于是 206 的 body
     * 被二次跳过 —— 音频流从中间错位，解码出来是持续滋滋声，而 currentTime 照常前进，
     * 没有 error 事件、看门狗也不会触发；缓存的每一首都会走这条路，所以切歌照样滋滋，
     * 只有杀进程重来才恢复。见 chromium 571186732。
     * 统一回 200 整首 + Accept-Ranges，让 WebView 自己 seek（这是 issue 里给的规避方式）。
     */
    private static WebResourceResponse serve(File file) {
        try {
            String mime = mimeOf(extOf(file.getName()));
            long size = file.length();
            file.setLastModified(System.currentTimeMillis());
            Map<String, String> h = new HashMap<>(8);
            h.put("Content-Type", mime);
            h.put("Content-Length", String.valueOf(size));
            h.put("Accept-Ranges", "bytes");
            h.put("Access-Control-Allow-Origin", "*");
            h.put("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges");
            return new WebResourceResponse(mime, null, 200, "OK", h, new FileInputStream(file));
        } catch (Exception e) {
            return null;
        }
    }

    private static String extOf(String path) {
        if (path == null) return null;
        int dot = path.lastIndexOf('.');
        if (dot < 0 || dot == path.length() - 1) return null;
        return path.substring(dot + 1).toLowerCase(Locale.US);
    }

    private static String extFromMime(String mime) {
        if (mime == null) return null;
        String m = mime.toLowerCase(Locale.US);
        if (m.contains("flac")) return "flac";
        if (m.contains("mpeg") || m.contains("mp3")) return "mp3";
        if (m.contains("mp4") || m.contains("m4a")) return "m4a";
        if (m.contains("aac")) return "aac";
        if (m.contains("wav")) return "wav";
        if (m.contains("ogg")) return "ogg";
        return null;
    }

    private static void deleteTree(File f) {
        if (f == null) return;
        File[] files = f.listFiles();
        if (files != null) for (File c : files) deleteTree(c);
        f.delete();
    }

    private static void trim() {
        File[] files = dir == null ? null : dir.listFiles();
        if (files == null) return;
        long total = 0;
        List<File> list = new ArrayList<>();
        long now = System.currentTimeMillis();
        for (File f : files) {
            if (f.getName().endsWith(".part")) {
                if (now - f.lastModified() > 24L * 3600 * 1000) f.delete();
                continue;
            }
            if (!isAudioExt(extOf(f.getName()))) continue;
            total += f.length();
            list.add(f);
        }
        if (total <= MAX_BYTES) return;
        Collections.sort(list, new Comparator<File>() {
            @Override public int compare(File a, File b) {
                return Long.compare(a.lastModified(), b.lastModified());
            }
        });
        for (File f : list) {
            if (total <= MAX_BYTES) break;
            total -= f.length();
            String sid = sidOf(f.getName());
            if (sid != null) index.remove(sid);
            f.delete();
        }
    }

    /** 把网络流边读边写进 .part；读完且长度匹配才转正，否则删掉半截。 */
    private static final class Tee extends FilterInputStream {
        private final OutputStream out;
        private final File part;
        private final File dest;
        private final String sid;
        private final long total;
        private long written;
        private boolean closed;

        Tee(InputStream in, OutputStream out, File part, File dest, String sid, long total) {
            super(in);
            this.out = out;
            this.part = part;
            this.dest = dest;
            this.sid = sid;
            this.total = total;
        }

        @Override public int read() throws IOException {
            if (closed) return -1;
            int b = super.read();
            if (b >= 0) {
                out.write(b);
                written++;
                if (written >= total) finish();
            } else {
                finish();
            }
            return b;
        }

        @Override public int read(byte[] buf, int off, int len) throws IOException {
            if (closed) return -1;
            int n = super.read(buf, off, len);
            if (n > 0) {
                out.write(buf, off, n);
                written += n;
                if (written >= total) finish();
            } else if (n < 0) {
                finish();
            }
            return n;
        }

        private void finish() {
            if (closed) return;
            closed = true;
            try { out.close(); } catch (IOException ignored) { }
            if (written == total && total > 0) {
                if (dest.exists()) dest.delete();
                if (part.renameTo(dest)) {
                    if (looksAudio(dest)) {
                        dest.setLastModified(System.currentTimeMillis());
                        index.put(sid, dest);
                        trim();
                    } else {
                        dest.delete();
                    }
                } else {
                    part.delete();
                }
            } else {
                part.delete();
            }
            active.remove(sid);
        }

        @Override public void close() throws IOException {
            try { super.close(); } catch (IOException ignored) { }
            finish();
        }
    }

    private static final class Limited extends FilterInputStream {
        private long left;
        Limited(InputStream in, long len) { super(in); left = len; }
        @Override public int read() throws IOException {
            if (left <= 0) return -1;
            int b = super.read();
            if (b >= 0) left--;
            return b;
        }
        @Override public int read(byte[] b, int off, int len) throws IOException {
            if (left <= 0) return -1;
            int n = super.read(b, off, (int) Math.min(len, left));
            if (n > 0) left -= n;
            return n;
        }
    }
}