"""配置：全部来自环境变量，容器里由 compose 注入。"""
import os
from pathlib import Path


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


BASE_DIR = Path(__file__).resolve().parent.parent


# 搜索源：kugou 实测 47s 才返回且 0 条，默认关闭
SOURCES = [s for s in _env("MUSIC_SOURCES", "bodian,kuwo,migu").split(",") if s]
SOURCE_LABELS = {
    "netease": "网易云", "kuwo": "酷我", "qq": "QQ音乐",
    "migu": "咪咕", "kugou": "酷狗", "qianqian": "千千", "bodian": "波点", "fivesing": "5sing",
}
SEARCH_SIZE = int(_env("SEARCH_SIZE", "10"))   # 每个源 10 条 = 只翻一页，再往上就是纯浪费      # 每个源返回条数
SEARCH_TIMEOUT = int(_env("SEARCH_TIMEOUT", "25"))  # 单次搜索总超时
RESULT_TTL = int(_env("RESULT_TTL", "7200"))      # 搜索结果（含下载 URL）在内存保留秒数

CACHE_DIR = _env("CACHE_DIR", "/data/cache")
CACHE_MAX_GB = float(_env("CACHE_MAX_GB", "20"))

# OSS + CDN
OSS_ENABLED = _env("OSS_ENABLED", "1") == "1"
OSS_ENDPOINT = _env("OSS_ENDPOINT", "oss-cn-shanghai-internal.aliyuncs.com")
OSS_BUCKET = _env("OSS_BUCKET", "")
OSS_KEY_ID = _env("OSS_KEY_ID", "")
OSS_KEY_SECRET = _env("OSS_KEY_SECRET", "")
OSS_AUDIO_PREFIX = _env("OSS_AUDIO_PREFIX", "audio")
CDN_BASE = _env("CDN_BASE", "").rstrip("/")   # 例：https://cdn.example.com
CDN_STATIC_BASE = _env("CDN_STATIC_BASE", "").rstrip("/")  # 例：https://cdn.example.com/web
# 同根域名共享登录态（例 example.com → Cookie 域 .example.com）；留空 = host-only
COOKIE_DOMAIN = _env("COOKIE_DOMAIN", "").lower().lstrip(".")

UA = _env("UA", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")

# 首次启动自动创建的账号（只在该手机号不存在时生效）
SEED_PHONE = _env("SEED_PHONE", "")
SEED_PASS = _env("SEED_PASS", "")
