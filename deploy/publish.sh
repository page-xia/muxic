#!/usr/bin/env bash
# 发布：上传代码 -> 重建容器 -> 刷新 CDN 静态资源缓存。
# 本机执行（需要 aliyun CLI 已登录）。
set -euo pipefail
cd "$(dirname "$0")/.."

bash deploy/deploy.sh

echo "== 刷新 CDN 静态缓存 =="
ALIYUN=${ALIYUN:-aliyun}
CDN_BASE="${CDN_BASE:-https://cdn.example.com}"
for f in app.js player-timing.js player-audio.js style.css favicon.svg; do
  "$ALIYUN" cdn RefreshObjectCaches --ObjectType File \
    --ObjectPath "$CDN_BASE/static/$f" >/dev/null 2>&1 \
    && echo "refreshed $f" || echo "refresh failed $f"
done
