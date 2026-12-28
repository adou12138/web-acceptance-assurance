"""LH-AGENT-05：链接业务可达性与后续操作闭环（link-closure/1）。

通用机械能力：链接存在、格式正确或 HTTP 成功不等于用户能完成目标操作。
逐链接核对：展示文字与点击范围、最终落点、所属业务模块、对象标识、
角色/资格、承诺的后续操作是否存在；有副作用的目标操作不因检查链接
而自动获得授权（not_authorized，不判通过也不判失败）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import link_closure as lc  # noqa: E402


def _link(**overrides):
    link = {
        "link_id": "L-1",
        "displayed_text": "管理设置入口",
        "click_scope": "仅入口文字可点",
        "final_url": "https://example.com/admin/settings",
        "module": "管理设置",
        "expected_module": "管理设置",
        "object_id": "OBJ-1",
        "expected_object_id": "OBJ-1",
        "role_or_qualification": {"current_role": "编辑者", "qualified": True},
        "promised_action": "修改成员角色",
        "promised_action_present": True,
        "terminal": "pc",
        "page_opened": True,
        "authorization": {"side_effects_authorized": False},
    }
    link.update(overrides)
    return {"links": [link]}


class LinkClosureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _audit(self, doc):
        path = self.dir / "links.json"
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        out = self.dir / "audit.json"
        rc = lc.main(["audit", "--links", str(path), "--out", str(out)])
        if rc != 0:
            return rc, None
        return rc, json.loads(out.read_text(encoding="utf-8"))

    def _state(self, report):
        return report["links"][0]["state"]

    def test_page_opened_with_all_fields_verified_is_entry_verified(self):
        rc, report = self._audit(_link())
        self.assertEqual(rc, 0)
        self.assertEqual(self._state(report), "entry_verified")

    def test_page_opened_but_wrong_module_is_entry_mismatch(self):
        # AC06：页面能打开但进入错误模块，不能判通过
        doc = _link(module="内容编辑")
        rc, report = self._audit(doc)
        link = report["links"][0]
        self.assertEqual(link["state"], "entry_mismatch")
        kinds = [f["kind"] for f in link["findings"]]
        self.assertIn("module_mismatch", kinds)
        self.assertEqual(link["page_opened"], True)

    def test_missing_promised_action_is_entry_mismatch(self):
        doc = _link(promised_action_present=False)
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("promised_action_missing", kinds)
        self.assertEqual(self._state(report), "entry_mismatch")

    def test_qualification_denied_is_entry_mismatch(self):
        doc = _link(role_or_qualification={"current_role": "普通成员", "qualified": False})
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("qualification_denied", kinds)

    def test_object_identity_missing_is_flagged(self):
        doc = _link(object_id=None)
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("object_identity_missing", kinds)
        self.assertEqual(self._state(report), "entry_mismatch")

    def test_mobile_promise_desktop_page_is_terminal_mismatch(self):
        doc = _link(terminal="pc", expected_terminal="mobile")
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("terminal_mismatch", kinds)

    def test_scoped_stats_link_without_scope_flag_is_flagged(self):
        doc = _link(link_id="L-2", promised_action="查看该范围的统计",
                    scope_limit={"expected_scope": "rangeA", "limited": False})
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("scope_limit_missing", kinds)

    def test_side_effect_action_without_authorization_is_not_authorized(self):
        doc = _link(promised_action="购买升级套餐", side_effect=True,
                    authorization={"side_effects_authorized": False})
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "not_authorized")
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("side_effect_not_authorized", kinds)

    def test_authorized_side_effect_can_be_verified(self):
        doc = _link(promised_action="购买升级套餐", side_effect=True,
                    authorization={"side_effects_authorized": True,
                                   "granted_by": "用户确认记录#1"})
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "entry_verified")

    def test_page_not_opened_is_not_observed_not_mismatch(self):
        doc = _link(page_opened=False)
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "not_observed")

    def test_missing_module_observation_is_not_observed(self):
        doc = _link(module=None, final_url=None, page_opened=None)
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "not_observed")

    def test_non_clickable_display_text_only_is_flagged(self):
        doc = _link(click_scope="仅静态文本不可点")
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("not_clickable", kinds)

    def test_same_condition_control_entry_divergence_is_flagged(self):
        # 存在主站等价入口时执行同条件对照：对照结果不一致即入口不符
        doc = _link(control_entry={"same_conditions": True, "outcome_consistent": False})
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("control_entry_divergence", kinds)
        self.assertEqual(self._state(report), "entry_mismatch")

    def test_same_condition_control_entry_unverified_is_disclosed(self):
        doc = _link(control_entry={"same_conditions": True})
        rc, report = self._audit(doc)
        kinds = [f["kind"] for f in report["links"][0]["findings"]]
        self.assertIn("control_entry_unverified", kinds)
        self.assertEqual(self._state(report), "entry_verified")

    def test_control_entry_consistent_is_not_flagged(self):
        doc = _link(control_entry={"same_conditions": True, "outcome_consistent": True})
        rc, report = self._audit(doc)
        self.assertEqual(self._state(report), "entry_verified")

    def test_unknown_link_id_field_is_usage_error(self):
        bad = _link()
        del bad["links"][0]["link_id"]
        rc, _ = self._audit(bad)
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
