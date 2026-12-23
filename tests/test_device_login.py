"""设备登录 HTTP 流程：注册/登录下发凭据 → 清 cookie 后免密换回 → 退出必须解绑。

这是“卸载重装不用重新登录”的完整契约，缺任何一环用户就会卡在登录页：
  - 登录不下发凭据 → 重装后没东西可换
  - device-login 不发 cookie → 换到了也进不去
  - 退出不解绑 → 用户点了退出，下次启动又被自动登回来
"""
import random
import unittest

from fastapi.testclient import TestClient

from app import db, main


def new_phone():
    return "139" + "".join(str(random.randint(0, 9)) for _ in range(8))


class DeviceLoginTests(unittest.TestCase):
    def setUp(self):
        db.init()                                        # 直接调，别依赖 TestClient 是否触发 startup
        # cookie 带 Secure，http:// 下 httpx 不会存也不会发；用 https 基址才测得出真实行为
        self.client = TestClient(main.app, base_url="https://testserver")
        self.phone = new_phone()
        self.device_key = "test-" + self.phone

    def tearDown(self):
        self.client.cookies.clear()

    def _register(self, **extra):
        body = {"phone": self.phone, "password": "secret123"}
        body.update(extra)
        r = self.client.post("/api/register", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ---- App 端：ANDROID_ID ----
    def test_android_device_survives_cookie_loss(self):
        self._register(device_key=self.device_key)
        self.client.cookies.clear()                      # 模拟卸载重装
        r = self.client.post("/api/device-login", json={"device_key": self.device_key})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json().get("device_token"), "App 端不需要下发 web token")
        self.assertEqual(self.client.get("/api/me").status_code, 200)

    def test_logout_unbinds_android_device(self):
        self._register(device_key=self.device_key)
        self.client.post("/api/logout", json={"device_key": self.device_key})
        self.client.cookies.clear()
        r = self.client.post("/api/device-login", json={"device_key": self.device_key})
        self.assertEqual(r.status_code, 401, "退出登录后必须解绑，否则退不出去")

    def test_unbound_device_is_rejected(self):
        r = self.client.post("/api/device-login", json={"device_key": "never-bound"})
        self.assertEqual(r.status_code, 401)

    # ---- web 端：长期 token ----
    def test_web_token_roundtrip(self):
        self._register()
        self.client.cookies.clear()
        r = self.client.post("/api/login", json={"phone": self.phone, "password": "secret123"})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json().get("device_token")
        self.assertTrue(token and len(token) >= 16, "web 登录必须下发长期 device_token")

        self.client.cookies.clear()                      # 模拟清 cookie
        r2 = self.client.post("/api/device-login", json={"device_token": token})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(self.client.get("/api/me").status_code, 200)

    def test_web_logout_unbinds_token(self):
        self._register()
        r = self.client.post("/api/login", json={"phone": self.phone, "password": "secret123"})
        token = r.json()["device_token"]
        self.client.post("/api/logout", json={"device_token": token})
        self.client.cookies.clear()
        self.assertEqual(
            self.client.post("/api/device-login", json={"device_token": token}).status_code, 401)

    def test_cookie_lasts_a_year(self):
        """Cookie 一年有效；同根域名共享登录态由 COOKIE_DOMAIN 配置（源码不写死具体域名）。

        配置了根域：该根域及其子域登录时 Cookie 带 Domain=.根域；别的域名和留空时仍是 host-only。
        """
        self._register()
        r2 = self.client.post("/api/login", json={"phone": self.phone, "password": "secret123"})
        header = r2.headers.get("set-cookie", "")
        self.assertIn("Max-Age=31536000", header, header)
        self.assertNotIn("domain=", header.lower())

        from app import config
        old = config.COOKIE_DOMAIN
        try:
            config.COOKIE_DOMAIN = "example.com"
            sub = TestClient(main.app, base_url="https://music.example.com")
            r = sub.post("/api/login", json={"phone": self.phone, "password": "secret123"})
            self.assertIn("domain=.example.com", r.headers.get("set-cookie", "").lower())
            other = TestClient(main.app, base_url="https://music.other.test")
            r_other = other.post("/api/login", json={"phone": self.phone, "password": "secret123"})
            self.assertNotIn("domain=", r_other.headers.get("set-cookie", "").lower())
            config.COOKIE_DOMAIN = ""
            r_empty = sub.post("/api/login", json={"phone": self.phone, "password": "secret123"})
            self.assertNotIn("domain=", r_empty.headers.get("set-cookie", "").lower())
        finally:
            config.COOKIE_DOMAIN = old


if __name__ == "__main__":
    unittest.main()
