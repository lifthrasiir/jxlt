# JXLT syntax reference

This document specifies the JXLT language as accepted by `jxlt asm` (the
`jxlt-asm` crate). Where the dumper (`jxlt dump`) or `jxlt lint` attach extra
meaning to something the assembler ignores, that is noted separately.

Notation: grammar rules use EBNF, with `'x'` for literal tokens, `?` for
optional, `*` for zero or more, `+` for one or more and `|` for alternatives.

## 1. Model

A JXLT document describes one or more *streams*. Each stream is a sequence of
bits; one of them is the *output stream*, whose bytes are what `jxlt asm`
writes.

Bits are written in JPEG XL order: **LSB first**. Bit 0 of the stream is the
least significant bit of byte 0, and an `n`-bit value `v` is written as bits
`v & 1`, `(v >> 1) & 1`, …, so it occupies stream bits in increasing order of
significance. Byte-oriented items (`"…"`, `x"…"`, `be16`/`be32`/`be64`) write
each byte as an 8-bit value in this order; at a byte-aligned position this
puts the bytes in the file as written.

Every stream must end on a byte boundary.

Assembly proceeds in three phases:

1. **Parsing.** Preludes are loaded, field names are resolved to encodings,
   and the document is flattened into a list of emitters per stream.
2. **Entropy lowering.** `%code` and `%symbols` are turned into plain bits.
   Nothing in this phase depends on positions.
3. **Layout.** Label positions and the sizes of variable-length emitters are
   computed by fixed-point iteration (§9), then the bits are emitted and
   position assertions checked.

## 2. Lexical structure

The source is UTF-8 text. Outside strings, non-ASCII characters are an error
(except inside comments, annotations and skipped `%view` bodies).

### Whitespace and comments

Whitespace separates tokens and is otherwise insignificant; in particular
line breaks carry no meaning. `#` starts a comment that runs to the end of
the line. (Inside an annotation `<…>`, `#` is not special.)

### Tokens

| token | form |
|---|---|
| identifier | `[A-Za-z_][A-Za-z0-9_]*`, except that `x"` and `b"` start strings |
| integer | decimal `123`, hexadecimal `0x7f` / `0X7F`, binary `0b101` / `0B101` |
| string | `"…"` |
| hex string | `x"…"` |
| bit string | `b"…"` |
| punctuation | one of `{ } [ ] ( ) : ; = \| . + - * / , $ @ % < > !` |

**Integers.** `_` may appear anywhere after the first digit (or after the
`0x`/`0b` prefix) as a separator and is ignored. At least one digit is
required. A literal must be below 2^64. An integer immediately followed by a
letter or digit that does not belong to it (e.g. `12ab`, `0x1g`) is
malformed. There are no negative literals at the token level: `-` is
punctuation, and the places that accept a negative integer accept `-`
followed by an integer literal (down to −2^63).

**Strings** `"…"` denote their bytes (UTF-8 for non-ASCII text). They may span
lines; a raw line break is a `0x0a` byte. Escapes:

| escape | byte |
|---|---|
| `\\` | `0x5c` |
| `\"` | `0x22` |
| `\n` | `0x0a` |
| `\r` | `0x0d` |
| `\t` | `0x09` |
| `\0` | `0x00` |
| `\xHH` | `0xHH` (exactly two hex digits) |

Any other escape is an error.

**Hex strings** `x"…"` denote bytes given as pairs of hex digits. Whitespace
and `_` are ignored; the number of digits must be even. `x"ff0a"`,
`x"ff 0a"` and `x"f_f0_a"` are the same.

**Bit strings** `b"…"` denote bits **in stream order**: the first character is
the first bit written. Only `0`, `1`, whitespace and `_` are allowed.
`b"110"` writes 1, 1, 0 — the same bits as `u3 3`.

### Raw words

Two constructs are not tokenized but scanned as a *raw word*, a maximal run of
`[-+0-9A-Za-z._]` after optional whitespace: the operand of a position
assertion `@…` (§8.3) and the literal of an `F16` encoding (§5.4).

### Annotations

`<` starts an *annotation*, which extends to the matching `>`. Annotations
nest (`<a <b> c>` is one annotation), and a string inside an annotation is
read as a string, so `<"a > b">` is one annotation too. Annotations carry no
meaning to the assembler and are skipped wherever they are allowed:

- wherever a statement may start (so also after a field value, as in
  `frame_type: 0 <Regular>`);
- between a block name and its `{` (`EntropyCode <ctxs=6> { … }`);
- between the keys of a `%code`, before a key;
- between the elements of a `%symbols` block;
- between the name and the `{` of a `%view`.

The dumper writes annotations for information and diagnostics (§12).

## 3. Document structure

```ebnf
document     = top_item* ;
top_item     = '%' 'jxlt' integer
             | '%' 'output' identifier
             | '%' 'stream' identifier '{' statement* '}'
             | declaration
             | statement ;
declaration  = '%' 'prelude' string
             | '%' 'def' identifier '=' template
             | '%' 'field' identifier ( '.' identifier )+ '=' template ;
```

### `%jxlt 1`

Declares the language version. Only `1` is accepted. The directive is
optional and may appear more than once; by convention a document starts with
it.

### Streams

`%stream NAME { … }` defines a stream. A stream name may be defined only once.
A stream may be referenced (by `%splice` or `%output`) before or after its
definition, but every referenced stream must be defined.

Statements at top level, outside any `%stream`, belong to an implicit stream
named `main`. They are appended to it in order, wherever they appear between
other top-level items. The implicit stream counts as defined at its first
statement. Declaring `%stream main` after that point is an error
(`already defined`); declaring it earlier and then writing top-level
statements appends those statements to it.

A document must contain at least one stream.

### `%output NAME`

Selects the output stream. At most one `%output` is allowed. Without it, the
output stream is the one whose definition (its `%stream` name, or the first
top-level statement for `main`) comes first in the source.

All streams are assembled and checked (labels, positions, ranges), not only
the output stream and the streams it splices.

### Declarations

`%prelude`, `%def` and `%field` are allowed only at top level and inside
preludes; they take effect from the point where they appear, for the rest of
the document. See §6.

## 4. Statements

```ebnf
statement   = '@' raw_word                       (* position assertion, §8.3 *)
            | annotation
            | '$' identifier ';'                 (* point label, §8.1 *)
            | '$' identifier item                (* labeled item, §8.1 *)
            | item ;

item        = encoded                            (* §5 *)
            | 'align'
            | string | hex_string | bit_string
            | field
            | block
            | '%' 'splice' splice                (* §8.4 *)
            | '%' 'code' code                    (* only after a label, §10.1 *)
            | '%' 'symbols' symbols              (* §10.2 *)
            | '%' 'view' view ;                  (* §11 *)

encoded     = encoding value | 'F16' raw_word ;
encoding    = raw_uint | 'be16' | 'be32' | 'be64'
            | 'U32' u32_dists ( '.' integer )?
            | 'U64' ( '.' integer ( '+' integer )? )?
            | def_name ( '.' integer ( '+' integer )? )? ;

field       = field_name ':' field_rhs ;
field_name  = identifier ( '.' identifier )* ;
field_rhs   = value                              (* encoding from %field, §6 *)
            | encoded                            (* explicit encoding *)
            | 'align' | string | hex_string | bit_string
            | block
            | '%' ( 'splice' splice | 'code' code | 'symbols' symbols | 'view' view ) ;

block       = identifier? annotation* '{' statement* '}' ;
```

An identifier at the start of an item is interpreted, in this order, as:

1. a field name, if followed by `:` (possibly after `.`-separated parts);
2. an encoding keyword (`u1`…`u64`, `be16`, `be32`, `be64`, `U32`, `U64`,
   `F16`);
3. `align`;
4. a `%def` name;
5. otherwise, a block name, which must be followed by `{` (after optional
   annotations).

A bare value with no field name and no encoding (`5`, `=bytes($x)`, `-1`) is
an error: the assembler has no way to know its encoding.

## 5. Raw items and field encodings

### 5.1 Raw items (L0)

| item | bits written |
|---|---|
| `u<N> v` | `v` in `N` bits, LSB first; `1 <= N <= 64`, `0 <= v < 2^N` |
| `be16 v`, `be32 v`, `be64 v` | `v` as 2/4/8 bytes, most significant byte first; `0 <= v < 2^(8n)` |
| `"…"`, `x"…"` | the bytes, each as an 8-bit value |
| `b"…"` | the bits, in the order written |
| `align` | zero bits up to the next byte boundary (none if already aligned) |

`u<N>` is recognized only with a decimal `N` without leading zeros: `u8` is
an encoding, `u08` is an ordinary identifier (and thus a block name). `u0`
and `u65` and above are errors.

### 5.2 `U32`

```ebnf
u32_dists = '[' dist '|' dist '|' dist '|' dist ']' ;
dist      = integer                              (* constant c, < 2^32 *)
          | raw_uint ( '+' integer )? ;          (* u<n>+offset, 1 <= n <= 32, offset < 2^32 *)
```

Exactly four distributions. `U32[d0 | d1 | d2 | d3] v` writes a 2-bit
selector `s`, then, if `ds` is `u<n>+off`, the value `v - off` in `n` bits.
A constant distribution `c` matches only `v = c` and writes no further bits.

The selector is the first distribution that can represent `v`. A suffix
`.s` (`0 <= s <= 3`) pins it, which is how non-canonical encodings are
written; it is an error if distribution `s` cannot represent `v`:

```
U32[0 | 1 | u4+2 | u6+18] 5        # selector 2, then u4 3
U32[0 | 1 | u4+2 | u6+18].3 20     # selector 3, then u6 2
```

### 5.3 `U64`

`U64 v` encodes `0 <= v < 2^64` as in ISO/IEC 18181-1:

| selector | values | bits after the selector |
|---|---|---|
| 0 | 0 | none |
| 1 | 1..=16 | `u4 v-1` |
| 2 | 17..=272 | `u8 v-17` |
| 3 | any | `u12` low bits, then continuation chunks |

With selector 3, each continuation chunk is a `1` bit followed by the next 8
bits of the value (the 7th chunk, if present, carries the remaining 4 bits);
after fewer than 7 chunks a terminating `0` bit follows.

By default the selector is the smallest that fits (0, 1, 2 or 3 by the
ranges above) and selector 3 uses the fewest chunks. Suffixes pin both:

- `U64.s v` pins the selector (`0 <= s <= 3`); `v` must fit it (selector 3
  fits every value);
- `U64.3+k v` also pins the number of continuation chunks
  (`0 <= k <= 7`), which must be at least the number `v` needs. Extra chunks
  carry zero bits.

```
U64 5          # 01 then u4 4
U64.3 5        # 11, u12 5, 0
U64.3+2 5      # 11, u12 5, 1 u8 0, 1 u8 0, 0
```

### 5.4 `F16`

`F16 lit` writes a 16-bit IEEE 754 binary16 value. `lit` is a raw word (§2):

- `0x` / `0X` followed by hex digits: the bit pattern itself (at most 16
  bits). This is the only way to write infinities, NaNs and other patterns.
- otherwise a decimal floating-point literal (digits, `.`, `e`/`E`, `+`,
  `-`), read as a correctly rounded double and accepted only if that double is
  exactly a binary16 value. `1.5`, `-0.0`, `65504`, `1e3`, `6e-8` (inexact: error),
  `0.1` (error).

`_` is ignored in both forms. An `F16` value cannot be an expression.

### 5.5 `%def` names

A name bound by `%def` (§6) stands for its template, and accepts the same
suffix as the template's encoding (`Enum.2 17` for a `U32` template,
`MyU64.3+1 v` for a `U64` one). A suffix written on the use overrides one
bound in the template.

## 6. Field names and preludes

### 6.1 Templates

```ebnf
template = encoding_keyword_or_def ( '.' integer ( '+' integer )? )? ;
```

A *template* is an encoding without a value: `u<N>`, `be16`, `be32`, `be64`,
`U32[…]`, `U64`, `F16`, or an earlier `%def` name, optionally with a
selector suffix (§5.2, §5.3).

### 6.2 `%def NAME = template`

Binds `NAME` to a template. A later `%def` of the same name replaces the
earlier one. Keywords (`u1`…`u64`, `U32`, `U64`, `F16`, `be16`, `be32`,
`be64`, `align`, `true`, `false`) cannot be redefined. A `%def` name shadows
a block of the same name: `NAME { … }` then becomes an encoding followed by
a stray `{`.

### 6.3 `%field Block.name = template`

Binds the field `name` inside blocks named `Block` to a template. The path
must contain at least one `.`. It is matched as a whole string (§6.4); since
block names contain no dots, `%field A.b.c = …` binds the dotted field `b.c`
of block `A`. A later `%field` with the same path replaces the earlier one.

### 6.4 Resolving a field

A field `NAME: value` whose right-hand side is a value (an integer, `-`
integer, `true`, `false` or `=expr`) takes its encoding from the `%field`
table. The lookup key is `B.NAME`, where `B` is the name of the innermost
*named* enclosing block; anonymous blocks `{ … }` and the body of a frozen
`%code` are transparent. Outside any named block the key is `NAME` itself,
which can only match if `NAME` is dotted: `SizeHeader.ysize: 5` at top level
uses `%field SizeHeader.ysize`. A field name may be dotted inside a block as
well (`a.b: 1` in block `B` looks up `B.a.b`).

If the key has no `%field`, the field is an error (`no encoding given and no
%field for …`).

Any other right-hand side ignores the table: the field name is then only a
label for readers (and for `jxlt lint`, which compares field names, §12):

```
ysize: 12                          # %field SizeHeader.ysize
ysize: U32[u9+1 | u13+1 | u18+1 | u30+1].1 12
has_global_tree: u1 true
alphabet_size: b"1010010"
type: "jxlc"
size: =bytes($b)                   # %field Box.size = be32
entry: x"0000"
child: Inner { … }                 # a block named Inner, looked up as Inner.*
```

There is no way to pin a selector while taking the encoding from the table;
spell the encoding out instead.

### 6.5 `%prelude "NAME"`

Loads a standard prelude: a file containing only `%def`, `%field` and
`%prelude` directives (and comments). Loading the same prelude again has no
effect. The only standard prelude is:

| name | contents |
|---|---|
| `jxl-2024` | ISO/IEC 18181-1:2024 field encodings, in `crates/jxlt-asm/prelude/jxl-2024.jxlt` |

The prelude is a flat table of encodings by name. It encodes no conditions:
whether a field is present at all is decided by the text, field by field.
Where a field's encoding depends on another field, the prelude gives one
name per encoding (e.g. `BitDepth.bits_per_sample_int` and
`BitDepth.bits_per_sample_float`).

## 7. Values and expressions

```ebnf
value   = integer | '-' integer | 'true' | 'false' | '=' expr ;
expr    = term ( ( '+' | '-' ) term )* ;
term    = unary ( ( '*' | '/' ) unary )* ;
unary   = '-' unary
        | integer
        | 'true' | 'false'
        | '(' expr ')'
        | ( 'start' | 'end' | 'bits' | 'bytes' ) '(' label_operand ')'
        | 'zz' '(' expr ')' ;
label_operand = '$' identifier | '$' '.' ;
```

`true` is 1 and `false` is 0. A literal value lies in [−2^63, 2^64) and is
range-checked against its encoding at emission.

An expression is introduced by `=` and evaluated in signed 64-bit
arithmetic: a literal that does not fit (≥ 2^63) is an error, as is any
overflow. Precedence is the usual one (unary minus, then `*` `/`, then `+`
`-`, all left-associative). `/` must divide exactly; `7/2` is an error, not
3, and so is division by zero.

| function | value |
|---|---|
| `start($l)` | bit position where label `l` starts |
| `end($l)` | bit position where it ends |
| `bits($l)` | `end − start` |
| `bytes($l)` | `(end − start) / 8`; an error unless the span is a whole number of bytes |
| `zz(e)` | zigzag: `2e` for `e >= 0`, `−2e − 1` otherwise |

Positions are counted in bits from the start of the label's stream. A label
operand names a label of the **current stream**; `$.` names the innermost
enclosing block (including anonymous blocks and the header of a frozen
`%code`), and is an error outside any block.

Expressions may refer forward and to the block they appear in; layout (§9)
resolves them.

## 8. Labels, blocks, positions and splices

### 8.1 Labels

`$name item` attaches the label `name` to the span of bits the item writes.
`$name;` defines a zero-width label at the current position. Each stream has
its own label namespace; a label may be defined once per stream and must be
defined if it is used. A statement carries at most one label (`$a $b u8 1`
is an error).

A label may be attached to any item, including fields, blocks, splices,
`%symbols` and strings. `%code` *requires* one, which names the code and
spans its header (§10.1).

### 8.2 Blocks

`NAME { … }` and `{ … }` group statements. A block writes exactly what its
statements write; it has no encoding of its own. Its span is a label (the
attached one, or an anonymous one) usable through `$.` inside it. A block's
name matters only for `%field` lookup (§6.4); the dumper uses names for the
structures it parses, but the assembler attaches no other meaning to them.

### 8.3 Position assertions

```ebnf
position = '@' ( number | number '.' number | '.' number ) ;
number   = decimal or 0x-hex digits, with optional '_' separators ;
```

`@B` asserts that the current position is byte `B` bit 0, `@B.b` byte `B`
bit `b` (`0 <= b <= 7`), and `@.N` absolute bit `N`. The position is
relative to the start of the current stream. `@5.2` equals `@.42`.

Assertions are checked at emission and a mismatch is an error, unless
`jxlt asm --no-pos-check` is given. They do not change the output.
`jxlt fmt` rewrites every assertion to the actual position.

The dumper writes an assertion at the start of a line, before any label:
`@14 $f0s0 All {`.

### 8.4 Splices

```ebnf
splice = identifier '[' bound ',' bound ']' ;
bound  = integer | 'end' | '$' identifier ;
```

`%splice S[from, to]` copies bytes `from .. to` (end exclusive) of the
assembled stream `S` into the current position. A bound is a byte offset, the
keyword `end` (the length of `S`), or a label **of stream `S`**, meaning the
byte at which that label starts; such a label must start on a byte boundary.
The range must satisfy `from <= to <= len(S)`. The copied bytes are written
as 8-bit values, so a splice need not be byte-aligned in the destination.

A stream may not splice itself, directly or indirectly. Splice sizes take
part in layout, so a stream may contain sizes that depend on another
stream's labels through splices, e.g. container boxes around codestream
parts:

```
%output file
%stream file {
  $b2 Box { size: =bytes($b2) type: "jxlp" index: 0 %splice cs[0, 20] }
  $b3 Box { size: =bytes($b3) type: "jxlp" index: 0x80000001 %splice cs[20, end] }
}
%stream cs { … }
```

## 9. Layout

Sizes of `U32`/`U64` emitters depend on their values, which may depend on
label positions, which depend on sizes. The assembler starts with all labels
at 0 and repeatedly lays out every stream (spliced streams first) using the
label positions of the previous round, until nothing changes. If that does
not happen within 100 rounds, assembly fails; pinning the selectors of the
oscillating fields (`U32[…].s`, `U64.s`) breaks the cycle.

Errors that depend on values (out-of-range values, inexact division, a
`bytes()` span that is not whole bytes) are reported at emission, after
layout has converged.

## 10. Entropy coding (L2)

### 10.1 `%code`

```ebnf
code       = 'frozen'? '{' key* '}' frozen_body? ;     (* frozen_body iff 'frozen' *)
frozen_body = '{' statement* '}' ;
key        = annotation* key_name ( '=' key_value )? ;
key_name   = identifier ( '[' integer ']' | '.' identifier )* ;   (* at most one index *)
key_value  = integer | '-' integer | identifier
           | '(' ( integer ( ',' integer )* )? ')'           (* tuple *)
           | '[' ( integer ( '*' integer )? )* ']' ;         (* list *)
```

`$NAME %code { keys }` writes the header of an entropy code as specified by
Annex C of ISO/IEC 18181-1 (the `EntropyCode` bundle: LZ77 parameters,
context map, prefix/ANS choice, hybrid uint configurations, then the prefix
codes or ANS histograms) and names the code `NAME` for `%symbols`. The label
spans the header bits.

A key name may carry one index, written either after the base name or after
the dotted part: `hist[0].method` and `hist.method[0]` are the same key. A
key without `=` is a flag. List elements are separated by whitespace (no
commas); `x*n` stands for `n` copies of `x` (`n <= 2^24`). Tuple elements are
separated by commas.

Keys may come in any order; a later key replaces an earlier one with the
same name and index.

| key | value | meaning |
|---|---|---|
| `ctxs=N` | 1..=2^20 | number of contexts. **Required.** |
| `prefix`, `ans` | flag | prefix codes or ANS. Default: ANS. |
| `log_alpha=N` | 5..=8 | ANS alphabet size `2^N`. Default: the smallest that holds every token used. Ignored with `prefix` (which uses 15). |
| `hybrid=(se, msb, lsb)` | 0..=32 each | hybrid uint configuration of every cluster. |
| `hybrid[k]=(se, msb, lsb)` | | configuration of cluster `k`, overriding `hybrid`. Every cluster needs one or the other. |
| `lz77=(min_symbol, min_length, se, msb, lsb)` | | enable LZ77 with the given minimum symbol, minimum length and length hybrid configuration. |
| `lz77=off` | | no LZ77 (default). |
| `map=[c0 c1 …]` | 0..=255 each | context map: cluster of each distribution. Default: identity. |
| `map.method=simple\|entropy` | | context map encoding. Default: `simple` if there are at most 8 clusters. |
| `map.mtf=0\|1` | | move-to-front for an entropy-coded map. Default 0. |
| `map.KEY…` | | any key above (except `ctxs`) for the nested code of an entropy-coded map. |
| `hist[k]=[f0 f1 …]` | 0..=4096 each | ANS distribution of cluster `k`. |
| `hist[k].method=simple\|flat\|general` | | its serialization form. |
| `hist[k].shift=N` | 0..=13 | the `shift` of a general histogram. Default 13. |
| `hist[k].omit=i` | 0..=255 | the position whose frequency is omitted (inferred) in a general histogram. |
| `hist.rule=R`, `hist[k].rule=R` | `default`, `libjxl_0_7`, `libjxl_0_12` | serialization rule of general histograms. |
| `lengths[k]=[l0 l1 …]` | 0..=15 each | prefix code lengths of cluster `k`. |
| `lengths.method=M`, `lengths[k].method=M` | `default`, `brotli` | serialization rule of prefix codes. |
| `alphabet[k]=N` | 1..=32768 | prefix alphabet size of cluster `k`. |

Hybrid uint configurations are checked against the field widths: `se` must
fit in `ceil(log2(log_alpha + 1))` bits, `msb + lsb <= se`, and `msb` and
`lsb` must be 0 when `se == log_alpha`. The LZ77 length configuration is
checked against `log_alpha = 8`. `min_symbol` must be representable as
`U32[224 | 512 | 4096 | u15+8]` and `min_length` as
`U32[3 | 4 | u2+5 | u8+9]`.

**Distributions and clusters.** There are `ctxs` distributions, plus one for
LZ77 distances if LZ77 is enabled (distribution index `ctxs`). The context
map assigns each a cluster; `map` must have exactly that many entries, every
cluster from 0 to the largest must be used, and a single distribution is
always cluster 0. A simple map holds at most 8 clusters. `map.KEY` keys
require `map.method=entropy`; the nested code has one context and defaults to
`hybrid=(4, 0, 0)`.

**Derived parts.** Whatever the keys leave open is derived from the symbols
of every `%symbols` block that uses the code, by fixed rules (implemented in
`crates/jxlt-asm/src/entropy/enc.rs`):

- ANS: counts are normalized to sum to 4096 (`hist[k]` that does not sum to
  4096 is normalized the same way). The serialization is simple for one or
  two nonzero entries, otherwise general with shift 13, the omitted position
  being the first maximal logcount, with the `default` rule (no RLE).
  `libjxl_0_7` and `libjxl_0_12` reproduce the RLE and omitted-logcount
  choices of those libjxl versions. `flat` requires the distribution to be
  the flat one.
- Prefix: length-limited (15) Huffman code lengths from the counts; the
  alphabet is the largest of the used tokens, the given lengths and 1. Given
  lengths must be complete (Kraft sum 1) unless at most one is nonzero, and
  every used token must have a code. `default` writes the code lengths
  without repeat codes; `brotli` follows the brotli encoder (as libjxl uses
  it).

**Frozen codes.** `$NAME %code frozen { keys } { statements }` writes the
statements verbatim as the header (they may be anything a block may hold:
fields, raw bits, nested blocks, labels, positions). The keys still define
the code used to encode symbols, and must give the complete code: every
cluster needs `hist[k]` summing to exactly 4096 (ANS) or `lengths[k]`
(prefix). The assembler does not check that the keys agree with the header
bits; `jxlt lint` does.

A label names at most one `%code`.

### 10.2 `%symbols`

```ebnf
symbols = label_operand ( 'ctx' '=' integer )? '{' sym_elem* '}' ;
sym_elem = integer ':' sym_val repeat?          (* context:value *)
         | sym_val repeat?                      (* needs ctx= *)
         | raw_emitter
         | annotation ;
sym_val  = integer | 'zz' '(' ( '-' )? integer ')' | 'lz' '(' integer ',' integer ')' ;
repeat   = '*' integer ;                        (* 0..=2^24 copies *)
```

`%symbols $NAME { … }` encodes a sequence of symbols with the code `$NAME`,
which must be a `%code` of the same stream (before or after the block). Each
symbol is `context:value`; with `ctx=N` a symbol may omit its context, which
then defaults to `N` (an explicit `c:value` is still allowed).

| value | meaning |
|---|---|
| `v` | the integer `v` (< 2^32) |
| `zz(v)` | zigzag of a signed `v`: `2v` or `−2v − 1` |
| `lz(len, dist)` | an LZ77 copy of `len` symbols; `dist` is the raw value coded in the distance distribution |
| `x*n` | `n` copies of `x` |

A value is split into a token and extra bits by the hybrid uint
configuration of its context's cluster: with `(se, msb, lsb)`, values below
`2^se` are their own token; otherwise, for `n = floor(log2 v)` and
`m = v − 2^n`, the token is
`2^se + ((n − se) << (msb + lsb)) + ((m >> (n − msb)) << lsb) + (m & (2^lsb − 1))`
and the extra bits are the low `n − msb − lsb` bits of `v >> lsb`. A literal's token must be below `min_symbol` when LZ77 is on.
`lz(len, dist)` codes `min_symbol + token(len − min_length)` (with the LZ77
length configuration) in the symbol's context, then `dist` in the distance
distribution. The context must be below `ctxs`.

All `%symbols` blocks of a code count toward its derived histograms or code
lengths. Each block is coded on its own:

- ANS: the 32-bit final state comes first, then, for each symbol in order,
  the 16-bit refill word if the decoder reads one there, then the extra bits.
- Prefix: for each symbol, the codeword (written most significant bit
  first, as Annex C reads it; zero bits when the cluster has a single
  symbol), then the extra bits.

`raw_emitter` is any item that writes plain bits without structure:
`u<N> v`, `U32[…] v`, `align`, strings, `field: value` and so on, but no
blocks, labels, splices or positions. It is written in place between the
symbols around it (for ANS, after the state). This is how data interleaved
with entropy-coded symbols (e.g. raw bits between two ANS streams' symbols)
is written.

## 11. `%view`

```ebnf
view = identifier annotation* '{' anything '}' ;
```

A view shows content derived from the data next to the bits that carry it
(the bytes of a decoded ICC stream, the decompressed payload of a `brob`
box). The assembler skips the body entirely (braces must balance; strings,
comments and annotations inside are honored when finding the end) and it
writes nothing.

`jxlt lint` reads the body as a standalone JXLT document (no prelude) and
compares its bytes with the view of the same name and occurrence that the
dumper derives from the assembled data; an empty body is zero bytes. The
dumper currently writes views named `icc_stream` and `brotli`. Editing a
view does not change the output: edit the bits that carry it. A label on a
`%view` spans nothing and gets no position; do not label views.

## 12. What the dumper writes

These are conventions of `jxlt dump`, not of the language; the assembler
reads all of them as described above.

- Block and field names come from ISO/IEC 18181-1 and from the `jxl-2024`
  prelude. Fields with a `%field` are written as `name: value`, others with
  an explicit encoding or as raw bits (`name: u3 5`, `name: b"1010010"`).
- `$name;` marks a point that a TOC entry or another expression refers to;
  TOC entries are written as expressions over labels (`entry: =bytes($f0s0)`).
- `@…` assertions precede the items they locate, at the granularity chosen
  by `--pos=none|blocks|all`.
- Annotations:
  - `<Regular>`, `<13>`, `<dist=[…]>`, … after a value: its meaning, or what
    the bits decode to;
  - `<ctxs=6>` and similar between a block name and `{`: parameters the
    block depends on;
  - `<c=1 v=0 leaf> b"0"`: a symbol of a frozen entropy-coded stream (its
    context, value and role) followed by its bits;
  - `<!…>`: a problem, following the checks libjxl makes;
  - `<unsupported …>`: a part the dumper does not interpret yet (the bits
    follow raw);
  - `<collapsed>` as the first line of a block: the section was printed as
    raw bytes by `--collapse`. `jxlt lint` collapses the same sections in its
    re-dump.
- `%code` / `%symbols` are printed live when re-encoding them reproduces the
  original bits, and as a frozen `%code` with symbols as annotated raw bits
  otherwise (or always, with `--frozen`).

`jxlt lint` compares the sequence of field names (`name:`) of a text with
that of a re-dump of its assembled bytes, so field names, though ignored by
the assembler beyond `%field` lookup, are what lint checks.

## 13. Reserved and contextual words

Always keywords (cannot be `%def` names; not usable as block names):
`u1`…`u64`, `U32`, `U64`, `F16`, `be16`, `be32`, `be64`, `align`, `true`,
`false`.

Contextual words, meaningful only where noted and ordinary identifiers
elsewhere:

| word | where |
|---|---|
| `jxlt`, `output`, `stream`, `prelude`, `def`, `field`, `splice`, `code`, `symbols`, `view` | after `%` |
| `start`, `end`, `bits`, `bytes`, `zz` | in expressions |
| `end` | as a splice bound |
| `frozen` | after `%code` |
| `ctx` | after `%symbols $NAME` |
| `zz`, `lz` | as symbol values |

## 14. Example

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
    FrameHeader { … }
    TOC { permuted: false align entry: =bytes($all) align }
    $all All {
      LfGlobal {
        …
        GlobalModular {
          has_global_tree: u1 true
          MaTree {
            $t %code { ctxs=6 hybrid=(4,0,0) map=[0*6] prefix }
            %symbols $t { 1:0 2:5 3:0 4:0 5:0 }
          }
          $d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,100,0,0,0) }
          …
          %symbols $d { 0:2 0:4 0:6 0:8 0:10 0:12 0:lz(100, 121) 0:lz(326, 122) }
        }
      }
      align
    }
  }
}
```

`corpus/cases/` holds about 1,400 complete examples.
