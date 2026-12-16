"""阶段 3 守卫：运行环境可移植化（V3/V7/V15 的机械下限）。

- api-test 默认配置路径搜索链的行为级测试（HOME 重定向三分支：
  都不存在→宿主无关新默认；仅 WorkBuddy 旧路径存在→兼容回退；
  新默认存在→新默认优先）；
- ui_baseline DEFAULT_PATHS 候选序（宿主无关在前、兼容回退在后）；
- 全部 SKILL.md 无裸 cwd 相对命令（python ../../scripts/ 形态）；
- references/portability.md 四类目录契约锚点存在。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
API_SCRIPTS = ROOT / "skills" / "api-test" / "scripts"
sys.path.insert(0, str(API_SCRIPTS))

import personal_config  # noqa: E402
import ui_baseline  # noqa: E402


class DefaultConfigPathTests(unittest.TestCase):
    def _with_home(self, home: Path):
        return mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)})

    def test_none_exist_returns_host_independent_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._with_home(Path(tmp)):
                result = personal_config._default_config_path()
        self.assertTrue(
            result.replace("\\", "/").endswith(".liheng/waa/wjx-api-test/personal_config.json"),
            f"无任何配置时应返回宿主无关新默认，实际 {result}",
        )
        self.assertNotIn(".workbuddy", result)

    def test_legacy_only_falls_back_for_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / ".workbuddy" / "wjx-api-test"
            legacy.mkdir(parents=True)
            (legacy / "personal_config.json").write_text("{}", encoding="utf-8")
            with self._with_home(Path(tmp)):
                result = personal_config._default_config_path()
        self.assertTrue(
            result.replace("\\", "/").endswith(".workbuddy/wjx-api-test/personal_config.json"),
            f"仅旧路径存在时应兼容回退，实际 {result}",
        )

    def test_new_default_preferred_when_both_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            new_dir = Path(tmp) / ".liheng" / "waa" / "wjx-api-test"
            legacy_dir = Path(tmp) / ".workbuddy" / "wjx-api-test"
            new_dir.mkdir(parents=True)
            legacy_dir.mkdir(parents=True)
            (new_dir / "personal_config.json").write_text("{}", encoding="utf-8")
            (legacy_dir / "personal_config.json").write_text("{}", encoding="utf-8")
            with self._with_home(Path(tmp)):
                result = personal_config._default_config_path()
        self.assertIn(".liheng", result, "两处都存在时新默认优先")


class UiBaselinePathsTests(unittest.TestCase):
    def test_default_paths_order_host_independent_first(self):
        paths = [p.replace("\\", "/") for p in ui_baseline.DEFAULT_PATHS]
        self.assertTrue(paths[0].endswith(".liheng/waa/wjx-api-test/ui_baseline.json"),
                        f"宿主无关默认应在首位，实际 {paths}")
        self.assertTrue(paths[1].endswith(".workbuddy/wjx-api-test/ui_baseline.json"),
                        f"WorkBuddy 兼容回退应在次位，实际 {paths}")


class SkillCommandCwdTests(unittest.TestCase):
    def test_no_bare_cwd_relative_skill_commands(self):
        offenders = []
        for md in ROOT.glob("skills/*/SKILL.md"):
            text = md.read_text(encoding="utf-8")
            if "python ../../scripts/" in text:
                offenders.append(md.relative_to(ROOT).as_posix())
        self.assertEqual(offenders, [], f"SKILL.md 存在裸 cwd 相对命令（宿主业务目录下不可达）：{offenders}")


class PortabilityDocTests(unittest.TestCase):
    def test_portability_doc_contract_anchors(self):
        doc = ROOT / "references" / "portability.md"
        self.assertTrue(doc.is_file(), "references/portability.md 不存在")
        text = doc.read_text(encoding="utf-8")
        for anchor in ("插件安装目录", "测试产物目录", "用户配置目录", "WJX_CONFIG", "~/.liheng/waa"):
            self.assertIn(anchor, text, f"四类目录契约缺锚点：{anchor}")


if __name__ == "__main__":
    unittest.main()