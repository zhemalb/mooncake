#!/usr/bin/env python3
"""Draw KT2 charts from a measurements.jsonl series."""

import argparse
import collections
import json
import pathlib
import statistics

import matplotlib

matplotlib.use("svg")
import matplotlib.pyplot as plt  # noqa: E402

# Без даты и со стабильными id SVG пересобирается байт в байт.
plt.rcParams.update({"svg.hashsalt": "kt2", "svg.fonttype": "none"})
SVG_METADATA = {"Date": None, "Creator": None}


def save(fig, out):
    if out.suffix == ".svg":
        fig.savefig(out, metadata=SVG_METADATA)
    else:
        fig.savefig(out, dpi=150)
    plt.close(fig)


def load(path):
    series = collections.defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        series[row["scenario"], row["mode"], row["rate_mib_s"]].append(row)
    return series


def band(series, scenario, mode, rates, value):
    rows = [[value(r) for r in series[scenario, mode, rate]] for rate in rates]
    medians = [statistics.median(v) for v in rows]
    spread = [[m - min(v) for m, v in zip(medians, rows)], [max(v) - m for m, v in zip(medians, rows)]]
    return medians, spread


def latency_chart(series, rates, out):
    fig, (cold, warm) = plt.subplots(1, 2, figsize=(11, 4.2), sharey=True)
    elapsed = lambda r: r["elapsed_ms"]
    total = lambda r: r["prefetch_ms"] + r["elapsed_ms"]
    for scenario, label in (("ram", "получение из RAM A"), ("file", "получение из файла A")):
        cold.errorbar(rates, *band(series, scenario, "remote", rates, elapsed), marker="o", capsize=3, label=label)
    cold.errorbar(rates, *band(series, "ram", "recompute", rates, elapsed), marker="s", capsize=3,
                  label="контроль: пересчёт")
    ideal = [series["ram", "remote", rate][0]["ideal_ms"] for rate in rates]
    cold.plot(rates, ideal, "k--", linewidth=1, label="расчёт передачи 4 МиБ")
    cold.axhline(series["ram", "recompute", rates[0]][0]["ideal_ms"], color="grey", linestyle=":",
                 label="модель пересчёта")
    cold.set_title("Холодный B, 16 блоков")

    warm.errorbar(rates, *band(series, "prefetched", "remote", rates, total), marker="o", capsize=3,
                  label="прогрев + получение 8 блоков")
    warm.errorbar(rates, *band(series, "prefetched", "recompute", rates, total), marker="s", capsize=3,
                  label="прогрев + пересчёт 8 блоков")
    warm.errorbar(rates, *band(series, "ram", "remote", rates, elapsed), marker="^", capsize=3, alpha=0.5,
                  label="холодное получение из RAM A")
    warm.set_title("Половина блоков прогрета заранее")

    for ax in (cold, warm):
        ax.set_xscale("log", base=2)
        ax.set_xticks(rates, [f"{r:g}" for r in rates])
        ax.set_xlabel("Лимит полосы A → B, МиБ/с")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
    repeats = len(series["ram", "remote", rates[0]])
    spread = "один повтор" if repeats == 1 else f"медиана и диапазон, повторов: {repeats}"
    cold.set_ylabel(f"Время до готовности префикса на B, мс\n({spread})")
    fig.tight_layout()
    save(fig, out)


def overhead_chart(series, rates, out):
    fig, ax = plt.subplots(figsize=(7, 4.2))
    width = 0.38
    for shift, scenario, label in ((-width / 2, "ram", "RAM A"), (width / 2, "file", "файл A")):
        rows = [series[scenario, "remote", rate] for rate in rates]
        proxy = [statistics.median(r["proxy_request_body_ms"] - r["ideal_ms"] for r in v) for v in rows]
        rest = [statistics.median(r["elapsed_ms"] - r["proxy_request_body_ms"] for r in v) for v in rows]
        xs = [i + shift for i in range(len(rates))]
        ax.bar(xs, proxy, width, label=f"{label}: тело в прокси сверх расчёта")
        ax.bar(xs, rest, width, bottom=proxy, label=f"{label}: вне участка прокси")
    ax.set_xticks(range(len(rates)), [f"{r:g}" for r in rates])
    ax.set_xlabel("Лимит полосы A → B, МиБ/с")
    ax.set_ylabel("Сверх расчёта передачи, мс (медиана)")
    ax.set_title("Из чего складывается превышение над расчётом")
    ax.grid(axis="y", alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    save(fig, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=pathlib.Path)
    parser.add_argument("--out", type=pathlib.Path, required=True, help="Directory for the SVG files")
    parser.add_argument("--format", choices=("svg", "png"), default="svg", help="png is for the demo video")
    args = parser.parse_args()
    series = load(args.measurements)
    rates = sorted({rate for _, _, rate in series})
    args.out.mkdir(parents=True, exist_ok=True)
    latency_chart(series, rates, args.out / f"latency.{args.format}")
    overhead_chart(series, rates, args.out / f"overhead.{args.format}")


if __name__ == "__main__":
    main()
