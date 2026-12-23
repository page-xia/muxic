"""MCP：一次性配对码换 token、token 鉴权、工具按 uid 隔离。

关键回归点：
- 配对码只能用一次、过期作废；
- 没有 token 的 /mcp 请求必须 401（不能让匿名客户端枚举工具）；
- token 能换到一个真实歌单列表（证明 contextvar 里的 uid 传到了工具里）。
"""
import json
import time
import unittest
import uuid

from fastapi.testclient import TestClient

from app import db, main, mcp_server

H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _rpc(client, payload, token=None):
    headers = dict(H)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = client.post("/mcp/", json=payload, headers=headers)
    body = r.text
    data = None
    for line in body.splitlines():
        if line.startswith("data: "):
            data = json.loads(line[6:])
            break
    return r, data


class McpPairingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.client = TestClient(main.app)
        cls.client.__enter__()          # 触发 startup：db.init + session manager
        cls.uid = db.create_user(f"mcp{uuid.uuid4().hex[:8]}", "pw")
        cls.cookie = {"mw_auth": db.sign(cls.uid, int(time.time()) + 600)}

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def _pair(self, name="测试客户端"):
        code, _ = db.mcp_issue_code(self.uid)
        r = self.client.post("/api/mcp/pair", json={"code": code, "name": name})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["token"]

    def test_code_requires_login(self):
        r = self.client.post("/api/mcp/code")
        self.assertEqual(r.status_code, 401)

    def test_code_then_pair_gives_token(self):
        r = self.client.post("/api/mcp/code", cookies=self.cookie)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(len(d["code"]), 8)
        self.assertTrue(d["pair_url"].endswith("/api/mcp/pair"))
        r2 = self.client.post("/api/mcp/pair", json={"code": d["code"]})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertTrue(r2.json()["token"].startswith("mcp_"))

    def test_code_is_single_use(self):
        code, _ = db.mcp_issue_code(self.uid)
        self.assertEqual(self.client.post("/api/mcp/pair", json={"code": code}).status_code, 200)
        self.assertEqual(self.client.post("/api/mcp/pair", json={"code": code}).status_code, 400)

    def test_expired_code_rejected(self):
        code, _ = db.mcp_issue_code(self.uid, ttl=0)
        self.assertEqual(self.client.post("/api/mcp/pair", json={"code": code}).status_code, 400)

    def test_bad_code_rejected(self):
        self.assertEqual(self.client.post("/api/mcp/pair", json={"code": "ZZZZZZZZ"}).status_code, 400)

    def test_mcp_requires_bearer(self):
        r, _ = _rpc(self.client, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                                             "clientInfo": {"name": "t", "version": "0"}}})
        self.assertEqual(r.status_code, 401)
        self.assertIn("未授权", r.text)

    def test_revoked_token_stops_working(self):
        tok = self._pair()
        r, data = _rpc(self.client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token=tok)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("tools", data.get("result") or {})
        for t in db.mcp_list_tokens(self.uid):
            db.mcp_revoke_token(self.uid, t["id"])
        r2, _ = _rpc(self.client, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, token=tok)
        self.assertEqual(r2.status_code, 401)

    def test_tool_sees_own_playlists(self):
        tok = self._pair()
        pid = db.create_playlist(self.uid, "mcp测试歌单")
        r, data = _rpc(self.client, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                     "params": {"name": "list_playlists", "arguments": {}}}, token=tok)
        self.assertEqual(r.status_code, 200, r.text)
        result = data.get("result") or {}
        self.assertFalse(result.get("isError"), result)
        texts = [c.get("text", "") for c in (result.get("content") or [])]
        raw = "".join(texts)
        self.assertIn("mcp测试歌单", raw, f"工具没拿到本账号歌单: {result}")
        self.assertNotIn("别人的歌单", raw)
        self.assertTrue(pid)

    def test_foreign_playlist_rejected(self):
        tok = self._pair()
        other = db.create_user(f"mcpother{uuid.uuid4().hex[:6]}", "pw")
        foreign = db.create_playlist(other, "别人的歌单")
        r, data = _rpc(self.client, {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                     "params": {"name": "list_songs",
                                                "arguments": {"playlist_id": foreign}}}, token=tok)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue((data.get("result") or {}).get("isError"), "越权歌单应当报错")


class McpToolTests(unittest.TestCase):
    """工具本身的契约：搜索带 sid、限时、limit 上限，add_songs 能把 sid 存进去。"""

    @classmethod
    def setUpClass(cls):
        db.init()
        cls.uid = db.create_user(f"tool{uuid.uuid4().hex[:8]}", "pw")

    def setUp(self):
        mcp_server._uid.set(self.uid)

    def tearDown(self):
        mcp_server._uid.set(0)

    def test_search_songs_returns_sid_and_caps_limit(self):
        from unittest import mock
        fake = {"items": [{"id": "abc123", "name": "Lemon", "singers": "米津玄師",
                           "album": "NULL", "duration": 292, "source": "bodian",
                           "quality": "MP3", "cover": "http://x/c.jpg", "ext": "mp3"}],
                "errors": {}, "elapsed": 1.2}
        with mock.patch.object(mcp_server.music, "search", return_value=fake) as m:
            out = mcp_server.search_songs("Lemon", 50)
        kwargs = m.call_args.kwargs
        self.assertEqual(kwargs.get("limit"), 10, "limit 上限应为 10")
        self.assertEqual(kwargs.get("timeout"), 8.0, "必须给搜索加 8 秒上限")
        self.assertEqual(kwargs.get("early"), 10, "凑够条数要提前返回，不能等慢源")
        self.assertEqual(out["items"][0]["sid"], "abc123")
        self.assertEqual(out["items"][0]["album"], "", "NULL 专辑要清掉")
        self.assertEqual(out["items"][0]["ext"], "mp3")

    def test_empty_keyword_returns_empty(self):
        out = mcp_server.search_songs("   ", 3)
        self.assertEqual(out["items"], [])

    def test_add_songs_keeps_sid(self):
        pid = db.create_playlist(self.uid, f"add{uuid.uuid4().hex[:6]}")
        out = mcp_server.add_songs(pid, [{"name": "复制测试", "singers": "某人",
                                          "sid": "deadbeefdeadbeef", "ext": "flac",
                                          "duration": 123, "album": "NULL"}])
        self.assertEqual(out["added"], 1)
        row = db.playlist_songs(pid)[0]
        self.assertEqual(row["sid"], "deadbeefdeadbeef")
        self.assertEqual(row["ext"], "flac")
        self.assertEqual(row["duration"], 123)


if __name__ == "__main__":
    unittest.main()
