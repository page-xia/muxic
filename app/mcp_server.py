"""MCP 服务：把歌单管理能力暴露给 AI 客户端（Streamable HTTP + Bearer token）。

鉴权链路：网页右上角生成一次性配对码 → `POST /api/mcp/pair` 换成 token（只存 sha256）
→ 客户端在 `Authorization: Bearer <token>` 里带上，每次请求解析出 uid。

工具都按 uid 隔离，越权歌单直接报错；单次批量上限 200 行，避免一次调坏整张歌单。
"""
import asyncio
import contextvars

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from . import db, music

_uid = contextvars.ContextVar("mcp_uid", default=0)
MAX_BATCH = 200

server = MCPServer(
    name="muxic",
    instructions=(
        "Muxic 拾音：管理用户自己的歌单。先用 list_playlists 看歌单，"
        "list_songs 看内容；批量改动前先确认 playlist_id 和 row_ids。"
        "添加歌曲用 add_songs（歌名/歌手必填），跨歌单复制用 copy_songs，"
        "删除用 remove_songs（不可撤销，先向用户确认）。"
    ),
)


def _uid_or_raise() -> int:
    uid = _uid.get()
    if not uid:
        raise ValueError("未授权：请在网页右上角 MCP 面板重新配对")
    return uid


def _own(uid: int, pid: int) -> dict:
    pl = db.own_playlist(uid, pid)
    if not pl:
        raise ValueError(f"歌单 {pid} 不存在或不属于当前账号")
    return pl


def _clamp(n, lo, hi, default):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


@server.tool()
def list_playlists() -> list:
    """列出当前账号的所有歌单（id、名称、歌曲数）。"""
    return [{"id": p["id"], "name": p["name"], "count": p.get("count", 0)}
            for p in db.list_playlists(_uid_or_raise())]


@server.tool()
def list_songs(playlist_id: int, query: str = "", limit: int = 50, offset: int = 0) -> dict:
    """查看某个歌单里的歌。query 可按歌名或歌手过滤；返回 total 和分页后的 items。"""
    uid = _uid_or_raise()
    _own(uid, int(playlist_id))
    songs = db.playlist_songs(int(playlist_id), limit=10000)
    if query:
        q = query.strip().lower()
        songs = [s for s in songs
                 if q in (s.get("name") or "").lower() or q in (s.get("singers") or "").lower()]
    limit = _clamp(limit, 1, 200, 50)
    offset = _clamp(offset, 0, max(0, len(songs)), 0)
    return {"playlist_id": int(playlist_id), "total": len(songs),
            "items": [{"row_id": s["id"], "name": s["name"], "singers": s.get("singers") or "",
                       "album": s.get("album") or "", "duration": s.get("duration") or 0}
                      for s in songs[offset:offset + limit]]}


@server.tool()
def search_songs(keyword: str, limit: int = 5) -> dict:
    """站内多源搜索（酷我/波点/咪咕），返回的 sid 可直接传给 add_songs。

    只等 8 秒：慢的源直接放弃，先把能搜到的给出去（默认全等要 17 秒以上）。
    """
    _uid_or_raise()
    kw = (keyword or "").strip()
    if not kw:
        return {"keyword": kw, "items": [], "elapsed": 0}
    limit = _clamp(limit, 1, 10, 5)
    res = music.search(kw, limit=limit, timeout=8.0, early=limit)
    items = []
    for it in (res.get("items") or [])[:limit]:
        album = (it.get("album") or "").strip()
        items.append({
            "sid": it.get("id") or "",
            "name": it.get("name") or "",
            "singers": it.get("singers") or "",
            "album": "" if album.upper() in ("NULL", "NONE") else album,
            "duration": it.get("duration") or 0,
            "cover": it.get("cover") or "",
            "ext": it.get("ext") or "",
            "source": it.get("source"),
            "quality": it.get("quality"),
        })
    return {"keyword": kw, "elapsed": res.get("elapsed"), "errors": res.get("errors") or {},
            "items": items}


@server.tool()
def create_playlist(name: str) -> dict:
    """新建一个歌单，返回新歌单 id。"""
    uid = _uid_or_raise()
    name = (name or "").strip()[:40]
    if not name:
        raise ValueError("歌单名不能为空")
    pid = db.create_playlist(uid, name, "", 9)
    return {"id": pid, "name": name}


@server.tool()
def add_songs(playlist_id: int, songs: list) -> dict:
    """把歌曲加入歌单。songs 每项至少要有 name，建议同时给 singers/album/duration。"""
    uid = _uid_or_raise()
    _own(uid, int(playlist_id))
    if not isinstance(songs, list) or not songs:
        raise ValueError("songs 必须是非空数组")
    if len(songs) > MAX_BATCH:
        raise ValueError(f"一次最多 {MAX_BATCH} 首")
    items = []
    for s in songs:
        if not isinstance(s, dict) or not (s.get("name") or "").strip():
            raise ValueError("每首歌都要有 name")
        album = (s.get("album") or "").strip()
        items.append({"sid": s.get("sid") or "", "name": s["name"].strip(),
                      "singers": (s.get("singers") or "").strip(),
                      "album": "" if album.upper() in ("NULL", "NONE") else album,
                      "cover": s.get("cover") or "", "ext": s.get("ext") or "",
                      "duration": int(s.get("duration") or 0)})
    added = db.add_songs(int(playlist_id), items)
    return {"added": added, "total": len(items), "skipped": len(items) - added}


@server.tool()
def copy_songs(from_playlist_id: int, to_playlist_id: int, row_ids: list) -> dict:
    """把源歌单里的若干行复制到目标歌单（sid/歌词原样带走）。row_ids 是 list_songs 返回的 row_id。"""
    uid = _uid_or_raise()
    _own(uid, int(from_playlist_id))
    _own(uid, int(to_playlist_id))
    if not isinstance(row_ids, list) or not row_ids:
        raise ValueError("row_ids 必须是非空数组")
    if len(row_ids) > MAX_BATCH:
        raise ValueError(f"一次最多 {MAX_BATCH} 行")
    items = db.songs_for_copy(int(from_playlist_id), row_ids)
    added = db.add_songs(int(to_playlist_id), items)
    return {"added": added, "total": len(items), "skipped": len(items) - added}


@server.tool()
def remove_songs(playlist_id: int, row_ids: list) -> dict:
    """从歌单移除若干行。不可撤销，调用前先和用户确认。"""
    uid = _uid_or_raise()
    _own(uid, int(playlist_id))
    if not isinstance(row_ids, list) or not row_ids:
        raise ValueError("row_ids 必须是非空数组")
    if len(row_ids) > MAX_BATCH:
        raise ValueError(f"一次最多 {MAX_BATCH} 行")
    return {"removed": db.delete_songs(int(playlist_id), row_ids)}


async def keep_sessions():
    """挂住 session manager：FastAPI 启动时创建这个任务，MCP 请求才能进来。"""
    async with server.session_manager.run():
        await asyncio.Event().wait()


class _AuthASGI:
    """把 Bearer token 解析成 uid 写进 contextvar；没带或失效直接 401。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in (scope.get("headers") or [])}
        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        uid = db.mcp_uid_by_token(token) if token else 0
        if not uid:
            body = (b'{"jsonrpc":"2.0","id":null,"error":{"code":-32001,"message":'
                    b'"\xe6\x9c\xaa\xe6\x8e\x88\xe6\x9d\x83\xef\xbc\x9a\xe8\xaf\xb7\xe5\x9c\xa8\xe7\xbd\x91\xe9\xa1\xb5\xe5\x8f\xb3\xe4\xb8\x8a\xe8\xa7\x92 MCP '
                    b'\xe9\x87\x8d\xe6\x96\xb0\xe9\x85\x8d\xe5\xaf\xb9"}}')
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json; charset=utf-8"),
                                    (b"content-length", str(len(body)).encode()),
                                    (b"www-authenticate", b'Bearer realm="muxic"')]})
            await send({"type": "http.response.body", "body": body})
            return
        tok = _uid.set(uid)
        try:
            await self.app(scope, receive, send)
        finally:
            _uid.reset(tok)


def build_asgi_app():
    inner = server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return _AuthASGI(inner)
