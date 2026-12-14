#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

sdk="$(xcrun --show-sdk-path)"
brew_prefix="$(brew --prefix)"
openssl_prefix="$(brew --prefix openssl@3)"
icu_prefix="$(brew --prefix icu4c)"
if [[ ! -r "$icu_prefix/include/unicode/uniset.h" ]]; then
    icu_prefix="$brew_prefix/opt/icu4c"
fi
python_prefix="$(brew --prefix python@3.14)"
clang_format="$(command -v clang-format || true)"
if [[ -z "$clang_format" && -x "$brew_prefix/opt/llvm/bin/clang-format" ]]; then
    clang_format="$brew_prefix/opt/llvm/bin/clang-format"
fi
if [[ -z "$clang_format" ]]; then
    clang_format="$(xcrun --find clang-format)"
fi

cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
    -DUSERVER_FEATURE_CCACHE=OFF \
    -DOPENSSL_ROOT_DIR="$openssl_prefix" \
    -DUSERVER_PYTHON_PATH="$python_prefix/bin/python3.14" \
    -DCMAKE_CXX_FLAGS="-I$icu_prefix/include" \
    -DCMAKE_EXE_LINKER_FLAGS="-L$icu_prefix/lib" \
    -DCMAKE_PREFIX_PATH="$brew_prefix;$icu_prefix" \
    -DCLANG_FORMAT_BIN="$clang_format" \
    -DBOOST_IOSTREAMS_ENABLE_ZLIB=ON \
    -DZLIB_INCLUDE_DIR="$sdk/usr/include" \
    -DZLIB_LIBRARY="$sdk/usr/lib/libz.tbd"
cmake --build build --parallel "${MOONCAKE_BUILD_JOBS:-8}" --target cache_node block_store_test
