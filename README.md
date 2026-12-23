# Muxic · 自托管多音源音乐服务

> 仓库名 `muxic` = multiplex + music：四个音源并行竞速、择优播放。下面示例里的域名都是占位符。

基于 [musicdl](https://github.com/CharlesPikachu/musicdl) 的在线音乐搜索/试听/下载服务，部署在阿里云 ECS，
音频缓存落 OSS 并经阿里云 CDN 分发，另带一个 Android 壳客户端（WebView + 前台播放服务）。

```
浏览器 / Android APK
   │
   ├─ https://<your-domain>               nginx(443) → FastAPI(127.0.0.1:8791)
   │     ├─ /            首页（服务端渲染 __STATIC_BASE__ 注入）
   │     ├─ /static/*    nginx 直读磁盘（CDN 回源）
   │     ├─ /api/search  多源并行搜索（musicdl）
   │     ├─ /api/stream  本地有缓存 → 302 到 CDN；没有 → 代理上游并边播边缓存
   │     ├─ /api/download 走服务器下发，带正确文件名
   │     └─ /audio/<id>.<ext>  CDN 回源专用（只服务已缓存文件，可从 OSS 恢复）
   │
   └─ https://<your-cdn>                 阿里云 CDN（源站 = 上边的域名）
         ├─ /audio/*  缓存 7 天
         └─ /static/* 缓存 7 天

OSS Bucket `<your-bucket>`（私有，RAM 用户只给该 Bucket 读写）
   └─ audio/<id>.<ext>  本地缓存被 LRU 清掉后可回源恢复
```

## 账号与歌单

- 进入站点先登录（手机号 + 密码），未登录时所有 `/api/*` 返回 401，`/audio/*` 保持公开供 CDN 回源。
- 登录态是 HMAC 签名的 HttpOnly Cookie（30 天），签名密钥存在 SQLite 的 `meta` 表里，重启不掉线。
- 每个账号有自己的歌单；歌单条目只存「歌名/歌手/专辑」，点播放时用 `/api/resolve` 实时搜一次音源
  再播放（所以能跨曲库找到可播版本，不用预先下载）。
- 账号数据在 `/data/music-web/db/app.db`（容器挂载 `/data/db`），`evict()` 只清音频后缀，不会误删库。

账号数据都在 SQLite 里，首次部署用环境变量 `SEED_PHONE` / `SEED_PASS` 建一个初始账号即可。
「我的喜欢」是每个账号默认带的歌单（注册时自动建），首页默认打开它；搜索结果的 ❤ 直接加入/取消。
右上角 ⬇ 按钮可以粘贴网易云歌单链接导入，去重后并入「我的喜欢」（每账号 10 分钟最多 5 次）。

歌单导入（网易云公开接口，`/api/v6/playlist/detail` 只回 10 首，所以用 `trackIds` + `/api/song/detail` 补全）：

```bash
python tools/netease_import.py     # 拉 5 个歌单 -> 去重 -> 按语种拆分 -> data/playlists.json
docker exec music-web python /app/tools/seed_recommend.py   # 灌「推荐 · 90后」
```

## 线上信息

| 项 | 值 |
|---|---|
| 站点 | https://music.example.com （HTTP 自动 301 到 HTTPS） |
| CDN | https://cdn.example.com （源站 music.example.com:443） |
| 证书 | Let's Encrypt，两个域名各一张，certbot 自动续期 |
| ECS | `<your-server>`（Alibaba Cloud Linux 3，4C7G） |
| 服务目录 | `/opt/music-web`（docker compose） |
| 缓存目录 | `/data/music-web/cache`，上限 60 GB，LRU 淘汰 |
| 容器 | `music-web`，host 网络，监听 127.0.0.1:8791 |
| OSS | `<your-endpoint>` / `<your-bucket>` / 前缀 `audio/` |
| 日志 | `docker logs music-web`，json-file 20MB × 3 |

## 部署 / 发布

```bash
# 只发代码（服务器侧重建容器）
bash deploy/deploy.sh

# 完整发布（含 CDN 静态缓存刷新，本机需要 aliyun CLI 已登录）
bash deploy/publish.sh
```

服务器上第一次部署需要：

```bash
mkdir -p /opt/music-web /data/music-web/cache /usr/share/nginx/html/music
# /opt/music-web/.env 存 OSS 凭据与 CDN 开关（见下）
docker compose up -d --build
```

## 环境变量（/opt/music-web/.env）

```
OSS_ENABLED=1
OSS_BUCKET=<your-bucket>
OSS_ENDPOINT=<your-endpoint>
OSS_KEY_ID=<RAM 用户 musicweb 的 AK>
OSS_KEY_SECRET=<...>
CDN_BASE=https://cdn.example.com
CDN_STATIC_BASE=https://cdn.example.com/static
MUSIC_SOURCES=netease,kuwo,qq,migu
SEARCH_SIZE=15
SEARCH_TIMEOUT=25
CACHE_MAX_GB=60
```

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/login` | `{phone,password}`，成功后种 Cookie；同号 10 分钟内失败 8 次后限流 |
| POST | `/api/register` | `{phone,password}` 注册（手机号校验、同 IP 每小时 5 次、新号自动建「我的收藏」） |
| POST | `/api/logout` | 清 Cookie |
| GET | `/api/me` | 当前账号 + 歌单列表（含歌曲数） |
| GET | `/api/playlists/{id}` | 歌单全部歌曲 |
| POST | `/api/playlists/{id}/add` | `{items:[{sid,name,singers,...}]}` 批量加歌，按 歌名+歌手 判重（忽略全半角/空格/大小写），返回 `{added,skipped}` |
| POST | `/api/playlists/{id}/copy` | `{from,rows:[行id]}` 从另一个歌单整行复制（sid/歌词原样带走），同样判重 |
| POST | `/api/import` | `{url}` 导入网易云歌单（异步任务），返回 `{job}` |
| GET | `/api/import/{job}` | 任务状态 `{status,added,total,name,error}` |
| GET | `/api/likes` | 当前账号「我的喜欢」的全部 key（归一化 歌名+歌手） |
| POST | `/api/likes/toggle` | `{name,singers,sid}` 加入/取消喜欢，返回 `{liked}` |
| DELETE | `/api/playlists/{id}/songs/{row}` | 从歌单移除 |
| POST | `/api/resolve` | `{row,name,singers,exclude?}` 匹配可播音源，`exclude` 用于换源重试 |
| GET | `/api/health` | 存活 + 源列表 + 缓存状态 |
| GET | `/api/search?q=&sources=&limit=` | 搜索，返回归一化结果（含 id、码率、封面） |
| GET | `/api/stream/{id}` | 试听：本地缓存 → 302 CDN；否则代理上游并落盘（断流后续传） |
| GET | `/api/download/{id}` | 下载，带 `Content-Disposition` 文件名 |
| GET | `/api/stats` | 缓存文件数/体积/OSS/CDN 状态 |
| POST | `/api/warm/{id}` | 后台整首预热（播放器点击时调用） |
| GET | `/audio/{id}.{ext}` | CDN 回源口，只服务已缓存文件，缺失时从 OSS 恢复 |
| POST | `/api/mcp/code` | 生成 MCP 一次性配对码（登录态，10 分钟、用一次） |
| POST | `/api/mcp/pair` | `{code,name?}` 配对码换 token（公开接口，按 IP 限流） |
| POST | `/api/mcp/token` | 登录态直接生成 token（客户端只能填 header 时用） |
| GET | `/api/mcp/tokens` | 当前账号已配对的客户端 |
| DELETE | `/api/mcp/tokens/{id}` | 撤销某个 token |

## MCP（让 AI 管理歌单）

线上入口 `https://music.example.com/mcp/`，Streamable HTTP + Bearer token。

1. 登录网页，右上角 **MCP** 图标 → **生成配对码**（8 位，10 分钟、只能用一次）。
2. 把配对码交给 agent/脚本换 token：`POST /api/mcp/pair {"code":"ABCD2345"}`；
   客户端只能填 header 的话，直接点 **直接生成 token**，把 `mcp_...` 粘进配置。
3. 客户端配置（示例）：

```json
{"mcpServers": {"muxic": {
  "url": "https://music.example.com/mcp/",
  "headers": {"Authorization": "Bearer mcp_xxx"}
}}}
```

工具：`list_playlists` / `list_songs` / `search_songs` / `create_playlist` /
`add_songs` / `copy_songs` / `remove_songs`，全部按 uid 隔离，单次批量上限 200 行。
没带 token 的请求直接 401；token 只存 sha256，泄露后网页里一键撤销。

## 界面结构（移动端，参考网易云版式）

底部四 Tab：**首页 / 搜索 / 歌单 / 我的**，迷你播放器贴在 Tab 上方。

- **首页**：问候语 + 三张卡（每日推荐＝按日期种子从「我的喜欢」抽 30 首、我的喜欢、心动模式＝随机）
  + 我的歌单网格（封面取歌单第一首歌的专辑图）+ 最近播放（localStorage 最近 30 首）+ 全部/清空
- **搜索**：原搜索页，结果行尾 ❤ 直接收藏
- **歌单**：歌单条横向滚动 + 列表 + 批量管理
- **我的**：账号、导入歌单、新建歌单、退出

桌面端不显示 Tab 条，首页同样可用。

参考的开源播放器：YesPlayMusic（MIT，Vue3）、music-you（MIT）、Vue-mmPlayer —— 版式都可借鉴，
但它们的前端都把后端写死成 NeteaseCloudMusicApi，换成 musicdl 要重写数据层，所以只照版式自建。

## 客户端（Android）

`android/` 下是自包含的 WebView 壳，不依赖 Gradle/AndroidX：

- 加载 `https://music.example.com`，JS/DOM Storage/媒体自动播放全开
- 外链跳系统浏览器；下载交给 `DownloadManager`
- 网页通过 `window.MusicHost.setPlaying(bool)` 通知原生，原生起 `PlaybackService`
  （前台服务 + 常驻通知），避免后台播放被系统回收
- `MusicHost.isWifi()` 查当前是不是连着 Wi-Fi；网页初始化完成后只要在 Wi-Fi 下就自动开播
  （接着上次的队列/进度，没有存档就放「每日推荐」），蜂窝网络仍只在「上次正在放 + 6 小时内」续播
- 返回键优先网页后退

构建：

```bash
cd android
ANDROID_SDK=G:/ai/music/android-sdk/sdk JAVA_HOME="G:\ai\music\jdk-17.0.21.1+2" python build.py
# 产物 build/music-square-1.0.0.apk
```

签名密钥 `android/keystore.jks`（口令走环境变量 `KS_PASS`，不入仓库）。**这个 keystore 要自己备份**，
换签名会导致已安装用户无法覆盖升级。

## 已知限制 / 注意事项

- **版权**：musicdl 是 PolyForm Noncommercial 协议，仓库明确写了不得镜像分发受版权保护的内容。
  本站把音频缓存进 OSS 并经 CDN 对外分发，属于「对外提供下载」，公开访问意味着任何人对该内容负责；
  小米/网易等权利方投诉会导致域名与 OSS 被处置。仅作个人学习用途时建议加访问控制。
- **播放源质量**：各平台返回的链接会过期（酷我约几小时），首播失败时前端会自动跳下一首；
  重新搜索即可拿到新链接。酷我的 `.mgg` 是加密封装，已在搜索层过滤。
- **酷狗**实测 47s 才返回且 0 条，默认不启用（`MUSIC_SOURCES` 可加）。
- **搜索结果存内存**：容器重启后 `/api/stream/{id}` 会返回 410（磁盘上有缓存则照常播放），需要重新搜索。
- **歌单播放要先匹配音源**：点一首歌会先搜（约 3–4s），期间显示「正在匹配音源」；结果写回该行，下一首会自动预解析。
- **队列跟随列表**：从歌单/搜索结果点播放，整个列表都会进队列，上一首/下一首在列表内走。
- **循环模式**：底部左侧按钮切换 列表循环（默认）/ 单曲循环 / 随机播放，选择记在 localStorage。
- **随机播放是伪随机**：进随机模式时按「当前这首 + 一个 seed」洗出一整轮固定顺序（`musicShuffleOrder`），
  所以「下一首 / 预热后面 3 首 / 提前测 R128」都按真实播放顺序来；以前每首现抽 `Math.random()`，预取等于瞎猜。
  进随机、换队列、刷新恢复都会重新洗一轮；上一首/下一首也走这条顺序。
- 播放卡住 20s 没出数据会自动换一次源重试，再不行跳下一首。
- **下一首预热**：开播即解析下一首；剩 30 秒时再拉下一首的第一块就主动断开——
  服务端会因此把整首续传落盘并推 OSS，切歌时直接命中缓存/CDN，几乎无感。
- **边播边缓存**：`/api/stream` 边转发边写 `.part`；浏览器只缓冲一段就断开时，服务端把已下的字节留住，
  后台用 `Range: bytes=<已有>-` 续传补齐，落盘后自动传 OSS。下次同一首歌直接 302 到 CDN，不再回源。
  （日志里能看到 `[resume] xxx.flac cached (25M)`）
- **CDN 证书**是手动上传的 Let's Encrypt 证书，90 天后需要重新上传
  （`certbot renew` 会更新服务器上的证书，但 CDN 侧不会自动同步）。
- 静态资源带 `?v=<hash>` 版本号；CDN 若忽略查询参数，靠 `deploy/publish.sh` 的刷新兜底。

## 前端能力速查（2026-12 改版）

- **搜索**：顶栏最右侧放大镜 → 独立搜索层（`#searchlayer`），内含最近搜索（localStorage `msearch-history`）与「从喜欢的歌曲开始」。层内搜索完成后关闭浮层，结果直接落在当前页。
- **播放详情**：`#np` 默认「歌词」视图，`#detailMode` / `#lyricToggle` 切「封面」。歌词来自 `/api/lyrics/{sid}`（来源 sid，缺失时按歌名回查），LRC 由 `app/lyrics.py` 解析，播放时二分查找高亮并自动居中。
- **进度环**：迷你播放键 `#play` 内含 `#playring`（`pathLength=100`，改 `stroke-dashoffset`），随 `timeupdate` 更新。
- **Pad / 桌面**：`@media (min-width:861px)` 起详情页为「左封面 + 右歌词」两栏；1024–1279px 额外压缩侧栏到 76px。
- **Android 桥**（`MusicHost`）：`setPlaying(bool)`、`setMeta(title, artist, cover, durationSeconds)`、`setProgress(positionSeconds, durationSeconds)`、`isWifi()`，原生侧据此更新 MediaSession 元数据、封面大图与通知进度条；`isWifi()` 不存在时（老版本壳）网页退回 `navigator.connection.type === 'wifi'`。

## 家庭 K 歌（KTV）

KTV 已拆分为独立项目 `G:\ai\ktv`（电视 / 手机遥控 / 评分），不在本服务内。
