"""Batch operations on a portable EasyCCD dataset, using only Python's standard library."""
from __future__ import annotations

import argparse
import csv
import json
import zlib
from pathlib import Path

from core.dataset_lab import describe, evaluate, read_labels, save_labels
from core.dataset_live import recover
from core.dataset_store import SPLITS, archive, catalog, extract, metadata, read_run, verify


def main() -> int:
    parser = argparse.ArgumentParser(description="EasyCCD 实验库：采集归档、标注、整组回归")
    parser.add_argument("--root", type=Path, required=True, help="实验库目录")
    subs = parser.add_subparsers(dest="op", required=True)
    add = subs.add_parser("add", help="导入原始 v2 CSV")
    add.add_argument("csv", type=Path)
    add.add_argument("--name", required=True)
    for field in ("route", "light", "firmware", "note"):
        add.add_argument("--" + field, default="")
    add.add_argument("--split", choices=SPLITS, default="dev")
    subs.add_parser("list", help="查看实验和编号")
    subs.add_parser("verify", help="校验所有原始数据、清单及标注")
    subs.add_parser("recover", help="只恢复中断记录的完整行").add_argument("part", type=Path)
    out = subs.add_parser("export", help="还原原始 CSV")
    out.add_argument("id")
    out.add_argument("csv", type=Path)
    label = subs.add_parser("label", help="追加区间标注：ID 批次 起始帧 结束帧 期望峰数")
    label.add_argument("id")
    for field in ("batch", "start", "end", "peaks"):
        label.add_argument(field, type=int)
    label.add_argument("--note", default="")
    run = subs.add_parser("run", help="批量回归一个分组")
    run.add_argument("--engine", type=Path, required=True, help="选择自行编译的可信 ccd_replay")
    run.add_argument("--split", choices=SPLITS, required=True)
    compare = subs.add_parser("compare", help="对比相同样本和标注上的两次回归")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("candidate", type=Path)
    args = parser.parse_args()
    root = args.root
    try:
        if args.op == "add":
            meta = metadata(args.name, route=args.route, light=args.light, firmware=args.firmware,
                            note=args.note, split=args.split)
            print(archive(root, args.csv, meta)["id"])
        elif args.op == "recover":
            print(recover(root, args.part)["id"])
        elif args.op == "export":
            extract(root, args.id, args.csv)
        elif args.op == "label":
            old = read_labels(root, read_run(root, args.id))
            annotation = {k: getattr(args, k) for k in ("batch", "start", "end", "peaks", "note")}
            print(json.dumps(save_labels(root, args.id, [*old, annotation], old), ensure_ascii=False))
        elif args.op == "compare":
            print(describe(args.candidate, args.baseline))
        elif args.op == "run":
            folder = evaluate(root, [i["id"] for i in catalog(root) if i["split"] == args.split], args.engine)
            print(describe(folder))
            print(folder)
        else:
            items = catalog(root)
            if args.op == "verify" and not items:
                raise ValueError("实验库为空或路径不存在")
            for item in items:
                if args.op == "verify":
                    verify(root, item["id"])
                labels = read_labels(root, item)
                print(item["id"], item["split"], item["name"], item["frames"], "帧，标注区间", len(labels))
    except (OSError, ValueError, TypeError, KeyError, EOFError, zlib.error, csv.Error) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
