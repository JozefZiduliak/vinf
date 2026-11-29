"""Draw the 11-point interpolated precision-recall curve, one line per system,
averaged over the gold queries. Same inputs as src.evaluate.

    uv run python -m src.plot_pr        # writes docs/pr_curve.png
"""

import json

import matplotlib

matplotlib.use("Agg")  # no display needed
import matplotlib.pyplot as plt

from src.evaluate import EVAL, LEVELS, interpolated, load_lookup, resolve

OUTPUT = "docs/pr_curve.png"


def main() -> None:
    gold = {k: v for k, v in json.loads((EVAL / "gold.json").read_text()).items() if not k.startswith("_")}
    lookup = load_lookup()
    systems = sorted(p.name for p in (EVAL / "runs").iterdir() if p.is_dir())

    fig, ax = plt.subplots(figsize=(6, 4))
    for system in systems:
        curves = []
        for qid, q in gold.items():
            relevant, _ = resolve(q["relevant"], lookup)
            ranked = (EVAL / "runs" / system / f"{qid}.txt").read_text().split()
            curves.append(interpolated(ranked, relevant))
        mean = [sum(c[i] for c in curves) / len(curves) for i in range(len(LEVELS))]
        ax.plot(LEVELS, mean, marker="o", label=system)

    ax.set_xlabel("recall")
    ax.set_ylabel("interpolated precision")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(OUTPUT, dpi=150)
    print("written", OUTPUT)


if __name__ == "__main__":
    main()
