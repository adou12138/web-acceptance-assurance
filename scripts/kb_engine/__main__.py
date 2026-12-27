# -*- coding: utf-8 -*-
"""独立运行入口：python kb_engine --kb <KB_ROOT> <command>。"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_engine.cli import main

if __name__ == "__main__":
    sys.exit(main())
