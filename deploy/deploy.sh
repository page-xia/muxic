#!/usr/bin/env bash
# 把 music-web 打包上传到 ECS 并重建容器。在本地仓库根目录执行。
set -euo pipefail

HOST="${HOST:-root@your-server.example.com}"
KEY="${KEY:-$HOME/.ssh/id_rsa}"
REMOTE_DIR=/opt/music-web

echo "== 打包上传 =="
tar czf - \
  --exclude=.venv --exclude=.cache --exclude=__pycache__ --exclude=.git \
  --exclude=.tmp --exclude='*.pyc' --exclude=.env.oss \
  . | ssh -i "$KEY" -o StrictHostKeyChecking=no "$HOST" "mkdir -p $REMOTE_DIR && tar xzf - -C $REMOTE_DIR"

echo "== 环境变量 =="
ssh -i "$KEY" "$HOST" "mkdir -p $REMOTE_DIR /data/music-web/cache /data/music-web/db /usr/share/nginx/html/music"

echo "== 同步静态资源到 nginx 目录 =="
ssh -i "$KEY" "$HOST" "cp -r $REMOTE_DIR/web/* /usr/share/nginx/html/music/ && chown -R nginx:nginx /usr/share/nginx/html/music && ls /usr/share/nginx/html/music/static"

echo "== 构建并启动 =="
ssh -i "$KEY" "$HOST" "cd $REMOTE_DIR && docker compose up -d --build 2>&1 | tail -20"

echo "== 健康检查 =="
sleep 5
ssh -i "$KEY" "$HOST" "curl -s --noproxy '*' http://127.0.0.1:8791/api/health || (docker logs --tail 40 music-web; exit 1)"
echo
