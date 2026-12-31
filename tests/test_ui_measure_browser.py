"""真实浏览器实测 ui_measure.js → ui_metrics.py（WCAG 2.5.8 五例外）。

用本机 Edge/Chromium 无头打开合成页面，页面侧执行 collectInDocument 取数，
再把 records 交给 ui_metrics 判定：欠尺寸且无法排除例外 → pending_evidence；
命中 spacing/inline/UA 例外 → advisory；不存在「未知被当作否」直接 fail。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ui_metrics  # noqa: E402

HTML = """<!doctype html><meta charset="utf-8"><style>
body{font-family:sans-serif;margin:40px}
#tiny-bad{width:16px;height:16px;padding:0;border:0;display:inline-block;margin:0}
#neighbor{width:16px;height:16px;padding:0;border:0;display:inline-block;margin-left:2px}
#isolated{width:16px;height:16px;padding:0;border:0;display:inline-block;margin-left:220px}
#inline-link{display:inline;font-size:16px}
</style>
<button id="neighbor">N</button><button id="tiny-bad">B</button>
<span style="margin-left:220px"><button id="isolated">I</button></span>
<p>这是句子里的一段 <a id="inline-link" href="#x">短链接</a> 后面还有更多足够长的文字用来构成句子。</p>
<input id="native-check" type="checkbox">
"""


def _load_js():
    source = (SCRIPTS / "ui_measure.js").read_text(encoding="utf-8")
    # 去 CommonJS 导出，仅保留页面侧函数声明，便于 add_script_tag 注入
    return "\n".join(line for line in source.splitlines()
                     if not line.strip().startswith("module.exports"))


class RealBrowserMeasure(unittest.TestCase):
    def test_real_browser_records_all_five_exceptions_and_pending_semantics(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright 未安装")
        executable = None
        for candidate in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                          r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                          r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
            if Path(candidate).is_file():
                executable = candidate
                break
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(
                headless=True, executable_path=executable) if executable else \
                playwright.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"无法启动真实浏览器：{exc}")
        try:
            page = browser.new_page(viewport={"width": 1000, "height": 600})
            page.set_content(HTML)
            page.add_script_tag(content=_load_js())
            inter = ('a[href],button,input,select,textarea,summary,[role="button"],'
                     '[role="tab"],[role="link"],[role="menuitem"],[onclick],'
                     '[tabindex]:not([tabindex="-1"])')
            records = page.evaluate(
                "(arg) => collectInDocument({pageName: 'https://example.invalid/ui', "
                "limit: 100, INTERACTIVE: arg.inter, spacingCss: 'body, body * {line-height: 1.5 !important;"
                " letter-spacing: 0.12em !important; word-spacing: 0.16em !important; }'})",
                {"inter": inter})
        finally:
            browser.close()
            playwright.stop()

        targets = [r for r in records if r.get("kind") == "target"]
        self.assertTrue(targets, "页面侧应采集到可交互目标")
        by_id = {r["element"].split()[0]: r for r in targets}
        for record in targets:
            for key in ("spacing_clear", "equivalent_control", "inline_in_text",
                        "ua_controlled", "essential"):
                self.assertIn(key, record, f"{record['element']} 缺例外字段 {key}")
            # 不可自动判定的例外必须是 null（未知），不能默认 false
            self.assertIsNone(record["essential"])
            self.assertIsNone(record["equivalent_control"])
        bad = next(r for r in targets if r["element"].startswith("button#tiny-bad"))
        self.assertFalse(bad["spacing_clear"], "紧邻目标应命中 24px 圆相交 → Spacing 不成立")
        self.assertFalse(bad["ua_controlled"], "作者显式设定尺寸的按钮不属于浏览器控件例外")
        verdict_bad = ui_metrics.check_record(dict(bad, id="T-BAD"))
        self.assertEqual(verdict_bad["status"], "pending_evidence",
                         "Spacing 不成立但其余例外未知：不能判 fail，也不能放行 pass")
        isolated = next(r for r in targets if r["element"].startswith("button#isolated"))
        self.assertTrue(isolated["spacing_clear"])
        self.assertEqual(ui_metrics.check_record(dict(isolated, id="T-ISO"))["status"], "advisory")
        inline = next(r for r in targets if r["element"].startswith("a#inline-link"))
        self.assertTrue(inline["inline_in_text"])
        self.assertEqual(ui_metrics.check_record(dict(inline, id="T-IN"))["status"], "advisory")
        native = next(r for r in targets if r["element"].startswith("input#native-check"))
        self.assertTrue(native["ua_controlled"], "未改尺寸的原生 checkbox 属于浏览器控件例外")
        self.assertEqual(ui_metrics.check_record(dict(native, id="T-UA"))["status"], "advisory")
        # JS 语法与文档出口仍保留
        self.assertIn("module.exports", (SCRIPTS / "ui_measure.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
