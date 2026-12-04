"""机械状态指纹（state_fingerprint.py）专项测试。

守住三件事：
  1. 确定性：同状态同指纹；只有元素/路由/存储变化才变；
  2. 新颖度只作次级排序：风险主序不被越过；
  3. 只排序不剔除——sampled/必选遍历单元即使指纹已见也保留。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import state_fingerprint as sf  # noqa: E402


SURFACE = {
    "controls": [{"selector": "#name", "tag": "input", "role": "", "name": "名称", "kind": "text"}],
    "constraints": [{"selector": "#name", "tag": "input", "type": "text",
                     "min": None, "max": None, "minlength": "1", "maxlength": "20"}],
    "status_words": [{"word": "保存成功"}],
    "ids": [{"template": "/detail/{id}"}],
    "list_params": [{"name": "page", "kind": "paging", "value": "1"}],
    "links": {"edges": [{"to": "/list"}], "shared_apis": [{"path": "/api/list"}]},
    "storage": {"local": [{"key": "token", "length": 32}], "session": []},
}


class FingerprintTests(unittest.TestCase):
    def test_deterministic(self):
        a = sf.fingerprint(SURFACE, "https://x.test/list?page=1")
        b = sf.fingerprint(SURFACE, "https://x.test/list?page=1")
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("FP-"))

    def test_query_value_ignored_but_path_counts(self):
        a = sf.fingerprint(SURFACE, "https://x.test/list?page=1")
        b = sf.fingerprint(SURFACE, "https://x.test/list?page=9")
        c = sf.fingerprint(SURFACE, "https://x.test/detail?page=1")
        self.assertEqual(a, b)   # 同一列表页换筛选值不算新状态
        self.assertNotEqual(a, c)

    def test_element_and_storage_changes(self):
        base = sf.fingerprint(SURFACE, "https://x.test/list")
        more_controls = {**SURFACE, "controls": SURFACE["controls"] + [
            {"selector": "#age", "tag": "input", "role": "", "name": "年龄", "kind": "number"}]}
        self.assertNotEqual(base, sf.fingerprint(more_controls, "https://x.test/list"))
        changed_storage = {**SURFACE, "storage": {"local": [{"key": "token", "length": 64}],
                                                  "session": []}}
        self.assertNotEqual(base, sf.fingerprint(changed_storage, "https://x.test/list"))


class NoveltyOrderTests(unittest.TestCase):
    def test_novelty_rank(self):
        self.assertEqual(sf.novelty_rank("FP-1", {"FP-2"}), 0)
        self.assertEqual(sf.novelty_rank("FP-1", {"FP-1"}), 1)
        self.assertEqual(sf.novelty_rank("", {"FP-1"}), 1)

    def test_risk_dominates_novelty(self):
        rows = [{"id": "A", "risk": "medium", "fingerprint": "FP-new"},
                {"id": "B", "risk": "high", "fingerprint": "FP-seen"}]
        ordered = sf.order_candidates(rows, seen_fingerprints={"FP-seen"})
        self.assertEqual([r["id"] for r in ordered], ["B", "A"])  # 高风险优先，不被新颖度越过

    def test_novelty_orders_within_same_risk(self):
        rows = [{"id": "A", "risk": "high", "fingerprint": "FP-seen"},
                {"id": "B", "risk": "high", "fingerprint": "FP-new"}]
        ordered = sf.order_candidates(rows, seen_fingerprints={"FP-seen"})
        self.assertEqual([r["id"] for r in ordered], ["B", "A"])

    def test_order_never_drops_rows(self):
        rows = [{"id": f"TC-{i}", "risk": "medium", "fingerprint": "FP-same"} for i in range(5)]
        ordered = sf.order_candidates(rows, seen_fingerprints={"FP-same"})
        self.assertEqual(len(ordered), 5)  # 指纹全部已见也不去重

    def test_no_fingerprint_keeps_legacy_order(self):
        rows = [{"id": "B", "risk": "high"}, {"id": "A", "risk": "high"}]
        self.assertEqual([r["id"] for r in sf.order_candidates(rows)], ["A", "B"])


class ObserverStorageContractTests(unittest.TestCase):
    """观察器存储签名必须只读：采集 key/长度，绝不 setItem/removeItem/clear。"""

    def test_observer_collects_storage_readonly(self):
        src = (ROOT / "scripts" / "browser_observer.js").read_text(encoding="utf-8")
        self.assertIn("'localStorage'", src)
        self.assertIn("'sessionStorage'", src)
        self.assertIn("result.storage = {local:", src)
        self.assertNotIn("setItem(", src)
        self.assertNotIn("removeItem(", src)


if __name__ == "__main__":
    unittest.main()
