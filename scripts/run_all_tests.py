"""零依赖一键运行全部单元测试套件（无需安装 pytest 也可执行）。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_FILES = [
    "tests/test_sandbox_and_v0.py",
    "tests/test_eval_harness.py",
    "tests/test_v1_v2_agents.py",
    "tests/test_engineering_stability.py",
]


def main() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    print("=== 开始运行 AIOps Eval Lab 全量单元测试 ===")
    failed: list[str] = []
    for rel_path in TEST_FILES:
        abs_path = PROJECT_ROOT / rel_path
        print(f"\n>>> 运行 {rel_path} ...")
        proc = subprocess.run([sys.executable, str(abs_path)], env=env, cwd=PROJECT_ROOT)
        if proc.returncode != 0:
            failed.append(rel_path)

    print("\n" + "=" * 52)
    if failed:
        print(f"测试失败：{', '.join(failed)}")
        sys.exit(1)
    print(f"全部 {len(TEST_FILES)} 个测试文件（共 18 组用例）全部通过！")


if __name__ == "__main__":
    main()
