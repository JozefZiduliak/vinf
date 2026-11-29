"""Retrieval evaluation: precision, recall, average precision, MAP and the
11-point interpolated precision-recall curve for every run in data/eval/runs.

    data/eval/gold.json          query id -> query text + relevant pages (gold)
    data/eval/titles.tsv         slug, wiki_title, scientific_name, source
    data/eval/runs/<system>/<qid>.txt   ranked slugs, one per line

    uv run python -m src.evaluate
"""

import json
from pathlib import Path

EVAL = Path("data/eval")
K = 10  # precision and recall are reported at this cutoff
LEVELS = [i / 10 for i in range(11)]  # 0.0, 0.1, ... 1.0


def load_lookup() -> dict[str, str]:
    """Every name a gold entry may use (slug, wiki title, scientific name) -> slug."""
    lookup: dict[str, str] = {}
    for line in (EVAL / "titles.tsv").open(encoding="utf-8"):
        parts = line.rstrip("\n").split("\t")
        if len(parts) != 4:  # a stray tab inside a scientific name
            continue
        slug, title, sci, _ = parts
        for key in (slug, title, sci):
            if key:
                lookup.setdefault(key, slug)
    return lookup


def resolve(names: list[str], lookup: dict[str, str]) -> tuple[set[str], list[str]]:
    found, missing = set(), []
    for name in names:
        slug = lookup.get(name) or lookup.get(name.replace("_", " "))
        (found.add(slug) if slug else missing.append(name))
    return found, missing


def precision_at(ranked: list[str], relevant: set[str], k: int) -> float:
    return sum(1 for s in ranked[:k] if s in relevant) / k


def recall_at(ranked: list[str], relevant: set[str], k: int) -> float:
    return sum(1 for s in ranked[:k] if s in relevant) / len(relevant)


def average_precision(ranked: list[str], relevant: set[str]) -> float:
    """Mean of precision at every rank where a relevant document appears,
    divided by the number of relevant documents (missed ones count as 0)."""
    hits, total = 0, 0.0
    for i, slug in enumerate(ranked, start=1):
        if slug in relevant:
            hits += 1
            total += hits / i
    return total / len(relevant)


def interpolated(ranked: list[str], relevant: set[str]) -> list[float]:
    """Precision at the 11 standard recall levels: for each level, the best
    precision reached at any rank whose recall is >= the level."""
    points = []
    hits = 0
    for i, slug in enumerate(ranked, start=1):
        if slug in relevant:
            hits += 1
            points.append((hits / len(relevant), hits / i))
    return [max((p for r, p in points if r >= level), default=0.0) for level in LEVELS]


def load_gold() -> dict[str, dict]:
    """Gold queries. A query Google answered with no species page has an empty
    list: nothing can be relevant, so it is left out of every metric."""
    gold = {}
    for qid, q in json.loads((EVAL / "gold.json").read_text()).items():
        if qid.startswith("_"):
            continue
        if not q["relevant"]:
            print(f"{qid} ({q['query']}): empty gold, left out of the metrics")
            continue
        gold[qid] = q
    return gold


def main() -> None:
    gold = load_gold()
    lookup = load_lookup()
    systems = sorted(p.name for p in (EVAL / "runs").iterdir() if p.is_dir())

    relevant: dict[str, set[str]] = {}
    for qid, q in gold.items():
        relevant[qid], missing = resolve(q["relevant"], lookup)
        if missing:
            print(f"{qid}: not in the index, dropped from gold: {missing}")
    print()

    curves: dict[str, list[list[float]]] = {s: [] for s in systems}
    print(f"| dopyt | systém | P@{K} | R@{K} | AP | zásahy v top {K} |")
    print("|---|---|---|---|---|---|")
    aps: dict[str, list[float]] = {s: [] for s in systems}
    for qid, q in gold.items():
        rel = relevant[qid]
        for system in systems:
            ranked = (EVAL / "runs" / system / f"{qid}.txt").read_text().split()
            ap = average_precision(ranked, rel)
            aps[system].append(ap)
            curves[system].append(interpolated(ranked, rel))
            marks = "".join("+" if s in rel else "-" for s in ranked[:K])
            print(
                f"| {q['query']} | {system} | {precision_at(ranked, rel, K):.2f} "
                f"| {recall_at(ranked, rel, K):.2f} | {ap:.2f} | `{marks}` |"
            )
    print()
    print("| systém | MAP |")
    print("|---|---|")
    for system in systems:
        print(f"| {system} | {sum(aps[system]) / len(aps[system]):.3f} |")
    print()
    print(f"11-bodová interpolovaná precision, priemer cez dopyty ({len(gold)})")
    print("| recall | " + " | ".join(systems) + " |")
    print("|---|" + "---|" * len(systems))
    for i, level in enumerate(LEVELS):
        row = [sum(c[i] for c in curves[s]) / len(curves[s]) for s in systems]
        print(f"| {level:.1f} | " + " | ".join(f"{v:.2f}" for v in row) + " |")


if __name__ == "__main__":
    main()
