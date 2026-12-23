"""静态脚本必须保持 Chrome 75（车机 WebView）可解析。

事故（2026-12-11）：随机播放改动里用了一个 `??`（空值合并，ES2020）。
compat.js 只探 async/fetch/Promise 这些运行能力，探不出语法，于是 Chrome 75
的车机能通过探测、加载 app.js 时整段解析失败 —— 页面有壳、没数据；手机内核
新，看不出问题。

这里按「老内核解析不了 / 没有的 API」扫一遍 web/static/*.js。
更严格的做法是用 ES2019 解析器真解析（需要 esprima，不在运行依赖里）：

    uv run --with esprima python -c "import esprima,sys; [esprima.parseScript(open(f,encoding='utf-8').read()) for f in sys.argv[1:]]" web/static/app.js
"""
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "web" / "static"

# Chrome < 80 不认的语法 / 没有的 API
BANNED = {
    "??": "空值合并（Chrome 80+）",
    "?.": "可选链（Chrome 80+）",
    "??=": "逻辑赋值（Chrome 85+）",
    "||=": "逻辑或赋值（Chrome 85+）",
    "&&=": "逻辑与赋值（Chrome 85+）",
    "replaceAll(": "String.replaceAll（Chrome 85+）",
    "Object.hasOwn": "Object.hasOwn（Chrome 93+）",
    "Promise.any": "Promise.any（Chrome 85+）",
    "allSettled": "Promise.allSettled（Chrome 76+）",
    "structuredClone": "structuredClone（Chrome 98+）",
    ".at(": "Array/String.at（Chrome 92+）",
}


def strip_comments(src):
    """去掉块注释和行注释，避免注释里提到这些写法时误报。"""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        out.append(line.split("//", 1)[0])
    return "\n".join(out)


class LegacySyntaxTests(unittest.TestCase):
    def test_static_scripts_avoid_es2020(self):
        files = sorted(STATIC.glob("*.js"))
        self.assertTrue(files, "web/static 下应该有脚本")
        for f in files:
            code = strip_comments(f.read_text(encoding="utf-8"))
            for token, why in BANNED.items():
                with self.subTest(file=f.name, token=token):
                    self.assertNotIn(token, code,
                                     f"{f.name} 用了 {why}，Chrome 75 的车机会整段解析失败")


if __name__ == "__main__":
    unittest.main()
