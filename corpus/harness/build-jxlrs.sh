#!/bin/sh
# Builds the jxl-rs decode harness with coverage instrumentation.
#   build-jxlrs.sh JXL_RS_SRC OUT_DIR
# JXL_RS_SRC is a checkout of https://github.com/libjxl/jxl-rs.
# Only the jxl-rs crates and their dependencies are instrumented, not
# build scripts (hence the explicit --target).
set -eu
SRC=$(cd "$1" && pwd)
OUT=$2
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT/proj/src"
OUT=$(cd "$OUT" && pwd)
cat >"$OUT/proj/Cargo.toml" <<EOF
[package]
name = "jxl_rs_decode"
version = "0.0.0"
edition = "2024"
publish = false

[dependencies]
jxl = { path = "$SRC/jxl", features = ["brotli"] }

[profile.release]
debug = 1
panic = "unwind"

[workspace]
EOF
cp "$HERE/jxlrs/main.rs" "$OUT/proj/src/main.rs"
TARGET=$(rustc -vV | sed -n 's/^host: //p')
LLVM_PROFILE_FILE=/dev/null RUSTFLAGS="-C instrument-coverage" CARGO_TARGET_DIR="$OUT/target" \
  cargo build --quiet --release --target "$TARGET" --manifest-path "$OUT/proj/Cargo.toml"
cp "$OUT/target/$TARGET/release/jxl_rs_decode" "$OUT/jxl_rs_decode"
echo "$OUT/jxl_rs_decode"
