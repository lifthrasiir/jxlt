# JXLT test corpus

JPEG XL streams written in JXLT, each exercising a particular situation, valid
or not. The goal is decoder coverage: together the cases should reach as much
of a conforming decoder as the format allows.

## Layout

```
corpus/
  cases/<area>/<name>.jxlt   the cases
  gen/<area>.py              generators, for families of similar cases (optional)
  harness/jxl_decode.c       libjxl decode harness (verdict + coverage)
  harness/build.sh           builds the harness with coverage instrumentation
  run.py                     check / bless / coverage
```

Areas: `headers`, `frame`, `modular`, `entropy`, `features`, `vardct`,
`container`, `jpeg`.

## A case

```
# expect: ok 4x3 frames=1 hash=77999914b6d53355
# purpose: one line saying what is exercised (and, for invalid streams, which check rejects it)
%jxlt 1
...
```

- `# expect:` is the verdict of the reference harness (libjxl): `ok WxH
  frames=N hash=H` or `error STAGE` (`header`, `decode`, `truncated`, ...).
  Write it with `run.py bless`, then check it by reading: an invalid case must
  fail for the intended reason, not an accidental one.
- `# purpose:` is mandatory. For an invalid stream, name the rule it breaks
  (spec section or the libjxl check, e.g. `dec_patch_dictionary.cc: Invalid
  reference frame ID`).
- Prefer small, hand-written streams: few pixels, live `%code`/`%symbols`,
  only the fields that matter spelled out. Encoder output (cjxl), dumped
  and edited, is fine where hand-writing is impractical (VarDCT, JPEG
  reconstruction); keep such cases under about 200 KB of text, using
  `jxlt dump --collapse=...` for sections that do not matter.
- Every case must assemble (`jxlt asm`). Valid cases should also pass
  `jxlt lint`; for invalid ones the dumper should flag the same problem
  (`<!...>` in `jxlt dump` of the assembled file) — when it does not, that is
  a dumper bug worth reporting.
- The hash is only meaningful for one build of the harness; `run.py check
  --no-hash` compares the rest.

## Running

```
corpus/harness/build.sh /path/to/libjxl /path/to/out     # prints the harness path
export JXL_HARNESS=/path/to/out/jxl_decode JXL_SRC=/path/to/libjxl
cargo build --release
corpus/run.py check                  # verdicts as expected?
corpus/run.py bless cases/x/y.jxlt   # record verdicts
corpus/run.py coverage --table 30    # line/region/branch coverage, worst files
corpus/run.py coverage --uncovered splines.cc   # annotated source of a file
```

`CORPUS_OUT` sets the scratch directory (default `target/corpus`); use a
separate one per concurrent run.
