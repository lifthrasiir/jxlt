Test inputs encoded with `cjxl` (libjxl 0.11) from small synthetic images:

| file | source | options |
|---|---|---|
| tiny.jxl | 1×1 RGB | `-d 0` |
| d0_grad.jxl | 64×64 RGB gradient | `-d 0` |
| vardct_grad.jxl | 64×64 RGB gradient | `-d 1` |
| d0_gray.jxl | 33×17 gray | `-d 0` |
| vardct_gray.jxl | 33×17 gray | `-d 1.5` |
| d0_deep16.jxl | 40×30 RGB, 16-bit | `-d 0` |
| alpha_d0.jxl | 48×32 RGBA | `-d 0` |
| alpha_lossy.jxl | 48×32 RGBA | `-d 1` |
| prog_big.jxl | 600×450 RGB | `-d 1 -p` |
| container_big.jxl | 600×450 RGB | `-d 1 --container=1` |
| modular_lossy.jxl | 600×450 RGB | `-d 2 -m 1` |
| icc_lossy.jxl | 40×24 RGB PNG with an embedded ICC profile | `-d 1` |
| perm_big.jxl | 600×450 RGB | `-d 1 --group_order=1` (permuted TOC) |
| jpeg_420.jxl | 700×600 JPEG, 4:2:0 (JPEG reconstruction, `jbrd` box, RAW quant tables) | `cjxl in.jpg` |
| jpeg_422.jxl | same picture as 4:2:2 JPEG | `cjxl in.jpg` |
| alpha_wide_lossy.jxl | 300×197 RGBA (alpha wider than a group: empty global modular stream with trailing ANS state) | `-d 1` |
| noise_lossy.jxl | 700×600 RGB | `-d 3 --photon_noise_iso=3200` |
| patches_lossy.jxl | 700×600 RGB (no patches found by the encoder) | `-d 2 --patches=1 -e 8` |
| brob_meta.jxl | 8×8 RGB PNG with `eXIf` and XMP `iTXt` chunks (stdlib-only Python) | `-d 0 --compress_boxes=1` (Exif and XMP in `brob` boxes) |
| patches_ref.jxl | 256×160 RGB, repeated 7×9 glyphs on a flat background (stdlib-only Python) | `-d 1 -e 7 --patches=1` (reference-only frame in slot 3 + patches) |
| dc_frame.jxl | 900×700 RGB (LF frame + `kUseDcFrame` frame) | `-d 2 --progressive_dc=2` |
| icc_prefix_rle.jxl | 8×8 RGB PNG with a self-made 2268-byte matrix/TRC ICC profile (300-entry curves; stdlib-only Python) | `-q 100` (ICC stream prefix-coded with brotli-style repeat codes) |
| glyphs_v014.jxl | 256×160 RGB glyphs (same source as patches_ref) | cjxl **v0.14.0** (libjxl 00f73b0) `-d 0 -e 9`: ANS histograms in the 0.12+ serialization |
