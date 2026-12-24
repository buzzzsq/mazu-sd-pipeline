"""Plot the entity coverage and CRM relation categories reported in Figure 2."""
import argparse
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.cli import bootstrap
from common.paths import p

RELATION_LABELS = {
    "crm_direct": "Direct or inverse",
    "crm_conditional": "Conditional",
    "eventification": "Event modelling",
    "local_extension": "Local only",
}


def save_bars(path, labels, values, annotations, ylabel, colors):
    fig, ax = plt.subplots(figsize=(10.4, 5.4), layout="constrained")
    bars = ax.bar(labels, values, color=colors)
    ax.bar_label(bars, labels=annotations, padding=4)
    ax.margins(y=0.15)
    ax.set_ylabel(ylabel)
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_axisbelow(True)
    ax.grid(axis="y", alpha=0.18)
    ax.tick_params(axis="x", labelrotation=20)
    fig.savefig(path, dpi=230)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage", type=Path, help="coverage_report.json from cidoc_interop.py")
    parser.add_argument("--output", type=Path, help="directory for the two PNG plots")
    bootstrap()
    args = parser.parse_args()
    coverage = args.coverage or p("application.cidoc_interop") / "data/results/coverage_report.json"
    out = args.output or coverage.parent
    report = json.loads(coverage.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)

    total = report["entities"]
    specific = report["entity_specific_crm_class_count"]
    entity_values = [specific, total - specific]
    labels = ["Specific CRM class", "Generic or local only"]
    annotations = [f"{n:,}\n({n / total:.2%})" if total else "0" for n in entity_values]
    save_bars(out / "entity_mapping_chart.png", labels, entity_values,
              annotations, "Unified entities", ["#527C8B", "#ABB0B6"])

    values = [report["category_counts"][key] for key in RELATION_LABELS]
    total = sum(values)
    annotations = [f"{value:,}\n({value / total:.2%})" if total else "0" for value in values]
    save_bars(out / "relation_classification_chart.png", list(RELATION_LABELS.values()), values,
              annotations, "Source relations", ["#BAAD90", "#4F758E", "#AA605C", "#868EAE"])
    print(f"Figure 2 charts saved to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
