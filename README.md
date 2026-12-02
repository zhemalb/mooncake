# Mooncake: глобальный многоуровневый KV-кэш

Задание
[P29. Mooncake: глобальный многоуровневый KV-кэш](https://distsys.ru/osukhoroslov/nis2/src/branch/main/project-tasks/p29-mooncake.md)

Участники

- Кирилл Агафонов
- Артем Акимов
- Альберт Жемуков

## Сокращённый запуск

### Требования для macOS

- macOS на Apple Silicon (проверено на arm64)
- Homebrew
- Xcode Command Line Tools (Apple Clang 17)
- CMake 3.24 или новее
- Ninja
- Python 3.14 для сборки userver
- Python 3.13 для замеров, тестов и демонстрации
- OpenSSL 3
- curl

### Установка зависимостей

```bash
brew install cmake ninja boost fmt yaml-cpp libev c-ares cctz openssl@3 curl nghttp2 \
  icu4c re2 cryptopp abseil googletest google-benchmark clang-format pkgconf python@3.13 python@3.14
```

### Сборка

Скрипт настраивает и собирает `cache_node` и `block_store_test`. ICU и OpenSSL 3 берёт из
Homebrew. Для zlib использует macOS SDK. Недостающие зависимости, которые userver умеет
скачивать, CMake загрузит в `build/`.

```bash
bash scripts/build_kt2_macos.sh
```

### Тесты

Скрипт собирает узел, запускает модульные тесты и поднимает два узла. Проверяет, что блок
можно записать и прочитать из памяти, с диска и через соседний узел.

```bash
scripts/check_node.sh
```

Чтобы включить LRU, задайте положительный `ram-limit-bytes` в `configs/config_vars.yaml`.
Лимит учитывает суммарный размер данных блоков в RAM. Вытесненные и слишком большие блоки
остаются в файловом слое. Значение `0` отключает лимит и используется по умолчанию.

### Ubuntu 24.04 ARM64

Сборку Release проверили на Ubuntu 24.04 ARM64 с системным Boost 1.83.0.
Установите остальные зависимости из [списка userver v3.2 для Ubuntu 24.04](https://github.com/userver-framework/userver/blob/v3.2/scripts/docs/en/deps/ubuntu-24.04.md).
Для Mooncake также нужны пакеты Boost 1.83 из команды ниже.

```bash
sudo apt-get update
sudo apt-get install libboost1.83-dev libboost-atomic1.83-dev \
  libboost-program-options1.83-dev libboost-filesystem1.83-dev \
  libboost-regex1.83-dev libboost-locale1.83-dev libboost-iostreams1.83-dev \
  libboost-context1.83-dev libboost-coroutine1.83-dev libboost-stacktrace1.83-dev
```

На Linux для сборки нужен системный Boost 1.83.0. Автоматическую загрузку Boost 1.89
отключили. Если меняли версию Boost, запустите CMake в чистом каталоге. В примере это
`build`.

```bash
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build --target cache_node block_store_test
./build/block_store_test
python3 -B -m unittest discover -s tests -p 'test_kt2_*.py' -v

set -o pipefail
kt2_diagnostics="$(mktemp -d)"
python3 -B scripts/benchmark_prefix.py --node-logs "$kt2_diagnostics/nodes" \
  --out "$kt2_diagnostics/results" 2>&1 | tee "$kt2_diagnostics/driver.log"
```

### Проверка трассы

```bash
scripts/fetch_trace.sh
scripts/trace_stats.py data/traces/conversation_trace.jsonl --limit 200
```

Что должно получиться, описано в [КТ-1](nis/checkpoints/01.md#технические-проверки).

## Опыт КТ2

На Mac с Apple Silicon обе цели собираются из Git-клона и из распакованного ZIP. В обоих
случаях запустите `bash scripts/build_kt2_macos.sh`. В ZIP исходный SHA записан в
`.archive-revision`, этого достаточно для замера без `.git`. Основную серию запускали на
Python 3.13.7. Для короткого прогона на видео использовали Python 3.13.6.

```bash
./build/block_store_test
kt2_results="$(mktemp -d)"
python3.13 scripts/benchmark_prefix.py --out "$kt2_results"
ls "$kt2_results"
```

Скрипт поднимает два узла на свободных локальных портах. В каталоге результатов появятся
`config.json`, `measurements.jsonl` и `summary.md`. Указывайте новый каталог для каждого
запуска. При построении таблицы скрипт сверяет JSONL с соседним `config.json`. Он
проверяет набор сценариев, скоростей и повторов, а также объём и расчётное время. Команда
ниже заново строит таблицу из результатов сдачи.

```bash
python3.13 scripts/benchmark_prefix.py --summarize artifacts/checkpoints/02/review-run/measurements.jsonl
```

Если конфиг лежит отдельно, передайте его через `--summary-config`.

С флагом `--node-logs` логи узлов сохраняются и при сбое посреди замера. Укажите новый
каталог результатов.

```bash
set -o pipefail
kt2_diagnostics="$(mktemp -d)"
python3.13 scripts/benchmark_prefix.py --out "$kt2_diagnostics/results" \
  --node-logs "$kt2_diagnostics/nodes" 2>&1 | tee "$kt2_diagnostics/driver.log"
```

Скрипт выведет путь к отдельному подкаталогу запуска. Для каждого узла там есть `node.log`
с общим выводом stdout и stderr и `status.json`. В `returncode_before_shutdown` записан
код выхода, если узел успел завершиться сам. В `returncode` будет итоговый код. По
`shutdown_action` видно, остановил ли процесс стенд.

Калибровку ограничения скорости на локальной HTTP-заглушке и журнал проверок можно
положить в тот же каталог `$kt2_results`.

```bash
python3.13 -B scripts/check_kt2_pacer.py --repeats 3 > "$kt2_results/calibration.json"
{
  python3.13 -B -m unittest discover -s tests -p 'test_kt2_*.py' -v &&
    bash scripts/check_node.sh
} > "$kt2_results/checks.txt" 2>&1
```

Графики основной серии строятся из её журнала. Для них нужен отдельный venv с matplotlib.

```bash
python3.13 -m venv .cache/kt2-plot
.cache/kt2-plot/bin/python -m pip install 'matplotlib==3.11.2'
.cache/kt2-plot/bin/python -B scripts/plot_kt2.py "$kt2_results/measurements.jsonl" --out "$kt2_results/plots"
```

Опыт с настоящим KV-кэшем запускайте отдельно на Apple Silicon с Metal. При первом запуске
скрипт скачает закреплённую ревизию модели.

```bash
python3.13 -m venv .cache/kt2-mlx
.cache/kt2-mlx/bin/python -m pip install 'mlx-lm==0.32.2' 'mlx==0.32.5'
HF_HOME="$PWD/.cache/huggingface" python3.13 scripts/benchmark_prefix.py \
  --mlx-python .cache/kt2-mlx/bin/python \
  --mlx-model mlx-community/SmolLM-135M-Instruct-4bit \
  --mlx-rate 10 \
  --out "$(mktemp -d)"
```

### Запись демонстрации

В MP4 видны команда и вывод реального запуска, а после него графики. Для записи нужны
`ffmpeg`, Pillow и matplotlib. `scripts/kt2_demo.sh` запускает unit-тесты `BlockStore`,
короткий прогон всех трёх сценариев на 5, 10 и 20 МиБ/с по одному повтору и строит графики
этого прогона в SVG и PNG. Рекордер рисует stdout и stderr в кадрах, сокращает паузы
между строками и показывает каждую картинку из `--image` по 7 секунд. Нужна собранная
`build/`. Если `tmp/kt2-demo-run` или одноимённый MP4 уже существует, поменяйте `demo_out`.

```bash
brew install ffmpeg
python3.13 -m venv .cache/kt2-demo
.cache/kt2-demo/bin/python -m pip install Pillow 'matplotlib==3.11.2'
mkdir -p tmp
demo_out=tmp/kt2-demo-run
test ! -e "${demo_out}.mp4" &&
  PLOT_PYTHON=.cache/kt2-demo/bin/python .cache/kt2-demo/bin/python scripts/record_kt2_demo.py \
    --output "${demo_out}.mp4" \
    --image "$demo_out/plots/latency.png" --image "$demo_out/plots/overhead.png" \
    --image artifacts/checkpoints/02/threshold-sweep/threshold.png \
    -- bash scripts/kt2_demo.sh "$demo_out"
```

Результаты и запись демонстрации собраны в [листе КТ2](nis/checkpoints/02.md).

## Навигация

- [Описание проекта](nis/project.md)
- [План эксперимента](nis/experiment-plan.md)
- [Контрольная точка 1](nis/checkpoints/01.md)
- [Контрольная точка 2](nis/checkpoints/02.md)
- [Контрольная точка 3](nis/checkpoints/03.md)
- [Состояние проекта](nis/status.md)
- [Результаты](nis/results.md)
- [Финальная версия](nis/final.md)
- [Код](src/)
- [Конфиги](configs/)
- [Скрипты](scripts/)
- [Тесты](tests/)
- [Данные](scripts/fetch_trace.sh)
- [Результаты проверок КТ-1](artifacts/checkpoints/01/)
- [Сдаваемые измерения КТ2](artifacts/checkpoints/02/review-run/)
