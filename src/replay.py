"""Headless EasyCCD raw CSV -> robot detector comparison. No Qt or serial port required."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from core.firmware_replay import analyze


def main() -> int:
    parser = argparse.ArgumentParser(description="对比机器人 C 寻线算法的默认、低、高梯度档位")
    parser.add_argument("source", type=Path, help="已标记为 raw 的 EasyCCD v2 CSV")
    parser.add_argument("--engine", type=Path, required=True, help="自行构建的可信 ccd_replay 可执行文件")
    parser.add_argument("--output", type=Path, required=True, help="另存为的新 CSV 路径")
    parser.add_argument("--replace", action="store_true", help="允许替换已有报告")
    args = parser.parse_args()
    if args.output.exists() and not args.replace:
        parser.error("报告已存在，请改名或指定 --replace")
    try:
        summary = analyze(args.source, args.output, args.engine)
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(summary.describe())
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
