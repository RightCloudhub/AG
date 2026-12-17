#!/usr/bin/env python3
"""Generate the DRAFT routing set (plan L-10) from templates over pilot triples.

Rows are template-labeled (`annotation_status: draft_auto`). They are not the
independently annotated set the plan requires: two annotators must review them
and agreement must be reported before held-out results are claimed.

  PYTHONPATH=src python scripts/gen_routing_set.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLING_SEED = 20261104
PER_CLASS = 100
CHITCHAT = (
    "hello",
    "hi",
    "你好",
    "thanks",
    "谢谢",
    "what can you do",
    "你能做什么",
    "who are you",
    "你是谁",
    "good morning",
)
SINGLE_EN = {
    "CEO_OF": ("Who is the CEO of {tail}?", "What is the name of {tail}'s CEO?"),
    "SUBSIDIARY_OF": ("What is the parent company of {head}?", "Who owns {head}?"),
}
SINGLE_ZH = {
    "CEO_OF": ("{tail} 的 CEO 是谁？",),
    "SUBSIDIARY_OF": ("{head} 的母公司是哪家？",),
}
MULTI = (
    "Who is the CEO of the parent company of {a}?",
    "{a} 的母公司的 CEO 是谁？",
    "Which company is both a competitor of {a} and a supplier to {b}?",
    "How is {a} connected to {b}?",
    "Where is the parent company of {a} headquartered?",
)
AMBIGUOUS = ("Tell me about {a}.", "{a} 怎么样？", "What about {a}?")


def _facts(path: Path) -> list[tuple[str, str, str]]:
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    return [(r["head"]["name"], str(r["relation"]).upper(), r["tail"]["name"]) for r in rows]


def _row(question: str, label: str, slice_name: str) -> dict[str, object]:
    digest = hashlib.sha256(f"{label}|{question}".encode()).hexdigest()[:12]
    return {
        "id": f"route-{digest}",
        "question": question,
        "label": label,
        "slice": slice_name,
        "annotation_status": "draft_auto",
    }


def _single(facts: list[tuple[str, str, str]]) -> list[dict[str, object]]:
    rows = []
    for head, relation, tail in facts:
        for template in SINGLE_EN.get(relation, ()):
            rows.append(_row(template.format(head=head, tail=tail), "single_hop", "en"))
        for template in SINGLE_ZH.get(relation, ()):
            rows.append(_row(template.format(head=head, tail=tail), "single_hop", "zh"))
    return rows


def _multi(names: list[str], rng: random.Random) -> list[dict[str, object]]:
    rows = []
    for name in names:
        other = rng.choice(names)
        for template in MULTI:
            rows.append(_row(template.format(a=name, b=other), "multi_hop", "template"))
        for template in AMBIGUOUS:
            rows.append(_row(template.format(a=name), "multi_hop", "ambiguous"))
    return rows


def build_rows(facts: list[tuple[str, str, str]], *, per_class: int) -> list[dict[str, object]]:
    rng = random.Random(SAMPLING_SEED)
    names = sorted({head for head, _, _ in facts})
    groups = [_single(facts), _multi(names, rng)]
    chat = [_row(q, "chitchat", "chat") for q in CHITCHAT]
    picked = list(chat)
    for group in groups:
        unique = list({str(row["id"]): row for row in group}.values())
        rng.shuffle(unique)
        picked.extend(unique[: per_class * 2])
    return picked


def split_rows(rows: list[dict[str, object]]) -> tuple[list[object], list[object]]:
    """Deterministic hash split, so adding rows never moves existing ones."""
    dev: list[object] = []
    heldout: list[object] = []
    for row in sorted(rows, key=lambda r: str(r["id"])):
        bucket = int(str(row["id"]).split("-")[1], 16) % 2
        (dev if bucket == 0 else heldout).append(row)
    return dev, heldout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--triples", default="data/processed/pilot_triples.jsonl")
    parser.add_argument("--out-dir", default="evals/datasets")
    parser.add_argument("--per-class", type=int, default=PER_CLASS)
    args = parser.parse_args()
    rows = build_rows(_facts(ROOT / args.triples), per_class=args.per_class)
    dev, heldout = split_rows(rows)
    for name, split in (("routing_dev", dev), ("routing_heldout", heldout)):
        path = ROOT / args.out_dir / f"{name}.jsonl"
        lines = [json.dumps(row, ensure_ascii=False) for row in split]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"{path}: {len(split)} rows, sha256={hashlib.sha256(path.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
