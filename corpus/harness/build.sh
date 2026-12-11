#!/bin/sh
# Builds a coverage-instrumented libjxl decoder and the harness.
#   build.sh LIBJXL_SRC OUT_DIR
# LIBJXL_SRC needs the highway, brotli and skcms submodules:
#   git -C LIBJXL_SRC submodule update --init --depth 1 \
#     third_party/highway third_party/brotli third_party/skcms
set -eu
SRC=$(cd "$1" && pwd)
OUT=$2
LLVM=${LLVM_BIN:-/opt/homebrew/opt/llvm/bin}
FLAGS="-fprofile-instr-generate -fcoverage-mapping -DHWY_COMPILE_ONLY_STATIC=1"
mkdir -p "$OUT/build"
OUT=$(cd "$OUT" && pwd)
cd "$OUT/build"
CC=$LLVM/clang CXX=$LLVM/clang++ cmake "$SRC" -G "Unix Makefiles" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_C_FLAGS="$FLAGS" -DCMAKE_CXX_FLAGS="$FLAGS" \
  -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF -DJPEGXL_ENABLE_TOOLS=OFF -DJPEGXL_ENABLE_JPEGLI=OFF \
  -DJPEGXL_ENABLE_BENCHMARK=OFF -DJPEGXL_ENABLE_EXAMPLES=OFF -DJPEGXL_ENABLE_MANPAGES=OFF \
  -DJPEGXL_ENABLE_SJPEG=OFF -DJPEGXL_ENABLE_OPENEXR=OFF -DJPEGXL_ENABLE_DOXYGEN=OFF \
  -DJPEGXL_ENABLE_SKCMS=ON -DJPEGXL_BUNDLE_LIBPNG=OFF -DJPEGXL_ENABLE_JNI=OFF -DJPEGXL_ENABLE_PLUGINS=OFF >/dev/null
make -j"$(sysctl -n hw.ncpu 2>/dev/null || nproc)" jxl_dec jxl_threads jxl_cms >/dev/null
HERE=$(cd "$(dirname "$0")" && pwd)
"$LLVM/clang" -O1 $FLAGS -I"$OUT/build/lib/include" -I"$SRC/lib/include" "$HERE/jxl_decode.c" -o "$OUT/jxl_decode" \
  lib/libjxl_dec.a lib/libjxl_cms.a third_party/highway/libhwy.a \
  third_party/brotli/libbrotlidec.a third_party/brotli/libbrotlicommon.a -lc++
echo "$OUT/jxl_decode"
