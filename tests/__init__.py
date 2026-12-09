"""测试环境兜底：别让任何测试往真实的 /data/cache、/data/db 里写。"""
import os
import tempfile

os.environ.setdefault("CACHE_DIR", tempfile.mkdtemp(prefix="music-test-cache-"))
os.environ.setdefault("DB_PATH", os.path.join(os.environ["CACHE_DIR"], "app.db"))
