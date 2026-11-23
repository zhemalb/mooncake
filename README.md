# Mooncake: глобальный многоуровневый KV-кэш

**Проектное задание:** [P29. Mooncake: глобальный многоуровневый KV-кэш](https://distsys.ru/osukhoroslov/nis2/src/branch/main/project-tasks/p29-mooncake.md)

**Участники:**

- Кирилл Агафонов
- Артем Акимов
- Альберт Жемуков

## Сокращённый запуск

### Требования для macOS

- macOS на Apple Silicon (проверено на arm64)
- Homebrew
- Xcode Command Line Tools (Apple Clang 17)
- CMake 3.24+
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

Скрипт настраивает и собирает `cache_node` и `block_store_test`. ICU и
OpenSSL 3 берутся из Homebrew, zlib — из macOS SDK. Недостающие зависимости,
для которых userver поддерживает скачивание, CMake загрузит в `build/`.

```bash
bash scripts/build_kt2_macos.sh
```

### Тесты

Собирает узел, гоняет unit-тесты, поднимает два узла и проверяет запись блока, чтение из памяти и с диска и чтение через соседний узел:

```bash
scripts/check_node.sh
```

### Ubuntu 24.04 ARM64

Сборку Release проверили на Ubuntu 24.04 ARM64 с системным **Boost 1.83.0**.
Установите остальные зависимости из [списка userver v3.2 для Ubuntu 24.04](https://github.com/userver-framework/userver/blob/v3.2/scripts/docs/en/deps/ubuntu-24.04.md).
Для Mooncake дополнительно проверьте наличие всех компонентов Boost 1.83:

```bash
sudo apt-get update
sudo apt-get install libboost1.83-dev libboost-atomic1.83-dev \
  libboost-program-options1.83-dev libboost-filesystem1.83-dev \
  libboost-regex1.83-dev libboost-locale1.83-dev libboost-iostreams1.83-dev \
  libboost-context1.83-dev libboost-coroutine1.83-dev libboost-stacktrace1.83-dev
```

На Linux CMake требует системный Boost 1.83.0. Автоматическая загрузка Boost
1.89 для Linux отключена. После смены версии Boost настройте сборку в новом
каталоге. В примере `build` — чистый каталог.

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

На macOS с Apple Silicon можно собрать обе цели из Git-клона или распакованного
ZIP через `bash scripts/build_kt2_macos.sh`. ZIP хранит исходный SHA в
`.archive-revision`, поэтому для самого замера каталог `.git` не нужен.
В исходной серии использовали Python 3.13.7, в коротком прогоне для видео —
Python 3.13.6.

```bash
./build/block_store_test
kt2_results="$(mktemp -d)"
python3.13 scripts/benchmark_prefix.py --out "$kt2_results"
ls "$kt2_results"
```

Скрипт сам запускает два узла на свободных локальных портах. Он пишет
`config.json`, `measurements.jsonl` и `summary.md` в указанный каталог.
У каждой серии свой каталог. Повторный запуск в этот же каталог будет отклонён.
Агрегатор проверяет, что в JSONL присутствуют все сценарии, скорости и повторы
из соседнего `config.json`, а объём и расчётное время соответствуют настройкам.
Чтобы пересобрать таблицу из результатов сдачи:

```bash
python3.13 scripts/benchmark_prefix.py --summarize artifacts/checkpoints/02/review-run/measurements.jsonl
```

Для отдельного конфига используйте `--summary-config`.

Чтобы сохранить диагностику узлов, в том числе при аварии посреди замера,
добавьте `--node-logs` и используйте новый каталог результатов.

```bash
set -o pipefail
kt2_diagnostics="$(mktemp -d)"
python3.13 scripts/benchmark_prefix.py --out "$kt2_diagnostics/results" \
  --node-logs "$kt2_diagnostics/nodes" 2>&1 | tee "$kt2_diagnostics/driver.log"
```

Скрипт печатает путь к уникальному подкаталогу запуска. Для каждого узла
в нём есть `node.log` с объединёнными stdout и stderr и `status.json`.
Поле `returncode_before_shutdown` показывает, успел ли узел завершиться
самостоятельно. Поля `returncode` и `shutdown_action` показывают итоговый
код и то, завершился ли процесс сам или его остановил стенд.

Калибровку ограничителя на локальной HTTP-заглушке и журнал проверок можно
сохранить в том же каталоге новой серии `$kt2_results`.

```bash
python3.13 -B scripts/check_kt2_pacer.py --repeats 3 > "$kt2_results/calibration.json"
{
  python3.13 -B -m unittest discover -s tests -p 'test_kt2_*.py' -v &&
    bash scripts/check_node.sh
} > "$kt2_results/checks.txt" 2>&1
```

Проверка с реальным KV-кэшем запускается отдельно на Apple Silicon с доступом
к Metal. При первом запуске она скачивает закреплённую ревизию модели.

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

MP4 показывает команду и вывод реального запуска. Скрипт захватывает stdout
и stderr, отрисовывает их в кадры и сокращает паузы между строками. Для
записи нужны `ffmpeg` и Pillow. Следующая команда сохраняет отдельный короткий
прогон RAM и прогретого случая с одним повтором на скорость. Если каталог
`tmp/kt2-demo-run` или одноимённый MP4 уже занят, выберите другое имя в
`demo_out`.

```bash
brew install ffmpeg
python3.13 -m venv .cache/kt2-demo
.cache/kt2-demo/bin/python -m pip install Pillow
mkdir -p tmp
demo_out=tmp/kt2-demo-run
test ! -e "${demo_out}.mp4" &&
  .cache/kt2-demo/bin/python scripts/record_kt2_demo.py --output "${demo_out}.mp4" -- \
    python3.13 -B scripts/benchmark_prefix.py --scenarios ram prefetched --rates 10 20 --repeats 1 --out "$demo_out"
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
