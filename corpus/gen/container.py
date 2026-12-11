#!/usr/bin/env python3
"""Generates corpus/cases/container/*.jxlt (ISOBMFF container families).

The committed artifacts are the .jxlt files; this script only writes them
(without `# expect:` lines, which `run.py bless` adds). Needs the `brotli` CLI
for brob payloads. Usage: gen/container.py  (run from the repo root)
"""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "corpus" / "cases" / "container"
CS = (ROOT / "corpus/cases/modular/seed_gradient_ans.jxlt").read_text()
CS = CS[CS.index("%stream cs"):]
N = 46  # codestream length of the seed

JXLSIG = b"\x0d\x0a\x87\x0a"
FTYP0 = b"jxl \0\0\0\0jxl "
FTYP1 = b"jxl \0\0\0\1jxl "


def brotli(data, q=5):
    return subprocess.run(["brotli", "-c", "-q", str(q)], input=data, capture_output=True, check=True).stdout


TIFF = b"\0\0\0\0MM\0*\0\0\0\x08\0\0\0\0\0\0"  # Exif box: 4-byte offset, then TIFF
XMP = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF/></x:xmpmeta>'


def hexs(b):
    return 'x"' + b.hex() + '"'


class Box:
    """size: 'auto' | int (literal) | ('d', delta) | 'large' | ('L', literal 64-bit)"""

    def __init__(self, typ, *parts, size="auto"):
        self.typ, self.parts, self.size = typ, parts, size

    def emit(self, lab):
        t = self.typ if isinstance(self.typ, bytes) else self.typ.encode()
        tf = f'type: "{t.decode()}"' if all(32 <= c < 127 and c != 34 for c in t) else f"type: {hexs(t)}"
        s = self.size
        if s == "auto":
            head = f'size: =bytes(${lab}) {tf}'
        elif isinstance(s, int):
            head = f'size: {s} {tf}'
        elif s[0] == "d":
            head = f'size: =bytes(${lab}){s[1]:+d} {tf}'
        elif s == "large":
            head = f'size: 1 {tf} largesize: =bytes(${lab})'
        elif s[0] == "L":
            head = f'size: 1 {tf} largesize: {s[1]}'
        parts = list(self.parts)
        if t == b"jxlp" and parts and isinstance(parts[0], bytes) and len(parts[0]) == 4:
            head += f" index: 0x{int.from_bytes(parts.pop(0), 'big'):x}"
        elif t == b"brob" and parts and isinstance(parts[0], bytes) and len(parts[0]) >= 4:
            first = parts.pop(0)
            it = first[:4]
            head += (f' inner_type: "{it.decode()}"' if all(32 <= c < 127 and c != 34 for c in it) else f" inner_type: {hexs(it)}")
            parts.insert(0, first[4:])
        body = []
        for p in parts:
            if isinstance(p, bytes):
                if p:
                    body.append(hexs(p))
            else:
                body.append(f'%splice cs[{p[0]}, {p[1]}]')
        return f'  ${lab} Box {{ {head} ' + " ".join(body) + " }"


class Raw:
    """Bytes outside any box; a (a, b) tuple splices that codestream range."""

    def __init__(self, b):
        self.b = b

    def emit(self, lab):
        if isinstance(self.b, tuple):
            return f"  %splice cs[{self.b[0]}, {self.b[1]}]"
        return "  " + hexs(self.b)


def SIG(): return Box("JXL ", JXLSIG)
def FTYP(v=FTYP0): return Box("ftyp", v)
def JXLC(a=0, b="end", **k): return Box("jxlc", (a, b), **k)
def JXLP(i, a, b, **k): return Box("jxlp", i.to_bytes(4, "big"), (a, b), **k)
LAST = 0x80000000
HDR = [SIG(), FTYP()]
cases = {}


def case(name, purpose, boxes):
    cases[name] = (purpose, boxes)


KEEP = set("""
jpeg_recon_brob_jbrd
jxlp_ooo_v1_gap
brob_unbounded
naked_basic
jxlp_ooo_v1_trunc
brob_big
box_largesize_max
jpeg_recon_no_exif
naked_one_byte
jbrd_unbounded
jxlp_ooo_v0
ftyp_version2
jxlc_truncated_cs_12
meta_naked_after
jpeg_recon_two_jbrd
jxlp_dup_index
naked_bad_second_byte
brob_header_only
brob_inner_ftyp
brob_unbounded_truncated
ftyp_empty
ftyp_twice
ftyp_wrong_brand
jxlc_bad_signature
jxlc_largesize_huge
jxlc_then_jxlp
jxlc_twice
jxlp_ooo_v1_dup
jxlp_too_small
brob_bitflip_brotli
brob_empty_payload
jxlp_split_1
meta_second_container
naked_container_like_garbage
jpeg_recon_jbrd_last
jxlc_largesize
jxlp_split_2
sig_truncated
brob_size_past_eof
jxlc_largesize_small
jxlp_empty_content
jxlp_empty_last
jxlp_ooo_v1_dup_processed
jxlc_basic
ftyp_version1
ftyp_compat_brands
jxlp_single_last
jxlp_two
jxlp_many
jxlp_split_24
jxlp_empty_part_mid
jxlp_no_last_flag
jxlp_last_early
jxlp_ooo_v1
jxlp_ooo_v1_three
jxlp_skip_index
jxll_level5
jxll_level10
jxll_wrong_size
jxll_level_other
meta_exif_after
meta_xml
meta_unknown
meta_trailing_garbage
brob_exif
brob_xml
brob_truncated_brotli
brob_corrupt_brotli
brob_inner_brob
brob_inner_jxlc
brob_inner_jxlp
jpeg_recon_plain
jpeg_recon_brob
jpeg_recon_no_xml
jpeg_recon_meta_last
jxlc_size_zero
jxlc_size_too_small
sig_bad_magic
sig_wrong_size
ftyp_missing
jxlp_too_small_mid
box_largesize_overflow
jxlp_ooo_v1_unbounded
meta_largesize
meta_size_past_eof
meta_box_zero_end
sig_second_between
naked_truncated
jxlp_after_last
jbrd_before
""".split())


def write():
    for f in OUT.glob("*.jxlt"):
        if f.stem not in KEEP:
            f.unlink()
    for name, (purpose, boxes) in cases.items():
        if name not in KEEP:
            continue
        p = OUT / f"{name}.jxlt"
        exp = None
        if p.exists():
            m = re.search(r"^# expect: (.*)$", p.read_text(), re.M)
            exp = m.group(1) if m else None
        if isinstance(boxes, bytes):
            dump = subprocess.run([str(ROOT / "target/release/jxlt"), "dump", "--pos=none", "-"], input=boxes, capture_output=True, check=True).stdout.decode()
            head = (f"# expect: {exp}\n" if exp else "") + f"# purpose: {purpose}\n"
            p.write_text(head + dump)
            continue
        lines = []
        if exp:
            lines.append(f"# expect: {exp}")
        lines.append(f"# purpose: {purpose}")
        lines += ["%jxlt 1", '%prelude "jxl-2024"', "%output file", "%stream file {"]
        for i, b in enumerate(boxes):
            lines.append(b.emit(f"b{i}"))
        lines.append("}")
        p.write_text("\n".join(lines) + "\n" + ("" if name.startswith("jpeg_") else CS))
    print(len(cases), "cases")


# ---------------------------------------------------------------- basic
case("jxlc_basic", "container with signature, ftyp and one jxlc box (valid baseline)", HDR + [JXLC()])
case("ftyp_version1", "ftyp minor version 1 (known, allows out-of-order jxlp) with a plain jxlc", [SIG(), FTYP(FTYP1), JXLC()])
case("ftyp_compat_brands", "ftyp with extra compatible brands after the mandatory 12 bytes", [SIG(), FTYP(FTYP0 + b"isom" + b"jxl "), JXLC()])
case("ftyp_exact_12", "ftyp with exactly the 12 bytes of content: smallest accepted size (kFtyp stage)", [SIG(), FTYP(), JXLC()])
case("ftyp_too_small", "decode.cc kFtyp: 'file type box too small' (content 8 bytes < 12)", [SIG(), Box("ftyp", b"jxl \0\0\0\0"), JXLC()])
case("ftyp_empty", "decode.cc kFtyp: ftyp box with no content (decode.cc: file type box too small)", [SIG(), Box("ftyp"), JXLC()])
case("ftyp_wrong_brand", "decode.cc kFtyp: major brand must be 'jxl '", [SIG(), FTYP(b"avif\0\0\0\0jxl "), JXLC()])
case("ftyp_version2", "decode.cc kFtyp: unknown jxl file format version 2", [SIG(), FTYP(b"jxl \0\0\0\2jxl "), JXLC()])
case("ftyp_missing", "decode.cc: 'the second box must be the ftyp box' (jxlc directly after signature)", [SIG(), JXLC()])
case("ftyp_third", "decode.cc: 'the ftyp box must come second' (a skipped box first)", [SIG(), Box("free", b"\0\0"), FTYP(), JXLC()])
case("ftyp_twice", "decode.cc: second ftyp box rejected ('must come second')", [SIG(), FTYP(), FTYP(), JXLC()])
case("ftyp_unbounded", "ftyp with size 0 (to end of file) holding the codestream bytes: kFtyp content check passes, brand mismatch", [SIG(), Box("ftyp", FTYP0, size=0)])
case("sig_only", "container with only the signature box: stream ends before any codestream", [SIG()])
case("sig_ftyp_only", "signature and ftyp but no codestream box: 'premature end of input'", [SIG(), FTYP()])

# ---------------------------------------------------------------- signature
case("sig_bad_magic", "signature box content 0d0a870b: JxlSignatureCheck says invalid", [Box("JXL ", b"\x0d\x0a\x87\x0b"), FTYP(), JXLC()])
case("sig_wrong_size", "signature box declared with size 13 (extra byte); not recognised as container signature", [Box("JXL ", JXLSIG + b"\0"), FTYP(), JXLC()])
case("sig_size_zero", "signature box with size 0 (to EOF); signature check needs size 12 so it is invalid", [Box("JXL ", JXLSIG, size=0), FTYP(), JXLC()])
case("sig_truncated", "file of 11 bytes: 'file too small for signature' (input closed)", [Raw(b"\0\0\0\x0cJXL \x0d\x0a\x87")])
case("sig_not_first", "ftyp first, no signature box: invalid signature", [FTYP(), SIG(), JXLC()])
case("sig_twice", "second signature box after the codestream box (boxes after last codestream are skipped)", HDR + [JXLC(), SIG()])
case("sig_second_between", "second JXL signature box between ftyp and jxlc: skipped as a plain box", HDR + [SIG(), JXLC()])

# ---------------------------------------------------------------- jxlc
case("jxlc_twice", "decode.cc: 'there can only be one jxlc box' (second jxlc after the first)", HDR + [JXLC(0, 20), JXLC(20, "end")])
case("jxlc_twice_complete", "two complete jxlc boxes: second is rejected even though the first finished the image", HDR + [JXLC(), JXLC()])
case("jxlc_empty", "jxlc box with no content and nothing else: stream never finishes", HDR + [Box("jxlc")])
case("jxlc_size_zero", "last jxlc box with size 0 (extends to end of file, box_contents_unbounded)", HDR + [JXLC(size=0)])
case("jxlc_largesize", "jxlc with 64-bit largesize header (size field 1)", HDR + [JXLC(size="large")])
case("jxlc_largesize_small", "largesize smaller than 16-byte header: 'invalid box size'", HDR + [JXLC(size=("L", 12))])
case("jxlc_largesize_huge", "largesize beyond the file: box runs past end of input", HDR + [JXLC(size=("L", 1 << 40))])
case("jxlc_largesize_truncated_hdr", "box header with size 1 but only 4 of the 8 largesize bytes present", HDR + [Raw(b"\0\0\0\1jxlc\0\0\0\0")])
case("jxlc_size_too_small", "box size 4 (< header 8): invalid box size", HDR + [JXLC(size=4)])
case("jxlc_size_7", "box size 7 (just under header size)", HDR + [JXLC(size=7)])
case("jxlc_size_8", "box size 8: empty jxlc via explicit minimum size", HDR + [JXLC(0, 0, size=8)])
case("jxlc_size_past_eof", "jxlc size larger than the file by 10 bytes: truncated codestream box", HDR + [JXLC(size=("d", 10))])
case("jxlc_size_short", "jxlc size smaller than content by 10: codestream cut, trailing bytes parsed as box header", HDR + [JXLC(size=("d", -10))])
case("jxlc_huge_size", "jxlc size 0xffffffff (4 GiB) running far past the end", HDR + [JXLC(size=0xffffffff)])
for c in (2, 5, 12, 25, 40):
    case(f"jxlc_truncated_cs_{c}", f"jxlc containing only the first {c} bytes of the codestream (box sized correctly): codestream never finished", HDR + [JXLC(0, c)])
case("jxlc_cs_trailing_garbage", "jxlc whose content has 5 bytes after the codestream's end: ignored", HDR + [Box("jxlc", (0, "end"), b"\xde\xad\xbe\xef\0")])
case("jxlc_bad_signature", "jxlc content starting 0xff 0x0b: codestream signature invalid", HDR + [Box("jxlc", b"\xff\x0b", (2, "end"))])

# ---------------------------------------------------------------- jxlp
case("jxlp_single_last", "single jxlp part with the last flag (index 0x80000000)", HDR + [JXLP(LAST, 0, "end")])
case("jxlp_two", "codestream split into two jxlp parts at byte 20", HDR + [JXLP(0, 0, 20), JXLP(1 | LAST, 20, "end")])
case("jxlp_many", "codestream in 12 jxlp parts, 4 bytes each", HDR + [JXLP(i | (LAST if i == 11 else 0), i * 4, "end" if i == 11 else i * 4 + 4) for i in range(12)])
for c in (1, 2, 3, 6, 10, 24, 45):
    case(f"jxlp_split_{c}", f"two jxlp parts split after codestream byte {c} (signature/size header/metadata/frame header/TOC/section region)", HDR + [JXLP(0, 0, c), JXLP(1 | LAST, c, "end")])
case("jxlp_empty_part_mid", "an empty jxlp part (index only) between two data parts", HDR + [JXLP(0, 0, 20), JXLP(1, 20, 20), JXLP(2 | LAST, 20, "end")])
case("jxlp_empty_first", "first jxlp part has no codestream bytes", HDR + [JXLP(0, 0, 0), JXLP(1 | LAST, 0, "end")])
case("jxlp_empty_last", "last jxlp part empty after the full codestream was supplied", HDR + [JXLP(0, 0, "end"), JXLP(1 | LAST, 0, 0)])
case("jxlp_all_empty", "only an empty jxlp part flagged last", HDR + [JXLP(LAST, 0, 0)])
case("jxlp_no_last_flag", "jxlp parts complete the codestream but none has the last flag; image decodes, input ends", HDR + [JXLP(0, 0, 20), JXLP(1, 20, "end")])
case("jxlp_no_last_partial", "jxlp parts with no last flag and an incomplete codestream", HDR + [JXLP(0, 0, 20)])
case("jxlp_last_early", "last flag set on first part, a second jxlp follows: 'cannot have jxlp box after last jxlp box'", HDR + [JXLP(LAST, 0, 20), JXLP(1, 20, "end")])
case("jxlp_after_last", "complete image in last jxlp, then another jxlp box", HDR + [JXLP(LAST, 0, "end"), JXLP(1 | LAST, 0, 0)])
case("jxlp_dup_index", "second part reuses index 0: 'jxlp box index 0 is a duplicate'", HDR + [JXLP(0, 0, 20), JXLP(0 | LAST, 20, "end")])
case("jxlp_skip_index", "indices 0 then 2 on a version-0 file: out of order error", HDR + [JXLP(0, 0, 20), JXLP(2 | LAST, 20, "end")])
case("jxlp_start_at_1", "first jxlp has index 1 on a version-0 file: out of order", HDR + [JXLP(1 | LAST, 0, "end")])
case("jxlp_ooo_v0", "parts in order 1, 0 with ftyp version 0: 'out-of-order jxlp boxes require file format version 1'", HDR + [JXLP(1 | LAST, 20, "end"), JXLP(0, 0, 20)])
case("jxlp_ooo_v1", "parts in order 1, 0 with ftyp version 1: buffered and injected in order", [SIG(), FTYP(FTYP1), JXLP(1 | LAST, 20, "end"), JXLP(0, 0, 20)])
case("jxlp_ooo_v1_three", "four parts in order 3, 1, 0, 2 with ftyp version 1", [SIG(), FTYP(FTYP1), JXLP(3 | LAST, 36, "end"), JXLP(1, 12, 24), JXLP(0, 0, 12), JXLP(2, 24, 36)])
case("jxlp_ooo_v1_gap", "version 1 parts 0 and 2 with no part 1: index 2 buffered, never injected", [SIG(), FTYP(FTYP1), JXLP(0, 0, 20), JXLP(2 | LAST, 20, "end")])
case("jxlp_ooo_v1_dup", "version 1, index 2 appears twice: 'duplicate jxlp box index'", [SIG(), FTYP(FTYP1), JXLP(2, 20, 30), JXLP(2 | LAST, 30, "end"), JXLP(0, 0, 20)])
case("jxlp_ooo_v1_dup_processed", "version 1, index 0 after index 0 was consumed: duplicate (already processed)", [SIG(), FTYP(FTYP1), JXLP(0, 0, 10), JXLP(0, 10, 20), JXLP(1 | LAST, 20, "end")])
case("jxlp_ooo_v1_empty_buffered", "version 1, an empty out-of-order part is buffered", [SIG(), FTYP(FTYP1), JXLP(2 | LAST, 20, "end"), JXLP(1, 20, 20), JXLP(0, 0, 20)])
case("jxlp_ooo_v1_last_early", "version 1, buffered part claims last but a higher index follows", [SIG(), FTYP(FTYP1), JXLP(1 | LAST, 20, 30), JXLP(2, 30, "end"), JXLP(0, 0, 20)])
case("jxlp_ooo_v1_trunc", "version 1, buffered out-of-order part is cut by end of file", [SIG(), FTYP(FTYP1), JXLP(0, 0, 10), JXLP(2 | LAST, 20, "end", size=("d", 5))])
case("jxlp_ooo_v1_unbounded", "version 1, an out-of-order jxlp with size 0 (to EOF) is buffered", [SIG(), FTYP(FTYP1), JXLP(0, 0, 10), JXLP(2 | LAST, 20, "end", size=0)])
case("jxlp_too_small", "jxlp box with 2 content bytes as the last box: fewer than 4 bytes available, premature end of input", HDR + [Box("jxlp", b"\x80\x00")])
case("jxlp_empty_content", "jxlp box with no content at all", HDR + [Box("jxlp")])
case("jxlp_unbounded", "last jxlp part with size 0 (to end of file)", HDR + [JXLP(0, 0, 20), JXLP(1 | LAST, 20, "end", size=0)])
case("jxlp_unbounded_nolast", "jxlp with size 0 whose index lacks the last flag (decode.cc TODO case)", HDR + [JXLP(0, 0, "end", size=0)])
case("jxlp_largesize", "jxlp parts using the 64-bit largesize header", HDR + [JXLP(0, 0, 20, size="large"), JXLP(1 | LAST, 20, "end", size="large")])
case("jxlp_size_past_eof", "second jxlp declared longer than the file", HDR + [JXLP(0, 0, 20), JXLP(1 | LAST, 20, "end", size=("d", 7))])
case("jxlp_then_jxlc", "jxlp part (not last) followed by a jxlc with the rest", HDR + [JXLP(0, 0, 20), JXLC(20, "end")])
case("jxlc_then_jxlp", "jxlc followed by a jxlp box: 'cannot have jxlp box after last jxlp box'", HDR + [JXLC(), JXLP(0 | LAST, 0, 0)])
case("jxlp_meta_between", "metadata boxes interleaved between jxlp parts", HDR + [JXLP(0, 0, 20), Box("Exif", TIFF), JXLP(1, 20, 30), Box("xml ", XMP), JXLP(2 | LAST, 30, "end")])
case("jxlp_with_first_partial_header_only", "jxlp holding only the 2-byte signature then an empty last part", HDR + [JXLP(0, 0, 2), JXLP(1 | LAST, 2, 2)])

case("jxlp_too_small_mid", "jxlp box with 2 content bytes followed by more data: 'jxlp box too small to contain index'", HDR + [Box("jxlp", b"\x80\x00"), JXLC()])
case("box_largesize_overflow", "largesize 0xfffffffffffffff0: file_pos + box_size wraps (decode.cc 'Box size overflow')", HDR + [Box("xml ", XMP, size=("L", 0xfffffffffffffff0)), JXLC()])
case("box_largesize_max", "largesize 0xffffffffffffffff on a metadata box after the codestream", HDR + [JXLC(), Box("xml ", XMP, size=("L", 0xffffffffffffffff))])

# ---------------------------------------------------------------- jxll
for lvl in (5, 10):
    case(f"jxll_level{lvl}", f"jxll codestream level box with level {lvl} between ftyp and the codestream", HDR + [Box("jxll", bytes([lvl])), JXLC()])
case("jxll_level_other", "jxll with level 7: skipped like an unknown box", HDR + [Box("jxll", b"\7"), JXLC()])
case("jxll_wrong_size", "jxll box with 3 content bytes instead of 1", HDR + [Box("jxll", b"\x0a\0\0"), JXLC()])
case("jxll_empty", "jxll box with no content", HDR + [Box("jxll"), JXLC()])
case("jxll_after_codestream", "jxll box placed after the codestream box", HDR + [JXLC(), Box("jxll", b"\x0a")])
case("jxll_before_ftyp", "jxll as second box (ftyp missing): second-box-must-be-ftyp", [SIG(), Box("jxll", b"\x0a"), FTYP(), JXLC()])
case("jxll_between_jxlp", "jxll between two jxlp parts", HDR + [JXLP(0, 0, 20), Box("jxll", b"\x0a"), JXLP(1 | LAST, 20, "end")])

# ---------------------------------------------------------------- metadata boxes
case("meta_exif_before", "Exif box (4-byte offset + TIFF) between ftyp and the jxlc", HDR + [Box("Exif", TIFF), JXLC()])
case("meta_exif_after", "Exif box after the jxlc; with box events the harness reads its contents", HDR + [JXLC(), Box("Exif", TIFF)])
case("meta_exif_empty", "empty Exif box", HDR + [JXLC(), Box("Exif")])
case("meta_xml", "xml box with an XMP packet after the codestream", HDR + [JXLC(), Box("xml ", XMP)])
case("meta_jumb", "jumb box (empty superbox with a jumd child) after the codestream", HDR + [JXLC(), Box("jumb", b"\0\0\0\x19jumd" + b"\0" * 17)])
case("meta_unknown", "unknown box types (including a type with non-ASCII bytes) before and after the codestream", HDR + [Box("abcd", b"hello"), Box(b"\xff\xfe\x00\x01", b"x"), JXLC(), Box("zzzz", b"")])
case("meta_all_after", "Exif, xml, jumb, unknown boxes after jxlc, then a final box with size 0", HDR + [JXLC(), Box("Exif", TIFF), Box("xml ", XMP), Box("jumb", b"\0\0\0\x08jumd"), Box("uuid", b"0123456789abcdef"), Box("free", b"tail", size=0)])
case("meta_box_zero_end", "an Exif box with size 0 as the last box: extends to end of file", HDR + [JXLC(), Box("Exif", TIFF, size=0)])
case("meta_zero_end_skip_unbounded", "a skipped unknown box with size 0 holding 100 zero bytes", HDR + [JXLC(), Box("junk", b"\0" * 100, size=0)])
case("meta_largesize", "xml box with a 64-bit largesize header after the codestream", HDR + [JXLC(), Box("xml ", XMP, size="large")])
case("meta_largesize_small", "metadata box with largesize 10 (smaller than its 16-byte header)", HDR + [JXLC(), Box("xml ", XMP, size=("L", 10))])
case("meta_size_past_eof", "xml box declared 40 bytes longer than the file; codestream already complete", HDR + [JXLC(), Box("xml ", XMP, size=("d", 40))])
case("meta_size_small", "xml box with size 3, after the codestream", HDR + [JXLC(), Box("xml ", XMP, size=3)])
case("meta_size_header_only", "box header with size 8 and no content after the codestream", HDR + [JXLC(), Box("xml ", size=8)])
case("meta_trailing_short", "3 stray bytes after the last box (truncated box header)", HDR + [JXLC(), Raw(b"\0\0\0")])
case("meta_trailing_garbage", "20 random bytes after the container: parsed as a bogus box header", HDR + [JXLC(), Raw(bytes(range(0xa0, 0xb4)))])
case("meta_trailing_zeros", "16 zero bytes after the container: a size-0 box to end of file", HDR + [JXLC(), Raw(b"\0" * 16)])
case("meta_naked_after", "a naked codestream (ff 0a ...) following the boxed codestream (decode.cc detects start of next stream)", HDR + [JXLC(), Raw(b"\xff\x0a\0\0")])
case("meta_second_container", "a complete second container (JXL box) following the first (next boxed stream)", HDR + [JXLC(), SIG(), FTYP(), JXLC()])
case("meta_before_ftyp_sig", "metadata box between the signature and ftyp", [SIG(), Box("Exif", TIFF), FTYP(), JXLC()])

# ---------------------------------------------------------------- brob
def brob(inner, payload, **k):
    inner = inner if isinstance(inner, bytes) else inner.encode()
    return Box("brob", inner, brotli(payload), **k)

case("brob_exif", "brob wrapping Exif with valid brotli", HDR + [JXLC(), brob("Exif", TIFF)])
case("brob_xml", "brob wrapping xml with valid brotli", HDR + [JXLC(), brob("xml ", XMP)])
case("brob_jumb", "brob wrapping jumb with valid brotli", HDR + [JXLC(), brob("jumb", b"\0\0\0\x08jumd")])
case("brob_unknown", "brob wrapping an unknown box type", HDR + [JXLC(), brob("abcd", b"hello hello hello hello")])
case("brob_before_codestream", "brob metadata between ftyp and the codestream", HDR + [brob("xml ", XMP), JXLC()])
case("brob_big", "brob with 20 KB of compressible payload, exceeding the box buffer in steps", HDR + [JXLC(), brob("xml ", XMP + b" " * 20000 + b"\n".join(b"line %d" % i for i in range(5000)))])
case("brob_empty_payload", "brob with valid brotli of an empty payload", HDR + [JXLC(), brob("Exif", b"")])
case("brob_truncated_brotli", "brob whose brotli stream is cut short: decompression ends with needing more input", HDR + [JXLC(), Box("brob", b"xml ", brotli(XMP + b"abc" * 500)[:-6])])
case("brob_corrupt_brotli", "brob whose brotli data is garbage: decompression error", HDR + [JXLC(), Box("brob", b"xml ", b"\xff\xff\xff\xff\x12\x34\x56\x78\x9a\xbc")])
case("brob_bitflip_brotli", "brob with a single flipped byte inside brotli data", HDR + [JXLC(), Box("brob", b"xml ", (lambda d: d[:5] + bytes([d[5] ^ 0x55]) + d[6:])(brotli(XMP * 20)))])
case("brob_trailing_after_brotli", "brob with extra bytes after the end of the brotli stream", HDR + [JXLC(), Box("brob", b"xml ", brotli(XMP), b"\0\1\2\3")])
case("brob_no_inner_type", "brob with only 2 content bytes: shorter than the inner type", HDR + [JXLC(), Box("brob", b"xm")])
case("brob_header_only", "brob with 4 bytes of inner type and no brotli data", HDR + [JXLC(), Box("brob", b"xml ")])
case("brob_empty", "brob box with no content at all", HDR + [JXLC(), Box("brob")])
case("brob_inner_brob", "brob of brob (inner type 'brob', invalid per spec): libjxl never looks inside, skips it, image still decodes", HDR + [JXLC(), brob("brob", brotli(XMP))])
case("brob_inner_jxlc", "brob with inner type jxlc (invalid per spec): libjxl only matches the outer type, so the hidden codestream is never decoded and the input ends prematurely", HDR + [brob("jxlc", b"\xff\x0a\0\0")])
case("brob_inner_jxlp", "brob with inner type jxlp (invalid per spec): ignored as a skipped box, no codestream found, premature end of input", HDR + [brob("jxlp", b"\x80\0\0\0\xff\x0a")])
case("brob_inner_jxlc_only", "brob 'jxlc' as the only candidate codestream: image never appears", HDR + [Box("brob", b"jxlc", brotli(b"\xff\x0a"))])
case("brob_inner_ftyp", "brob of ftyp, as the ftyp position box: second box is brob, not ftyp", [SIG(), brob("ftyp", FTYP0), JXLC()])
case("brob_unbounded", "brob with size 0 (to end of file), valid brotli", HDR + [JXLC(), Box("brob", b"Exif", brotli(TIFF), size=0)])
case("brob_unbounded_truncated", "brob with size 0 and cut brotli stream", HDR + [JXLC(), Box("brob", b"xml ", brotli(XMP * 30)[:-5], size=0)])
case("brob_largesize", "brob with a 64-bit largesize header", HDR + [JXLC(), brob("xml ", XMP, size="large")])
case("brob_size_past_eof", "brob declared longer than the file", HDR + [JXLC(), brob("xml ", XMP, size=("d", 30))])
case("brob_between_jxlp", "brob metadata between two jxlp parts", HDR + [JXLP(0, 0, 20), brob("Exif", TIFF), JXLP(1 | LAST, 20, "end")])
case("brob_jbrd_inner", "brob wrapping a jbrd (jpeg reconstruction data) payload of junk; compressed jbrd is the legal form", HDR + [brob("jbrd", b"\0\0\0\0\0\0\0\0"), JXLC()])

# ---------------------------------------------------------------- jbrd placement
case("jbrd_before", "jbrd box with unparseable content before jxlc: the plain decode ignores it, the JPEG reconstruction pass fails before the basic info (decode.cc: reconstruction data never completes)", HDR + [Box("jbrd", b"\0\1\2\3\4\5\6\7"), JXLC()])
case("jbrd_after", "jbrd box after jxlc", HDR + [JXLC(), Box("jbrd", b"\0\1\2\3\4\5\6\7")])
case("jbrd_empty", "empty jbrd box before the codestream", HDR + [Box("jbrd"), JXLC()])
case("jbrd_unbounded", "jbrd with size 0 before codestream swallowing the rest of the file (decode.cc: codestream never finished)", HDR + [Box("jbrd", b"\0\1\2\3", size=0), JXLC()])
case("jbrd_between_jxlp", "jbrd between jxlp parts", HDR + [JXLP(0, 0, 20), Box("jbrd", b"\0\1\2\3"), JXLP(1 | LAST, 20, "end")])

# ---------------------------------------------------------------- naked
case("naked_trailing", "naked codestream (no container) followed by 8 stray bytes: ignored after the image completes", [Raw((0, "end")), Raw(b"\0" * 8)])
case("naked_basic", "naked codestream, the seed (signature check JXL_SIG_CODESTREAM, no box parsing)", [Raw((0, "end"))])
case("naked_truncated", "naked codestream cut after 30 bytes: premature end of input", [Raw((0, 30))])
case("naked_sig_only", "just the two codestream signature bytes", [Raw((0, 2))])
case("naked_one_byte", "a single 0xff byte: not enough bytes for a signature", [Raw(b"\xff")])
case("naked_bad_second_byte", "0xff followed by 0x0b: invalid signature", [Raw(b"\xff\x0b"), Raw((2, "end"))])
case("naked_container_like_garbage", "bytes resembling a box header but not the signature box: invalid signature", [Raw(b"\0\0\0\x0cJXL!\x0d\x0a\x87\x0a"), Raw((0, "end"))])

# ---------------------------------------------------------------- JPEG reconstruction container layouts
# 16x16 JPEG with Exif and XMP APP1 segments, `cjxl --container=1`: boxes (type, content).
JPEG_PLAIN = [(b'JXL ', bytes.fromhex("0d0a870a")), (b'ftyp', bytes.fromhex("6a786c20000000006a786c20")), (b'jxlp', bytes.fromhex("00000000ff0a434024")), (b'jbrd', bytes.fromhex("c210dc3680200842cb6401e02c002000428d02290100000064ff9f6004000000200f76d8ff8a00000000faff0505000000e01ff6bfc00f005416000b0880e000104a4649460001010000010001000003")), (b'Exif', bytes.fromhex("000000004d4d002a00000008000000000000")), (b'xml ', bytes.fromhex("3c783a786d706d65746120786d6c6e733a783d2261646f62653a6e733a6d6574612f223e3c7264663a5244462f3e3c2f783a786d706d6574613e")), (b'jxlp', bytes.fromhex("80000001e05b021000a4020a6a0a6a0a6afeff0e000018000800010000000000808025897488bbb91e028032598b7b0185c28c1414a6e3a828c5c818a3182319ceff010022ae037097917a807569009c0062f66f3327b8d24107e877a2cd12c246808ac6940a83a26fcaa0831d626b74c4025e9047f39acb8800e63b325de3bf88a0130423e94ca1b26f9ff2f04acf0467a831e0120000000000004049223585b7f3560030806a81e917383d09b705a6156a8500"))]
JPEG_BROB = [(b'JXL ', bytes.fromhex("0d0a870a")), (b'ftyp', bytes.fromhex("6a786c20000000006a786c20")), (b'jxlp', bytes.fromhex("00000000ff0a434024")), (b'jbrd', bytes.fromhex("c210dc3680200842cb6401e02c002000428d02290100000064ff9f6004000000200f76d8ff8a00000000faff0505000000e01ff6bfc00f005416000b0880e000104a4649460001010000010001000003")), (b'brob', bytes.fromhex("457869661b110000a4019a5410662293849201f2d0e53700")), (b'brob', bytes.fromhex("786d6c201b39000044dd96fa43591ffb92483764b109621a6cc0017bf6a00b0e32800d1b637cb7f4ba41a530f72d34f62b6ad2d55711d443597f1fae3161216203")), (b'jxlp', bytes.fromhex("80000001e05b021000a4020a6a0a6a0a6afeff0e000018000800010000000000808025897488bbb91e028032598b7b0185c28c1414a6e3a828c5c818a3182319ceff010022ae037097917a807569009c0062f66f3327b8d24107e877a2cd12c246808ac6940a83a26fcaa0831d626b74c4025e9047f39acb8800e63b325de3bf88a0130423e94ca1b26f9ff2f04acf0467a831e0120000000000004049223585b7f3560030806a81e917383d09b705a6156a8500"))]


def ser(items):
    """items: (type, content[, size]) -> container bytes (size: None = exact, 0 = to EOF, else literal)."""
    out = b""
    for it in items:
        ty, c = it[0], it[1]
        sz = it[2] if len(it) > 2 else None
        out += (len(c) + 8 if sz is None else sz).to_bytes(4, "big") + ty + c
    return out


def jb(boxes, order, drop=(), mod=None, extra=()):
    out = [(b"JXL ", boxes[0][1]), (b"ftyp", boxes[1][1])]
    d = {}
    for t, c in boxes[2:]:
        d.setdefault(t, []).append(c)
    for k in order:
        t, n = k if isinstance(k, tuple) else (k, 0)
        if t in drop:
            continue
        c = d[t][n]
        f, sz = (mod[t] if isinstance(mod[t], tuple) else (mod[t], None)) if mod and t in mod else (lambda c: c, None)
        out.append((t, f(c), sz))
    return ser(out + list(extra))


P, B = JPEG_PLAIN, JPEG_BROB
ORDER = [(b"jxlp", 0), b"jbrd", b"Exif", b"xml ", (b"jxlp", 1)]
case("jpeg_recon_plain", "JPEG reconstruction container: jxlp, jbrd, Exif, xml, jxlp (as cjxl writes it, boxes uncompressed)", jb(P, ORDER))
case("jpeg_recon_brob", "JPEG reconstruction container with brob-compressed Exif and xml boxes", jb(B, [(b"jxlp", 0), b"jbrd", b"brob", (b"brob", 1), (b"jxlp", 1)]))
case("jpeg_recon_meta_last", "JPEG reconstruction with Exif and xml boxes after the codestream (decoder must keep reading boxes)", jb(P, [(b"jxlp", 0), b"jbrd", (b"jxlp", 1), b"Exif", b"xml "]))
case("jpeg_recon_jbrd_last", "jbrd after the whole codestream: the jpeg frame decodes before the reconstruction data is seen", jb(P, [(b"jxlp", 0), (b"jxlp", 1), b"jbrd", b"Exif", b"xml "]))
case("jpeg_recon_jbrd_first", "jbrd before the first jxlp", jb(P, [b"jbrd", (b"jxlp", 0), b"Exif", b"xml ", (b"jxlp", 1)]))
case("jpeg_recon_no_exif", "jbrd announces an Exif marker but no Exif box exists: reconstruction waits for the box (decode.cc JbrdNeedMoreBoxes) and the input ends prematurely", jb(P, ORDER, drop=(b"Exif",)))
case("jpeg_recon_no_xml", "jbrd announces an XMP marker but no xml box exists: reconstruction waits for the box (decode.cc JbrdNeedMoreBoxes) and the input ends prematurely", jb(P, ORDER, drop=(b"xml ",)))
case("jpeg_recon_no_meta", "jbrd with neither Exif nor xml boxes", jb(P, ORDER, drop=(b"Exif", b"xml ")))
case("jpeg_recon_exif_zero", "Exif box of size 0 (to EOF) as last box with xml before it", jb(P, [(b"jxlp", 0), b"jbrd", b"xml ", (b"jxlp", 1), b"Exif"], mod={"Exif": lambda c: c, "Exif!": 0}))
case("jpeg_recon_xml_zero", "xml box of size 0 (to EOF) as last box", jb(P, [(b"jxlp", 0), b"jbrd", b"Exif", (b"jxlp", 1), b"xml "], mod={"xml ": lambda c: c, "xml !": 0}))
case("jpeg_recon_exif_short", "Exif box content cut to 10 bytes (smaller than the recorded marker size)", jb(P, ORDER, mod={"Exif": lambda c: c[:10]}))
case("jpeg_recon_xml_short", "xml box content cut to 10 bytes", jb(P, ORDER, mod={"xml ": lambda c: c[:10]}))
case("jpeg_recon_exif_long", "Exif box content with 40 extra bytes", jb(P, ORDER, mod={"Exif": lambda c: c + b"\0" * 40}))
case("jpeg_recon_two_exif", "second Exif box after the first", jb(P, ORDER, extra=[(b"Exif", P[4][1])]))
case("jpeg_recon_two_jbrd", "second jbrd box after the first (already satisfied reconstruction): fine for a decoder that stops at the JPEG, rejected once boxes are processed further (decode.cc: multiple JPEG reconstruction boxes not supported)", jb(P, ORDER, extra=[(b"jbrd", P[3][1])]))
case("jpeg_recon_two_jbrd_early", "second jbrd box before the codestream ends", jb(P, [(b"jxlp", 0), b"jbrd", b"jbrd", b"Exif", b"xml ", (b"jxlp", 1)]))
case("jpeg_recon_jbrd_trunc", "jbrd box cut to 30 bytes: brotli stream incomplete", jb(P, ORDER, mod={"jbrd": lambda c: c[:30]}))
case("jpeg_recon_jbrd_unbounded", "jbrd box with size 0 (to EOF) at the end", jb(P, [(b"jxlp", 0), (b"jxlp", 1), b"Exif", b"xml ", b"jbrd"], mod={"jbrd": lambda c: c, "jbrd!": 0}))
case("jpeg_recon_jbrd_garbage", "jbrd content replaced by bytes that are not a valid brotli/jbrd stream", jb(P, ORDER, mod={"jbrd": lambda c: bytes(range(88))}))
case("jpeg_recon_brob_jbrd", "jbrd wrapped in a brob box (brob jbrd is not recognised as jbrd by the container parser)", ser([(b"JXL ", P[0][1]), (b"ftyp", P[1][1]), (b"jxlp", P[2][1]), (b"brob", b"jbrd" + P[3][1]), (b"Exif", P[4][1]), (b"xml ", P[5][1]), (b"jxlp", P[6][1])]))

write()
