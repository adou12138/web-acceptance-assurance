"""kb_query 只读检索、契约统一选择与关系发现增量（合成知识库夹具，不依赖真实/私有 KB）。

覆盖 LH-KB-05 W1–W5 的最小反退化行为：
- status / route / search / resolve / read / contract 的输出口径、路径约束与降级；
- search 能命中正文（不受前 1500 字截断）、帮助导航噪声不作片段、个人字段默认屏蔽；
- resolve 保留全部来源引用：精确 ID、唯一标题、仅尾号候选不绑定、外部引用 unresolved；
- 契约定位只认契约原文（manifest action 精确匹配），多候选 ambiguous 不取首项，非契约来源不作候选；
- 关系发现保留 source_refs/hypothesis、显式范围分组、确认冲突不压成一个结论。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import business_knowledge as bk  # noqa: E402

KB_QUERY = SCRIPTS / "kb_query.py"
KB_LOAD = ROOT / "skills" / "api-test" / "scripts" / "kb_load_contract.py"
FLOW_DIR = ROOT / "skills" / "api-test" / "scripts"
STORY1 = "1000000000000000001"
STORY2 = "1000000000000000002"
STORY_A = "1000000000000000009"
ID22 = "9" * 16 + STORY2[-6:]

_KB_ENV_KEYS = ("KB_PATH", "QA_KB_HOME")
_MASKED_KB_ENV = {}


def setUpModule():
    # 仅在本模块测试作用域内屏蔽宿主知识库配置，缺安装/本地降级前提不受宿主影响；模块结束恢复外部值
    for key in _KB_ENV_KEYS:
        if key in os.environ:
            _MASKED_KB_ENV[key] = os.environ.pop(key)


def tearDownModule():
    os.environ.update(_MASKED_KB_ENV)
    _MASKED_KB_ENV.clear()


def _isolated_kb_env(extra=None):
    env = dict(os.environ)
    for key in _KB_ENV_KEYS:
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _dump(path: Path, obj):
    _write(path, json.dumps(obj, ensure_ascii=False, indent=2))


def build_fixture(base: Path) -> Path:
    kb = base / "user_knowledge"
    proj = kb / "project"

    # ---- wjx_help ----
    _dump(proj / "wjx_help" / "manifest.json", {
        "source": "wjx_help", "crawled_at": "2026-06-15T17:32:09+08:00",
        "articles": [
            {"helpid": "101", "title": "选项关联功能说明", "url": "https://example.invalid/help?helpid=101",
             "category": "", "file": "helpid_101_选项关联功能说明.md", "char_count": 120},
            {"helpid": "102", "title": "长文档样本", "url": "https://example.invalid/help?helpid=102",
             "category": "", "file": "helpid_102_长文档样本.md", "char_count": 2400},
        ],
        "failed": [], "failed_count": 0,
    })
    _write(proj / "wjx_help" / "articles" / "helpid_101_选项关联功能说明.md",
           "# 选项关联功能说明\n\n- 来源: https://example.invalid/help?helpid=101\n\n---\n\n"
           "图片没有添加Alt属性\n帮助中心\n>\n逻辑设置\n编辑此文章\n选项关联功能说明\n"
           "一、功能说明\n选项关联是指根据前面题目的选择显示后面题目的选项。\n")
    _write(proj / "wjx_help" / "articles" / "helpid_102_长文档样本.md",
           "# 长文档样本\n\n" + ("填充说明文字。" * 420) + "\n尾段线索词出现在后半段。\n")

    # ---- tapd_launched ----
    _dump(proj / "tapd_launched" / "manifest.json", {
        "source": "tapd_launched", "workspace_id": "1", "workspace_name": "样例",
        "status": "产品已上线", "since": "2023-06-16",
        "synced_at": "2026-06-16T09:58:50+08:00",
        "stories": [
            {"id": STORY1, "title": "支持批量复制问卷至文件夹", "url": "https://example.invalid/s1",
             "completed": "2024-11-03 22:45:59", "owner": "张三;李四;", "priority_label": "Middle",
             "category_name": "问卷编辑", "file": f"story_{STORY1}_支持批量复制问卷至文件夹.md",
             "char_count": 160},
            {"id": STORY2, "title": "复制问卷设置", "url": "https://example.invalid/s2",
             "completed": "2025-10-19 22:29:40", "owner": "王五;", "priority_label": "High",
             "category_name": "问卷设置", "file": f"story_{STORY2}_复制问卷设置.md",
             "char_count": 80},
        ],
        "failed": [], "failed_count": 0,
    })
    _write(proj / "tapd_launched" / "stories" / f"story_{STORY1}_支持批量复制问卷至文件夹.md",
           "# 支持批量复制问卷至文件夹\n\n- TAPD: https://example.invalid/s1\n"
           f"- story_id: {STORY1}\n- 状态: 产品已上线\n- 完成时间: 2024-11-03 22:45:59\n"
           "- 创建时间: 2024-10-16 17:29:03\n- 处理人: 张三;李四;\n- 优先级: Middle\n\n---\n\n"
           "需求背景\n用户需要批量复制相同问卷进行调研。\n需求描述\n"
           "1、仅可对本账号创建的文件夹操作。\n"
           "2、点击复制到文件夹后，将选中问卷以原标题复制到当前文件夹中。\n")
    _write(proj / "tapd_launched" / "stories" / f"story_{STORY2}_复制问卷设置.md",
           "# 复制问卷设置\n\n- TAPD: https://example.invalid/s2\n"
           f"- story_id: {STORY2}\n- 状态: 产品已上线\n- 完成时间: 2025-10-19 22:29:40\n"
           "- 处理人: 王五;\n- 优先级: High\n\n---\n\n"
           "流程审批：复制问卷时同步复制相关流程设置，并保持问卷设置一致。\n")

    # ---- wjx_site ----
    _dump(proj / "wjx_site" / "manifest.json", {
        "source": "wjx_site", "crawled_at": "2026-06-16T16:22:04+08:00",
        "pages": [
            {"page_id": "app_exam", "title": "在线考试", "url": "https://example.invalid/exam",
             "module": "应用展示", "description": "在线考试产品落地页", "requires_login": False,
             "category": "应用展示", "file": "page_app_exam_在线考试.md", "char_count": 50},
        ],
        "failed": [], "failed_count": 0,
    })
    _write(proj / "wjx_site" / "pages" / "page_app_exam_在线考试.md",
           "# 在线考试\n\n- 来源: https://example.invalid/exam\n- page_id: app_exam\n\n在线考试产品落地页\n")

    # ---- showdoc_api_docs ----
    _dump(proj / "showdoc_api_docs" / "manifest.json", {
        "source": "showdoc_api_docs", "description": "样例接口文档", "generated_at": "2026-09-07T08:52:22",
        "total_docs": 5,
        "docs": [
            {"id": "showdoc_001", "file": "开放接口文档/001_创建AI主页[2000002].md",
             "title": "2.1.14 创建AI主页[2000002]", "seq": "001", "category": "开放接口文档", "action": "2000002"},
            {"id": "showdoc_002", "file": "开放接口文档/002_接口甲[2000001].md",
             "title": "2.1.1 接口甲[2000001]", "seq": "002", "category": "开放接口文档", "action": "2000001"},
            {"id": "showdoc_003", "file": "开放接口文档/003_接口乙[2000001].md",
             "title": "2.1.2 接口乙[2000001]", "seq": "003", "category": "开放接口文档", "action": "2000001"},
            {"id": "showdoc_004", "file": "开放接口文档/004_标题编号冲突[9999999].md",
             "title": "2.1.3 接口丙[9999999]", "seq": "004", "category": "开放接口文档", "action": "2000003"},
            {"id": "showdoc_005", "file": "开放接口文档/005_缺失文件[2000004].md",
             "title": "2.1.4 缺失文件[2000004]", "seq": "005", "category": "开放接口文档", "action": "2000004"},
            {"id": "showdoc_006", "file": "000_开放能力.md",
             "title": "开放能力", "seq": "000", "category": "目录", "action": ""},
        ],
    })
    for rel, body in {
        "开放接口文档/001_创建AI主页[2000002].md":
            "# 2.1.14 创建AI主页[2000002]\n\n参数：html_content 必填；action=2000002。\n",
        "开放接口文档/002_接口甲[2000001].md": "# 接口甲[2000001]\n\n参数：a。\n",
        "开放接口文档/003_接口乙[2000001].md": "# 接口乙[2000001]\n\n参数：b。\n",
        "开放接口文档/004_标题编号冲突[9999999].md": "# 标题编号冲突[9999999]\n\naction 写 2000003。\n",
        "000_开放能力.md": "# 开放能力\n\n接口总览目录。\n",
    }.items():
        _write(proj / "showdoc_api_docs" / rel, body)

    # ---- distilled ----
    _dump(proj / "distilled" / "manifest.json", {
        "source": "distilled", "description": "样例蒸馏", "total_rules": 4,
        "rules": [
            {"id": "M01_R001", "title": "R001：复制问卷", "module": "M01_问卷编辑器",
             "file": "M01_R001_复制问卷.md", "char_count": 100},
            {"id": "M01_R002", "title": "R002：批量复制", "module": "M01_问卷编辑器",
             "file": "M01_R002_批量复制.md", "char_count": 80},
            {"id": "M01_R003", "title": "R003：选项与帮助", "module": "M01_问卷编辑器",
             "file": "M01_R003_选项与帮助.md", "char_count": 80},
            {"id": "M02_R001", "title": "R001：考试设置", "module": "M02_考试问卷",
             "file": "M02_R001_考试设置.md", "char_count": 60},
        ],
        "modules": [
            {"id": "M01", "title": "M01_问卷编辑器", "module": "M01_问卷编辑器",
             "file": "M01_问卷编辑器/M01_问卷编辑器.md", "char_count": 120},
            {"id": "M02", "title": "M02_考试问卷", "module": "M02_考试问卷",
             "file": "M02_考试问卷/M02_考试问卷.md", "char_count": 80},
        ],
        "total_modules": 2,
    })
    _write(proj / "distilled" / "rules" / "M01_R001_复制问卷.md",
           "# R001：复制问卷\n\n**模块**: M01_问卷编辑器\n\n"
           "- 来源：tapd_launched(支持批量复制问卷至文件夹)\n"
           "- 规则描述：复制问卷。\n- 影响范围：PC端\n- 测试要点：验证复制后问卷标题自动添加副本标识。\n")
    _write(proj / "distilled" / "rules" / "M01_R002_批量复制.md",
           "# R002：批量复制\n\n**模块**: M01_问卷编辑器\n\n"
           f"- 来源：tapd_launched(story_{ID22}相关)\n"
           "- 规则描述：批量复制到文件夹。\n- 影响范围：PC端\n- 测试要点：验证标题。\n")
    _write(proj / "distilled" / "rules" / "M01_R003_选项与帮助.md",
           "# R003：选项与帮助\n\n**模块**: M01_问卷编辑器\n\n"
           f"- 来源：story_{STORY_A}, helpid_101, showdoc https://www.showdoc.com.cn/x/999, wjx_help(helpid_102)\n"
           "- 规则描述：选项关联显示。\n- 影响范围：全平台\n- 测试要点：验证子题显示。\n")
    _write(proj / "distilled" / "rules" / "M02_R001_考试设置.md",
           "# R001：考试设置\n\n**模块**: M02_考试问卷\n\n"
           "- 来源：tapd_launched\n- 规则描述：考试设置。\n- 测试要点：验证考试设置。\n")
    _write(proj / "distilled" / "M01_问卷编辑器" / "M01_问卷编辑器.md",
           "# M01_问卷编辑器\n\n## 通用业务规则\n\n### R001：复制问卷\n- 来源：tapd_launched(支持批量复制问卷至文件夹)\n"
           "- 复制问卷应保留内容。\n\n### R002：批量复制\n- 批量复制到文件夹。\n")
    _write(proj / "distilled" / "M02_考试问卷" / "M02_考试问卷.md",
           "# M02_考试问卷\n\n## 通用业务规则\n\n### R001：考试设置\n- 来源：tapd_launched\n")
    _write(proj / "distilled" / "INDEX.md",
           "# L5知识库索引\n\n> 版本：样例 | 模块数：2 | 蒸馏日期：2026-07-07\n\n"
           "| 编号 | 模块名称 | TAPD | Help | Site | 合计 | 规则数 | 关键词 |\n"
           "|------|----------|------|------|------|------|--------|--------|\n"
           "| M01 | 问卷编辑器 | 2 | 1 | 0 | 3 | 3 | 复制、编辑、选项、外观 |\n"
           "| M02 | 考试问卷 | 1 | 0 | 0 | 1 | 1 | 考试、成绩、阅卷 |\n\n"
           "## 模块间关联关系\n\n"
           "| 模块 | 关联模块 |\n|---|---|\n"
           "| M01_问卷编辑器 | M02(考试题型)、M10(问卷设置) |\n")
    _dump(proj / "distilled" / "classification_result.json",
          {"M01_问卷编辑器": {"tapd_launched": "2", "wjx_help": "1"},
           "M02_考试问卷": {"tapd_launched": "1"}})
    _dump(proj / "distilled" / "M01_问卷编辑器" / "_source_titles.json",
          {"tapd_launched": ["支持批量复制问卷至文件夹", "复制问卷设置"],
           "wjx_help": ["选项关联功能说明"]})
    _dump(proj / "distilled" / "M02_考试问卷" / "_source_titles.json",
          {"tapd_launched": ["考试设置调整"]})

    # ---- business_flows ----
    _dump(proj / "business_flows" / "manifest.json",
          {"source": "business_flows", "version": 1,
           "docs": [{"id": "survey_lifecycle", "title": "问卷生命周期业务流程", "file": "survey_lifecycle.json",
                     "kind": "business_flow"}]})
    _dump(proj / "business_flows" / "survey_lifecycle.json",
          {"flow_id": "survey_lifecycle", "knowledge_status": "confirmed_scope_pending_execution_approval",
           "approval": {"approved": False},
           "steps": [{"step": 1, "name": "创建"}, {"step": 2, "name": "复制到文件夹"}],
           "confirmed_rules": [{"rule": "复制问卷保留设置"}]})

    # ---- api_relations ----
    _dump(proj / "api_relations" / "manifest.json",
          {"source": "api_relations", "description": "接口依赖", "generated_at": "2026-09-28",
           "total_docs": 1,
           "docs": [{"id": "api_relations_index", "file": "接口依赖关系.md", "title": "接口依赖关系",
                     "kind": "api_relation", "actions": ["2000002"]}]})
    _write(proj / "api_relations" / "接口依赖关系.md",
           "# 接口依赖关系\n\n- 2000002 前需先调用 2000002 前置接口（契约声明）。\n")

    # 干扰项：一份蒸馏规则文件名/正文含契约 action，不得被选作契约
    _write(proj / "distilled" / "rules" / "M01_R004_干扰契约[2000002].md",
           "# R004 干扰\n\n- 来源：tapd_launched\n- 提到 action 2000002\n")
    return kb


class KbQueryFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls._tmp.name)
        cls.kb = build_fixture(cls.base)
        # 把干扰规则加进 manifest（文件真实存在，验证 distill 不作契约候选）
        mf_path = cls.kb / "project" / "distilled" / "manifest.json"
        mf = json.loads(mf_path.read_text(encoding="utf-8"))
        mf["rules"].append({"id": "M01_R004", "title": "R004：干扰契约[2000002]", "module": "M01_问卷编辑器",
                            "file": "M01_R004_干扰契约[2000002].md", "char_count": 40})
        _dump(mf_path, mf)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, args, kb=None, env_extra=None, script=None):
        env = _isolated_kb_env(env_extra)
        cmd = [sys.executable, "-B", str(script or KB_QUERY)]
        if kb is not False:
            cmd += ["--kb", str(kb or self.kb)]
        cmd += list(args)
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env, timeout=120)
        data = None
        try:
            data = json.loads(r.stdout)
        except ValueError:
            pass
        return r, data

    # ---- W1: status / route / search / resolve / read / contract ----

    def test_status_reports_all_sources_and_missing_files(self):
        r, d = self._run(["status"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "partial")  # showdoc_005 文件缺失
        by = {x["source"]: x for x in d["items"]}
        self.assertEqual(by["wjx_help"]["items_count"], 2)
        self.assertEqual(by["wjx_help"]["failed_count"], 0)
        self.assertEqual(by["tapd_launched"]["event_date_range"],
                         {"min": "2024-11-03 22:45:59", "max": "2025-10-19 22:29:40"})
        self.assertIsNone(by["business_flows"]["collected_at"])
        self.assertFalse(by["business_flows"]["failed_count_known"])
        self.assertEqual(by["showdoc_api_docs"]["missing_files"], 1)
        self.assertTrue(by["distilled"]["readable"])
        self.assertEqual(by["distilled"]["collected_at"], "2026-07-07")

    def test_explicit_invalid_kb_does_not_fallback_to_env(self):
        r, d = self._run(["status"], kb=self.base / "not_exists", env_extra={"KB_PATH": str(self.kb)})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(d["status"], "unavailable")
        self.assertIn("不存在", d["warnings"][0])

    def test_missing_kb_arg_and_env_is_nonzero(self):
        r, d = self._run(["status"], kb=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(d["status"], "unavailable")

    def test_route_returns_module_starts_with_real_entry_reasons(self):
        r, d = self._run(["route", "--text", "批量复制问卷到文件夹"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertLessEqual(len(d["items"]), 3)
        top = d["items"][0]
        self.assertEqual(top["id"], "M01")
        self.assertEqual(top["kind"], "module_route")
        self.assertTrue(any("支持批量复制问卷至文件夹" in e["title"] for e in top["related_entries"]))
        self.assertIn("routing_preference", top["applicability"])
        self.assertTrue(any(m["module"] == "M02" for m in top["related_modules"]))

    def test_route_no_match_and_empty_text_error(self):
        r, d = self._run(["route", "--text", "完全无关的天气查询"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(d["status"], "no_match")
        r2, d2 = self._run(["route", "--text", "   "])
        self.assertNotEqual(r2.returncode, 0)

    def test_route_include_enrichment_flag_accepted_with_local_degrade_note(self):
        r, d = self._run(["route", "--text", "批量复制问卷到文件夹", "--include-enrichment"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertTrue(any("--include-enrichment" in w for w in d.get("warnings", [])))

    def test_explicit_fake_shared_config_still_effective_in_isolated_scope(self):
        # 隔离只屏蔽宿主继承值；显式传入的临时假共享入口与显式 --kb 仍生效
        fake_home = self.base / "fake_shared_home"
        fake_home.mkdir(exist_ok=True)
        (fake_home / "kb.py").write_text(
            "import json, sys\n"
            "raw = sys.argv[1:]\n"
            "kb = raw[raw.index('--kb') + 1]\n"
            "print(json.dumps({'schema': 'kb-query/1', 'status': 'partial', 'command': 'status',\n"
            "                  'items': [], 'warnings': ['fake-shared-hit'], 'kb_root': kb}))\n",
            encoding="utf-8")
        r, d = self._run(["status"], env_extra={"QA_KB_HOME": str(fake_home), "KB_PATH": "fake-kb-env"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "partial")
        self.assertIn("fake-shared-hit", d.get("warnings", []))

    def test_search_body_beyond_1500_chars_and_help_noise_skipped(self):
        # 长文档：目标词在 2000+ 字之后仍能命中
        r, d = self._run(["search", "--query", "尾段线索词", "--source", "wjx_help"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertEqual(d["items"][0]["id"], "102")
        self.assertEqual(d["items"][0]["match_basis"], "body")
        self.assertIn("尾段线索词", d["items"][0]["snippet"])
        # 帮助页导航噪声不选作片段
        r2, d2 = self._run(["search", "--query", "前面题目", "--source", "wjx_help"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        it = d2["items"][0]
        self.assertIn("选项关联是指", it["snippet"])
        self.assertNotIn("编辑此文章", it["snippet"])
        self.assertTrue(it["lines"])

    def test_search_module_dedupe_and_explicit_filters(self):
        # 规则单条与模块汇总同源去重：M01 汇总 md 不应与 M01_R001/R002 重复出现
        r, d = self._run(["search", "--query", "复制问卷", "--source", "distilled", "--limit", "20"])
        self.assertEqual(r.returncode, 0, r.stderr)
        hit_ids = [x["id"] for x in d["items"]]
        self.assertIn("M01_R001", hit_ids)
        self.assertNotIn("M01", hit_ids)
        self.assertTrue(any("已去重模块汇总" in w for w in d["warnings"]))
        # 显式 --module 只做硬过滤；未限定时保留相邻模块
        r2, d2 = self._run(["search", "--query", "考试", "--source", "distilled", "--module", "M02"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertTrue(d2["items"])
        self.assertTrue(all(x["id"].startswith("M02") for x in d2["items"]))
        r3, d3 = self._run(["search", "--query", "考试", "--source", "distilled"])
        self.assertTrue(any(x["id"].startswith("M02") for x in d3["items"]))
        # 截断披露
        r4, d4 = self._run(["search", "--query", "复制", "--source", "distilled", "--limit", "1"])
        self.assertTrue(d4["truncated"])
        self.assertIn("continue_with", d4)

    def test_search_covers_flows_and_relations(self):
        r, d = self._run(["search", "--query", "生命周期", "--source", "business_flows"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["items"][0]["id"], "survey_lifecycle")
        self.assertEqual(d["items"][0]["applicability"], "pending_approval")  # 审批态不升级为确认
        r2, d2 = self._run(["search", "--query", "前置接口", "--source", "api_relations"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(d2["items"][0]["id"], "api_relations_index")

    def test_search_and_read_mask_personal_fields(self):
        r, d = self._run(["search", "--query", "张三", "--source", "tapd_launched"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertNotIn("张三", d["items"][0]["snippet"])
        self.assertIn("已屏蔽", d["items"][0]["snippet"])
        r2, d2 = self._run(["read", "--source", "tapd_launched", "--id", STORY1, "--match", "处理人"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        text = "\n".join(x["text"] for x in d2["items"][0]["excerpt"])
        self.assertIn("已屏蔽", text)
        self.assertNotIn("张三", text)
        # 原文件未被修改
        raw = (self.kb / "project" / "tapd_launched" / "stories" / f"story_{STORY1}_支持批量复制问卷至文件夹.md").read_text(encoding="utf-8")
        self.assertIn("张三", raw)

    def test_read_truncation_and_start_line_continuation(self):
        r, d = self._run(["read", "--source", "wjx_help", "--id", "102", "--max-chars", "300"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(d["truncated"])
        first = d["items"][0]
        self.assertEqual(first["start_line"], 1)
        self.assertGreater(d["next_start_line"], 1)
        r2, d2 = self._run(["read", "--source", "wjx_help", "--id", "102",
                            "--start-line", str(d["next_start_line"]), "--max-chars", "300"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertGreater(d2["items"][0]["excerpt"][0]["line"], first["excerpt"][-1]["line"])

    def test_read_no_match_and_missing_file(self):
        r, d = self._run(["read", "--source", "wjx_help", "--id", "102", "--match", "根本不存在词"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(d["status"], "no_match")
        r2, d2 = self._run(["read", "--source", "wjx_help", "--id", "nope"])
        self.assertEqual(d2["status"], "no_match")
        r3, d3 = self._run(["read", "--source", "showdoc_api_docs", "--id", "showdoc_005"])
        self.assertEqual(d3["status"], "unavailable")
        self.assertTrue(any("原文文件不存在" in w for w in d3["warnings"]))

    def test_resolve_title_match_and_all_reference_shapes(self):
        # 唯一标题匹配：给出原文位置与日期，但注明不等于适用
        r, d = self._run(["resolve", "--rule", "M01_R001"])
        self.assertEqual(r.returncode, 0, r.stderr)
        refs = d["items"][0]["references"]
        self.assertEqual(refs[0]["resolution"], "title_match")
        m = refs[0]["matched"][0]
        self.assertEqual(m["id"], STORY1)
        self.assertEqual(m["event_date"], "2024-11-03 22:45:59")
        self.assertIn("不等于", refs[0]["note"] + d["advisory"])

        # 22 位长 ID：不按截位自动绑定，只给尾号候选
        r2, d2 = self._run(["resolve", "--rule", "M01_R002"])
        refs2 = d2["items"][0]["references"]
        self.assertEqual(refs2[0]["resolution"], "candidate_tail_only")
        self.assertEqual(refs2[0]["matched"], [])
        self.assertEqual(refs2[0]["candidates"][0]["id"], STORY2)
        self.assertEqual(d2["status"], "partial")

        # 多来源全部保留：精确 story_id、help id、外部 URL unresolved、wjx_help 括号 id
        r3, d3 = self._run(["resolve", "--rule", "M01_R003"])
        self.assertEqual(r3.returncode, 0, r3.stderr)
        refs3 = d3["items"][0]["references"]
        kinds = [(x["kind"], x["resolution"]) for x in refs3]
        self.assertIn(("tapd_id", "unresolved"), kinds)  # story_...0009 不在清单
        self.assertIn(("help_id", "exact_id"), kinds)    # helpid_101
        self.assertIn(("showdoc_url", "external_unresolved"), kinds)
        self.assertIn(("help_id", "exact_id"), kinds)    # wjx_help(helpid_102) -> 也解析
        self.assertEqual(sum(1 for x in refs3 if x["resolution"] == "exact_id"), 2)

    def test_resolve_missing_rule_and_unspecified_source(self):
        r, d = self._run(["resolve", "--rule", "M99_R999"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(d["status"], "no_match")
        r2, d2 = self._run(["resolve", "--rule", "M02_R001"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        ref = d2["items"][0]["references"][0]
        self.assertEqual(ref["kind"], "unspecified_source")
        self.assertEqual(ref["resolution"], "unresolved")
        self.assertEqual(d2["status"], "partial")

    # ---- W2: contract 统一定位 ----
    def test_contract_unique_action_selects_only_showdoc_contract(self):
        r, d = self._run(["contract", "--action", "2000002"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertEqual(len(d["items"]), 1)
        it = d["items"][0]
        self.assertEqual(it["id"], "showdoc_001")
        self.assertIn("showdoc_api_docs/", it["rel_path"])
        self.assertIn("manifest.action", it["match_basis"])
        # 蒸馏规则 M01_R004 虽文件名/正文含 2000002，不得被选作契约
        self.assertNotIn("distilled", it["rel_path"])

    def test_contract_ambiguous_lists_candidates_without_picking_first(self):
        r, d = self._run(["contract", "--action", "2000001"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ambiguous")
        self.assertEqual({x["id"] for x in d["items"]}, {"showdoc_002", "showdoc_003"})
        self.assertTrue(all(x["resolution"] == "candidate" for x in d["items"]))
        self.assertIn("不取首项", d["advisory"])

    def test_contract_title_conflict_missing_file_and_no_match(self):
        # 标题编号与 manifest.action 冲突 → 拒绝，不当作契约
        r, d = self._run(["contract", "--action", "2000003"])
        self.assertEqual(d["status"], "no_match")
        self.assertTrue(any("标题编号" in w for w in d["warnings"]))
        # 清单登记但文件缺失 → partial（不是无记录，也不模糊选别处）
        r2, d2 = self._run(["contract", "--action", "2000004"])
        self.assertEqual(d2["status"], "partial")
        self.assertTrue(any("不存在" in w for w in d2["warnings"]))
        # 不存在的 action
        r3, d3 = self._run(["contract", "--action", "9999998"])
        self.assertEqual(d3["status"], "no_match")

    def test_contract_keyword_returns_title_category_matches(self):
        r, d = self._run(["contract", "--keyword", "AI主页"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertEqual([x["id"] for x in d["items"]], ["showdoc_001"])

    def test_kb_load_contract_cli_uses_unified_selection(self):
        r, d = self._run(["--action", "2000001", "--no-print"], script=KB_LOAD)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("契约定位状态: ambiguous", r.stdout)
        self.assertIn("多候选未自动选择", r.stdout)
        r2, _ = self._run(["--action", "2000002", "--no-print"], script=KB_LOAD)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("创建AI主页[2000002]", r2.stdout)
        self.assertNotIn("M01_R004", r2.stdout)

    def test_flow_resolve_uses_unified_selection(self):
        code = (
            "import sys, json; sys.path.insert(0, r'%s'); import flow; "
            "print(json.dumps({'ok': flow.resolve_contract_from_kb('2000002', r'%s'), "
            "'amb': flow.resolve_contract_from_kb('2000001', r'%s'), "
            "'none': flow.resolve_contract_from_kb('2000003', r'%s')}, ensure_ascii=False))"
            % (FLOW_DIR, self.kb, self.kb, self.kb))
        env = _isolated_kb_env()
        r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"] and d["ok"].endswith("001_创建AI主页[2000002].md"))
        self.assertIsNone(d["amb"])
        self.assertIsNone(d["none"])

    def test_legacy_kb_without_manifest_keeps_filename_compat_but_excludes_non_contract(self):
        legacy = self.base / "legacy_kb"
        _write(legacy / "project" / "showdoc_api_docs" / "demo" / "033_创建AI主页[2000107].md", "# 创建AI主页\n")
        _write(legacy / "project" / "distilled" / "rules" / "M20_R091_干扰[2000107].md", "# 蒸馏规则\n")
        r, d = self._run(["contract", "--action", "2000107"], kb=legacy)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertEqual(len(d["items"]), 1)
        self.assertIn("showdoc_api_docs", d["items"][0]["rel_path"])
        self.assertNotIn("distilled", d["items"][0]["rel_path"])

    def test_legacy_generic_openapi_contract_dir_is_supported(self):
        legacy = self.base / "legacy_openapi"
        _write(legacy / "project" / "contracts" / "openapi_3000001.yaml", "openapi: 3.0.0\ninfo:\n  title: demo\n")
        r, d = self._run(["contract", "--action", "3000001"], kb=legacy)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "ok")
        self.assertEqual(d["items"][0]["rel_path"], "contracts/openapi_3000001.yaml")
        self.assertEqual(d["items"][0]["match_basis"], "legacy_filename")

    def test_one_corrupt_source_does_not_block_other_sources(self):
        import shutil
        broken = self.base / "broken_kb"
        if broken.exists():
            shutil.rmtree(broken)
        shutil.copytree(self.kb, broken)
        _write(broken / "project" / "wjx_help" / "manifest.json", "{not valid json")
        r, d = self._run(["status"], kb=broken)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "partial")
        by = {x["source"]: x for x in d["items"]}
        self.assertEqual(by["wjx_help"]["status"], "partial")
        self.assertFalse(by["wjx_help"]["readable"])
        self.assertTrue(by["distilled"]["readable"])
        r2, d2 = self._run(["search", "--query", "复制问卷", "--limit", "3"], kb=broken)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(d2["status"], "ok")
        self.assertTrue(d2["items"])
        # 损坏来源仍如实出现在 warnings 中，但不阻断其它来源
        self.assertTrue(any("wjx_help" in w or "来源清单不可读" in w for w in d2["warnings"]))

    def test_read_rejects_manifest_path_traversal(self):
        bad = self.base / "bad_kb"
        _write(bad / "project" / "outside.md", "# 不应被读到\n")
        _dump(bad / "project" / "wjx_help" / "manifest.json", {
            "source": "wjx_help", "crawled_at": None,
            "articles": [{"helpid": "1", "title": "越界", "file": "../../outside.md"}],
            "failed": [], "failed_count": 0,
        })
        r, d = self._run(["read", "--source", "wjx_help", "--id", "1"], kb=bad)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(d["status"], "no_match")  # 越界条目在清单加载时被拒绝
        self.assertNotIn("不应被读到", r.stdout)

    def test_w3_relations_source_refs_hypothesis_scope_and_conflict(self):
        facts = {"product_knowledge": [
            {"object": "副本", "action": "复制", "entry": "目标列表",
             "condition": "单条复制且目标无同名项",
             "checkable_result": "按对象标识重开，比较列表与详情名称",
             "confirmed": False, "source_refs": ["local:ref-A"], "hypothesis": "列表展示与详情可能取自不同字段"}]}
        row = bk.discover_relations(facts)["relations"][0]
        self.assertEqual(row["source_refs"], ["local:ref-A"])
        self.assertEqual(row["hypothesis"], "列表展示与详情可能取自不同字段")
        self.assertEqual(row["condition"], "单条复制且目标无同名项")
        self.assertEqual(row["condition_source"], "explicit")
        self.assertEqual(row["given_condition"], "单条复制且目标无同名项")
        self.assertIn("尚待确认", row["applicability_hint"])
        self.assertEqual(row["applicability"], "to_confirm")
        self.assertFalse(row["verified_dependency"])

        # 同四元组、不同显式条件：各自成条，不互相覆盖确认状态
        two = bk.discover_relations({"product_knowledge": [
            {"object": "副本", "action": "复制", "entry": "目标列表", "condition": "单条复制",
             "checkable_result": "比较名称", "confirmed": False},
            {"object": "副本", "action": "复制", "entry": "目标列表", "condition": "批量复制",
             "checkable_result": "比较名称", "confirmed": True, "evidence": "需求已确认批量"}]})
        self.assertEqual(len(two["relations"]), 2)
        states = {r["given_condition"]: r["applicability"] for r in two["relations"]}
        self.assertEqual(states, {"单条复制": "to_confirm", "批量复制": "confirmed"})

        # 同范围：已确认来源 + 未确认来源 → 保留冲突，不压成 confirmed
        conflict = bk.discover_relations({
            "product_knowledge": [
                {"object": "副本", "action": "复制", "entry": "目标列表", "condition": "单条复制",
                 "checkable_result": "比较名称", "confirmed": True, "evidence": "文档"}],
            "page_entries": [
                {"object": "副本", "action": "复制", "entry": "目标列表", "condition": "单条复制",
                 "checkable_result": "比较名称"}]})
        cr = conflict["relations"][0]
        self.assertTrue(cr["confirmation_conflict"])
        self.assertEqual(cr["applicability"], "to_confirm")
        self.assertEqual(set(cr["sources"]), {"product_knowledge", "page_entries"})

        # 无 entry 分支也保留 action/条件/可核对结果/来源
        no_entry = bk.discover_relations({"product_knowledge": [
            {"object": "副本", "action": "复制", "condition": "单条复制",
             "checkable_result": "比较名称", "confirmed": False, "source_refs": ["local:r1"]}]})
        nr = no_entry["relations"][0]
        self.assertEqual(nr["action"], "复制")
        self.assertEqual(nr["condition"], "单条复制")
        self.assertEqual(nr["source_refs"], ["local:r1"])
        self.assertEqual(nr["entry"], "")

        # 旧输入无显式范围：仍按原四元组去重合并
        old = bk.discover_relations({
            "requirement": {"object": "问卷", "action": "复制", "entry": "列表",
                            "checkable_result": "复制结果", "basis": "需求"},
            "page_entries": [{"object": "问卷", "action": "复制", "entry": "列表",
                              "checkable_result": "复制结果"}]})
        self.assertEqual(len([r for r in old["relations"] if r["object"] == "问卷"]), 1)
        self.assertEqual(set(old["relations"][0]["sources"]), {"requirement", "page_entries"})

    def test_docs_wire_kb_query_and_unified_contract_entry(self):
        agent = (ROOT / "agents" / "web-acceptance-assurance.md").read_text(encoding="utf-8")
        self.assertIn("scripts/kb_query.py", agent)
        auto = (ROOT / "references" / "autonomous-testing.md").read_text(encoding="utf-8")
        self.assertIn("scripts/kb_query.py", auto)
        self.assertIn("skills/api-test/scripts/kb_load_contract.py", auto)
        self.assertNotIn("`scripts/kb_load_contract.py` 只是接口契约入口", auto)
        self.assertIn("source_refs", auto)


class SharedEngineArchitecture(unittest.TestCase):
    """通用知识引擎可迁移性、源/安装分离、版本化输出与降级（纯合成夹具）。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls._tmp.name)
        cls.kb = build_fixture(cls.base / "fixture_base")
        cls.engine = ROOT / "scripts" / "kb_engine"
        cls.installed = cls.base / "extracted_engine"
        cls.installed.mkdir(parents=True)
        import shutil
        shutil.copytree(cls.engine, cls.installed / "kb_engine")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, cmd, env_extra=None, cwd=None):
        env = _isolated_kb_env(env_extra)
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env, cwd=cwd, timeout=120)
        data = None
        try:
            data = json.loads(r.stdout)
        except ValueError:
            pass
        return r, data

    def test_standalone_engine_versioned_json_and_relocation(self):
        # 从仓库外独立目录、不同 cwd 运行，证明源目录与安装目录分离
        cmd = [sys.executable, "-B", "-m", "kb_engine", "--kb", str(self.kb), "status"]
        r, d = self._run(cmd, cwd=str(self.installed))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["schema"], "kb-query/1")
        self.assertEqual(d["schema_version"], 1)
        self.assertEqual(d["engine_name"], "kb_engine")
        self.assertTrue(d["engine_version"])
        self.assertEqual(d["status"], "partial")
        self.assertGreaterEqual(len(d["items"]), 7)

    def test_role_detection_independent_of_source_dir_names(self):
        # 把来源目录改成任意名字，角色仍按 manifest 结构识别
        import shutil
        moved = self.base / "renamed_kb" / "user_knowledge"
        shutil.copytree(self.kb, moved)
        proj = moved / "project"
        for old, new in (("wjx_help", "alpha"), ("tapd_launched", "beta"),
                         ("showdoc_api_docs", "gamma"), ("distilled", "delta"),
                         ("business_flows", "epsilon"), ("api_relations", "zeta"),
                         ("wjx_site", "eta")):
            (proj / old).rename(proj / new)
        r, d = self._run([sys.executable, "-B", "-m", "kb_engine", "--kb", str(moved), "status"],
                         cwd=str(self.installed))
        self.assertEqual(r.returncode, 0, r.stderr)
        roles = {x["source"]: x["role"] for x in d["items"]}
        self.assertEqual(roles["alpha"], "help_article")
        self.assertEqual(roles["beta"], "requirement_history")
        self.assertEqual(roles["gamma"], "api_contract")
        self.assertEqual(roles["delta"], "distilled")
        self.assertEqual(roles["epsilon"], "business_flow")
        self.assertEqual(roles["zeta"], "api_relation")
        self.assertEqual(roles["eta"], "site_page")

    def test_kb_precedence_and_invalid_explicit_root(self):
        r, d = self._run([sys.executable, "-B", "-m", "kb_engine", "status"],
                         env_extra={"KB_PATH": str(self.kb)}, cwd=str(self.installed))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(d["status"], "partial")
        r2, d2 = self._run([sys.executable, "-B", "-m", "kb_engine", "--kb",
                            str(self.base / "missing"), "status"],
                           env_extra={"KB_PATH": str(self.kb)}, cwd=str(self.installed))
        self.assertEqual(r2.returncode, 2)
        self.assertEqual(d2["status"], "unavailable")
        self.assertIn("不存在", d2["warnings"][0])

    def test_wrapper_degrades_when_shared_engine_is_absent(self):
        standalone = self.base / "wrapper_only"
        standalone.mkdir()
        (standalone / "kb_query.py").write_text((ROOT / "scripts" / "kb_query.py").read_text(encoding="utf-8"),
                                                encoding="utf-8")
        r, d = self._run([sys.executable, "-B", str(standalone / "kb_query.py"),
                          "--kb", str(self.kb), "status"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(d["schema"], "kb-query/1")
        self.assertEqual(d["status"], "unavailable")
        self.assertIn("kb_engine", d["warnings"][0])

    def test_api_skill_standalone_without_engine(self):
        # 只拷贝技能脚本到隔离目录，不提供 kb_engine，仍可独立定位契约
        skill_dir = self.base / "isolated_api_skill"
        skill_dir.mkdir()
        (skill_dir / "kb_load_contract.py").write_text(KB_LOAD.read_text(encoding="utf-8"), encoding="utf-8")
        r, _ = self._run([sys.executable, "-B", str(skill_dir / "kb_load_contract.py"),
                          "--kb", str(self.kb), "--action", "2000002", "--no-print"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("创建AI主页[2000002]", r.stdout)
        self.assertNotIn("M01_R004", r.stdout)

    def test_engine_sources_have_no_private_or_host_hardcoding(self):
        private = ("qa-req2testcase-generator", "web-acceptance-assurance", "D:\\\\TestCase")
        source_names = ("wjx_help", "tapd_launched", "showdoc_api_docs")
        generic_core = {"profiles.py", "core.py", "cli.py", "version.py",
                        "__init__.py", "__main__.py"}
        for py in sorted(self.engine.glob("*.py")):
            text = py.read_text(encoding="utf-8")
            for needle in private:
                self.assertNotIn(needle, text, "%s 含私有/宿主路径" % py.name)
            if py.name in generic_core:
                for needle in source_names:
                    self.assertNotIn(needle, text, "%s 绑定了具体来源" % py.name)
            else:
                # wiki.py 是可选项适配层，允许来源段记号预设，但不得拼接具体目录
                for needle in source_names:
                    self.assertNotIn(needle + "/", text, "%s 绑定了来源目录" % py.name)


class KbEngineAuditHardeningTests(unittest.TestCase):
    """审核增量：JSON 参数错误契约、逐项路径解析/越界保护、NFKC 预筛兜底、来源段精确提取与脱敏。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.kb = self.base / "kb"
        proj = self.kb / "project"

        # 混合 file 写法来源：root.md 在根，b.md 在 sub/，dup.md 在两个子目录同名冲突
        _dump(proj / "mix" / "manifest.json", {
            "source": "mix",
            "docs": [
                {"id": "r1", "title": "根目录文档", "file": "root.md"},
                {"id": "b1", "title": "子目录乙文档", "file": "b.md"},
                {"id": "d1", "title": "重名冲突文档", "file": "dup.md"},
            ],
        })
        _write(proj / "mix" / "root.md",
               "# 根目录文档\n\n兼容符号①与全角Ａ在此，联系 13800138000 或 tester@example.com。\n")
        _write(proj / "mix" / "sub" / "b.md", "# 子目录乙文档\n\n乙独有正文词乙xyz。\n")
        _write(proj / "mix" / "s1" / "dup.md", "第一处 dup 内容\n")
        _write(proj / "mix" / "s2" / "dup.md", "第二处 dup 内容\n")

        # 自定义来源 custom_kb
        _dump(proj / "custom_kb" / "manifest.json", {
            "source": "custom_kb",
            "docs": [{"id": "c001", "title": "自定义条目标题", "file": "c001.md"}],
        })
        _write(proj / "custom_kb" / "c001.md", "# 自定义条目标题\n\n自定义原文内容。\n")

        # 帮助来源 + 带括号限定标题
        _dump(proj / "help_src" / "manifest.json", {
            "helpid": "1",
            "articles": [{"helpid": "501", "title": "限定标题(仅管理员)", "file": "h501.md"}],
        })
        _write(proj / "help_src" / "h501.md", "# 限定标题(仅管理员)\n\n管理员可见说明。\n")

        # 蒸馏来源：验证只取行首来源标签、保留括号、自定义来源括号、手机号邮箱脱敏
        _dump(proj / "dist" / "manifest.json", {
            "rules": [{"id": "M01_R001", "title": "R1", "module": "M01_测试",
                       "file": "M01_R001.md"}],
            "modules": [{"id": "M01", "title": "M01_测试", "module": "M01_测试",
                         "file": "M01_测试/M01_测试.md"}],
        })
        _write(proj / "dist" / "rules" / "M01_R001.md",
               "# R1\n\n- 来源：custom_kb(自定义条目标题), 限定标题(仅管理员), 联系电话 13912345678、mailme@test.org\n"
               "- 测试要点：该规则的来源涉及多方（本句提到 来源：叙述性引用不应抽取）。\n")
        _write(proj / "dist" / "M01_测试" / "M01_测试.md", "# M01_测试\n")
        _dump(proj / "dist" / "M01_测试" / "_source_titles.json",
              {"help_src": ["限定标题(仅管理员)"]})

    def tearDown(self):
        self._tmp.cleanup()

    def _run_kb_query(self, args, env_extra=None):
        env = _isolated_kb_env(env_extra)
        r = subprocess.run([sys.executable, "-B", str(KB_QUERY), "--kb", str(self.kb)] + list(args),
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, timeout=60)
        return r, json.loads(r.stdout)

    def test_argparse_errors_return_json_envelope(self):
        for argv in (["search"], ["status", "--bogus-flag"], ["read", "--source", "mix"]):
            r, d = self._run_kb_query(list(argv))
            self.assertEqual(r.returncode, 2, (argv, r.stdout, r.stderr))
            self.assertEqual(d["schema"], "kb-query/1")
            self.assertEqual(d["status"], "unavailable")
            self.assertEqual(d["error_code"], "invalid_arguments")

        # 独立 -m kb_engine 入口同样结构化
        env = _isolated_kb_env()
        r = subprocess.run([sys.executable, "-B", "-m", "kb_engine", "search"],
                           cwd=str(SCRIPTS), capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error_code"], "invalid_arguments")

        # 引擎缺失时的降级 parser 参数错误也必须输出 JSON 而非 argparse 文本退出
        lone = self.base / "lone"
        lone.mkdir()
        (lone / "kb_query.py").write_text(KB_QUERY.read_text(encoding="utf-8"), encoding="utf-8")
        r2 = subprocess.run([sys.executable, "-B", str(lone / "kb_query.py"), "search"],
                            capture_output=True, text=True, encoding="utf-8", env=_isolated_kb_env())
        self.assertEqual(r2.returncode, 2, r2.stdout)
        d2 = json.loads(r2.stdout)
        self.assertEqual(d2["schema"], "kb-query/1")
        self.assertEqual(d2["status"], "unavailable")

    def test_per_item_prefix_ambiguity_and_nfkc_fallback(self):
        r, d = self._run_kb_query(["search", "--query", "乙xyz"])
        self.assertEqual(r.returncode, 0)
        self.assertTrue(any(x["id"] == "b1" for x in d["items"]), d)

        # 两个子目录同名文件不盲选，明确披露缺失/歧义
        r, d = self._run_kb_query(["search", "--query", "第一处 dup"])
        self.assertFalse(any(x["id"] == "d1" for x in d["items"]))
        r, d = self._run_kb_query(["status"])
        mix = next(x for x in d["items"] if x["source"] == "mix")
        self.assertEqual(mix["missing_files"], 1)

        # NFKC 预筛防假阴性：全角查询命中半角，半角数字命中带圈字符
        r, d = self._run_kb_query(["search", "--query", "全角a"])
        self.assertTrue(any(x["id"] == "r1" for x in d["items"]), d)
        self.assertIsNotNone(d["items"][0]["lines"])
        r, d = self._run_kb_query(["search", "--query", "1"])
        self.assertTrue(any(x["id"] == "r1" for x in d["items"]), d)
        body_hits = [x for x in d["items"] if x["match_basis"] == "body"]
        self.assertTrue(body_hits and all(x["lines"] for x in body_hits))

        # 手机号与邮箱默认脱敏
        for it in d["items"]:
            self.assertNotIn("13800138000", it["snippet"] or "")
            self.assertNotIn("tester@example.com", it["snippet"] or "")

    def test_resolve_label_only_parens_custom_source_and_masking(self):
        r, d = self._run_kb_query(["resolve", "--rule", "M01_R001"])
        self.assertEqual(r.returncode, 0, r.stderr)
        it = d["items"][0]
        self.assertNotIn("叙述性引用不应抽取", it["source_text"])
        self.assertNotIn("13912345678", it["source_text"])
        self.assertNotIn("mailme@test.org", it["source_text"])
        refs = it["references"]
        # custom_kb(自定义条目标题) 在指定来源内精确解析
        self.assertTrue(any(x["resolution"] == "title_match" and
                            x["matched"] and x["matched"][0]["id"] == "c001" for x in refs), refs)
        # 中文括号限定词不丢失，完整标题精确命中
        self.assertTrue(any(x["resolution"] == "title_match" and
                            x["matched"] and x["matched"][0]["id"] == "501" for x in refs), refs)

        # --module 过滤：命中 _source_titles 近似标题时给出正确方向的提示
        r2, d2 = self._run_kb_query(["search", "--query", "管理员可见", "--module", "M01"])
        self.assertEqual(r2.returncode, 0, d2)
        self.assertTrue(any("近似筛选" in w for w in d2["warnings"]), d2["warnings"])


if __name__ == "__main__":
    unittest.main()
