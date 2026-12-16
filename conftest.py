"""pytest 启动配置。

方案要求 ``--import-mode=importlib``，但 pytest 9 的该选项目前不是 ini 键。
pytest 在 Config.parse 中先解析参数、再触发 pytest_load_initial_conftests；
此处同时更新已知命名空间与 Config.option（后续导入器读取后者），并显式提供
tests 目录，供 3 个按模块名复用夹具的既有测试使用。不使用 addopts/testpaths。
"""
from __future__ import annotations

from pathlib import Path
import sys


def pytest_configure(config):
    # 根 conftest 自身在 initial-conftest 阶段才被加载，收不到更早的
    # pytest_load_initial_conftests；pytest_configure 在收集测试模块前执行，
    # 此时覆盖导入器读取的最终选项即可。显式命令行仍优先。
    explicit = any(x == "--import-mode" or x.startswith("--import-mode=")
                   for x in config.invocation_params.args)
    if not explicit:
        config.option.importmode = "importlib"
        config.known_args_namespace.importmode = "importlib"


ROOT = Path(__file__).resolve().parent
TESTS = ROOT / "tests"
for candidate in (str(ROOT), str(TESTS)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)
