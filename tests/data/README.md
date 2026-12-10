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
