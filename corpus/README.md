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
  harness/oxide/main.rs      jxl-oxide decode harness (same output format)
  harness/build-oxide.sh     builds it with coverage instrumentation
  harness/jxlrs/main.rs      jxl-rs decode harness (same output format)
  harness/build-jxlrs.sh     builds it with coverage instrumentation
  run.py                     check / bless / coverage / agree
  regen.py                   re-dump plain-dump cases after dumper changes
  known-disagreements.txt    cases where jxlt dump and libjxl disagree, for now
  known-oxide-disagreements.txt  cases where jxl-oxide and libjxl disagree
  known-jxlrs-disagreements.txt  cases where jxl-rs and libjxl disagree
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
  frames=N hash=H` or `error STAGE` (`header`, `decode`, `truncated`, ...),
  followed by ` passN=VERDICT` for each extra harness pass that disagrees
  with it (1: non-coalesced, 2: progressive, 3: boxes and JPEG
  reconstruction; 4: float output through a callback, linear sRGB, tone
  mapping; 5: 12-bit big-endian output, Rec.2100 PQ, spot colors not
  rendered), e.g. `ok 4x3 frames=1 hash=... pass3=decode`. A case is
  *valid* if the verdict is `ok` with no `pass1`-`pass3` suffix; passes 4
  and 5 change only output options, so their failures are API limits
  (blending XYB frames into another color space, say), not invalidity.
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
  (`<!...>` in `jxlt dump` of the assembled file). `run.py agree` lists the
  cases where it does not; those not yet fixed are listed in
  `known-disagreements.txt`. `cargo test` checks this offline (from the
  recorded verdicts, without libjxl) together with a dump round trip of
  every case: a new disagreement fails it, and so does a listed one that
  has been fixed.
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
corpus/run.py agree                  # dumper markers vs recorded verdicts
```

### jxl-oxide

The corpus also measures [jxl-oxide](https://github.com/tirr-c/jxl-oxide).
Its harness prints verdicts in the same format; its passes feed the input
byte by byte and in chunks with partial renders (1, 2), crop (2), reconstruct
JPEG and read boxes (3), and request other output color encodings and ICC
profiles (4 and up).

```
corpus/harness/build-oxide.sh /path/to/jxl-oxide /path/to/out   # prints the harness path
export JXL_OXIDE_HARNESS=/path/to/out/jxl_oxide_decode
corpus/run.py --oxide coverage --table 30
corpus/run.py --oxide coverage --uncovered jxl-modular/
corpus/run.py --oxide check          # jxl-oxide vs the recorded libjxl verdicts
```

`# expect:` stays libjxl's verdict (`bless` refuses `--oxide`). `--oxide
check` compares accept/reject (main pass and passes 1-3), size and frame
count only, and lists the cases that differ, panic or time out; those
already known, with the reason, are in `known-oxide-disagreements.txt`.
Some jxl-oxide results vary from run to run (races between frame renders);
entries whose reason says `nondeterministic` are not reported when they
happen to agree.

### jxl-rs

[jxl-rs](https://github.com/libjxl/jxl-rs) is measured the same way with
`--jxlrs` and `JXL_RS_HARNESS`; known differences are in
`known-jxlrs-disagreements.txt`. Like libjxl's, the main pass allows level
10 limits only when a `jxll` box declares them, but unlike libjxl, jxl-rs
enforces the level 5 limits otherwise. The other passes feed the input byte
by byte or in chunks with partial renders, crop and downsample, read boxes,
request other pixel formats and output options, and seek between frames
(see `harness/jxlrs/main.rs`). jxl-rs has no JPEG reconstruction, so the
cases whose libjxl verdict comes from reconstruction all differ.

```
corpus/harness/build-jxlrs.sh /path/to/jxl-rs /path/to/out   # prints the harness path
export JXL_RS_HARNESS=/path/to/out/jxl_rs_decode
corpus/run.py --jxlrs coverage --table 30
corpus/run.py --jxlrs check
```

`CORPUS_OUT` sets the scratch directory (default `target/corpus`); use a
separate one per concurrent run (`--oxide` and `--jxlrs` default to
`target/corpus-oxide` and `target/corpus-jxlrs`).

## After dumper changes

`corpus/regen.py` (dry run; `--write` to apply) re-dumps every case whose
text is a plain dump: same field skeleton as a fresh dump (names and values,
ignoring annotations, positions, encodings, entropy-coded bodies and jbrd
contents), no comments besides the header, not in `entropy/` (hand-made
entropy headers), and under 200 KB. Header lines and collapse options are
kept and the bytes cannot change. The cases it lists need a manual merge.
