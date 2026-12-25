"""Versioned labels and immutable, comparable test reports; no GUI or serial dependencies."""
from __future__ import annotations

import csv
import hashlib
import json
import uuid
from collections import Counter
from pathlib import Path

from core.csv_io import CsvCancelled, safe_label
from core.dataset_score import score_report, validate_labels
from core.dataset_store import Cancel, read_run, run_dir, staging, utc_now, verify, write_json
from core.firmware_replay import MODES, analyze


class StaleLabels(ValueError):
    pass


def check_ranges(item: dict, labels: list[dict]) -> None:
    validate_labels(labels)
    for label in labels:
        if not any(label["batch"] == batch and lo <= label["start"] <= label["end"] <= hi
                   for batch, lo, hi in item["segments"]):
            raise ValueError("标注必须在同批连续帧内，不能包含缺失帧")


def read_labels(root: Path, item: dict) -> list[dict]:
    labels = json.loads((run_dir(root, item["id"]) / "labels.json").read_text(encoding="utf-8"))
    check_ranges(item, labels)
    return labels


def save_labels(root: Path, key: str, labels: list[dict], previous: list[dict]) -> list[dict]:
    item = read_run(root, key)
    check_ranges(item, labels)
    if read_labels(root, item) != previous:
        raise StaleLabels("标注已被更新，请重新打开实验后再编辑")
    ordered = sorted(labels, key=lambda label: (label["batch"], label["start"]))
    write_json(run_dir(root, key) / "labels.json", ordered)
    return ordered


def _fingerprint(data: object) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _engine_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(262144), b""):
            digest.update(block)
    return digest.hexdigest()


def evaluate(root: Path, keys: list[str], engine: Path, *, cancelled: Cancel = lambda: False) -> Path:
    """Evaluate one split. A partial report is never published, even on late cancellation."""
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("请至少选择一个实验，且不能重复")
    created = utc_now()
    engine_sha = _engine_hash(engine)
    destination = root / "reports" / (created[:19].replace(":", "") + "-" + uuid.uuid4().hex[:8])
    total = {mode: Counter() for mode in MODES}
    version = split = None
    snapshots = []
    with staging(destination.parent) as folder:
        with (folder / "summary.csv").open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["分组", "实验编号", "名称", "路段", "光照", "采集固件", "回放源码", "档位", "全部帧", "标注帧",
                             "峰数符合", "符合率", "漏检", "误检", "峰数错", "全部零峰", "最长零峰", "跳号数", "覆盖数"])
            for key in sorted(keys):
                if cancelled():
                    raise CsvCancelled()
                item = verify(root, key, cancelled=cancelled)
                if split is not None and split != item["split"]:
                    raise ValueError("调参、验收和演示必须分开回归")
                split = item["split"]
                labels = read_labels(root, item)
                report = folder / f"{key}-frames.csv"
                summary = analyze(run_dir(root, key) / "raw.csv.gz", report, engine, cancelled=cancelled)
                config = [summary.revision, summary.normalized, summary.width_filter]
                if version is not None and config != version:
                    raise ValueError("运行中回放器版本发生了变化，未发布报告")
                version = config
                scores = score_report(report, labels, folder / f"{key}-errors.csv", cancelled=cancelled)
                snapshots.append(dict(manifest=item, labels=labels, scores=scores))
                for mode, counts in scores.items():
                    total[mode].update(counts)
                    rate = f'{counts["correct"]/counts["labeled"]:.2%}' if counts["labeled"] else ""
                    writer.writerow([split, key, *(safe_label(item[k]) for k in ("name", "route", "light", "firmware")),
                                     summary.revision, mode, counts["total"], counts["labeled"], counts["correct"], rate,
                                     counts["miss"], counts["false_positive"], counts["wrong_count"], counts["zero"],
                                     summary.stats[mode].longest_zero, item["gaps"],
                                     "" if item["unknown_overwrites"] else item["overwritten"]])
        if _engine_hash(engine) != engine_sha:
            raise ValueError("运行期间回放程序被替换")
        corpus = _fingerprint([(s["manifest"]["sha256"], s["labels"]) for s in snapshots])
        write_json(folder / "result.json", dict(schema="easyccd-result-1", created=created, split=split, corpus=corpus,
                   engine_sha256=engine_sha, version=version, runs=snapshots, totals=total))
        if cancelled():
            raise CsvCancelled()
        folder.rename(destination)
    return destination


def read_result(folder: Path) -> dict:
    data = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != "easyccd-result-1":
        raise ValueError("不是 EasyCCD 实验报告目录")
    return data


def describe(folder: Path, baseline: Path | None = None) -> str:
    current = read_result(folder)
    lines = [f'{current["split"]} · {len(current["runs"])} 场实验 · 回放源码 {current["version"][0]}']
    old = read_result(baseline) if baseline is not None else None
    if old:
        if old["corpus"] != current["corpus"] or old["split"] != current["split"]:
            raise ValueError("两份报告的分组、原始样本或标注不同，不可直接比较")
        lines.append(f'与 {old["version"][0]} 比较（相同样本、标注）')
    for mode, counts in current["totals"].items():
        count, hit = counts["labeled"], counts["correct"]
        text = f'{mode}：{counts["total"]} 帧，零峰 {counts["zero"]}'
        if count:
            text += f'，标注峰数符合 {hit}/{count} ({hit/count:.1%})，漏检 {counts["miss"]}，误检 {counts["false_positive"]}'
            text += f'，峰数错 {counts["wrong_count"]}'
            if old:
                text += f'，符合数变化 {hit - old["totals"][mode]["correct"]:+d}'
        else:
            text += "，无标注，不评分"
        lines.append(text)
    lines.append("仅评价标注帧的峰数，不代表定位正确或实车通过率。")
    return "\n".join(lines)
