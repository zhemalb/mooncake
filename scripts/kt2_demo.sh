#!/usr/bin/env bash
# Short KT2 demo: unit tests, one repeat per configuration around the crossover, plots from this run.
set -euo pipefail
out="$1"
python="${PYTHON:-python3.13}"
plot_python="${PLOT_PYTHON:-$python}"
cd "$(dirname "$0")/.."

echo "== 1/3 BlockStore: unit-тесты, включая лимит RAM с LRU =="
./build/block_store_test
echo
echo "== 2/3 Два узла и прокси с лимитом полосы: RAM A, файл A, прогрев половины блоков =="
# Широкая таблица не помещается в кадр, она остаётся в summary.md.
"$python" -B scripts/benchmark_prefix.py --rates 5 10 20 --repeats 1 --out "$out" | grep -v '^|'
echo "Таблица: $out/summary.md"
echo
echo "== 3/3 Графики из журнала этого прогона =="
"$plot_python" -B scripts/plot_kt2.py "$out/measurements.jsonl" --out "$out/plots"
"$plot_python" -B scripts/plot_kt2.py "$out/measurements.jsonl" --out "$out/plots" --format png
ls "$out/plots"
