#!/usr/bin/env python3
"""Generator for corpus/cases/jpeg: builds small JPEGs with cjpeg/jpegtran/
ImageMagick, recompresses them with cjxl, optionally edits the jbrd box, and
dumps the result with `jxlt dump`.  Usage: gen/jpeg.py [name-substring ...]
Env: SCRATCH (work dir).  The committed artifacts are the .jxlt files."""
import os, subprocess, sys, struct, shutil

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
JXLT = os.path.join(ROOT, "target/release/jxlt")
OUT = os.path.join(ROOT, "corpus/cases/jpeg")
W = os.environ.get("SCRATCH", "/private/tmp/claude-501/s/783698999152/scratchpad/agents/jpeg/w")
os.makedirs(W, exist_ok=True)

def sh(*a, **k):
    return subprocess.run(a, check=k.get("check", True), capture_output=True, **{x: y for x, y in k.items() if x != "check"})

def ppm(name, w, h, kind="rose"):
    p = f"{W}/{name}.ppm"
    if kind == "rose":
        sh("magick", "rose:", "-resize", f"{w}x{h}!", p)
    elif kind == "plasma":
        sh("magick", "-seed", "7", "-size", f"{w}x{h}", "plasma:fractal", p)
    elif kind == "gray":
        sh("magick", "rose:", "-resize", f"{w}x{h}!", "-colorspace", "Gray", p.replace(".ppm", ".pgm"))
        return p.replace(".ppm", ".pgm")
    return p

def split_boxes(d):
    i, boxes = 0, []
    while i < len(d):
        sz, t = struct.unpack(">I4s", d[i:i+8]); hl = 8
        if sz == 1:
            sz = struct.unpack(">Q", d[i+8:i+16])[0]; hl = 16
        elif sz == 0:
            sz = len(d) - i
        boxes.append((t, d[i+hl:i+sz])); i += sz
    return boxes

def join_boxes(bs):
    return b"".join(struct.pack(">I4s", len(p) + 8, t) + p for t, p in bs)

def cjxl(jpg, out, *extra):
    r = sh("cjxl", jpg, out, "--container=1", "-e", "3", *extra, check=False)
    if r.returncode:
        raise RuntimeError(r.stderr.decode()[-300:])

def emit(name, jxl, purpose, collapse="PassGroup", wholefile=None):
    args = [JXLT, "dump"]
    if collapse and len(open(jxl, "rb").read()) > 6000:
        args.append("--collapse=" + collapse)
    args.append(jxl)
    txt = sh(*args).stdout.decode()
    if len(txt) > 200000:  # a huge decompressed jbrd payload: drop the (parse-only) %view of it
        i = txt.index("    %view brotli {"); j = txt.index("\n    }\n", i)
        txt = txt[:i] + txt[j + 7:]
    open(f"{OUT}/{name}.jxlt", "w").write(f"# expect: pending\n# purpose: {purpose}\n" + txt)
    r = sh(JXLT, "asm", f"{OUT}/{name}.jxlt", "-o", f"{W}/_chk.jxl", check=False)
    if r.returncode:
        print("ASM FAIL", name, r.stderr.decode()[:200])
    return len(txt)

CASES = []
def case(name, purpose):
    def deco(f):
        CASES.append((name, purpose, f)); return f
    return deco

def mk(name, purpose, jpg_fn, *cjxl_args, edit=None):
    def f():
        jpg = f"{W}/{name}.jpg"; jpg_fn(jpg)
        jxl = f"{W}/{name}.jxl"; cjxl(jpg, jxl, *cjxl_args)
        if edit:
            bs = split_boxes(open(jxl, "rb").read())
            bs = [(t, edit(p) if t == b"jbrd" else p) for t, p in bs]
            open(jxl, "wb").write(join_boxes(bs))
        return jxl
    CASES.append((name, purpose, f))

def cjpeg(src, *opts):
    return lambda out: open(out, "wb").write(sh("cjpeg", *opts, src).stdout)

def magick(args):
    return lambda out: sh("magick", *args, out)

def run_all(only):
    for name, purpose, f in CASES:
        if only and not any(o in name for o in only): continue
        try:
            jxl = f()
            n = emit(name, jxl, purpose)
            print(name, n)
        except Exception as e:
            print("FAIL", name, e)


# ---------------------------------------------------------------- jbrd codec
class BR:
    """LSB-first bit reader (JXL bit order)."""
    def __init__(s, b): s.b, s.p = b, 0
    def bits(s, n):
        v = 0
        for i in range(n):
            byte = s.b[s.p >> 3]
            v |= ((byte >> (s.p & 7)) & 1) << i; s.p += 1
        return v
    def align(s): s.p = (s.p + 7) & ~7

class BW:
    def __init__(s): s.bs = []
    def bits(s, n, v):
        assert 0 <= v < (1 << n) or n == 0, (n, v)
        for i in range(n): s.bs.append((v >> i) & 1)
    def bytes(s):
        b = s.bs + [0] * (-len(s.bs) % 8)
        return bytes(sum(b[i + j] << j for j in range(8)) for i in range(0, len(b), 8))

class V:
    """Visitor usable for reading (w is None) or writing.  sel= forces the U32 selector."""
    def __init__(s, r=None, w=None): s.r, s.w = r, w
    def bits(s, n, v=None):
        if s.r: return s.r.bits(n)
        s.w.bits(n, v); return v
    def bool(s, v=None): return bool(s.bits(1, int(bool(v))))
    def u32(s, encs, v=None, sel=None):
        if s.r:
            sl = s.r.bits(2); e = encs[sl]
        else:
            if sel is None:
                for sel, e in enumerate(encs):
                    if e[0] == 'v' and v == e[1]: break
                    if e[0] == 'b' and 0 <= v < (1 << e[1]): break
                    if e[0] == 'o' and 0 <= v - e[2] < (1 << e[1]): break
                else: raise ValueError(v)
            e = encs[sel]; s.w.bits(2, sel)
        if e[0] == 'v': return e[1]
        if e[0] == 'b': return s.bits(e[1], v)
        return s.bits(e[1], None if v is None else v - e[2]) + e[2]

def Val(x): return ('v', x)
def Bits(n): return ('b', n)
def Off(n, o): return ('o', n, o)

def visit(v, d):
    """Mirror of JPEGData::VisitFields.  d is a dict; filled when reading.  Raw fields are left as-is when writing."""
    rd = v.r is not None
    d['gray'] = v.bool(d.get('gray'))
    if rd:
        d['marker_order'] = []
        m = 0xc0
        while True:
            m = v.bits(6) + 0xc0
            d['marker_order'].append(m)
            if m == 0xd9: break
    else:
        for m in d['marker_order']: v.bits(6, m - 0xc0)
    mo = d['marker_order']
    napp = sum(1 for m in mo if (m & 0xf0) == 0xe0); ncom = mo.count(0xfe)
    nscan = mo.count(0xda); ninter = mo.count(0xff)
    if rd:
        d['app'] = [{} for _ in range(napp)]; d['com'] = [0] * ncom
        d['scans'] = [{} for _ in range(nscan)]
    for a in d['app']:
        a['type'] = v.u32([Val(0), Val(1), Off(1, 2), Off(2, 4)], a.get('type'))
        a['len1'] = v.bits(16, a.get('len1'))        # size - 1
    for i in range(ncom): d['com'][i] = v.bits(16, d['com'][i])
    d['nquant'] = v.u32([Val(1), Val(2), Val(3), Val(4)], d.get('nquant'))
    if rd: d['quant'] = [{} for _ in range(d['nquant'])]
    for i, q in enumerate(d['quant']):
        q['prec'] = v.bits(1, q.get('prec')); q['index'] = v.bits(2, q.get('index'))
        q['last'] = v.bool(q.get('last'))
    d['ctype'] = v.bits(2, d.get('ctype'))   # 0 gray 1 ycbcr 2 rgb 3 custom
    if d['ctype'] == 3:
        d['ncomp'] = v.u32([Val(1), Val(2), Val(3), Val(4)], d.get('ncomp'))
        d['ids'] = [v.bits(8, (d.get('ids') or [0] * 4)[i]) for i in range(d['ncomp'])]
        n = d['ncomp']
    else:
        n = 1 if d['ctype'] == 0 else 3
    if rd: d['qidx'] = [0] * n
    for i in range(n): d['qidx'][i] = v.bits(2, d['qidx'][i])
    d['nhuff'] = v.u32([Val(4), Off(3, 2), Off(4, 10), Off(6, 26)], d.get('nhuff'))
    if rd: d['huff'] = [{} for _ in range(d['nhuff'])]
    for h in d['huff']:
        h['ac'] = v.bool(h.get('ac')); h['id'] = v.bits(2, h.get('id')); h['last'] = v.bool(h.get('last'))
        if rd: h['counts'] = [0] * 17
        for i in range(17):
            h['counts'][i] = v.u32([Val(0), Val(1), Off(3, 2), Bits(8)], h['counts'][i])
        ns = sum(h['counts'])
        if ns == 0: h['values'] = []; continue
        if rd: h['values'] = [0] * ns
        for i in range(ns):
            h['values'][i] = v.u32([Bits(2), Off(2, 4), Off(4, 8), Off(8, 1)], h['values'][i])
    for s in d['scans']:
        s['nc'] = v.u32([Val(1), Val(2), Val(3), Val(4)], s.get('nc'))
        s['Ss'] = v.bits(6, s.get('Ss')); s['Se'] = v.bits(6, s.get('Se'))
        s['Al'] = v.bits(4, s.get('Al')); s['Ah'] = v.bits(4, s.get('Ah'))
        if rd: s['comps'] = [{} for _ in range(s['nc'])]
        for c in s['comps']:
            c['idx'] = v.bits(2, c.get('idx')); c['ac'] = v.bits(2, c.get('ac')); c['dc'] = v.bits(2, c.get('dc'))
        s['lnp'] = v.u32([Val(0), Val(1), Val(2), Off(3, 3)], s.get('lnp'))
    if 0xdd in mo: d['dri'] = v.bits(16, d.get('dri'))
    for s in d['scans']:
        s['nrp'] = v.u32([Val(0), Off(2, 1), Off(4, 4), Off(16, 20)], len(s.get('rp', [])))
        if rd: s['rp'] = [0] * s['nrp']
        last = -1
        for i in range(len(s['rp'])):
            x = v.u32([Val(0), Off(3, 1), Off(5, 9), Off(28, 41)], s['rp'][i] - last - 1) + last + 1
            s['rp'][i] = x; last = x
        s['nez'] = v.u32([Val(0), Off(2, 1), Off(4, 4), Off(16, 20)], len(s.get('ez', [])))
        if rd: s['ez'] = [[0, 0] for _ in range(s['nez'])]
        last = -1
        for e in s['ez']:
            e[1] = v.u32([Val(1), Off(2, 2), Off(4, 5), Off(8, 20)], e[1])
            e[0] = v.u32([Val(0), Off(3, 1), Off(5, 9), Off(28, 41)], e[0] - last - 1) + last + 1
            last = e[0]
    if rd: d['inter'] = [0] * ninter
    for i in range(ninter): d['inter'][i] = v.bits(16, d['inter'][i])
    d['tail'] = v.u32([Val(0), Off(8, 1), Off(16, 257), Off(22, 65793)], d.get('tail'))
    d['zp'] = v.bool(d.get('zp'))
    if d['zp']:
        d['nbit'] = v.bits(24, d.get('nbit'))
        if rd: d['pad'] = [0] * d['nbit']
        for i in range(d['nbit']): d['pad'][i] = v.bits(1, d['pad'][i])

def brotli_c(b, q=5):
    return subprocess.run(["brotli", "-c", "-q", str(q)], input=b, capture_output=True, check=True).stdout

def brotli_d(b):
    return subprocess.run(["brotli", "-d", "-c"], input=b, capture_output=True, check=True).stdout

def jbrd_parse(p):
    br = BR(p); d = {}
    visit(V(r=br), d); br.align()
    d['hdr_len'] = br.p // 8
    raw = brotli_d(p[d['hdr_len']:])
    # layout: unknown-type app markers, com markers, inter-marker data, tail
    o = 0; d['app_raw'] = []
    for a in d['app']:
        if a['type'] == 0:
            n = a['len1'] + 1; d['app_raw'].append(raw[o:o+n]); o += n
        else: d['app_raw'].append(None)
    d['com_raw'] = []
    for n in d['com']: d['com_raw'].append(raw[o:o+n+1]); o += n + 1
    d['inter_raw'] = []
    for n in d['inter']: d['inter_raw'].append(raw[o:o+n]); o += n
    d['tail_raw'] = raw[o:o+d['tail']]; o += d['tail']
    assert o == len(raw), (o, len(raw))
    return d

def jbrd_build(d, q=5, raw_override=None, post=b""):
    w = BW(); visit(V(w=w), d)
    raw = b"".join(x for x in d['app_raw'] if x) + b"".join(d['com_raw']) + b"".join(d['inter_raw']) + d['tail_raw']
    if raw_override is not None: raw = raw_override
    return w.bytes() + brotli_c(raw, q) + post

def jbrd_edit(fn, **kw):
    def edit(p):
        d = jbrd_parse(p)
        r = fn(d)
        return jbrd_build(d, **kw) if r is None else r
    return edit

# ---------------------------------------------------------------- JPEG helpers
def segs(j):
    """Split a JPEG into [(marker, bytes incl. marker & length)] ; the SOS entropy data is attached to the SOS segment."""
    out, i = [], 2
    assert j[:2] == b"\xff\xd8"
    while i < len(j):
        assert j[i] == 0xff, i
        m = j[i+1]
        if m == 0xd9: out.append((m, j[i:i+2])); i += 2; continue
        n = struct.unpack(">H", j[i+2:i+4])[0]
        e = i + 2 + n
        if m == 0xda:
            while True:
                k = j.index(b"\xff", e)
                if j[k+1] == 0 or 0xd0 <= j[k+1] <= 0xd7: e = k + 2
                else: e = k; break
        out.append((m, j[i:e])); i = e
    return out

def unsegs(ss, head=b"\xff\xd8", tail=b""):
    return head + b"".join(b for _, b in ss) + tail

def app(n, payload): return bytes([0xff, 0xe0 + n]) + struct.pack(">H", len(payload) + 2) + payload
def com(text): return b"\xff\xfe" + struct.pack(">H", len(text) + 2) + text

def with_markers(base, after_marker, new, replace=False):
    """Insert byte strings `new` after the first segment with marker `after_marker` (0xd8 = right after SOI)."""
    def f(out):
        j = open(base, "rb").read() if isinstance(base, str) else base
        if after_marker == 0xd8:
            j = j[:2] + b"".join(new) + j[2:]
        else:
            ss = segs(j); r = []
            done = False
            for m, b in ss:
                r.append((m, b))
                if m == after_marker and not done:
                    r.append((0, b"".join(new))); done = True
            j = unsegs(r)
        open(out, "wb").write(j)
    return f

def mod_jpeg(base, fn):
    def f(out):
        j = open(base, "rb").read()
        open(out, "wb").write(fn(j))
    return f

# ---------------------------------------------------------------- cases: source JPEG variety
_pc = {}
def P(w, h, kind="rose"):
    k = (w, h, kind)
    if k not in _pc: _pc[k] = ppm(f"src_{kind}_{w}x{h}", w, h, kind)
    return _pc[k]

def J(w, h, *opts, kind="rose"):
    """lazy cjpeg"""
    return lambda out: open(out, "wb").write(sh("cjpeg", *opts, P(w, h, kind)).stdout)

def scanfile(name, text):
    p = f"{W}/{name}.scans"; open(p, "w").write(text); return p

def qtfile(name, text):
    p = f"{W}/{name}.qt"; open(p, "w").write(text); return p

def sub(w, h, s, *extra, kind="rose"):
    return J(w, h, "-sample", s, *extra, kind=kind)

mk("base_444", "baseline sequential JPEG, 4:4:4, standard Huffman tables: the plain JPEG-reconstruction path", sub(40, 32, "1x1"))
mk("base_420", "baseline JPEG 4:2:0 with odd size (not a multiple of the 16x16 MCU)", sub(37, 29, "2x2"))
mk("base_422", "baseline JPEG 4:2:2 (horizontal chroma subsampling)", sub(40, 24, "2x1"))
mk("base_440", "baseline JPEG 4:4:0 (vertical chroma subsampling)", sub(24, 40, "1x2"))
mk("base_gray", "grayscale baseline JPEG (single component, is_gray in jbrd)", lambda out: open(out, "wb").write(sh("cjpeg", "-grayscale", P(32, 24)).stdout))
mk("base_gray_odd", "grayscale JPEG 13x7 (partial blocks)", lambda out: open(out, "wb").write(sh("cjpeg", "-grayscale", P(13, 7)).stdout))
mk("size_1x1", "1x1 JPEG 4:2:0", sub(1, 1, "2x2"))
mk("size_8x8", "8x8 JPEG, exactly one block 4:4:4", sub(8, 8, "1x1"))
mk("size_9x17_420", "9x17 JPEG 4:2:0: partial MCU in both directions", sub(9, 17, "2x2"))
mk("size_17x1_422", "17x1 JPEG 4:2:2", sub(17, 1, "2x1"))
mk("size_wide_gray", "grayscale 70x3 JPEG (many MCUs, one row)", lambda out: open(out, "wb").write(sh("cjpeg", "-grayscale", P(70, 3)).stdout))
mk("optimized_huff", "baseline JPEG with optimized (image-specific) Huffman tables", sub(40, 32, "2x2", "-optimize"))
mk("prog_default", "progressive JPEG with libjpeg's default 4:2:0 scan script (spectral selection and successive approximation)", sub(40, 32, "2x2", "-progressive", kind="plasma"))
mk("prog_444", "progressive JPEG 4:4:4, default script", sub(32, 32, "1x1", "-progressive", kind="plasma"))
mk("prog_gray", "progressive grayscale JPEG", lambda out: open(out, "wb").write(sh("cjpeg", "-grayscale", "-progressive", P(40, 24, "plasma")).stdout))
mk("prog_spectral_only", "progressive JPEG using spectral selection only (no successive approximation)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-scans", scanfile("spec", "0,1,2: 0-0, 0, 0;\n0: 1-5, 0, 0;\n1: 1-63, 0, 0;\n2: 1-63, 0, 0;\n0: 6-63, 0, 0;\n"), "-sample", "2x2", P(40, 32, "plasma")).stdout))
mk("prog_succ_approx", "progressive JPEG with DC and AC successive approximation refinement passes (Ah/Al)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-scans", scanfile("sa", "0,1,2: 0-0, 0, 1;\n0: 1-63, 0, 2;\n1: 1-63, 0, 1;\n2: 1-63, 0, 1;\n0: 1-63, 2, 1;\n0,1,2: 0-0, 1, 0;\n0: 1-63, 1, 0;\n1: 1-63, 1, 0;\n2: 1-63, 1, 0;\n"), "-sample", "1x1", P(32, 24, "plasma")).stdout))
mk("prog_dc_separate", "progressive JPEG whose DC scans are non-interleaved (one component per scan)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-scans", scanfile("dcs", "0: 0-0, 0, 0;\n1: 0-0, 0, 0;\n2: 0-0, 0, 0;\n0: 1-63, 0, 0;\n1: 1-63, 0, 0;\n2: 1-63, 0, 0;\n"), "-sample", "2x1", P(40, 32, "plasma")).stdout))
mk("seq_multiscan", "sequential (baseline-style) JPEG with one scan per component (non-interleaved scans)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-scans", scanfile("ms", "0: 0-63, 0, 0;\n1: 0-63, 0, 0;\n2: 0-63, 0, 0;\n"), "-sample", "2x2", "-baseline", P(40, 32)).stdout))
mk("seq_multiscan_gray", "grayscale progressive JPEG with several AC bands",
   lambda out: open(out, "wb").write(sh("cjpeg", "-grayscale", "-scans", scanfile("gs", "0: 0-0, 0, 1;\n0: 1-9, 0, 1;\n0: 10-63, 0, 1;\n0: 0-0, 1, 0;\n0: 1-63, 1, 0;\n"), P(24, 24, "plasma")).stdout))
mk("restart_rows", "baseline JPEG with a restart interval of one MCU row (-restart 3B)", sub(48, 32, "1x1", "-restart", "3B"))
mk("restart_blocks", "baseline JPEG 4:2:0 with restart interval of 2 MCUs (reset points inside the scan)", sub(48, 32, "2x2", "-restart", "2"))
mk("restart_prog", "progressive JPEG with restart interval (reset points per scan)", sub(48, 32, "2x2", "-progressive", "-restart", "1B", kind="plasma"))
mk("restart_gray", "grayscale JPEG with restart interval 1", lambda out: open(out, "wb").write(sh("cjpeg", "-grayscale", "-restart", "1", P(24, 16)).stdout))
mk("quant_q5", "very coarse quantization tables (quality 5)", sub(40, 32, "2x2", "-quality", "5"))
mk("quant_q100", "quality 100: all quantization values 1 (large coefficients, many escape symbols)", sub(32, 32, "1x1", "-quality", "100", kind="plasma"))
mk("quant_q100_420", "quality 100 with 4:2:0", sub(32, 32, "2x2", "-quality", "100", kind="plasma"))
_qt = "\n".join(" ".join(str(1 + ((i * 7 + r * 13) % 250)) for i in range(8)) for r in range(8))
mk("quant_custom8", "custom 8-bit quantization tables with distinct luma and chroma values",
   lambda out: open(out, "wb").write(sh("cjpeg", "-qtables", qtfile("q8", _qt + "\n" + _qt.replace("1", "3")), "-baseline", "-sample", "2x2", P(32, 32, "plasma")).stdout))
_q16 = "\n".join(" ".join(str(256 + ((i * 37 + r * 11) % 700)) for i in range(8)) for r in range(8))
mk("quant_16bit", "JPEG with 16-bit precision quantization tables (values > 255; jbrd precision bit)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-qtables", qtfile("q16", _q16 + "\n" + _q16), "-sample", "1x1", P(32, 24, "plasma")).stdout))
mk("quant_16bit_mixed", "JPEG whose luma table is 8-bit and chroma table is 16-bit",
   lambda out: open(out, "wb").write(sh("cjpeg", "-qtables", qtfile("q16m", _qt + "\n" + _q16), "-sample", "1x1", P(32, 24, "plasma")).stdout))
mk("quant_shared", "JPEG where luma and chroma share one quantization table (num_quant_tables=1 in jbrd)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-qtables", qtfile("qs", _qt), "-qslots", "0,0,0", "-baseline", "-sample", "2x2", P(32, 32)).stdout))
mk("quant_three", "JPEG with three distinct quantization tables, one per component",
   lambda out: open(out, "wb").write(sh("cjpeg", "-qtables", qtfile("q3", _qt + "\n" + _qt.replace("1", "2") + "\n" + _qt.replace("1", "4")), "-qslots", "0,1,2", "-baseline", "-sample", "1x1", P(32, 32)).stdout))

# ---------------------------------------------------------------- cases: metadata markers, odd layouts
def B(w, h, s="2x2", *opts, kind="rose"):
    """bytes of a baseline JPEG"""
    return sh("cjpeg", "-sample", s, *opts, P(w, h, kind)).stdout

EXIF = b"Exif\0\0" + bytes.fromhex("4d4d002a00000008") + b"\x00\x01" + bytes.fromhex("010f00020000000500000026") + b"\0\0\0\0" + b"Test\0"
XMP = b"http://ns.adobe.com/xap/1.0/\0" + b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/></x:xmpmeta>'
ICCP = "/System/Library/ColorSync/Profiles/sRGB Profile.icc"

def icc_markers(n):
    icc = open(ICCP, "rb").read() if os.path.exists(ICCP) else None
    if icc is None:
        sh("magick", "rose:", f"{W}/_p.icc") ; icc = open(f"{W}/_p.icc", "rb").read()
    k = -(-len(icc) // n)
    return [app(2, b"ICC_PROFILE\0" + bytes([i + 1, n]) + icc[i*k:(i+1)*k]) for i in range(n)]

def jfn(fn):
    return lambda out: open(out, "wb").write(fn())

def ins(base_fn, after, new):
    """JPEG bytes with `new` markers inserted after the first segment of marker `after`"""
    def f():
        j = base_fn()
        if after == 0xd8: return j[:2] + b"".join(new) + j[2:]
        r = []; done = False
        for m, b in segs(j):
            r.append((m, b))
            if m == after and not done: r.append((0, b"".join(new))); done = True
        return unsegs(r)
    return f

b420 = lambda: B(32, 24, "2x2")
mk("app_exif", "JPEG with an APP1 Exif marker: jbrd marker type kExif, content stored in the Exif box", jfn(ins(b420, 0xe0, [app(1, EXIF)])))
mk("app_exif_brob", "Exif APP1 marker with the Exif box compressed (brob) by cjxl --compress_boxes=1", jfn(ins(b420, 0xe0, [app(1, EXIF)])), "--compress_boxes=1")
mk("app_xmp", "JPEG with an XMP APP1 marker (jbrd type kXMP; XML box)", jfn(ins(b420, 0xe0, [app(1, XMP)])))
mk("app_exif_xmp", "JPEG with both Exif and XMP APP1 markers after JFIF", jfn(ins(b420, 0xe0, [app(1, EXIF), app(1, XMP)])))
mk("app_icc_1", "JPEG with a single-marker ICC profile in APP2 (ICC moves to the codestream; jbrd type kICC)", jfn(ins(b420, 0xe0, icc_markers(1))))
mk("app_icc_3", "JPEG with the ICC profile split across three APP2 markers (sequence numbers regenerated by the decoder)", jfn(ins(b420, 0xe0, icc_markers(3))))
mk("app_icc_gray", "grayscale JPEG with an ICC profile marker", jfn(lambda: ins(lambda: sh("cjpeg", "-grayscale", P(24, 24)).stdout, 0xe0, icc_markers(2))()))
mk("app_adobe", "JPEG with an APP14 Adobe marker (unknown-type marker stored verbatim in the brotli part)", jfn(ins(b420, 0xe0, [app(14, b"Adobe\0\x64\x80\0\0\0\0\x01")])))
mk("app_unknown_many", "JPEG with many unknown APPn markers (APP3, APP5, APP15) of different sizes, some right after SOI",
   jfn(ins(b420, 0xd8, [app(3, b"hello"), app(5, b"x" * 300), app(15, b"\0")])))
mk("app_all_kinds", "JPEG mixing Exif, XMP, split ICC, Adobe, unknown APP markers and two COM markers in one stream",
   jfn(ins(ins(b420, 0xe0, [app(1, EXIF), app(14, b"Adobe\0\x64\x80\0\0\0\0\x01")] + icc_markers(2) + [app(1, XMP), app(7, b"seven")]), 0xdb, [com(b"first"), com(b"second comment")])))
mk("com_one", "JPEG with a COM marker before the quantization tables", jfn(ins(b420, 0xe0, [com(b"a comment")])))
mk("com_many", "JPEG with COM markers between tables, before SOF and before SOS (jbrd com_data sizes)", jfn(ins(ins(ins(b420, 0xdb, [com(b"between DQT")]), 0xc4, [com(b"x" * 200)]), 0xc0, [com(b"\0\0\0")])))
mk("com_empty", "JPEG with an empty COM marker (length field 2)", jfn(ins(b420, 0xe0, [com(b"")])))
mk("tail_data", "JPEG with trailing bytes after EOI (jbrd tail_data)", jfn(lambda: b420() + b"trailing garbage after EOI\xff\xd9\x00"))
mk("tail_big", "JPEG with 300 bytes after EOI (tail length uses the BitsOffset(16,257) selector)", jfn(lambda: b420() + bytes(range(256)) + b"abcdefghijklmnopqrstuvwxyz0123456789ABCDEF"))
def _inter(): return ins(b420, 0xdb, [b"\xff\xff\xff"])()
mk("inter_marker_fill", "JPEG with 0xFF fill bytes between markers (inter-marker data)", jfn(_inter))
mk("inter_marker_junk", "JPEG with junk bytes between segments, before SOS",
   jfn(lambda: (lambda j: j)(b"".join(b if m != 0xda else b"\xff\x00junk\xff" + b for m, b in segs(b420())).join([b"\xff\xd8", b""]))), )

def clear_pad(j, nbits=1):
    """Zero the low bits of the byte preceding each RSTn/EOI/segment marker following entropy data (padding bits)."""
    out = bytearray(j)
    ss = segs(j); pos = 2
    for m, b in ss:
        end = pos + len(b)
        if m == 0xda:
            # find the last entropy byte before each FFDn marker and at the end
            i = pos
            hdr = struct.unpack(">H", j[pos+2:pos+4])[0] + 2
            i = pos + hdr
            while i < end:
                if j[i] == 0xff and j[i+1] != 0:
                    out[i-1] &= ~((1 << nbits) - 1) & 0xff; i += 2
                else: i += 1
            out[end-1] &= ~((1 << nbits) - 1) & 0xff
        pos = end
    # last scan ends before EOI
    return bytes(out)
mk("padding_zero", "JPEG whose last scan is padded with 0 bits instead of 1 bits (jbrd has_zero_padding_bit and padding_bits)", jfn(lambda: clear_pad(B(32, 24, "2x2"), 1)))
mk("padding_zero_rst", "JPEG with restart markers where the padding before each marker is 0 bits", jfn(lambda: clear_pad(B(40, 32, "1x1", "-restart", "2"), 1)))
mk("padding_zero_prog", "progressive JPEG with zero padding bits at the end of each scan", jfn(lambda: clear_pad(B(32, 24, "2x2", "-progressive", kind="plasma"), 1)))

# cjxl option variety on a JPEG
mk("opt_no_recon", "JPEG recompressed with --allow_jpeg_reconstruction=0: YCbCr VarDCT codestream without a jbrd box", jfn(b420), "--allow_jpeg_reconstruction=0")
mk("opt_cfl0", "JPEG recompressed with chroma-from-luma disabled (--jpeg_reconstruction_cfl=0)", jfn(b420), "--jpeg_reconstruction_cfl=0")
mk("opt_progressive", "JPEG recompression with progressive AC (-p): multiple passes in the VarDCT frame", jfn(lambda: B(48, 40, "2x2", kind="plasma")), "-p")
mk("opt_progressive_dc", "JPEG recompression with --progressive_dc=1 (an LF frame plus the main frame)", jfn(lambda: B(48, 40, "2x2", kind="plasma")), "--progressive_dc=1")
mk("opt_effort9", "JPEG recompression at effort 9", jfn(b420), "-e", "9")
mk("opt_effort1", "JPEG recompression at effort 1 (lightest context modelling)", jfn(b420), "-e", "1")
mk("opt_large_groups", "JPEG 4:2:0 above one 256x256 group (320x260): several DC and AC groups", jfn(lambda: B(320, 260, "2x2", "-quality", "20", kind="plasma")), "-e", "1")
mk("opt_gray_large", "grayscale JPEG 300x270 spanning several groups", jfn(lambda: sh("cjpeg", "-grayscale", "-quality", "30", P(300, 270, "plasma")).stdout), "-e", "1")
mk("opt_444_wide", "4:4:4 JPEG 520x12 spanning two group columns", jfn(lambda: B(520, 12, "1x1", "-quality", "40", kind="plasma")), "-e", "1")

# ---------------------------------------------------------------- cases: valid jbrd edits (reconstruction path variants)
import copy
def E(fn, **kw): return jbrd_edit(fn, **kw)
bprog = lambda: B(32, 24, "2x2", "-progressive", kind="plasma")
b444 = lambda: B(32, 24, "1x1", kind="plasma")

def _rp(d):
    d['scans'][0]['rp'] = [0, 3, 4, 9]
mk("jbrd_reset_points", "jbrd edit: reset points inside a sequential scan (writer flushes the Huffman coder mid-scan)", jfn(b420), edit=E(_rp))
def _rp_prog(d):
    for s in d['scans']: s['rp'] = [1, 2, 5]
mk("jbrd_reset_points_prog", "jbrd edit: reset points in every scan of a progressive JPEG (EOB-run flushes)", jfn(bprog), edit=E(_rp_prog))
def _rp_many(d):
    d['scans'][0]['rp'] = [i * 2 for i in range(30)] + [100]
mk("jbrd_reset_points_many", "jbrd edit: 31 reset points (num_reset_points selector 3, 16-bit count) incl. a large block index", jfn(b444), edit=E(_rp_many))
def _ez(d):
    d['scans'][0]['ez'] = [[0, 1], [3, 2], [4, 4]]
mk("jbrd_extra_zero_runs", "jbrd edit: extra zero runs (ZRL symbols) before blocks of a sequential scan", jfn(b444), edit=E(_ez))
def _ez_prog(d):
    for s in d['scans']:
        if s['Ss'] != 0 and s['Ah'] == 0: s['ez'] = [[0, 1], [2, 3]]
mk("jbrd_extra_zero_runs_prog", "jbrd edit: extra zero runs in progressive AC scans; the writer rejects the reconstruction (dec_jpeg_data_writer.cc: JPEG serialization error)", jfn(bprog), edit=E(_ez_prog))
def _ez_many(d):
    d['scans'][0]['ez'] = [[i * 2, 1 + i % 4] for i in range(25)]
mk("jbrd_extra_zero_runs_many", "jbrd edit: 25 extra-zero-run entries (num_extra_zero_runs selector 3)", jfn(b444), edit=E(_ez_many))
def _dri(d):
    i = d['marker_order'].index(0xda); d['marker_order'].insert(i, 0xdd); d['dri'] = 2
mk("jbrd_add_dri", "jbrd edit: a DRI marker with interval 2 that the original JPEG did not have (writer emits restart markers)", jfn(b420), edit=E(_dri))
def _dri_prog(d):
    i = d['marker_order'].index(0xda); d['marker_order'].insert(i, 0xdd); d['dri'] = 5
mk("jbrd_add_dri_prog", "jbrd edit: DRI marker added to a progressive JPEG", jfn(bprog), edit=E(_dri_prog))
def _dri_big(d):
    i = d['marker_order'].index(0xda); d['marker_order'].insert(i, 0xdd); d['dri'] = 1
mk("jbrd_dri_1_gray", "jbrd edit: restart interval 1 in a grayscale JPEG (restart marker after every block, wraps RST0-7)", jfn(lambda: sh("cjpeg", "-grayscale", P(48, 24)).stdout), edit=E(_dri_big))
def _rst_marker(d):
    i = d['marker_order'].index(0xda); d['marker_order'][i:i] = [0xd3, 0xd0]
mk("jbrd_rst_markers", "jbrd edit: bare RSTn markers (0xD0-0xD7) in marker_order (EncodeRestart)", jfn(b420), edit=E(_rst_marker))
def _com_add(d):
    i = d['marker_order'].index(0xdb); d['marker_order'].insert(i, 0xfe)
    d['com'] = [7]; d['com_raw'] = [b"\xfe\x00\x07hello"]
mk("jbrd_add_com", "jbrd edit: a COM marker added through marker_order and the brotli payload", jfn(b420), edit=E(_com_add))
def _app_add(d):
    d['marker_order'].insert(1, 0xe5); d['app'].insert(1, {'type': 0, 'len1': 7}); d['app_raw'].insert(1, b"\xe5\x00\x07hello")
mk("jbrd_add_app", "jbrd edit: an unknown APP5 marker added to the jbrd payload", jfn(b420), edit=E(_app_add))
def _ctype_custom(d):
    d['ctype'] = 3; d['ncomp'] = 3; d['ids'] = [7, 8, 9, 0]
mk("jbrd_custom_ids", "jbrd edit: custom component ids (component_type kCustom, num_components=3, ids 7,8,9)", jfn(b420), edit=E(_ctype_custom))
def _ctype_rgb(d): d['ctype'] = 2
mk("jbrd_rgb_ids", "jbrd edit: component ids 'R','G','B' (component_type kRGB)", jfn(b420), edit=E(_ctype_rgb))
def _ctype_custom1(d):
    d['ctype'] = 3; d['ncomp'] = 1; d['ids'] = [5, 0, 0, 0]; d['qidx'] = d['qidx'][:1]
    d['scans'][0]['nc'] = 1; d['scans'][0]['comps'] = d['scans'][0]['comps'][:1]
mk("jbrd_custom_single_id", "jbrd edit on a grayscale file: custom component type with one component id", jfn(lambda: sh("cjpeg", "-grayscale", P(24, 24)).stdout), edit=E(_ctype_custom1))
def _unused_q(d):
    d['nquant'] = 3; d['quant'].append({'prec': 0, 'index': 2, 'last': True})
mk("jbrd_unused_quant_copy", "jbrd edit: a third, unused quant table (decoder copies the previous table into it)", jfn(b420), edit=E(_unused_q))
def _scan_split(d):
    s = d['scans'][0]; ss = []
    for k, c in enumerate(s['comps']):
        t = copy.deepcopy(s); t['nc'] = 1; t['comps'] = [c]; ss.append(t)
    d['scans'] = ss; i = d['marker_order'].index(0xda); d['marker_order'][i:i+1] = [0xda] * 3
mk("jbrd_scan_split", "jbrd edit: a sequential scan split into three single-component scans (non-interleaved MCU order)", jfn(b420), edit=E(_scan_split))
def _scan_dup(d):
    d['scans'].append(copy.deepcopy(d['scans'][0])); i = d['marker_order'].index(0xda); d['marker_order'].insert(i, 0xda)
mk("jbrd_scan_dup", "jbrd edit: the whole sequential scan emitted twice", jfn(b444), edit=E(_scan_dup))
def _many_huff(d):
    base = copy.deepcopy(d['huff'])
    for h in base: h['last'] = False
    ext = []
    for k in range(8):
        for h in copy.deepcopy(base): ext.append(h)
    ext[-1]['last'] = True
    d['huff'] = d['huff'] + ext; d['nhuff'] = len(d['huff'])
    d['marker_order'].insert(d['marker_order'].index(0xda), 0xc4)
mk("jbrd_many_huff", "jbrd edit: 36 Huffman codes (num_huffman selector with 6-bit offset) and an extra DHT marker", jfn(b420), edit=E(_many_huff))
def _dht_split(d):
    d['marker_order'] = [m for m in d['marker_order'] if m != 0xc4]
    k = d['marker_order'].index(0xda)
    d['marker_order'][k:k] = [0xc4, 0xc4, 0xc4, 0xc4]
    for h in d['huff']: h['last'] = True
mk("jbrd_dht_one_per_marker", "jbrd edit: each Huffman table in its own DHT marker (is_last on every code)", jfn(b420), edit=E(_dht_split))
def _empty_dht(d):
    d['huff'].append({'ac': False, 'id': 0, 'last': True, 'counts': [0] * 17, 'values': []}); d['nhuff'] += 1
    d['marker_order'].insert(d['marker_order'].index(0xda), 0xc4)
mk("jbrd_empty_dht", "jbrd edit: an empty DHT marker (all code counts zero)", jfn(b420), edit=E(_empty_dht))
def _lnp(d):
    for i, s in enumerate(d['scans']): s['lnp'] = [0, 1, 2, 5][i % 4]
mk("jbrd_last_needed_pass", "jbrd edit: last_needed_pass set in each progressive scan (all U32 selectors)", jfn(bprog), edit=E(_lnp))
def _tail_pad(d):
    d['tail_raw'] = b"T" * 70000; d['tail'] = 70000
mk("jbrd_tail_70k", "jbrd edit: 70000 bytes of tail data (tail_data_len selector 3: 22-bit offset)", jfn(b420), edit=E(_tail_pad))
def _pad_bits(d):
    d['zp'] = True; d['pad'] = []; d['nbit'] = 0
mk("jbrd_zero_padding_empty", "jbrd edit: has_zero_padding_bit set with an empty padding list (data() is null, so the writer falls back to all-ones padding)", jfn(b420), edit=E(_pad_bits))

# ---------------------------------------------------------------- cases: invalid jbrd boxes
def raw(fn):
    """edit that works on the raw jbrd bytes"""
    return fn

def hdr_len(p): return jbrd_parse(p)['hdr_len']

def _bad_brotli(p):
    h = hdr_len(p); return p[:h] + bytes(b ^ 0xff for b in p[h:h+4]) + p[h+4:]
mk("jbrd_bad_brotli", "invalid jbrd: corrupted brotli stream (dec_jpeg_data.cc: Brotli decoding error)", jfn(b420), edit=raw(_bad_brotli))
def _trunc_brotli(p): return p[:-4]
mk("jbrd_trunc_brotli", "invalid jbrd: brotli stream cut short (dec_jpeg_data.cc: incomplete brotli data)", jfn(b420), edit=_trunc_brotli)
mk("jbrd_trunc_header", "invalid jbrd: box ends in the middle of the bit-coded header", jfn(b420), edit=lambda p: p[:20])
mk("jbrd_empty", "invalid jbrd: zero-length box", jfn(b420), edit=lambda p: b"")
mk("jbrd_one_byte", "invalid jbrd: a single byte", jfn(b420), edit=lambda p: p[:1])
mk("jbrd_no_brotli", "invalid jbrd: header only, no brotli stream at all", jfn(b420), edit=lambda p: p[:hdr_len(p)])
mk("jbrd_extra_after_brotli", "invalid jbrd: stray bytes after the brotli stream (dec_jpeg_data.cc: Unused data after brotli stream)", jfn(b420), edit=lambda p: p + b"\0\1\2")
mk("jbrd_garbage_box", "invalid jbrd: 64 bytes of 0xA5", jfn(b420), edit=lambda p: b"\xa5" * 64)
mk("jbrd_zeros_box", "invalid jbrd: 100 zero bytes (header parses with a long all-zero marker list)", jfn(b420), edit=lambda p: bytes(100))
def _raw_payload(extra=None, replace=None):
    def f(p):
        d = jbrd_parse(p)
        r = b"".join(x for x in d['app_raw'] if x) + b"".join(d['com_raw']) + b"".join(d['inter_raw']) + d['tail_raw']
        if replace is not None: r = replace
        if extra: r += extra
        return jbrd_build(d, raw_override=r)
    return f
mk("jbrd_excess_decompressed", "invalid jbrd: brotli payload longer than the header accounts for (dec_jpeg_data.cc: Excess data in compressed stream)", jfn(b420), edit=_raw_payload(extra=b"EXTRA"))
mk("jbrd_short_decompressed", "invalid jbrd: brotli payload shorter than required (dec_jpeg_data.cc: Not enough decompressed output)", jfn(b420), edit=_raw_payload(replace=b"\xe0\x00"))
mk("jbrd_empty_payload", "invalid jbrd: brotli stream decoding to nothing while the header wants an APP marker", jfn(b420), edit=_raw_payload(replace=b""))
mk("jbrd_bad_app_size", "invalid jbrd: unknown APP marker whose embedded length field disagrees with its size (dec_jpeg_data.cc: Incorrect marker size)", jfn(b420),
   edit=_raw_payload(replace=b"\xe0\x00\x20JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"))
def _com_bad(d):
    i = d['marker_order'].index(0xdb); d['marker_order'].insert(i, 0xfe); d['com'] = [7]; d['com_raw'] = [b"\xfe\x00\x30hello"]
mk("jbrd_bad_com_size", "invalid jbrd: COM marker whose length field disagrees with its size (dec_jpeg_data.cc: Incorrect marker size)", jfn(b420), edit=E(_com_bad))
def _no_scans(d): d['marker_order'] = [m for m in d['marker_order'] if m != 0xda]
mk("jbrd_no_scans", "invalid jbrd: marker order without any SOS (jpeg_data.cc: JPEG: no scans)", jfn(b420), edit=E(_no_scans))
def _many_markers(d): d['marker_order'] = [0xc1] * 16400 + [0xda, 0xd9]
mk("jbrd_too_many_markers", "invalid jbrd: more than 16384 markers (jpeg_data.cc: Too many markers)", jfn(b420), edit=E(_many_markers))
def _app_type(t):
    def f(d): d['app'][0]['type'] = t
    return f
mk("jbrd_app_type_4", "invalid jbrd: APP marker type 4 (jpeg_data.cc: Unknown app marker type)", jfn(b420), edit=E(_app_type(4)))
mk("jbrd_app_type_7", "invalid jbrd: APP marker type 7 (jpeg_data.cc: Unknown app marker type)", jfn(b420), edit=E(_app_type(7)))
mk("jbrd_app_tiny", "invalid jbrd: APP marker of size 2 (jpeg_data.cc: Invalid marker size)", jfn(b420), edit=E(lambda d: d['app'][0].update(len1=1)))
mk("jbrd_icc_type_short", "invalid jbrd: APP0 reinterpreted as an ICC marker, too short for the 17-byte ICC header (dec_jpeg_data.cc: ICC markers must be at least 17 bytes)", jfn(b420), edit=E(lambda d: d['app'][0].update(type=1, len1=10)))
mk("jbrd_exif_type_short", "invalid jbrd: APP marker of type Exif with a size below the 'Exif' tag (dec_jpeg_data.cc: Incorrect Exif marker size)", jfn(b420), edit=E(lambda d: d['app'][0].update(type=2, len1=5)))
mk("jbrd_xmp_type_short", "invalid jbrd: APP marker of type XMP with a size below the XMP tag (dec_jpeg_data.cc: Incorrect XMP marker size)", jfn(b420), edit=E(lambda d: d['app'][0].update(type=3, len1=5)))
mk("jbrd_exif_without_box", "jbrd declares an Exif APP marker but the container has no Exif box: reconstruction waits for the box and the input ends prematurely (decode.cc JbrdNeedMoreBoxes)", jfn(b420), edit=E(lambda d: (d["app"][0].update(type=2, len1=30), d["app_raw"].__setitem__(0, None))[0] and None))
mk("jbrd_xmp_without_box", "jbrd declares an XMP APP marker but the container has no xml box: reconstruction waits for the box and the input ends prematurely (decode.cc JbrdNeedMoreBoxes)", jfn(b420), edit=E(lambda d: (d["app"][0].update(type=3, len1=60), d["app_raw"].__setitem__(0, None))[0] and None))
mk("jbrd_icc_without_icc", "jbrd declares an ICC APP marker (40 bytes) but the codestream has no ICC profile (sRGB enum): the synthesized profile does not fit (jpeg_data.cc: ICC length is more than APP markers)", jfn(b420), edit=E(lambda d: (d["app"][0].update(type=1, len1=40), d["app_raw"].__setitem__(0, None))[0] and None))
mk("jbrd_exif_size_mismatch", "jbrd Exif marker size does not match the Exif box size (SetExif: size mismatch)", jfn(lambda: ins(b420, 0xe0, [app(1, EXIF)])()), edit=E(lambda d: d['app'][1].update(len1=d['app'][1]['len1'] + 5)))
def _icc_mismatch(d): d['app'][1]['len1'] += 3
mk("jbrd_icc_size_mismatch", "jbrd ICC marker size does not match the ICC profile length (jpeg_data.cc: ICC length is less than APP markers)", jfn(lambda: ins(b420, 0xe0, icc_markers(1))()), edit=E(_icc_mismatch))
def _icc_extra(d):
    d['app'].append({'type': 1, 'len1': 200}); d['marker_order'].insert(2, 0xe2)
mk("jbrd_icc_extra_marker", "jbrd lists one more ICC marker than the profile fills (jpeg_data.cc: ICC length is less than APP markers)", jfn(lambda: ins(b420, 0xe0, icc_markers(1))()), edit=E(_icc_extra))
def _icc_short(d): d['app'][1]['len1'] -= 40
mk("jbrd_icc_marker_short", "jbrd ICC marker smaller than the profile (jpeg_data.cc: ICC length is more than APP markers)", jfn(lambda: ins(b420, 0xe0, icc_markers(1))()), edit=E(_icc_short))
mk("jbrd_com_tiny", "invalid jbrd: COM marker of size 2 (jpeg_data.cc: Invalid marker size)", jfn(lambda: ins(b420, 0xe0, [com(b"abc")])()), edit=E(lambda d: d['com'].__setitem__(0, 1)))
def _four_quant(d):
    d.update(nquant=4); d['quant'].extend([{'prec': 0, 'index': 2, 'last': True}, {'prec': 0, 'index': 3, 'last': True}])
mk("jbrd_four_quant", "invalid jbrd: num_quant_tables = 4 (jpeg_data.cc: Invalid number of quant tables)", jfn(b420), edit=E(_four_quant))
mk("jbrd_custom_two_comps", "invalid jbrd: custom component type with 2 components (jpeg_data.cc: Invalid number of components)", jfn(b420), edit=E(lambda d: d.update(ctype=3, ncomp=2, ids=[1, 2, 0, 0], qidx=d['qidx'][:2])))
mk("jbrd_custom_four_comps", "invalid jbrd: custom component type with 4 components (jpeg_data.cc: Invalid number of components)", jfn(b420), edit=E(lambda d: d.update(ctype=3, ncomp=4, ids=[1, 2, 3, 4], qidx=d['qidx'] + [0])))
mk("jbrd_quant_idx_oob", "invalid jbrd: component refers to a quant table index beyond num_quant_tables (jpeg_data.cc: Invalid quant table for component)", jfn(b420), edit=E(lambda d: d['qidx'].__setitem__(2, 2)))
mk("jbrd_first_quant_unused", "invalid jbrd: all components use quant table 1 so table 0 is unused (jpeg_data.cc: First quant table unused)", jfn(b420), edit=E(lambda d: d.update(qidx=[1, 1, 1])))
mk("jbrd_nontrivial_unused_quant", "jbrd quant table 1 unused although luma and chroma tables differ; jpeg_data.cc: Non-trivial unused quant table compares still-zero tables at parse time, so it is accepted (the decoder later overwrites the copy)", jfn(b420), edit=E(lambda d: d.update(qidx=[0, 0, 0])))
def _huff(i, **kw):
    def f(d): d['huff'][i].update(kw)
    return f
mk("jbrd_huff_too_large", "invalid jbrd: a Huffman code with more than 257 symbols (jpeg_data.cc: Huffman code too large)", jfn(b420), edit=E(lambda d: d['huff'][0].update(counts=[0] + [255] * 16, values=[0] * 4080)))
def _no_eoi(d): d['huff'][0]['values'][-1] = 5
mk("jbrd_huff_no_eoi", "invalid jbrd: Huffman value list not terminated by the EOI pseudo-symbol 256 (jpeg_data.cc: Missing EOI symbol)", jfn(b420), edit=E(_no_eoi))
def _dup_sym(d): d['huff'][0]['values'][0] = d['huff'][0]['values'][1]
mk("jbrd_huff_dup_symbol", "invalid jbrd: duplicate Huffman symbol (jpeg_data.cc: Duplicate Huffman symbols)", jfn(b420), edit=E(_dup_sym))
def _dc_range(d):
    h = d['huff'][0]; assert not h['ac']; h['values'][0] = 40
mk("jbrd_huff_dc_range", "invalid jbrd: DC Huffman table containing symbols above 11 (jpeg_data.cc: Huffman symbols out of DC range)", jfn(b420), edit=E(_dc_range))
def _scan_nc4(d): d['scans'][0]['nc'] = 4; d['scans'][0]['comps'] = d['scans'][0]['comps'] + [{'idx': 0, 'ac': 0, 'dc': 0}]
mk("jbrd_scan_four_components", "invalid jbrd: SOS with 4 components (jpeg_data.cc: Invalid number of components in SOS marker)", jfn(b420), edit=E(_scan_nc4))
mk("jbrd_scan_comp_oob", "invalid jbrd: SOS refers to component index 3 of a three-component image (jpeg_data.cc: Invalid component idx in SOS marker)", jfn(b420), edit=E(lambda d: d['scans'][0]['comps'][2].update(idx=3)))
mk("jbrd_scan_comp_oob_gray", "invalid jbrd: grayscale JPEG whose SOS refers to component 1", jfn(lambda: sh("cjpeg", "-grayscale", P(24, 24)).stdout), edit=E(lambda d: d['scans'][0]['comps'][0].update(idx=1)))
mk("jbrd_reset_point_huge", "invalid jbrd: reset-point block index >= 3<<26 (jpeg_data.cc: Invalid block ID)", jfn(b420), edit=E(lambda d: d['scans'][0].update(rp=[(3 << 26) + 5])))
mk("jbrd_extra_zero_block_huge", "invalid jbrd: extra-zero-run block index above 3<<26 (jpeg_data.cc: Invalid block ID)", jfn(b420), edit=E(lambda d: d['scans'][0].update(ez=[[(3 << 26) + 1, 1]])))
mk("jbrd_extra_zero_runs_5", "invalid jbrd: 5 extra zero runs at one block (jpeg_data.cc: Invalid number of extra zero runs)", jfn(b420), edit=E(lambda d: d['scans'][0].update(ez=[[0, 5]])))
def _dc_undefined(d):
    # drop the first DHT marker so the DC table of the scan is used before being defined
    i = d['marker_order'].index(0xc4); d['marker_order'].pop(i)
    d['marker_order'].insert(d['marker_order'].index(0xda), 0xc4)
    d['marker_order'].insert(1, 0xda)
    d['scans'].insert(0, copy.deepcopy(d['scans'][0]))
mk("jbrd_dc_table_undefined", "invalid jbrd: a scan placed before any DHT marker (jpeg_data.cc: DC Huffman table used before defined)", jfn(b420), edit=E(_dc_undefined))
def _ac_undefined(d):
    d['huff'] = [h for h in d['huff'] if not h['ac']]
    d['huff'][-1]['last'] = True
    d['nhuff'] = len(d['huff']); d['marker_order'] = [m for m in d['marker_order'] if m != 0xc4]
    d['marker_order'].insert(d['marker_order'].index(0xda), 0xc4)
    for h in d['huff']: h['last'] = False
    d['huff'][-1]['last'] = True
mk("jbrd_ac_table_undefined", "invalid jbrd: only DC Huffman tables are defined before a sequential scan (jpeg_data.cc: AC Huffman table used before defined)", jfn(b420), edit=E(_ac_undefined))
mk("jbrd_pad_way_too_many", "invalid jbrd: has_zero_padding_bit with more padding bits than the scans consume (dec_jpeg_data_writer.cc: Invalid number of padding bits)", jfn(b420), edit=E(lambda d: d.update(zp=True, nbit=40, pad=[0] * 40)))
padprog = lambda: clear_pad(B(32, 24, "2x2", "-progressive", kind="plasma"), 1)
def _pad_few(d): d['pad'] = d['pad'][:-1]; d['nbit'] = len(d['pad'])
mk("jbrd_pad_too_few", "invalid jbrd: one padding bit fewer than the scans need (dec_jpeg_data_writer.cc: JumpToByteBoundary runs out of pad bits, reconstruction fails)", jfn(padprog), edit=E(_pad_few))
def _pad_mixed(d): d['pad'] = [(i * 5 + 1) % 3 % 2 for i in range(len(d['pad']))]
mk("jbrd_pad_mixed", "jbrd with explicit mixed 0/1 padding bits across the scans of a progressive JPEG (valid: pad pattern is arbitrary)", jfn(padprog), edit=E(_pad_mixed))
def _pad_many(d): d['pad'] = d['pad'] + [1, 0]; d['nbit'] = len(d['pad'])
mk("jbrd_pad_one_extra", "invalid jbrd: two padding bits more than the scans consume (dec_jpeg_data_writer.cc: Invalid number of padding bits)", jfn(padprog), edit=E(_pad_many))
def _pad_ones(d): d['pad'] = [1] * len(d['pad'])
mk("jbrd_pad_all_ones", "jbrd with has_zero_padding_bit set but all padding bits explicitly 1 (equivalent to the default)", jfn(padprog), edit=E(_pad_ones))
mk("jbrd_pad_huge_count", "invalid jbrd: has_zero_padding_bit with a 24-bit count far beyond the box size (jpeg_data.cc: CheckHasEnoughBits)", jfn(b420), edit=E(lambda d: d.update(zp=True, nbit=0xffffff, pad=[])) if False else (lambda p: bitpatch_pad(p)))
def bitpatch_pad(p):
    d = jbrd_parse(p); d.update(zp=True, nbit=0, pad=[])
    w = BW(); visit(V(w=w), d)
    bits = w.bs[:-24]            # drop the (zero) 24-bit nbit field, then re-add a huge count
    w2 = BW(); w2.bs = bits; w2.bits(24, 0xffffff)
    return w2.bytes() + brotli_c(b"".join(x for x in d['app_raw'] if x))
mk("jbrd_tail_not_in_payload", "invalid jbrd: tail_data_len larger than the brotli payload (dec_jpeg_data.cc: Not enough decompressed output)", jfn(b420), edit=E(lambda d: d.update(tail=500)))

# ---------------------------------------------------------------- cases: jbrd vs. codestream / container mismatches
DATA = os.path.join(ROOT, "tests/data")

def codestream_of(path):
    """concatenated codestream of a .jxl (bare or container)"""
    d = open(path, "rb").read()
    if d[:2] == b"\xff\x0a": return d
    cs = b""
    for t, p in split_boxes(d):
        if t == b"jxlc": cs += p
        elif t == b"jxlp": cs += p[4:]
    return cs

def box(t, p, big=False):
    if big: return struct.pack(">I4sQ", 1, t, len(p) + 16) + p
    return struct.pack(">I4s", len(p) + 8, t) + p

SIG = box(b"JXL ", b"\r\n\x87\n"); FTYP = box(b"ftyp", b"jxl \0\0\0\0jxl ")

def mkbox(name, purpose, build):
    """build(jbrd_payload, codestream, paired_jxl_bytes) -> file bytes, from the b420 recompression"""
    def f():
        jpg = f"{W}/{name}.jpg"; open(jpg, "wb").write(b420())
        jxl = f"{W}/{name}.jxl"; cjxl(jpg, jxl)
        bs = split_boxes(open(jxl, "rb").read())
        jb = [p for t, p in bs if t == b"jbrd"][0]
        data = build(jb, codestream_of(jxl))
        open(jxl, "wb").write(data)
        return jxl
    CASES.append((name, purpose, f))

def with_cs(path_or_bytes):
    def b(jb, cs):
        c = codestream_of(path_or_bytes) if isinstance(path_or_bytes, str) else path_or_bytes()
        return SIG + FTYP + box(b"jbrd", jb) + box(b"jxlc", c)
    return b

mkbox("mismatch_modular_cs", "jbrd with a Modular (lossless) codestream (dec_frame.cc: Cannot output JPEG from Modular)", with_cs(f"{DATA}/d0_grad.jxl"))
mkbox("mismatch_xyb_cs", "jbrd with an XYB-encoded VarDCT codestream (dec_frame.cc: Cannot decode to JPEG an XYB image)", with_cs(f"{DATA}/vardct_grad.jxl"))
mkbox("mismatch_gray_xyb_cs", "jbrd (3 components) with a grayscale XYB VarDCT codestream", with_cs(f"{DATA}/vardct_gray.jxl"))
mkbox("mismatch_other_jpeg_422", "jbrd of a 4:2:0 JPEG attached to the codestream of an unrelated 4:2:2 JPEG recompression (sampling and size disagree with the jbrd's idea of the image)", with_cs(lambda: codestream_of(f"{W}/base_422.jxl")))
mkbox("mismatch_gray_cs_color_jbrd", "jbrd for a three-component JPEG attached to a grayscale JPEG codestream (component count mismatch)",
      with_cs(lambda: codestream_of(f"{W}/base_gray.jxl")))
def _gray_jbrd_color_cs(name):
    pass
mkbox("mismatch_color_cs_gray_jbrd", "jbrd of a grayscale JPEG attached to a three-channel YCbCr codestream",
      lambda jb, cs: SIG + FTYP + box(b"jbrd", [p for t, p in split_boxes(open(f"{W}/base_gray.jxl", "rb").read()) if t == b"jbrd"][0]) + box(b"jxlc", cs))
mkbox("mismatch_prog_jbrd_seq_cs", "jbrd of a progressive JPEG (many scans) attached to the codestream of a baseline recompression",
      lambda jb, cs: SIG + FTYP + box(b"jbrd", [p for t, p in split_boxes(open(f"{W}/prog_default.jxl", "rb").read()) if t == b"jbrd"][0]) + box(b"jxlc", cs))
mkbox("mismatch_cs_without_recon_flag", "jbrd with a JPEG-quantized codestream made with --allow_jpeg_reconstruction=0 (same data, so reconstruction still works)", with_cs(lambda: codestream_of(f"{W}/opt_no_recon.jxl")))
mkbox("box_jbrd_twice", "two jbrd boxes in one container (decode.cc: multiple JPEG reconstruction boxes not supported)", lambda jb, cs: SIG + FTYP + box(b"jbrd", jb) + box(b"jbrd", jb) + box(b"jxlc", cs))
mkbox("box_jbrd_after_cs", "jbrd box placed after the codestream box (reconstruction data arrives late)", lambda jb, cs: SIG + FTYP + box(b"jxlc", cs) + box(b"jbrd", jb))
mkbox("box_jbrd_jxlc", "jbrd followed by a single jxlc codestream box instead of jxlp partial boxes", lambda jb, cs: SIG + FTYP + box(b"jbrd", jb) + box(b"jxlc", cs))
mkbox("box_jbrd_large_size", "jbrd box with a 64-bit extended box size", lambda jb, cs: SIG + FTYP + box(b"jbrd", jb, big=True) + box(b"jxlc", cs))
mkbox("box_jbrd_brob", "jbrd box stored brotli-compressed inside a brob box", lambda jb, cs: SIG + FTYP + box(b"brob", b"jbrd" + brotli_c(jb)) + box(b"jxlc", cs))
mkbox("box_jbrd_split_jxlp", "jbrd between jxlp partial codestream boxes, codestream split into three parts",
      lambda jb, cs: SIG + FTYP + box(b"jxlp", struct.pack(">I", 0) + cs[:50]) + box(b"jbrd", jb) + box(b"jxlp", struct.pack(">I", 1) + cs[50:400]) + box(b"jxlp", struct.pack(">I", 0x80000002) + cs[400:]))
mkbox("box_jbrd_before_ftyp", "jbrd box before the ftyp box", lambda jb, cs: SIG + box(b"jbrd", jb) + FTYP + box(b"jxlc", cs))
mkbox("box_jbrd_nested_exif", "jbrd with additional Exif box and an empty xml box in the container (no matching marker in jbrd)", lambda jb, cs: SIG + FTYP + box(b"jbrd", jb) + box(b"Exif", b"\0\0\0\0MM\0*\0\0\0\x08") + box(b"xml ", b"<x/>") + box(b"jxlc", cs))
mkbox("box_jbrd_empty_cs_truncated", "jbrd with a codestream truncated in the middle of the AC data (truncated input)", lambda jb, cs: SIG + FTYP + box(b"jbrd", jb) + box(b"jxlc", cs[:len(cs) // 2]))
mkbox("box_jbrd_cs_trunc_early", "jbrd with a codestream cut after the frame header", lambda jb, cs: SIG + FTYP + box(b"jbrd", jb) + box(b"jxlc", cs[:120]))

# ---------------------------------------------------------------- cases: edited codestreams (JXLT text edits of a recompressed JPEG)
import re
def txtcase(name, purpose, base, edits, regex=()):
    def f():
        t = open(f"{OUT}/{base}.jxlt").read()
        t = t.split("\n", 2)[2]          # drop expect/purpose
        for old, new in edits:
            assert t.count(old) >= 1, (name, old)
            t = t.replace(old, new, 1)
        if name in UNFREEZE:
            t, n = re.subn(r"(\$e2 %code \{ ctxs=990 hybrid=\(4,2,0\) map=\[0\*990\] prefix) alphabet\[0\]=24 lengths\[0\]=\[[^\]]*\]", r"\1", t); assert n == 1
        if name in UNFREEZE1:
            t = t.replace("%code frozen {", "%code {"); t = re.sub(r" hist\[\d+\]=\[[^\]]*\]", "", t)
        for pat, new in regex:
            t, n = re.subn(pat, new, t, count=1, flags=re.S); assert n == 1, (name, pat)
        tmp = f"{W}/{name}.jxlt"
        open(tmp, "w").write(t)
        r = subprocess.run([JXLT, "fmt", tmp, "-o", tmp + ".fmt"], capture_output=True, text=True)
        if r.returncode: raise RuntimeError(r.stderr[-300:])
        t = open(tmp + ".fmt").read()
        open(f"{OUT}/{name}.jxlt", "w").write(f"# expect: pending\n# purpose: {purpose}\n" + t)
        return None
    CASES.append((name, purpose, f))

_orig_run_all = run_all
def run_all(only):
    for name, purpose, f in CASES:
        if only and not any(o in name for o in only): continue
        try:
            jxl = f()
            if jxl is None: print(name, "text"); continue
            print(name, emit(name, jxl, purpose))
        except Exception as e:
            print("FAIL", name, e)

TB = "size_8x8"
UNFREEZE1 = set()
UNFREEZE = {"cs_coeff_range", "cs_nzeros_big", "cs_nzeros_left"}
txtcase("cs_cfl_base_x", "jbrd with a codestream whose chroma-from-luma base_correlation_x is non-zero (dec_group.cc: The CfL map is not JPEG-compatible)", TB, [("base_correlation_x: F16 0.0", "base_correlation_x: F16 0.25")])
txtcase("cs_cfl_base_b", "jbrd with base_correlation_b non-zero (CfL map not JPEG-compatible)", TB, [("base_correlation_b: F16 0.0", "base_correlation_b: F16 0.5")])
txtcase("cs_cfl_dc_x", "jbrd with x_factor_lf != 128 (DC chroma-from-luma, CfL map not JPEG-compatible)", TB, [("x_factor_lf: u8 128", "x_factor_lf: u8 130")])
txtcase("cs_cfl_dc_b", "jbrd with b_factor_lf != 128 (CfL map not JPEG-compatible)", TB, [("b_factor_lf: u8 128", "b_factor_lf: u8 100")])
txtcase("cs_cfl_colour_factor", "jbrd with a non-default CfL colour_factor (CfL map not JPEG-compatible)", TB, [("colour_factor: U32[84 | 256 | u8+2 | u16+258] 84", "colour_factor: U32[84 | 256 | u8+2 | u16+258] 256")])
txtcase("cs_quant_den", "jbrd with a raw quant table whose qtable_den is not 1/(8*255) (dec_group.cc: Quantization table is not a JPEG quantization table)", TB, [("qtable_den: F16 0.0004901885986328125", "qtable_den: F16 0.0009765625")])
txtcase("cs_quant_library", "jbrd with quant table 0 coded as the library default instead of RAW (dec_frame.cc/dec_group.cc: not a JPEG quantization table)", TB, [], regex=[(r"mode: u3 7 <RAW>.*?\n          \}\n(?=          @[0-9.]+ QuantEncoding <table=1>)", "mode: u3 0 <Library>\n          }\n")])
txtcase("cs_acs_identity", "jbrd with a codestream whose only block uses the IDENTITY transform (dec_group.cc: Can only decode to JPEG if only DCT-8 is used)", TB, [("<Channel 2 1x2>\n            0 0", "<Channel 2 1x2>\n            2 0")])
txtcase("cs_acs_dct2x2", "jbrd whose block uses raw AC strategy 2 (DCT2X2; DCT16x16 would not fit the 8x8 image): dec_group.cc: Can only decode to JPEG if only DCT-8 is used", TB, [("<Channel 2 1x2>\n            0 0", "<Channel 2 1x2>\n            4 0")])
txtcase("cs_coeff_range", "jbrd with an AC coefficient far beyond the JPEG range (dec_group.cc: JPEG DCT coefficients out of range)", TB, [("443:15", "443:60000")])
txtcase("cs_nzeros_big", "codestream whose per-block non-zero count exceeds the block (dec_group.cc: Invalid AC: nzeros too large)", TB, [("<nz c1 b0,0> 40:31", "<nz c1 b0,0> 40:99")])
txtcase("cs_nzeros_left", "codestream whose per-block non-zero count is larger than the coded coefficients (dec_group.cc: nzeros at end of block should be 0)", TB, [("<nz c0 b0,0> 41:7", "<nz c0 b0,0> 41:40")])

# Raw quant tables in size_8x8 are modular channels (gradient predictor); the context of each sample depends on the
# gradient of its neighbours (tree property 9 > 49: ctx 2, else ctx 3), so edited samples must be re-encoded.
def _qparse(block):
    chans = []
    for m in re.finditer(r"<Channel (\d+) 8x8>\n(.*?)(?=\n\s*<Channel|\n\s*\}|\Z)", block, re.S):
        toks = []
        for t in m.group(2).split():
            c, v = t.split(":"); n = 1
            if "*" in v: v, n = v.split("*"); n = int(n)
            toks += [(int(c), int(v))] * n
        chans.append(toks)
    return chans
def _qneigh(px, x, y):
    L = px[y][x-1] if x > 0 else (px[y-1][x] if y > 0 else 0)
    T = px[y-1][x] if y > 0 else L
    TL = px[y-1][x-1] if x > 0 and y > 0 else L
    return L, T, TL
def _qpred(L, T, TL): return max(min(L, T), min(max(L, T), L + T - TL))
def _qdecode(toks):
    px = [[0] * 8 for _ in range(8)]
    for i, (c, v) in enumerate(toks):
        y, x = divmod(i, 8); px[y][x] = _qpred(*_qneigh(px, x, y)) + (-((v + 1) // 2) if v & 1 else v // 2)
    return px
def _qencode(px):
    out = []; tmp = [[0] * 8 for _ in range(8)]
    for y in range(8):
        for x in range(8):
            L, T, TL = _qneigh(tmp, x, y); r = px[y][x] - _qpred(L, T, TL)
            out.append((2 if L + T - TL > 49 else 3, -2 * r - 1 if r < 0 else 2 * r)); tmp[y][x] = px[y][x]
    return out
def _qfmt(toks):
    s = []; i = 0
    while i < len(toks):
        j = i
        while j < len(toks) and toks[j] == toks[i]: j += 1
        s.append(f"{toks[i][0]}:{toks[i][1]}" + (f"*{j-i}" if j - i > 1 else "")); i = j
    return " ".join(s)
def _qcase(name, purpose, edits):
    """size_8x8 with samples (channel, y, x, value) of its raw quant table replaced (unfrozen entropy code)"""
    def f():
        t = open(f"{OUT}/size_8x8.jxlt").read().split("\n", 2)[2]
        i = t.index("mode: u3 7 <RAW>"); j = t.index("%symbols $e1 {", i); k = t.index("\n            }", j)
        ch = [_qdecode(x) for x in _qparse(t[j:k])]
        for c, y, x, v in edits: ch[c][y][x] = v
        ind = " " * 14
        body = "%symbols $e1 {\n" + "".join(f"{ind}<Channel {c} 8x8>\n{ind}{_qfmt(_qencode(p))}\n" for c, p in enumerate(ch))
        t = t[:j] + body.rstrip("\n") + t[k:]
        t = t.replace("%code frozen {", "%code {"); t = re.sub(r" hist(?:\.\w+|\[\d+\])*(?:\[\d+\])?=(?:\[[^\]]*\]|\S+)", "", t)
        tmp = f"{W}/{name}.jxlt"; open(tmp, "w").write(t)
        r = subprocess.run([JXLT, "fmt", tmp, "-o", tmp + ".fmt"], capture_output=True, text=True)
        if r.returncode: raise RuntimeError(r.stderr[-300:])
        open(f"{OUT}/{name}.jxlt", "w").write(f"# expect: pending\n# purpose: {purpose}\n" + open(tmp + ".fmt").read())
    CASES.append((name, purpose, f))
_qcase("cs_quant_zero_den", "jbrd with a raw quant table whose channel 0 starts with 0 (dec_modular.cc: Invalid raw quantization table, entry <= 0)", [(0, 0, 0, 0)])
_qcase("cs_quant_zero_num", "jbrd with a raw quant table whose channel 1 starts with 0 (dec_modular.cc: Invalid raw quantization table, entry <= 0)", [(1, 0, 0, 0)])
_qcase("cs_quant_huge", "jbrd with a raw quant table entry 70000 >= 65536 (JPEG reconstruction only, dec_group.cc: Invalid JPEG quantization table)", [(1, 0, 0, 70000)])

def _dims_case():
    """size_8x8 as a 65600x8 frame with an all-zero TOC: the dimension check runs right after the TOC is read"""
    t = open(f"{OUT}/size_8x8.jxlt").read().split("\n", 2)[2]
    L = t.split("\n")
    i = next(k for k, l in enumerate(L) if "$f0s0 All" in l)
    j = next(k for k in range(i + 1, len(L)) if L[k] == "    }")
    t = "\n".join(L[:i] + L[j + 1:])
    t, c = re.subn(r"small: true\n    ysize_div8_minus_1: 0\n    ratio: 1 <1:1 xsize=8>", "small: false\n    ysize: 8\n    ratio: 0\n    xsize: 65600", t, count=1); assert c == 1
    t, c = re.subn(r"      entry: =bytes\(\$f0s0\)\n", "      entry: 0\n" * (1 + 33 + 1 + 257), t, count=1); assert c == 1
    tmp = f"{W}/cs_dims_too_large.jxlt"; open(tmp, "w").write(t)
    r = subprocess.run([JXLT, "fmt", tmp, "-o", tmp + ".fmt"], capture_output=True, text=True)
    if r.returncode: raise RuntimeError(r.stderr[-300:])
    open(f"{OUT}/cs_dims_too_large.jxlt", "w").write("# expect: pending\n# purpose: jbrd with a 65600x8 frame and a matching all-zero TOC (JPEG reconstruction only, dec_frame.cc: Frame dimensions too large for JPEG reconstruction)\n" + open(tmp + ".fmt").read())
CASES.append(("cs_dims_too_large", "", _dims_case))

# ---------------------------------------------------------------- cases: synthetic content for rare Huffman paths
import math, random
def synth(name, w, h, fn):
    p = f"{W}/{name}_{w}x{h}.ppm"
    if not os.path.exists(p):
        with open(p, "wb") as f:
            f.write(b"P6\n%d %d\n255\n" % (w, h))
            for y in range(h):
                for x in range(w):
                    f.write(bytes(max(0, min(255, int(v))) for v in fn(x, y)))
    return p

def zrl_img(x, y):
    # lowest horizontal frequency plus highest vertical frequency in every 8x8 block: coefficients far apart in zigzag order
    v = 128 + 50 * math.cos((2 * (x % 8) + 1) * math.pi / 16) + 45 * math.cos((2 * (y % 8) + 1) * 7 * math.pi / 16)
    return (v, v, v)
def noise_img(x, y):
    r = random.Random(x * 7919 + y * 104729)
    return (r.randrange(256), r.randrange(256), r.randrange(256))
def sparse_img(x, y):
    r = random.Random((x // 8) * 31 + (y // 8) * 17)
    k = r.randrange(1, 8)
    v = 128 + 70 * math.cos((2 * (x % 8) + 1) * k * math.pi / 16) * math.cos((2 * (y % 8) + 1) * (8 - k) * math.pi / 16)
    return (v, 255 - v, 128 + (v - 128) / 3)

mk("synth_zrl_seq", "baseline JPEG whose blocks have DC plus two far-apart AC coefficients: ZRL (0xF0) symbols in sequential Huffman coding",
   lambda out: open(out, "wb").write(sh("cjpeg", "-quality", "100", "-sample", "1x1", synth("zrl", 32, 32, zrl_img)).stdout))
mk("synth_zrl_prog", "progressive JPEG with far-apart AC coefficients: ZRL in progressive first and refinement scans",
   lambda out: open(out, "wb").write(sh("cjpeg", "-quality", "100", "-progressive", "-sample", "1x1", synth("zrl", 32, 32, zrl_img)).stdout))
mk("synth_sparse_prog", "progressive JPEG of strongly textured sparse blocks: many EOB runs, correction bits",
   lambda out: open(out, "wb").write(sh("cjpeg", "-quality", "95", "-progressive", "-sample", "2x2", synth("sparse", 64, 48, sparse_img)).stdout))
mk("synth_noise_prog", "progressive JPEG of white noise (dense coefficients: long refinement bit buffers in successive approximation)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-quality", "90", "-progressive", "-sample", "1x1", synth("noise", 64, 48, noise_img)).stdout), "-e", "1")
mk("synth_noise_seq_q100", "baseline JPEG of white noise at quality 100: large coefficients, large symbols, many 0xFF bytes needing stuffing",
   lambda out: open(out, "wb").write(sh("cjpeg", "-quality", "100", "-sample", "1x1", synth("noise", 48, 32, noise_img)).stdout), "-e", "1")
mk("synth_noise_gray_prog", "progressive grayscale JPEG of white noise",
   lambda out: open(out, "wb").write(sh("cjpeg", "-grayscale", "-quality", "90", "-progressive", synth("noise", 48, 32, noise_img)).stdout), "-e", "1")
mk("synth_flat", "uniformly gray JPEG: all AC coefficients zero (EOB-only blocks, minimal DC differences)",
   lambda out: open(out, "wb").write(sh("cjpeg", "-sample", "2x2", synth("flat", 40, 40, lambda x, y: (100, 100, 100))).stdout))
mk("synth_flat_prog", "uniformly gray progressive JPEG: long EOB runs",
   lambda out: open(out, "wb").write(sh("cjpeg", "-progressive", "-sample", "2x2", synth("flat", 40, 40, lambda x, y: (100, 100, 100))).stdout))
mk("synth_extreme", "black/white checker at block scale: maximal DC differences and large-magnitude coefficients",
   lambda out: open(out, "wb").write(sh("cjpeg", "-quality", "100", "-sample", "1x1", synth("check", 64, 32, lambda x, y: (255, 255, 255) if ((x // 8) + (y // 8)) % 2 else (0, 0, 0))).stdout))
mk("synth_extreme_prog", "black/white checker at block scale as progressive JPEG",
   lambda out: open(out, "wb").write(sh("cjpeg", "-quality", "100", "-progressive", "-sample", "1x1", synth("check", 64, 32, lambda x, y: (255, 255, 255) if ((x // 8) + (y // 8)) % 2 else (0, 0, 0))).stdout))

def unbounded_jbrd(jb, cs):
    # jbrd as last box with size field 0 ("extends to end of file")
    return SIG + FTYP + box(b"jxlc", cs) + struct.pack(">I4s", 0, b"jbrd") + jb
mkbox("box_jbrd_unbounded", "jbrd as the last box with size 0 (box extends to the end of the file)", unbounded_jbrd)

# ---------------------------------------------------------------- cases: jbrd accepted by the parser but unwritable
def _extra_dqt(d): d['marker_order'].insert(d['marker_order'].index(0xc0), 0xdb)
mk("jbrd_extra_dqt_marker", "jbrd whose marker order has one more DQT than quant tables (dec_jpeg_data_writer.cc: EncodeDQT corrupt input; reconstruction fails)", jfn(b420), edit=E(_extra_dqt))
def _extra_dht(d): d['marker_order'].insert(d['marker_order'].index(0xda), 0xc4)
mk("jbrd_extra_dht_marker", "jbrd whose marker order has one more DHT than Huffman codes (dec_jpeg_data_writer.cc: EncodeDHT runs out of codes; reconstruction fails)", jfn(b420), edit=E(_extra_dht))
def _bad_code(d): d['huff'][0].update(counts=[0, 3] + [0] * 15, values=[0, 1, 256])
mk("jbrd_huff_oversubscribed", "jbrd Huffman code with three 1-bit symbols (oversubscribed): passes parsing, BuildHuffmanCodeTable rejects it at write time", jfn(b420), edit=E(_bad_code))
def _empty_all(d):
    for h in d['huff']: h.update(counts=[0] * 17, values=[])
mk("jbrd_huff_all_empty", "jbrd whose Huffman codes are all empty: table is 'defined' for the parser but uninitialized for the scan writer (DC table uninitialized)", jfn(b420), edit=E(_empty_all))
def _empty_ac(d):
    for h in d['huff']:
        if h['ac']: h.update(counts=[0] * 17, values=[])
mk("jbrd_huff_ac_empty", "jbrd whose AC Huffman codes are empty: AC table uninitialized in the scan writer", jfn(b420), edit=E(_empty_ac))
def _marker_c1(d): d['marker_order'].insert(1, 0xc8)
mk("jbrd_unknown_marker", "jbrd marker order containing the JPG marker 0xC8, which the serializer does not know (SerializeSection default: ERROR)", jfn(b420), edit=E(_marker_c1))
def _dri_pad(d):
    i = d['marker_order'].index(0xda); d['marker_order'].insert(i, 0xdd); d['dri'] = 1
    d.update(zp=True, nbit=1, pad=[0])
mk("jbrd_restart_pad_exhausted", "jbrd with DRI interval 1 and a single explicit padding bit: the writer runs out of pad bits at the first restart (JumpToByteBoundary fails)", jfn(b420), edit=E(_dri_pad))
def _dri_pad_ok(d):
    i = d['marker_order'].index(0xda); d['marker_order'].insert(i, 0xdd); d['dri'] = 4
    d.update(zp=True, nbit=0, pad=[])
mk("jbrd_restart_pad_default", "jbrd with DRI interval 4 plus has_zero_padding_bit and an empty bit list (null pad pointer: default all-ones padding at restarts)", jfn(b420), edit=E(_dri_pad_ok))
mk("jbrd_restart_pad_surplus", "invalid jbrd: DRI interval 1 with 400 explicit padding bits, more than the writer consumes (Invalid number of padding bits)", jfn(b420), edit=E(lambda d: (_dri_pad(d), d.update(nbit=400, pad=[(i * 7) % 5 == 0 for i in range(400)]))[0] and None))

# ---------------------------------------------------------------- cases: brotli stream shape, output larger than the harness buffer
def _no_app(d):
    d['marker_order'] = [m for m in d['marker_order'] if (m & 0xf0) != 0xe0]; d['app'] = []; d['app_raw'] = []
def _empty_payload_stream(stream):
    """jbrd without APP markers (empty payload: no byte is requested from the brotli decoder), followed by `stream`"""
    def edit(p):
        d = jbrd_parse(p); _no_app(d)
        w = BW(); visit(V(w=w), d)
        return w.bytes() + stream
    return edit
mk("jbrd_empty_payload_no_stream", "invalid jbrd: no APP markers, so the payload is empty and nothing is read from the brotli part, which is missing altogether (dec_jpeg_data.cc: Incomplete brotli-stream)", jfn(b420), edit=_empty_payload_stream(b""))
mk("jbrd_empty_payload_bad_stream", "invalid jbrd: empty payload followed by a brotli stream with non-zero padding bits after its last empty meta-block (dec_jpeg_data.cc: Corrupted brotli-stream)", jfn(b420), edit=_empty_payload_stream(b"\x0e"))
mk("jbrd_empty_payload_ok", "jbrd edit: APP0 marker dropped, so the payload is empty and the brotli part is a bare empty stream (valid; the reconstructed JPEG has no JFIF header)", jfn(b420), edit=_empty_payload_stream(b"\x06"))
def _tail_huge(d): d['tail_raw'] = b"T" * 1500000; d['tail'] = 1500000
mk("jbrd_tail_1500k", "jbrd edit: 1500000 bytes of tail data, so the reconstructed JPEG outgrows a 1 MiB output buffer (dec_jpeg_data_writer.cc: Failed to write output, resumed with a bigger buffer); the view of the payload is dropped", jfn(b420), edit=E(_tail_huge))

if __name__ == "__main__":
    run_all(sys.argv[1:])
