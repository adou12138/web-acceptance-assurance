"""TAPD 1037999 反射型 XSS 整改漏测清单回放（LH-ENC-01 已知样本回归）。

来源：2026-12-28 反射型 XSS 整改三阶段复测后，用户提交约 18 条"漏测问题"
——全部是「同一份含特殊字符的文本，在不同载体出口出现实体/转译/全角/
截断/剥离/静默丢失」的同类问题。本次把它们通用化为多载体转译一致性
能力（`scripts/text_transport.py`，探针模板 P42），并在此建立脱敏可复跑
的已知样本。

口径声明：
- 编号 X01~X18 仅作已知样本回归编号，不是通用运行时检查表；
- 合成夹具不复现原始业务数据，只保留触发同类检查的结构；观测值形态
  取自本轮实测中真实出现过的转译层（原文/实体一次/二次/URL/全角/截断/
  剥离/未观测）；
- 全部样本经 `text_transport.profile / compare / plan` 真实入口消费，禁止
  关键词比对与写死字符串断言；
- 通过本回放≠证实真实网站漏测率下降，也≠对真实网站实测。
"""
from __future__ import annotations

import contextlib
import html
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import text_transport as tt  # noqa: E402

SRC = "<T1> & \"T2\" 'T3' /T4 %T5 {T6}"
# 转译形态一律用标准库生成，不手写实体：手写正变换本身就是本轮漏测的成因之一
ESC1 = html.escape(SRC, quote=True)
ESC2 = html.escape(ESC1, quote=True)

# 每条样本的追溯信息（脱敏摘要）：漏测位置 = 历史上只验到哪一层就停了
SAMPLE_TRACE = {
    "X01": {"carrier": "archive_name",  "gap": "压缩包内文件夹名按问卷标题命名时被转译",
            "historical": "只核对了压缩包能否下载，未解压核对内部文件名"},
    "X02": {"carrier": "external_send", "gap": "联系人发送/外发后特殊字符变乱码",
            "historical": "只验证发送成功回执，未在接收端打开核对正文"},
    "X03": {"carrier": "notification",  "gap": "预定义参数/添加参数弹框中题目文本被转译",
            "historical": "只验证参数能添加，未核对弹框内题目回显"},
    "X04": {"carrier": "template_render", "gap": "样本服务套用模板后占位符文本被转译",
            "historical": "只验证模板能选用，未核对替换结果"},
    "X05": {"carrier": "api_output",     "gap": "自动翻译结果含特殊字符时被二次编码",
            "historical": "只验证翻译触发，未核对含符号文本的译文"},
    "X06": {"carrier": "display",        "gap": "提交后显示条件触发的文案含特殊字符被转译",
            "historical": "只验证条件触发，未核对触发文案的字符"},
    "X07": {"carrier": "template_render", "gap": "企业模板库预览标题被转译",
            "historical": "只验证模板可见，未核对预览标题"},
    "X08": {"carrier": "control",        "gap": "质量控制配额下拉选项含特殊字符被转译/裂图",
            "historical": "只验证配额可设，未展开下拉核对选项文本"},
    "X09": {"carrier": "control",        "gap": "量表规则下拉选项含特殊字符被转译",
            "historical": "只验证规则可保存，未核对下拉回显"},
    "X10": {"carrier": "export_doc",     "gap": "统计导出 docx 中特殊字符被二次转义",
            "historical": "只导出 Excel 核对，未导出 docx"},
    "X11": {"carrier": "export_table",   "gap": "统计导出 csv 中特殊字符被二次转义/乱码",
            "historical": "只核对 xlsx 的 sharedStrings，未核对 csv 原始字节"},
    "X12": {"carrier": "export_doc",     "gap": "单 PDF 导出标题被截断/转译",
            "historical": "未导出 PDF"},
    "X13": {"carrier": "control",        "gap": "自定义查询筛选下拉含特殊字符的选项不可选/转译",
            "historical": "只验证筛选可保存，未展开下拉"},
    "X14": {"carrier": "control",        "gap": "查看/下载答卷筛选下拉同上",
            "historical": "只验证答卷可下载，未核对筛选下拉"},
    "X15": {"carrier": "notification",   "gap": "多用户管理中子账户名含特殊字符被转译/显示错乱",
            "historical": "只验证子账户可创建，未在列表与邀请通知中核对名称"},
    "X16": {"carrier": "filename_rule",  "gap": "文件命名规则展开后文件夹名含特殊字符被转译",
            "historical": "只验证规则可保存，未触发一次真实导出核对文件名"},
    "X17": {"carrier": "api_output",     "gap": "API 数据查询/自动化受特殊字符影响（静默丢失或编码）",
            "historical": "只验证接口可调通，未用含特殊字符的数据核对返回"},
    "X18": {"carrier": "display",        "gap": "自定义链接弹框提示语含特殊字符被转译",
            "historical": "只验证弹框出现，未核对提示语字符"},
}


class TransportReplayBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _write(self, name, payload):
        path = self.dir / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def _run(self, argv):
        """经真实 CLI 入口执行；CLI 会向 stdout 回显报告，这里吞掉避免污染测试输出。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tt.main(argv)
        self.assertEqual(rc, 0)
        return rc

    def _profile(self, name, observed, allowed=None, source=SRC):
        doc = {"observed": observed}
        if allowed:
            doc["allowed_transforms"] = allowed
        out = self.dir / f"{name}.profile.json"
        self._run(["profile", "--source", source, "--observed",
                   self._write(f"{name}.obs.json", doc), "--out", str(out)])
        return json.loads(out.read_text(encoding="utf-8")), str(out)

    def _compare(self, name, profile_path, expected=None):
        out = self.dir / f"{name}.compare.json"
        argv = ["compare", "--observations", profile_path, "--out", str(out)]
        if expected:
            argv += ["--expected-kinds", ",".join(expected)]
        self._run(argv)
        return json.loads(out.read_text(encoding="utf-8"))

    @staticmethod
    def _transform(report, carrier_id):
        return {c["carrier_id"]: c for c in report["carriers"]}[carrier_id]["transform"]


class SingleCarrierReplays(TransportReplayBase):
    """X01/X04/X05/X06/X07/X10/X11/X18：单一出口多转一层或少转一层。"""

    def _assert_double_escaped_finding(self, sample_id, kind):
        trace = SAMPLE_TRACE[sample_id]
        rep, path = self._profile(
            sample_id,
            [{"carrier_id": "page", "kind": "display", "value": SRC, "evidence": "e/page.png"},
             {"carrier_id": "out", "kind": kind,
              "value": ESC2,
              "evidence": f"e/{sample_id}.raw"}])
        self.assertEqual(self._transform(rep, "out"), "html_escaped_twice")
        kinds = [f for f in rep["findings"] if f["kind"] == "transport_divergence"
                 and f["carrier_id"] == "out"]
        self.assertEqual(len(kinds), 1)
        cmp = self._compare(sample_id, path)
        self.assertEqual(cmp["forks"][0]["state"], "fork")
        # 历史漏测根因：该载体过去根本不在观测清单里 → 现在必须显式登记
        self.assertIn(trace["carrier"], tt.plan(SRC)["required_carrier_kinds"],
                      f"{sample_id} 的载体 {trace['carrier']} 未进必测清单")

    def test_X01_archive_folder_name_double_escaped(self):
        self._assert_double_escaped_finding("X01", "archive_name")

    def test_X04_template_placeholder_double_escaped(self):
        self._assert_double_escaped_finding("X04", "template_render")

    def test_X05_auto_translate_output_double_escaped(self):
        self._assert_double_escaped_finding("X05", "api_output")

    def test_X06_post_submit_display_condition_double_escaped(self):
        self._assert_double_escaped_finding("X06", "display")

    def test_X07_enterprise_template_preview_double_escaped(self):
        self._assert_double_escaped_finding("X07", "template_render")

    def test_X10_export_docx_double_escaped(self):
        self._assert_double_escaped_finding("X10", "export_doc")

    def test_X11_export_csv_double_escaped(self):
        # csv 载体：表格层允许 html_escaped 一次（契约声明），二次仍超出
        rep, _ = self._profile(
            "X11",
            [{"carrier_id": "csv", "kind": "export_table",
              "value": ESC2, "evidence": "e/x11.csv.hex"}],
            allowed={"*:export_table": ["identity", "html_escaped"]})
        c = {c["carrier_id"]: c for c in rep["carriers"]}["csv"]
        self.assertEqual(c["transform"], "html_escaped_twice")
        self.assertFalse(c["within_allowed"])
        # 合法对照：同载体一次转译在允许范围内，只披露不判
        rep2, _ = self._profile(
            "X11ok",
            [{"carrier_id": "csv", "kind": "export_table",
              "value": ESC1, "evidence": "e/x11ok.csv"}],
            allowed={"*:export_table": ["identity", "html_escaped"]})
        c2 = {c["carrier_id"]: c for c in rep2["carriers"]}["csv"]
        self.assertEqual(c2["transform"], "html_escaped")
        self.assertTrue(c2["within_allowed"])

    def test_X18_custom_link_dialog_tooltip_double_escaped(self):
        self._assert_double_escaped_finding("X18", "tooltip")


class ControlCarrierReplays(TransportReplayBase):
    """X08/X09/X13/X14：下拉/选择器选项层的转译与裂图（控件层）。"""

    def _assert_control_fork(self, sample_id):
        rep, path = self._profile(
            sample_id,
            [{"carrier_id": "page", "kind": "display", "value": SRC, "evidence": "e/page.png"},
             {"carrier_id": "opt_a", "kind": "control",
              "value": ESC1, "evidence": "e/opt_a.png"},
             {"carrier_id": "opt_b", "kind": "control",
              "value": SRC, "evidence": "e/opt_b.png"}])
        self.assertEqual(self._transform(rep, "opt_a"), "html_escaped")
        cmp = self._compare(sample_id, path)
        # 同类载体两个实例分叉：一个转译一个原文 → carrier_fork
        self.assertTrue(any(f["kind"] == "carrier_fork" and f["carrier_kind"] == "control"
                            for f in rep["findings"]))
        self.assertTrue(any(f["state"] == "fork" for f in cmp["forks"]))

    def test_X08_quota_dropdown(self):
        self._assert_control_fork("X08")

    def test_X09_scale_rule_dropdown(self):
        self._assert_control_fork("X09")

    def test_X13_custom_query_filter_dropdown(self):
        self._assert_control_fork("X13")

    def test_X14_download_response_filter_dropdown(self):
        self._assert_control_fork("X14")


class SilentAndMojibakeReplays(TransportReplayBase):
    """X02/X03/X12/X15/X16/X17：乱码、截断、剥离、未观测与合法剥离对照。"""

    def test_X02_external_send_mojibake(self):
        rep, path = self._profile(
            "X02",
            [{"carrier_id": "page", "kind": "display", "value": SRC, "evidence": "e/page.png"},
             {"carrier_id": "recv", "kind": "external_send",
              "value": "<T1> & ï¿½T2ï¿½ ï¿½T3ï¿½ /T4 %T5 {T6}", "evidence": "e/recv.eml"}])
        self.assertEqual(self._transform(rep, "recv"), "mojibake")
        cmp = self._compare("X02", path)
        self.assertEqual(cmp["forks"][0]["state"], "fork")

    def test_X03_param_dialog_truncated(self):
        rep, _ = self._profile(
            "X03",
            [{"carrier_id": "dlg", "kind": "notification",
              "value": "<T1> & \"T2\" 'T3' /T4 %T5", "evidence": "e/dlg.png"}])
        c = {c["carrier_id"]: c for c in rep["carriers"]}["dlg"]
        self.assertEqual(c["transform"], "truncated")
        self.assertTrue(any("截断" in n for n in c["notes"]))

    def test_X12_pdf_title_stripped(self):
        rep, _ = self._profile(
            "X12",
            [{"carrier_id": "pdf", "kind": "export_doc",
              "value": "T1 & \"T2\" 'T3' T4 %T5 {T6}", "evidence": "e/x12.pdf.txt"}])
        self.assertEqual(self._transform(rep, "pdf"), "stripped")

    def test_X15_multi_user_name_stripped_with_legal_control(self):
        # 子账户名：若需求声明"名称仅允许字母数字与中文"，剥离属合法 → 允许清单内只披露
        rep, _ = self._profile(
            "X15",
            [{"carrier_id": "list", "kind": "notification",
              "value": "T1 & T2 T3 T4 %T5 {T6}", "evidence": "e/x15.list.png"}],
            allowed={"list": ["stripped"]})
        c = {c["carrier_id"]: c for c in rep["carriers"]}["list"]
        self.assertEqual(c["transform"], "stripped")
        self.assertTrue(c["within_allowed"])
        self.assertEqual(
            [f for f in rep["findings"] if f["kind"] == "transport_divergence"
             and f["carrier_id"] == "list"][0]["within_allowed"], True)

    def test_X16_filename_rule_not_observed_is_disclosed_not_passed(self):
        rep, path = self._profile(
            "X16",
            [{"carrier_id": "page", "kind": "display", "value": SRC, "evidence": "e/page.png"},
             {"carrier_id": "zip", "kind": "filename_rule", "value": None, "evidence": None}])
        self.assertEqual(self._transform(rep, "zip"), "not_observed")
        self.assertFalse(any(f.get("carrier_id") == "zip" for f in rep["findings"]))
        cmp = self._compare("X16", path, expected=["display", "filename_rule", "archive_name"])
        # 已登记但取不到 → not_observed_kinds；根本没登记 → silent_carriers；两者分账
        self.assertEqual(cmp["not_observed_kinds"], ["filename_rule"])
        self.assertEqual(cmp["silent_carriers"], ["archive_name"])
        self.assertTrue(all(row["state"] == "one_side_not_observed"
                            for row in cmp["matrix"]))

    def test_X17_api_output_silent_loss(self):
        rep, _ = self._profile(
            "X17",
            [{"carrier_id": "page", "kind": "display", "value": SRC, "evidence": "e/page.png"},
             {"carrier_id": "api", "kind": "api_output", "value": "", "evidence": "e/x17.json"}])
        self.assertEqual(self._transform(rep, "api"), "empty")
        self.assertTrue(any("<T1>" in seg or "<" in seg
                            for f in rep["findings"] if f["carrier_id"] == "api"
                            for seg in f["missing_segments"]))


class PlanDisciplineReplays(TransportReplayBase):
    """覆盖清单纪律：输入清单必须按字符类别把载体列全，防止只测页面不测出口。"""

    def test_plan_requires_every_carrier_touched_by_trace(self):
        plan = tt.plan(SRC, risk="LH-ENC-01")
        kinds = set(plan["required_carrier_kinds"])
        for sid, trace in SAMPLE_TRACE.items():
            self.assertIn(trace["carrier"], kinds, f"{sid} 的载体 {trace['carrier']} 未进必测清单")
        self.assertEqual(len(plan["required_carrier_kinds"]), len(set(plan["required_carrier_kinds"])))

    def test_plan_cli_and_classes(self):
        out = self.dir / "plan.json"
        self._run(["plan", "--source", "a/b", "--out", str(out), "--risk", "ATK-1"])
        rep = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([c["class"] for c in rep["char_classes"]], ["slash"])
        # 只有斜杠时不必强制 export_doc/api_output，但 filename_rule/external_send 必须
        self.assertIn("filename_rule", rep["required_carrier_kinds"])
        self.assertNotIn("api_output", rep["required_carrier_kinds"])

    def test_compare_other_other_is_not_consistency(self):
        """两个都归不了类的载体不得互证一致（回归锁：曾把 other/other 判成 consistent）。"""
        rep, path = self._profile(
            "uncls",
            [{"carrier_id": "a", "kind": "display", "value": "完全不同的甲", "evidence": "e/a"},
             {"carrier_id": "b", "kind": "display", "value": "完全不同的乙", "evidence": "e/b"}])
        self.assertEqual(self._transform(rep, "a"), "other")
        cmp = self._compare("uncls", path)
        self.assertEqual(cmp["matrix"][0]["state"], "both_unclassified")
        self.assertEqual(cmp["forks"], [])

    def test_json_escape_and_trim_are_classified(self):
        """回归锁：JSON 转义曾被判 stripped；trim 曾归 other。"""
        rep, _ = self._profile("enc", [{"carrier_id": "api", "kind": "api_output",
                                        "value": SRC.replace('"', '\\"'), "evidence": "e/api.json"}])
        self.assertEqual(self._transform(rep, "api"), "json_escaped")
        # 原文以反斜杠结尾时 JSON 转义会以原文为前缀，不能被"更长"分支先截走
        rep, _ = self._profile(
            "enc_bs",
            [{"carrier_id": "api", "kind": "api_output", "value": "a\\\\", "evidence": "e/api.json"}],
            source="a\\",
        )
        self.assertEqual(self._transform(rep, "api"), "json_escaped")
        # 经真实 CLI 入口验证 trimmed，并核对提示语
        rep, _ = self._profile(
            "trim",
            [{"carrier_id": "p", "kind": "display", "value": SRC, "evidence": "e/p.png"}],
            source=" " + SRC + " ",
        )
        trim_rec = {c["carrier_id"]: c for c in rep["carriers"]}["p"]
        self.assertEqual(trim_rec["transform"], "trimmed")
        self.assertTrue(any("首尾空白" in note for note in trim_rec["notes"]))

    def test_usage_errors(self):
        with self.assertRaises(tt.UsageError):
            tt.profile(SRC, [])
        with self.assertRaises(tt.UsageError):
            tt.profile_one(SRC, {"carrier_id": "x", "kind": "nope", "value": SRC})
        with self.assertRaises(tt.UsageError):
            tt.profile_one(SRC, {"kind": "display", "value": SRC})
        with self.assertRaises(tt.UsageError):
            tt.compare({"schema": "other/1"})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = tt.main(["profile", "--source", SRC, "--observed",
                          str(self.dir / "missing.json"), "--out", str(self.dir / "o.json")])
        self.assertEqual(rc, 2)

    def test_no_domain_hardcoding(self):
        text = (ROOT / "scripts" / "text_transport.py").read_text(encoding="utf-8")
        for word in ["问卷", "答卷", "sojump", "wjx", "问卷星"]:
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
