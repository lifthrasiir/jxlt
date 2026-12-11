# JXLT

JXLT is a textual, bit-exact representation of JPEG XL files: an assembler language in which every bit of a codestream or container is spelled out, and a toolchain to go back and forth between it and `.jxl`.

```
jxlt dump in.jxl -o in.jxlt     # every bit of the file, as text
$EDITOR in.jxlt                 # change a field, break a rule, drop a section
jxlt asm in.jxlt -o out.jxl     # back to bytes
```

`asm(dump(f)) == f` holds for any input, including truncated, mutated and random bytes: whatever the dumper cannot interpret stays raw bits. This makes JXLT a convenient way to read a JPEG XL file, to hand-craft one, and to write test streams that hit a specific decoder path, valid or not.

## A taste

```
%jxlt 1
%prelude "jxl-2024"
%stream cs {
  signature: x"ff0a"
  SizeHeader { small: false ysize: 12 ratio: 0 xsize: 12 }
  ImageMetadata { all_default: true }
  CustomTransformData { all_default: true }
  align
  Frame {
    FrameHeader { ... }
    TOC { permuted: false align entry: =bytes($all) align }
    $all All {
      LfGlobal {
        ...
        GlobalModular {
          has_global_tree: u1 true
          MaTree {
            $t %code { ctxs=6 hybrid=(4,0,0) map=[0*6] prefix }
            %symbols $t { 1:0 2:5 3:0 4:0 5:0 }
          }
          $d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,100,0,0,0) }
          ...
          %symbols $d { 0:2 0:4 0:6 0:8 0:10 0:12 0:lz(100, 121) 0:lz(326, 122) }
        }
      }
      align
    }
  }
}
```

(Abridged and simplified from `corpus/cases/entropy/lz77_min_length_100.jxlt`.)

## The language

The language is layered, and the assembler core knows only field *encodings*, never bundle schemas. [`SYNTAX.md`](SYNTAX.md) is the complete reference.

- **L0, raw items.** Bits and bytes: `u3 5`, `b"01100"`, `x"ff 0a"`, `"JX"`, `be32 …`, `u64 …`, `align`.
- **L1, field encodings.** JPEG XL's `U32[0 | 1 | u4+2 | u6+18]`, `U64` and `F16`, with the selector chosen automatically or pinned (`U32[…].1`, `U64.3+2`) to write non-canonical forms.
- **L1+, layout.** Named blocks (`SizeHeader { … }`), labels (`$all`) and expressions over them (`=bytes($all)`, `=end($c)/8`) resolved by a fixed-point layout, so a TOC entry can refer to the size of the section it describes. Multiple `%stream`s with splicing; position assertions (`@9`, `@5.2`) that the assembler checks.
- **Preludes.** `%def` / `%field` tables mapping field names to encodings, so `ysize: 12` inside `SizeHeader` means `U32[u9+1 | u13+1 | u18+1 | u30+1] 12`. The standard prelude `jxl-2024` (ISO/IEC 18181-1:2024) lives in `crates/jxlt-asm/prelude/`. It is a flat table: conditions stay in the text, not in the schema.
- **L2, entropy coding.** `%code { … }` describes an entropy code (ANS or prefix, hybrid uint config, LZ77, context map, …) and `%symbols` lists the `context:value` pairs to encode with it, LZ77 copies as `lz(len, dist)` and runs as `value*N`. The encoder turns them into bits by fixed rules (histogram normalization and serialization, Huffman tie-breaks), matching libjxl's serialization where it matters. Headers can also be *frozen*: given as exact bits, with symbols listed in decoded form.
- **Views.** `%view` shows derived content (a decoded ICC stream, the payload of a `brob` box) next to the bits that carry it.

## Tools

```
jxlt dump [--pos=none|blocks|all] [--no-prelude] [--frozen]
          [--collapse=SECTION,...] <in.jxl|-> [-o out.jxlt]
jxlt asm [--no-pos-check] <in.jxlt|-> [-o out.jxl]
jxlt fmt [--canonical|--expand] <in.jxlt|-> [-o out.jxlt]
jxlt lint <in.jxlt|->
jxlt verify <in.jxl|->
```

**`dump`** is a tolerant, tracing JPEG XL parser: every read becomes a token, and a section that fails to parse rolls back to raw bytes. It covers the container (including `jxlp` splitting, `brob` and `jbrd` boxes), image and frame headers, TOC (permuted too), ICC, LfGlobal (patches, splines, noise), modular sub-bitstreams (MA trees, all predictors, transforms) and VarDCT (quantizer, HF metadata, dequantization matrices, coefficient orders, AC coefficients). Entropy coded data is printed in the live `%code` / `%symbols` form whenever re-encoding reproduces the original bits, frozen otherwise (`--frozen` forces it). Problems are flagged inline as `<!…>` annotations, following the checks libjxl makes; parts not interpreted yet show as `<unsupported …>`. `--collapse` prints chosen sections as raw bytes to keep large dumps short.

**`asm`** assembles text into bytes, checking position assertions unless told not to.

**`fmt`** rewrites position assertions to the actual positions, leaving the rest alone; `--canonical` / `--expand` re-dump the assembled bytes in the shortest / fully frozen form. The result always assembles to the same bytes.

**`lint`** assembles a text, dumps the result again and compares the field sequences, reporting the first divergence by line along with any annotations the re-dump finds. Use it to catch a hand edit that does not mean what it looks like.

**`verify`** dumps a `.jxl`, reassembles it, checks the bytes match, and summarizes the annotations.

## Workspace

| crate | |
|---|---|
| `crates/jxlt-asm` | the assembler: lexer, parser, layout, preludes, L2 entropy encoder |
| `crates/jxlt-dump` | the dumper, plus `fmt` and `lint`; its own Annex C entropy decoder |
| `crates/jxlt` | the `jxlt` command-line tool |

The dumper's decoder and the assembler's encoder are independent implementations (sharing only the ANS alias table), and they test each other.

```
cargo build --release
cargo test
```

`cargo test` covers the assembler core, the L2 encoder against the decoder (randomized and pinned codes), dump/asm round trips on the cjxl fixtures in `tests/data/` (see its README), mutated inputs and random bytes, and the corpus checks below. None of it needs libjxl.

## Test Suite

This repository also hosts an extensive test suite with the same name, in the form of jxlt corpus.

`corpus/` holds about 1,400 JPEG XL streams written in JXLT, in eight areas (`headers`, `frame`, `modular`, `entropy`, `features`, `vardct`, `container`, `jpeg`), each exercising one situation, valid or not. Each case records libjxl's verdict and a one-line purpose; invalid ones name the check that rejects them. The aim is decoder coverage: together the cases should reach as much of a conforming decoder as the format allows.

A coverage-instrumented libjxl harness (`corpus/harness/`) and `corpus/run.py` record verdicts, check them, report coverage, and compare libjxl's verdicts with the dumper's annotations. Remaining disagreements are tracked in `corpus/known-disagreements.txt`; `cargo test` fails on a new one and on a listed one that has been fixed. See [`corpus/README.md`](corpus/README.md) for the details.

## License

MIT OR Apache-2.0.

## AI Use Disclosure

This software and test suite was mostly written and prepared by Claude Opus 5.5.

