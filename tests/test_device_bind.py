"""设备凭据：卸载重装 / 清 cookie 后免登录。

线上需求：车机装的是 WebView 壳，登录态是 WebView 私有目录里的 cookie，
卸载就删光；而且原来 COOKIE_MAX_AGE 只有 30 天。现在登录时把设备凭据
（App=ANDROID_ID，web=服务端签的随机 token）的 HMAC 存进 devices 表，
启动时换 cookie。这里只测存储层，HTTP 流程由 test_device_login 覆盖。
"""
import unittest
import uuid

from app import db


class DeviceBindTests(unittest.TestCase):
    def setUp(self):
        db.init()

    def test_bind_lookup_unbind(self):
        secret = "t-" + uuid.uuid4().hex
        db.bind_device("web", secret, 424242)
        self.assertEqual(db.device_uid("web", secret), 424242)
        db.unbind_device("web", secret)
        self.assertIsNone(db.device_uid("web", secret))

    def test_kind_namespaces_do_not_collide(self):
        secret = "t-" + uuid.uuid4().hex
        db.bind_device("android", secret, 7)
        self.assertEqual(db.device_uid("android", secret), 7)
        self.assertIsNone(db.device_uid("web", secret), "同一个凭据不能跨 kind 命中")
        db.unbind_device("android", secret)

    def test_rebind_moves_device_to_new_uid(self):
        secret = "t-" + uuid.uuid4().hex
        db.bind_device("android", secret, 1)
        db.bind_device("android", secret, 2)      # 同一台设备换账号登录
        self.assertEqual(db.device_uid("android", secret), 2)
        db.unbind_device("android", secret)

    def test_plaintext_secret_is_not_stored(self):
        secret = "t-" + uuid.uuid4().hex
        db.bind_device("web", secret, 9)
        with db.conn() as c:
            row = c.execute("SELECT k FROM devices").fetchall()
        keys = [r["k"] for r in row]
        self.assertNotIn(secret, keys)
        self.assertTrue(all(len(k) == 32 for k in keys))
        db.unbind_device("web", secret)


if __name__ == "__main__":
    unittest.main()
