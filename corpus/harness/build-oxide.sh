#!/bin/sh
# Builds the jxl-oxide decode harness with coverage instrumentation.
#   build-oxide.sh JXL_OXIDE_SRC OUT_DIR
# JXL_OXIDE_SRC is a checkout of https://github.com/tirr-c/jxl-oxide.
# Only the jxl-oxide crates and their dependencies are instrumented, not
# build scripts (hence the explicit --target).
set -eu
SRC=$(cd "$1" && pwd)
OUT=$2
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT/proj/src"
OUT=$(cd "$OUT" && pwd)
cat >"$OUT/proj/Cargo.toml" <<EOF
[package]
name = "jxl_oxide_decode"
version = "0.0.0"
edition = "2024"
publish = false

[dependencies]
jxl-oxide = { path = "$SRC/crates/jxl-oxide", features = ["moxcms"] }

[profile.release]
debug = 1
panic = "unwind"

[workspace]
EOF
cp "$HERE/oxide/main.rs" "$OUT/proj/src/main.rs"
TARGET=$(rustc -vV | sed -n 's/^host: //p')
LLVM_PROFILE_FILE=/dev/null RUSTFLAGS="-C instrument-coverage" CARGO_TARGET_DIR="$OUT/target" \
  cargo build --quiet --release --target "$TARGET" --manifest-path "$OUT/proj/Cargo.toml"
cp "$OUT/target/$TARGET/release/jxl_oxide_decode" "$OUT/jxl_oxide_decode"
echo "$OUT/jxl_oxide_decode"
