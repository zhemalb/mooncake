# Mooncake: глобальный многоуровневый KV-кэш

**Проектное задание:** [P29. Mooncake: глобальный многоуровневый KV-кэш](https://distsys.ru/osukhoroslov/nis2/src/branch/main/project-tasks/p29-mooncake.md)

**Участники:**

- Кирилл Агафонов
- Артем Акимов
- Альберт Жемуков

## Сокращённый запуск

### Требования

- macOS
- Homebrew
- Apple Clang 17
- CMake 3.24+
- Ninja
- Python 3.14
- OpenSSL 3
- curl

### Установка зависимостей

```bash
brew install cmake ninja boost fmt yaml-cpp libev c-ares cctz openssl@3 curl nghttp2 \
  icu4c zlib re2 cryptopp abseil googletest google-benchmark clang-format pkgconf python@3.14
```

Конфигурация сборки ниже выбирает OpenSSL 3 через `OPENSSL_ROOT_DIR`.

### Сборка

Сборка занимает пару минут, userver подтянет CMake.

```bash
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DUSERVER_FEATURE_CCACHE=OFF \
  -DOPENSSL_ROOT_DIR="$(brew --prefix openssl@3)" \
  -DUSERVER_PYTHON_PATH="$(brew --prefix python@3.14)/bin/python3.14" \
  -DCMAKE_EXE_LINKER_FLAGS="-L$(brew --prefix icu4c)/lib" \
  -DCMAKE_PREFIX_PATH="$(brew --prefix curl);$(brew --prefix icu4c);$(brew --prefix zlib)"
```

### Тесты

Собирает узел, гоняет unit-тесты, поднимает два узла и проверяет запись блока, чтение из памяти и с диска и чтение через соседний узел:

```bash
scripts/check_node.sh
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
Для сборки нужны Command Line Tools, CMake, Ninja,
Homebrew, OpenSSL 3, ICU, Python 3.14 и clang-format. Скрипт явно задаёт пути
к ICU, OpenSSL и zlib из macOS SDK. Недостающие зависимости, для которых
userver поддерживает скачивание, CMake загрузит в `build/`.

```bash
bash scripts/build_kt2_macos.sh
./build/block_store_test
kt2_results="$(mktemp -d)"
python3 scripts/benchmark_prefix.py --out "$kt2_results"
ls "$kt2_results"
```

Скрипт сам запускает два узла на свободных локальных портах. Он пишет
`config.json`, `measurements.jsonl` и `summary.md` в указанный каталог.
У каждой серии свой каталог. Повторный запуск в этот же каталог будет отклонён.
Агрегатор проверяет, что в JSONL присутствуют все сценарии, скорости и повторы
из соседнего `config.json`, а объём и расчётное время соответствуют настройкам.
Чтобы пересобрать таблицу из результатов сдачи:

```bash
python3 scripts/benchmark_prefix.py --summarize artifacts/checkpoints/02/measurements.jsonl
```

Для отдельного конфига используйте `--summary-config`. Проверки упаковки,
агрегации и записи результатов запускаются командой
`python3 -m unittest discover -s tests -p test_kt2_tools.py`.

Проверка с реальным KV-кэшем запускается отдельно на Apple Silicon с доступом
к Metal. При первом запуске она скачивает закреплённую ревизию модели.

```bash
python3 -m venv .cache/kt2-mlx
.cache/kt2-mlx/bin/python -m pip install 'mlx-lm==0.32.2' 'mlx==0.32.5'
HF_HOME="$PWD/.cache/huggingface" python3 scripts/benchmark_prefix.py \
  --mlx-python .cache/kt2-mlx/bin/python \
  --mlx-model mlx-community/SmolLM-135M-Instruct-4bit \
  --out "$(mktemp -d)"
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
- [Измерения КТ2](artifacts/checkpoints/02/)
