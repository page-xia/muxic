"""index.html 与 app.js 的静态契约。

线上真实故障（2026-12-10 13:05）：另一路部署把 web/index.html 换回没有音效弹窗的旧版，
而 app.js 是新版 —— 顶层 `$('#audiofxOpen').onclick` 拿到 null，脚本抛错中断，
播放器整段没初始化，页面看着正常但点不动。这个测试保证仓库里两者配套。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")


class StaticContractTests(unittest.TestCase):
    def test_index_loads_player_audio_before_app(self):
        self.assertIn("player-audio.js", HTML)
        self.assertLess(HTML.index("player-audio.js"), HTML.index("app.js?v="),
                        "player-audio.js 必须先于 app.js 加载")

    def test_audiofx_dom_ids_exist(self):
        for dom_id in ("audiofxOpen", "audiofxClose", "audiofxModal", "autoeqSearch", "autoeqResults"):
            self.assertIn(f'id="{dom_id}"', HTML, f"app.js 绑定了 #{dom_id}，index.html 必须存在")

    def test_audiofx_bindings_are_guarded(self):
        """app.js 顶层绑定音效弹窗时要先判空，避免 HTML 版本落后时整页脚本崩掉。"""
        self.assertIn("if (audioFxOpenBtn)", JS)
        self.assertNotIn("\n$('#audiofxOpen').onclick", JS)

    def test_np_add_button_exists(self):
        """播放详情右上角「加入歌单」：app.js 顶层直接绑定，HTML 必须存在。"""
        self.assertIn('id="npadd"', HTML)
        self.assertIn("$('#npadd').onclick", JS)

    def test_menu_close_listener_is_registered_once(self):
        """加入歌单菜单的收起监听只能注册一次。

        旧写法每次 openAddMenu 都挂 {once:true} 的 document 监听：点按钮自己也会
        触发还没消费的旧监听，连点两次之后菜单永远弹不出来。
        """
        self.assertNotIn("{ once: true }, 0)", JS)
        self.assertIn("!e.target.closest('#menu, #batchadd", JS)

    def test_batch_selection_keys_are_strings(self):
        """全选写进 sel 的 key 必须是字符串，跟行 data-key 一致。

        数字 key 会让「已选 N 首」翻倍，currentSourceItems 里的 k.startsWith 还会抛错，
        结果是点「加入歌单」毫无反应。
        """
        self.assertIn("String(state.view === 'pl' ? x.id : 's' + x.id)", JS)
        self.assertIn("String(k).startsWith('s')", JS)

    def test_sid_backfill_is_wired(self):
        """随机播放不现解析：开播后要按播放顺序把空 sid 的行补上。"""
        self.assertIn("async function backfillSids", JS)
        self.assertIn("startSidBackfill();", JS)
        self.assertIn("playOrderFromCurrent", JS)

    def test_track_end_guard_resets_on_play(self):
        """同一首连放两遍（单曲循环 / 单曲队列 / 重播）也要继续自动切歌。

        ended 去重标记 lastAdvanceFrom 若只在结束时赋值、开播时不清理，同一首第二次放完
        会直接 return，歌就停住不切下一首了。
        """
        self.assertIn("let lastAdvanceFrom = null;", JS)
        play_handler = JS.split("audio.onplay = () => {", 1)[1].split("\n};", 1)[0]
        self.assertIn("lastAdvanceFrom = null;", play_handler)
        end_handler = JS.split("function onTrackEnd() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("if (lastAdvanceFrom === key) return;", end_handler)

    def test_wifi_auto_start_is_wired(self):
        """连 Wi-Fi 打开 App：初始化完成后自动开播，Wi-Fi 判定走原生桥 MusicHost.isWifi。"""
        self.assertIn("MusicHost.isWifi", JS)
        self.assertIn("musicShouldAutoStart", JS)
        html = (ROOT / "android" / "src" / "xin" / "muxic" / "app" / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("public boolean isWifi()", html)
        manifest = (ROOT / "android" / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn("android.permission.ACCESS_NETWORK_STATE", manifest)


if __name__ == "__main__":
    unittest.main()
