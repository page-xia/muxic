# 万级并发在线听歌：架构设计与迁移路线

目标：1 万同时在线播放，服务端不成为瓶颈，播放数据面尽量只走 CDN + OSS。
现状基线：单台 4C8G ECS、单 uvicorn worker、SQLite、60GB 本地缓存、CDN 回源到 ECS nginx、源解析同步发生在请求里。

---

## 1. 现状瓶颈（按影响排序）

| # | 瓶颈 | 证据 / 后果 |
|---|------|-------------|
| 1 | CDN 回源打到单台 ECS | CDN 源站是 `music.example.com:443`，miss 时回源 nginx → uvicorn → 本地缓存/OSS。热门新歌一发布，所有边缘同时回源，单机 400Mbps 出口瞬间打满 |
| 2 | 单 uvicorn worker | `--workers 1`，API、流代理、预热、ffmpeg 调度都在一个进程；1k rps 就会排队 |
| 3 | SQLite | 单文件、单写者；歌单/喜欢/指标写入与高频读互相阻塞，无法多副本 |
| 4 | 本地缓存只有 60GB | 约 1,200 首 FLAC；长尾歌曲命中率低，miss 全部压回源 |
| 5 | 解析在请求路径里 | `/api/resolve` 同步搜源 2–9 秒，上游还有频控；并发一高直接雪崩 |
| 6 | 客户端每人预热 3 首 | 1 万在线 = 最多 3 万次 `/api/warm`，是巨大的请求放大 |
| 7 | 音频处理在播放后触发 | R128/ffmpeg 与播放请求争 CPU；应改为入库时一次完成 |
| 8 | 静态资源也走 ECS | 首页/JS/CSS 回源同样占单机带宽 |

结论：**万级并发的核心不是“缓存更大”，而是把数据面（音频字节）从 ECS 彻底挪到 CDN+OSS，把控制面（API/解析/预热）做成无状态、可水平扩展。**

---

## 2. 目标架构

```
                       ┌──────────────┐
   客户端 ──音频/静态──▶│  CDN 边缘     │──miss──▶ OSS（音频/静态，唯一源站）
      │                └──────────────┘
      │ 控制面 HTTPS
      ▼
   SLB / WAF
      │
      ▼
 ┌─────────────┐   ┌────────────┐   ┌──────────────┐
 │ API 副本 ×N │──▶│ Redis      │   │ PostgreSQL   │
 │ (FastAPI)   │   │ 会话/缓存/ │   │ 用户/歌单/   │
 │ 无状态      │   │ 限流/状态  │   │ 曲库/指标    │
 └─────┬───────┘   └────────────┘   └──────┬───────┘
       │ 入队                                  │
       ▼                                       │
 ┌─────────────┐   搜源/下载/转码/上传          │
 │ Worker 池 ×N│──────────────────────────────┘
 │ 解析/预热/  │──▶ OSS ──▶ CDN 预热
 │ 转码/R128   │
 └─────────────┘
```

原则：

1. **播放字节永不经过 API/ECS**：客户端拿到的播放地址永远是 CDN 地址（或 302 到 CDN）。
2. **API 只做元数据与鉴权**：查询曲库、返回 sid + CDN URL、记录行为；不代理音频。
3. **解析和下载异步化**：请求只负责“确保有人在处理”，不等待搜源/下载完成。
4. **CDN 源站是 OSS**：ECS 只作为回源兜底/管理面，不进入正常数据面。
5. **所有缓存键不可变**：sid = 内容哈希，URL 可长期缓存；静态资源用内容哈希路径。

---

## 3. 关键数据流

### 3.1 热歌（对象已在 OSS）

```
客户端 GET /api/song/{sid}
API: Redis 查 object 状态 → 命中
返回 { sid, cdn_url: https://cdn.../audio/{sid}.{ext}, duration, ... }
客户端直接播放 CDN URL
```

- 每个 sid 的元数据客户端可缓存；同一首歌二次播放 0 次 API 请求。
- CDN 边缘命中时，源站 0 请求。

### 3.2 冷歌（OSS 还没有对象）

```
客户端 POST /api/resolve {name, singers, duration}
API:
  1. 规范化 key（歌名+歌手+时长）查 Redis/Postgres
  2. 未命中 → 调源适配器（限流、熔断）拿候选，写入 songs 表，状态=resolved
  3. 入队 fetch 任务（按 sid 去重，优先级=等待人数）
  4. 立即返回 { sid, status: "fetching", retry_after_ms }
客户端轮询 /api/song/{sid}/status（1s 退避）或由前端先播 30s 试听片段
Worker: 下载 → 转码 → 上传 OSS → 更新状态 ready
客户端拿到 ready 后播放 CDN URL
```

- **不在请求里下载音频**，避免 2–9 秒卡顿和并发放大。
- 同一 sid 的并发请求由 Redis 锁合并，只产生一个下载任务。
- 首播体验：热门新歌由“榜单预热”提前完成；冷门歌可接受 2–5 秒“正在准备”。

### 3.3 搜索

```
GET /api/search?q=...
API → Redis 查询缓存（10 分钟）→ 命中直接返回
      → 未命中：源适配器并发查询（每源 QPS 配额 + 熔断）→ 只返回元数据，不解析音频 URL
```

- 搜索是高频操作，必须缓存 + 限流；解析留给播放时/后台。
- 搜索结果里的歌曲可以先不解析，点击播放走 3.2。

### 3.4 预热（替代“每人 3 首”）

- 客户端只对**下一首**发 `/api/warm`（或干脆不发，由服务端按播放行为预热）。
- 服务端维护**全局预热队列**：
  - 输入：用户即将播放（下一首）、榜单 Top N、最近 24h 高频。
  - 去重：sid 唯一；优先级：等待播放人数 > 榜单 > 普通。
  - 并发：worker 池固定 8–16 个，避免打爆上游。
- 1 万在线时，预热请求从 3 万降到“真正缺对象的几十/几百”，上游压力可控。

### 3.5 “CDN 回源即解析”的边界

你的思路（回源时顺带匹配音源）可以做，但要分两种：

1. **推荐：异步回源（读穿缓存）**
   - CDN 只回源 OSS；OSS 没有对象就 404（短 TTL 10s）。
   - API 在返回播放地址前确认对象存在；不存在则走 3.2 异步 fetch。
   - 优点：CDN 回源稳定、可水平扩展、不会被搜源拖死。

2. **可选：源站 fetch 服务（read-through origin）**
   - CDN 源站指向一个无状态 fetch 服务；`GET /audio/{sid}.{ext}` 时查 Postgres 的源地址，实时拉流并写 OSS。
   - 风险：回源超时（30s）、惊群、上游频控、单点；必须配 Redis 锁合并、每 sid 单飞、CDN 分层回源/回源收敛。
   - 只在“对象缺失且已有解析记录”时启用；**绝不在回源里做实时搜源**。

建议第一版用方案 1；方案 2 作为后续优化。

---

## 4. CDN 设计（决定成败）

| 项 | 方案 |
|---|---|
| 源站 | OSS Bucket（私有），CDN 回源鉴权（RAM 角色/私有桶回源），ECS 仅作备用源或不参与 |
| 缓存键 | 仅路径；忽略 query（`?v=` 不参与缓存键，避免碎片） |
| TTL | 音频 `max-age=2592000`（30 天，内容不可变）；静态哈希文件 1 年；404 短 TTL 10s |
| Range | 开启 Range 回源与分片缓存；OSS 原生支持 |
| 压缩 | 音频不压缩；JS/CSS 开 Brotli/Gzip |
| 协议 | HTTPS + HTTP/2/3；开启 TLS 1.3 |
| 回源收敛 | 开启分层缓存/回源合并（源站 shield），降低热门 miss 对 OSS 的冲击 |
| 预热 | 发布新歌/榜单前调用 CDN 预热 API；Top N 提前灌入边缘 |
| 刷新 | 只刷新变更对象；静态用新路径而非覆盖 |
| 鉴权 | 公开 CDN + 短时签名 URL（可选）；若签名，确保鉴权参数不参与缓存键 |
| 限流 | CDN 侧带宽/CC 防护；API 侧按 uid 限流 |
| 多域名 | 音频、静态分开域名，便于配额、缓存策略和故障隔离 |

**关键**：CDN 的 miss 只能打到 OSS；OSS 的 QPS/带宽远高于单台 ECS，且天然多副本。

---

## 5. 服务拆分与容量

### 5.1 API 层

- FastAPI + uvicorn，`--workers 4`/副本，无状态；会话用签名 cookie 或 Redis。
- 3 副本 × 4 worker（2C4G）可支撑约 1,000–2,000 rps 的轻量元数据请求。
- 接口分级：
  - 高频：`/api/song/{sid}`、`/api/playlists`、`/api/lyrics` → Redis 缓存 + 本地 TTL。
  - 中频：`/api/search` → 结果缓存 10 分钟。
  - 低频/写：`/api/likes`、`/api/playlists` 写 → Postgres。

### 5.2 Worker 层

- 三类队列：`resolve`（搜源）、`fetch`（下载+转码+上传）、`analyze`（R128）。
- 用 Redis Stream/RabbitMQ；每类独立 worker 池，按队列深度扩缩。
- 重试与熔断：源级熔断、sid 级单飞、失败退避。
- 转码：统一输出 AAC 128k/192k（移动默认），FLAC 按需；R128 在转码时计算并入库。

### 5.3 存储

- PostgreSQL（2C4G + 只读副本）：users、playlists、songs、metrics、play_events。
- Redis（2GB）：会话、解析缓存、对象状态、限流、队列。
- OSS：音频 + 静态；生命周期：30 天未访问转 IA（可选）。

### 5.4 容量估算（1 万并发）

| 指标 | 128kbps AAC | 192kbps | FLAC ~1Mbps |
|---|---|---|---|
| CDN 峰值带宽 | 1.28 Gbps | 1.92 Gbps | ~10 Gbps |
| 每小时流量 | 576 GB | 864 GB | 4.5 TB |
| 3 小时/天、月流量 | ~52 TB | ~78 TB | ~405 TB |
| CDN 月成本（¥0.18–0.24/GB） | ¥9k–12k | ¥14k–19k | ¥73k–97k |

结论：**必须提供 128/192kbps 档作为默认播放码率**，FLAC 只给“高清/下载”少数用户，否则 CDN 账单会先于架构爆掉。

API/DB 成本（估算）：API 3×2C4G ≈ ¥600/月；Postgres ¥300；Redis ¥150；Worker 2×2C4G ≈ ¥400；OSS 存储 ~¥50；合计平台 ~¥1.5k/月，远小于 CDN。

---

## 6. 迁移路线

### P0（1–2 天，先止血）

1. CDN 音频源站切到 OSS（或 OSS 主 + ECS 备）；确认对象先上传再返回 CDN URL。
2. 静态资源上传 OSS 或保持 nginx（静态量小，优先级低）。
3. uvicorn 改多 worker（注意 SQLite 写锁；先只读接口多副本）。
4. 客户端预热从 3 首降为 1 首，减少请求放大。
5. 加 Redis 缓存 `/api/resolve` 结果（短期可先用内存 LRU + 单进程）。

### P1（2–4 周，控制面拆分）

1. SQLite → PostgreSQL（迁移脚本 + 双写/只读切换）。
2. API 无状态化，SLB 后 2–3 副本；会话/限流迁 Redis。
3. 解析/下载移出请求路径，建立 fetch 队列与 worker。
4. 统一转码与 R128 入库；播放只读 OSS/CDN。
5. CDN 预热 Top N + 404 短 TTL + 回源收敛。

### P2（1–2 月，规模化）

1. Worker 按队列深度自动扩缩；源级配额与熔断。
2. CDN 多域名/多账号、带宽包、95 计费评估。
3. 可观测性：CDN 命中率、回源率、API P99、队列积压、源失败率。
4. 安全：WAF、签名 URL、防刷、按 uid 限流。
5. 成本优化：码率自适应、冷门歌 IA、按热度分层。

---

## 7. 取舍与风险

- **不推荐**：把 CDN 源站继续指向单台 ECS；用“加机器”硬扛回源；在 CDN 回源里做实时搜源。
- **必须接受**：冷门歌首次播放有 2–5 秒准备时间；热门歌靠预热做到秒开。
- **版权/合规**：源站解析与缓存涉及第三方版权，规模化前需要确认授权与合规边界（本设计只讨论技术）。
- **上游频控**：搜源是最大不确定性；必须有缓存、配额、熔断和降级（无源时明确提示）。

---

## 8. 1,000 并发精简版（当前目标）

1,000 同时在线不需要拆微服务，单台 4C8G + CDN 足够，但要先把三个“放大器”关掉：

| 风险 | 现状 | 1k 模式 |
|---|---|---|
| 预热放大 | 1k 用户 × 3 首 = 3,000 次 `/api/warm`，每次一个线程 + 整首下载 | 全局预热队列（8 个 worker、按 sid 去重、队列上限），客户端只预热下一首；其余按需 |
| CDN 回源单机 | 音频 miss 回源 ECS nginx，400Mbps 出口 | 音频源站切 OSS（现有对象已在 OSS），上传完成后再返回 CDN URL；ECS 只做兜底 |
| 播放后分析 | 每首新缓存都跑 ffmpeg/R128，单线程 | 只分析“被播放”的对象；预热不触发分析；队列积压时丢弃低优先级 |

容量账（1k × 192kbps）：CDN 峰值约 192Mbps；按 10–20% 回源，源站 20–40Mbps，单机 400Mbps 有余量。API 约 100–300 rps，单 worker + WAL SQLite 可撑，但没有余量；先保持 1 worker，压测后再决定是否加 worker/Redis。

预期：不做以上三件事，当前代码大约 300–500 并发就会因预热线程和回源尖峰抖动；做完后可稳定支撑 1,000 并发。

---

## 9. CDN 回源：OSS 优先，服务器兜底（你的思路）

可行，而且阿里云 CDN 有原生能力，但**不是普通“主备源站”**：普通主备只在 TCP 连接失败/5xx 时切换，404 不会切。要用 **源站组（source_group, FunctionId 294）** 的 `retry_status_rule=404-or-5xx`：

```json
{
  "functionName": "source_group",
  "functionArgs": [
    {"argName": "source_group_name", "argValue": "music_origin"},
    {"argName": "source_info", "argValue": "<your-bucket>.oss-cn-shanghai.aliyuncs.com_10_10_443,<your-origin-ip>_20_10_443"},
    {"argName": "retry_times", "argValue": "1"},
    {"argName": "retry_status_rule", "argValue": "404-or-5xx"},
    {"argName": "failback_source", "argValue": "on"}
  ]
}
```

- 优先级 10 = OSS 主源；20 = ECS 备源；`retry_status_rule=404-or-5xx` 让 OSS 404 时切到 ECS。
- 服务端 `/audio/{fname}` 需要新增“兜底回源”：`sid → DB 查歌名/歌手/时长 → music.resolve → 流式返回并缓存`；当前 `cdn_origin` 只服务本地/OSS，缺对象直接 404，必须补。
- 回源超时：CDN 默认 30s，可调到 60s；解析 2–9s + 首包要留余量。

必须处理的两个坑：

1. **sid 是内容哈希**：兜底解析出的新 sid 和请求的旧 sid 不同。若只把新对象存到新 sid，旧 URL 在每个边缘/每次过期都会重新回源。要在下载完成后把对象**别名写回旧 sid 的 OSS key**（或改用稳定歌曲 ID 作为 URL）。
2. **惊群**：新歌发布时所有边缘同时 404，会同时打到 ECS。需要服务端按 sid 单飞 + 限流，CDN 侧开回源收敛/预热；OSS 镜像回源也能做兜底，但默认超时只有 10s、Range 行为受限，不适合大音频，优先用源站组。

落地顺序：先加 ECS 兜底端点并用测试 sid 验证 Range/缓存/404（不动 CDN）；再灰度配源站组；最后上热门预热和 404 短 TTL。

**已落地（2026-12-11）**

- `source_group`：OSS 主（priority 10）/ ECS 备（priority 20, port 80），`retry_status_rule=404-or-5xx`，ConfigId `534799570575360`。
- 私有 Bucket 鉴权：控制台开启后生成 `l2_oss_key`（`private_oss_auth=on`）；API 没有可用的 `private_oss_auth` 函数名，只能走控制台。
- ECS 备源入口：`/etc/nginx/conf.d/cdn-http.conf`，监听 80，接住 Host 为 Bucket 域名的 `/audio/`、`/audio-eq/`、`/static/`。
- CDN 响应头：`set_resp_header` 补 `Access-Control-Allow-Origin: *` 与 `Access-Control-Expose-Headers`。
- OSS 存量对象批量修正 `Content-Type`（303 个；`cache._upload` 新上传已带正确类型）。
- 验证：`/audio/806de...flac` 走 OSS 206（`x-oss-server-time`、`x-oss-cdn-auth: success`），`/audio/738ac...m4a` OSS 404 → ECS 兜底 200（日志 `[origin] ... -> bodian ...`），2.6 秒级完成，缓存后 HIT 带 CORS；浏览器 `audiofx=1` 播放正常。

---

## 10. 需要你确认的决策

1. 默认播放码率：128kbps / 192kbps / FLAC 三档是否可接受？
2. 预算上限：CDN 月成本能接受到哪个量级（¥10k / ¥30k / ¥100k）？
3. 是否接受冷门歌首次播放 2–5 秒“准备中”，换取架构稳定？
4. 是否现在就做 P0（CDN 源站切 OSS + 多 worker），还是先只交付设计评审？
