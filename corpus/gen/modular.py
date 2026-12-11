#!/usr/bin/env python3
"""Generator for corpus/cases/modular/*.jxlt (families of modular-mode streams).

Key trick: every MA-tree leaf is mapped to ONE entropy cluster, so the symbol
stream does not depend on the context the tree walk selects.  The residual
bit stream is then valid whatever predictors/properties the tree uses, and the
only bookkeeping needed is the number of residuals per modular stream, which
this script derives by simulating the channel list (MetaApply) of libjxl.

Usage: modular.py [name-filter ...]   (writes corpus/cases/modular/<name>.jxlt;
                                       run `run.py bless` afterwards for `# expect:`)
"""
import copy
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "corpus" / "cases" / "modular"

# ------------------------------------------------------------------ trees


class L:  # leaf
    def __init__(s, pred=5, off=0, mlog=0, mbits=0):
        s.pred, s.off, s.mlog, s.mbits = pred, off, mlog, mbits


class S:  # split: property > val goes left
    def __init__(s, prop, val, left, right):
        s.prop, s.val, s.left, s.right = prop, val, left, right


def zz(v):
    return 2 * v if v >= 0 else -2 * v - 1


def tree_leaves(t):
    return 1 if isinstance(t, L) else tree_leaves(t.left) + tree_leaves(t.right)


def tree_symbols(t, raw=None):
    """BFS-ordered symbol list (as text) for tree t.  `raw` is a ready symbol
    string used verbatim (for malformed trees)."""
    out = []
    q = [t]
    while q:
        n = q.pop(0)
        if isinstance(n, L):
            out.append("1:0 2:%d 3:%d 4:%d 5:%d" % (n.pred, zz(n.off), n.mlog, n.mbits))
        else:
            out.append("1:%d 0:%d" % (n.prop + 1, zz(n.val)))
            q += [n.left, n.right]
    return out


_lab = [0]


def lab():
    _lab[0] += 1
    return "$c%d" % _lab[0]


def tree_text(t, raw=None, code="prefix", hybrid="(4,0,0)"):
    l = lab()
    syms = raw if raw is not None else "\n".join("      " + s for s in tree_symbols(t))
    return (
        "MaTree {\n"
        "  %s %%code { ctxs=6 hybrid=%s map=[0*6] %s }\n"
        "  %%symbols %s {\n%s\n  }\n}\n" % (l, hybrid, code, l, syms)
    )


# ------------------------------------------------------------ transforms

BEGIN = "U32[u3 | u6+8 | u10+72 | u13+1096]"


def rct(b=0, t=6):
    return ("rct", b, t)


def pal(b=0, n=3, nb=8, nd=0, dp=0):
    return ("pal", b, n, nb, nd, dp)


def sq(*params):
    """params: (horizontal, in_place, begin_c, num_c); none = default squeeze."""
    return ("sq", list(params))


def transform_text(t):
    if t[0] == "rct":
        return (
            "Transform { id: Val0123 0 begin_c: %s %d rct_type: U32[6 | u2 | u4+2 | u6+10] %d }\n"
            % (BEGIN, t[1], t[2])
        )
    if t[0] == "pal":
        return (
            "Transform { id: Val0123 1 begin_c: %s %d num_c: U32[1 | 3 | 4 | u13+1] %d\n"
            "  nb_colors: U32[u8 | u10+256 | u12+1280 | u16+5376] %d\n"
            "  nb_deltas: U32[0 | u8+1 | u10+257 | u16+1281] %d d_pred: u4 %d }\n" % (BEGIN, t[1], t[2], t[3], t[4], t[5])
        )
    if t[0] == "sq":
        s = "Transform { id: Val0123 2 num_sq: U32[0 | u4+1 | u6+9 | u8+41] %d\n" % len(t[1])
        for h, ip, b, n in t[1]:
            s += "  SqueezeParams { horizontal: u1 %d in_place: u1 %d begin_c: %s %d num_c: U32[1 | 2 | 3 | u4+4] %d }\n" % (
                h, ip, BEGIN, b, n)
        return s + "}\n"
    if t[0] == "raw":  # ("raw", text)
        return t[1]
    raise ValueError(t)


# --------------------------------------------------- channel simulation


class Fail(Exception):
    pass


def check_equal(chs, nbm, c1, c2):
    if c1 > len(chs) or c2 >= len(chs) or c2 < c1:
        raise Fail("range")
    if c1 < nbm and c2 >= nbm:
        raise Fail("meta mix")
    for c in range(c1 + 1, c2 + 1):
        if chs[c][:4] != chs[c1][:4]:
            raise Fail("shape")


def default_squeeze(chs, nbm):
    nb = len(chs) - nbm
    w, h = chs[nbm][0], chs[nbm][1]
    ps = []
    wide = w > h
    if nb > 2 and chs[nbm + 1][0] == w and chs[nbm + 1][1] == h:
        ps.append((1, 0, nbm + 1, 2))
        ps.append((0, 0, nbm + 1, 2))
    if not wide and h > 8:
        ps.append((0, 1, nbm, nb))
        h = (h + 1) // 2
    while w > 8 or h > 8:
        if w > 8:
            ps.append((1, 1, nbm, nb))
            w = (w + 1) // 2
        if h > 8:
            ps.append((0, 1, nbm, nb))
            h = (h + 1) // 2
    return ps


def meta_apply(chs, nbm, t):
    if t[0] == "rct":
        check_equal(chs, nbm, t[1], t[1] + 2)
    elif t[0] == "pal":
        b, n, nbc, nbd = t[1], t[2], t[3], t[4]
        check_equal(chs, nbm, b, b + n - 1)
        if b >= nbm:
            nbm += 1
        else:
            nbm += 2 - n
        del chs[b + 1 : b + n]
        chs.insert(0, [nbc + nbd, n, -1, -1])
    elif t[0] == "sq":
        ps = t[1] or default_squeeze(chs, nbm)
        for h, ip, b, n in ps:
            e = b + n - 1
            if b < 0 or b >= len(chs) or e < 0 or e >= len(chs) or e < b:
                raise Fail("sq range")
            if b < nbm:
                if e >= nbm:
                    raise Fail("mix")
                if not ip:
                    raise Fail("meta needs in place")
                nbm += n
            off = e + 1 if ip else len(chs)
            for c in range(b, e + 1):
                ch = chs[c]
                if ch[2] > 30 or ch[3] > 30:
                    raise Fail("shift")
                w, hh = ch[0], ch[1]
                if w == 0 or hh == 0:
                    raise Fail("empty")
                if h:
                    ch[0] = (w + 1) // 2
                    if ch[2] >= 0:
                        ch[2] += 1
                    w = w - (w + 1) // 2
                else:
                    ch[1] = (hh + 1) // 2
                    if ch[3] >= 0:
                        ch[3] += 1
                    hh = hh - (hh + 1) // 2
                chs.insert(off + (c - b), [w, hh, ch[2], ch[3]])
    elif t[0] == "raw":
        raise Fail("raw")
    else:
        raise ValueError(t)
    return nbm


def dc_channel(ch):
    return min(ch[2], ch[3]) >= 3


def rect_clip(x0, y0, xs, ys, w, h):
    x0 = min(x0, w)
    y0 = min(y0, h)
    return x0, y0, min(xs, w - x0), min(ys, h - y0)


# ------------------------------------------------------------- headers


class Hdr:
    """GroupHeader: use_global_tree, WP parameters, transforms."""

    def __init__(s, ugt=True, wp=None, transforms=(), tree=None, raw_tree=None, wp_raw=None):
        s.ugt, s.wp, s.transforms = ugt, wp, list(transforms)
        s.tree = tree  # own tree when ugt is false
        s.raw_tree = raw_tree

    def text(s):
        t = "GroupHeader {\n  use_global_tree: u1 %d\n" % s.ugt
        if s.wp is None:
            t += "  WPHeader { all_default: u1 true }\n"
        else:
            d = dict(p1C=16, p2C=10, p3Ca=7, p3Cb=7, p3Cc=7, p3Cd=0, p3Ce=0, w0=13, w1=12, w2=12, w3=12)
            d.update(s.wp)
            t += "  WPHeader { all_default: u1 false\n"
            for k in "p1C p2C p3Ca p3Cb p3Cc p3Cd p3Ce".split():
                t += "    %s: u5 %d\n" % (k, d[k])
            for k in "w0 w1 w2 w3".split():
                t += "    %s: u4 %d\n" % (k, d[k])
            t += "  }\n"
        t += "  num_transforms: U32[0 | 1 | u4+2 | u8+18] %d\n" % len(s.transforms)
        for tr in s.transforms:
            t += "  " + transform_text(tr)
        return t + "}\n"


def bitdepth_text(bits, flt, expbits):
    if flt:
        return "BitDepth { floating_point_sample: true bits_per_sample_float: %d exponent_bits_per_sample_minus_1: %d }" % (
            bits, expbits - 1)
    return "BitDepth { floating_point_sample: false bits_per_sample_int: %d }" % bits


class Extra:
    def __init__(s, typ=0, bits=8, flt=False, expbits=5, dim_shift=0):
        s.typ, s.bits, s.flt, s.expbits, s.dim_shift = typ, bits, flt, expbits, dim_shift


def metadata_text(ncolor, bits, flt, expbits, extras, meta16, extra_fields=""):
    t = "ImageMetadata {\n  all_default: false\n  extra_fields: false\n  %s\n" % bitdepth_text(bits, flt, expbits)
    t += "  modular_16_bit_buffer_sufficient: %s\n  num_extra_channels: %d\n" % ("true" if meta16 else "false", len(extras))
    for e in extras:
        t += "  ExtraChannelInfo { all_default: false type: Enum %d %s dim_shift: U32[0 | 3 | 4 | u3+1] %d name_length: NameLen 0" % (
            e.typ, bitdepth_text(e.bits, e.flt, e.expbits), e.dim_shift)
        if e.typ == 0:
            t += " alpha_associated: u1 0"
        elif e.typ == 2:
            t += " spot_color: F16 0 spot_color: F16 0 spot_color: F16 0 spot_color: F16 1"
        t += " }\n"
    t += "  xyb_encoded: false\n"
    if ncolor == 1:
        t += ("  ColorEncoding { all_default: false want_icc: false color_space: Enum 1 white_point: Enum 1\n"
              "    CustomTransferFunction { have_gamma: false transfer_function: Enum 13 } rendering_intent: Enum 1 }\n")
    else:
        t += "  ColorEncoding { all_default: true }\n"
    t += "  extensions: 0\n}\n"
    return t


# ------------------------------------------------------------- frames

rng = random.Random(12345)


def residuals(n, spread=3, zero_bias=0.4):
    out = []
    for _ in range(n):
        if rng.random() < zero_bias:
            out.append(0)
        else:
            out.append(zz(rng.randint(-spread, spread)))
    return out


def lz_resid(n, runlen=(7, 40), lits=(1, 3), spread=3):
    """literal residuals interleaved with lz(len,1) copies; returns symbol list (ints and 'lz(l,1)')"""
    out, left = [], n
    while left > 0:
        for _ in range(min(left, rng.randint(*lits))):
            out.append(zz(rng.randint(-spread, spread)))
            left -= 1
        if left >= 7:
            r = min(left, rng.randint(*runlen))
            if r >= 7:
                out.append("lz(%d,1)" % r)
                left -= r
    return out


def lz_count(vals):
    return sum(int(v[3:-3]) if isinstance(v, str) else 1 for v in vals)


def sym_text(vals, label, ind="    "):
    lines = []
    for i in range(0, len(vals), 24):
        lines.append(ind + " ".join(str(v) for v in vals[i : i + 24]))
    return "%%symbols %s ctx=0 {\n%s\n}\n" % (label, "\n".join(lines))


def code_text(label, nleaves, hybrid="(4,1,0)", extra=""):
    m = " map=[0*%d]" % nleaves if nleaves > 1 else ""
    if "lz77" in extra and "map=" in extra:
        m = ""
    elif "lz77" in extra:
        m = " map=[0*%d]" % (nleaves + 1)
    return "%s %%code { ctxs=%d hybrid=%s%s%s }\n" % (label, nleaves, hybrid, m, extra)


class Frame:
    def __init__(
        s,
        W,
        H,
        ncolor=3,
        bits=8,
        flt=False,
        expbits=8,
        extras=(),
        gss=1,
        tree=L(5),
        ghdr=None,
        gtrees=None,
        group_hdrs=None,
        meta16=True,
        spread=3,
        zero_bias=0.4,
        hybrid="(4,1,0)",
        code_extra="",
        resid=None,
        tree_raw=None,
        tree_code="prefix",
        tree_hybrid="(4,0,0)",
        no_global_tree=False,
        sim=True,
        passes=1,
        ds=(),
        tree_override=None,
        frame_extra="",
        sizeheader=None,
        meta_extra="",
        ec_up=1,
        ycbcr=None,
    ):
        s.__dict__.update(locals())
        del s.__dict__["s"]
        s.extras = list(extras)
        s.ghdr = ghdr or Hdr()
        s.group_hdrs = group_hdrs or {}

    # -- geometry
    @property
    def gd(s):
        return 128 << s.gss

    def groups(s):
        gd = s.gd
        gx, gy = -(-s.W // gd), -(-s.H // gd)
        dx, dy = -(-s.W // (gd * 8)), -(-s.H // (gd * 8))
        return gx, gy, dx, dy

    def bracket(s, pas):
        mx, mn = 2, 3
        i = 0
        while True:
            for d, lp in s.ds:
                if i == lp:
                    mn = {8: 3, 4: 2, 2: 1, 1: 0}[d]
            if i == s.passes - 1:
                mn = 0
            if i == pas:
                return mn, mx
            mx = mn - 1
            i += 1

    def passes_text(s):
        if s.passes == 1:
            return "Passes { num_passes: 1 }"
        t = "Passes { num_passes: %d num_downsample: %d" % (s.passes, len(s.ds))
        t += " shift: u2 0" * (s.passes - 1)
        t += "".join(" downsample: Pow2 %d" % d for d, _ in s.ds)
        t += "".join(" last_pass: U32[0 | 1 | 2 | u3] %d" % lp for _, lp in s.ds)
        return t + " }"

    def initial_channels(s):
        chs = []
        for c in range(s.ncolor):
            hs = vs = 0
            if s.ycbcr:
                kh, kv = [0, 1, 1, 0], [0, 1, 0, 1]
                hs = max(kh[m] for m in s.ycbcr) - kh[s.ycbcr[c]]
                vs = max(kv[m] for m in s.ycbcr) - kv[s.ycbcr[c]]
            chs.append([-(-s.W // (1 << hs)), -(-s.H // (1 << vs)), hs, vs])
        for e in s.extras:
            sh = e.dim_shift
            chs.append([-(-s.W // (1 << sh)), -(-s.H // (1 << sh)), sh, sh])
        return chs

    def text(s):
        gd = s.gd
        gx, gy, dx, dy = s.groups()
        ng, ndc = gx * gy, dx * dy
        chs = s.initial_channels()
        nbm = 0
        used = {}
        # --- global stream
        gtrans = s.ghdr.transforms
        if s.sim:
            try:
                for t in gtrans:
                    nbm = meta_apply(chs, nbm, t)
            except Fail:
                pass  # invalid stream on purpose; the decoder stops at MetaApply
        full = [list(c) for c in chs]
        # which channels does the global stream decode?
        gl = []
        for i, c in enumerate(full):
            if i >= nbm and (c[0] > gd or c[1] > gd):
                break
            gl.append(i)
        beginc = len(gl)
        nleaves = tree_leaves(s.tree) if isinstance(s.tree, (L, S)) else 1
        dl = lab()
        sections = []  # (label, kind, text)
        out_syms = []

        def stream_body(hdr, idxs, sizes, is_global, groupid):
            """text of one modular stream: header + (own tree) + symbols."""
            t = hdr.text() if (True) else ""
            n = sum(w * h for (w, h) in sizes)
            nonempty = [sz for sz in sizes if sz[0] and sz[1]]
            if not nonempty:
                return t
            if not hdr.ugt:
                tr = hdr.tree or L(5)
                t += tree_text(tr, raw=hdr.raw_tree, code=s.tree_code, hybrid=s.tree_hybrid)
                ol = lab()
                t += code_text(ol, tree_leaves(tr) if isinstance(tr, (L, S)) else 1, s.hybrid, s.code_extra)
                lbl = ol
            else:
                if s.no_global_tree:
                    return t  # invalid stream: the decoder fails right after the header
                lbl = dl
            vals = s.resid(n) if s.resid else residuals(n, s.spread, s.zero_bias)
            t += sym_text(vals, lbl)
            return t

        gsizes = [(full[i][0], full[i][1]) for i in gl]
        gtxt = "LfGlobal {\n  LfChannelDequantization { all_default: u1 true }\n  GlobalModular {\n"
        if s.no_global_tree:
            gtxt += "    has_global_tree: u1 false\n"
        else:
            gtxt += "    has_global_tree: u1 true\n"
            gtxt += s.tree_override or tree_text(s.tree, raw=s.tree_raw, code=s.tree_code, hybrid=s.tree_hybrid)
            gtxt += code_text(dl, nleaves, s.hybrid, s.code_extra)
        gtxt += stream_body(s.ghdr, gl, gsizes, True, 0) if full else ""
        gtxt += "  }\n}\n"
        sections.append(("LfGlobal", gtxt))
        # --- group streams
        if not (ng == 1 and s.passes == 1):  # TOC has 1 entry only in that case
            def group_stream(rect, lo, hi, gid):
                idxs, sizes = [], []
                for c in range(beginc, len(full)):
                    ch = full[c]
                    sh = min(ch[2], ch[3])
                    if sh > hi or sh < lo:
                        continue
                    x0, y0, xs, ys = rect_clip(rect[0] >> ch[2], rect[1] >> ch[3], rect[2] >> ch[2], rect[3] >> ch[3], ch[0], ch[1])
                    if xs == 0 or ys == 0:
                        continue
                    idxs.append(c)
                    sizes.append((xs, ys))
                if not idxs:
                    return ""
                hdr = s.group_hdrs.get(gid, Hdr())
                return stream_body(hdr, idxs, sizes, False, gid)

            for d in range(ndc):
                r = ((d % dx) * gd * 8, (d // dx) * gd * 8, gd * 8, gd * 8)
                sections.append(("LfGroup", group_stream(r, 3, 1000, "dc%d" % d)))
            sections.append(("HfGlobal", ""))
            for ps in range(s.passes):
                lo, hi = s.bracket(ps)
                for g in range(ng):
                    r = ((g % gx) * gd, (g // gx) * gd, gd, gd)
                    sections.append(("PassGroup", group_stream(r, lo, hi, g if ps == 0 else "%d.%d" % (g, ps))))
        # --- assemble
        t = "%jxlt 1\n%prelude \"jxl-2024\"\n%stream cs {\n  signature: x\"ff0a\"\n"
        if s.sizeheader:
            t += s.sizeheader
        else:
            t += "  SizeHeader { small: false ysize: %d ratio: 0 xsize: %d }\n" % (s.H, s.W)
        t += metadata_text(s.ncolor, s.bits, s.flt, s.expbits, s.extras, s.meta16)
        t += "  CustomTransformData { all_default: true }\n  align\n  Frame {\n    FrameHeader {\n"
        t += "      all_default: false\n      frame_type: 0 is_modular: true flags: 0 do_ycbcr: %s\n" % ("false" if not s.ycbcr else "true YCbCrChromaSubsampling { channel_mode: u2 %d channel_mode: u2 %d channel_mode: u2 %d }" % tuple(s.ycbcr))
        t += "      upsampling: 1\n"
        for _ in s.extras:
            t += "      ec_upsampling: %d\n" % s.ec_up
        t += "      group_size_shift: %d\n" % s.gss
        t += "      %s\n" % s.passes_text()
        t += "      custom_size_or_origin: false\n"
        for _ in range(1 + len(s.extras)):
            t += "      BlendingInfo { mode: 0 }\n"
        t += "      is_last: true\n      name_length: 0\n"
        t += "      LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 0 }\n      extensions: 0\n    }\n"
        n = len(sections)
        if n == 1:
            t += "    TOC { permuted: false align entry: =bytes($s0) align }\n"
            t += "    $s0 All {\n%s      align\n    }\n" % indent(sections[0][1])
        else:
            t += "    TOC { permuted: false align\n"
            for i in range(n):
                t += "      entry: =bytes($s%d)\n" % i
            t += "      align }\n"
            for i, (k, body) in enumerate(sections):
                t += "    $s%d %s {\n%s      align\n    }\n" % (i, k, indent(body))
        t += "  }\n}\n"
        return t


def indent(txt, pre="      "):
    return "".join(pre + ln + "\n" if ln.strip() else "\n" for ln in txt.split("\n") if ln != "") if txt else ""


# ----------------------------------------------------------- case table

CASES = {}


def case(name, purpose, frame_or_text):
    CASES[name] = (purpose, frame_or_text)


def write_all(filters):
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (purpose, f) in CASES.items():
        if filters and not any(x in name for x in filters):
            continue
        rng.seed(name)
        _lab[0] = 0
        txt = f.text() if isinstance(f, Frame) else f
        p = OUT / (name + ".jxlt")
        old_expect = None
        if p.exists():
            for ln in p.read_text().splitlines():
                if ln.startswith("# expect:"):
                    old_expect = ln
                    break
        with open(p, "w") as fh:
            fh.write((old_expect or "# expect: ?") + "\n# purpose: " + purpose + "\n" + txt)
    print("wrote", len([1 for n in CASES if not filters or any(x in n for x in filters)]), "cases")


# =============================================================== cases
# --- helpers for random trees
def rand_tree(r, depth, nprops=20, preds=range(14), ranges=None, p_leaf=0.15, maxmul=0, offsets=False, props=None):
    if ranges is None:
        ranges = {}
    props = props or list(range(nprops))
    if depth == 0 or (depth < 5 and r.random() < p_leaf):
        return L(r.choice(list(preds)), r.randint(-3, 3) if offsets else 0,
                 r.randint(0, maxmul) if maxmul else 0, r.randint(0, 1) if maxmul else 0)
    for _ in range(20):
        p = r.choice(props)
        lo, hi = ranges.get(p, (-(1 << 31), (1 << 31) - 1))
        if lo >= hi:
            continue
        v = r.randint(max(lo, -40), min(hi - 1, 40))
        left = dict(ranges); left[p] = (v + 1, hi)
        right = dict(ranges); right[p] = (lo, v)
        return S(p, v, rand_tree(r, depth - 1, nprops, preds, left, p_leaf, maxmul, offsets, props),
                 rand_tree(r, depth - 1, nprops, preds, right, p_leaf, maxmul, offsets, props))
    return L(5)


# --- basics: every predictor with a one-leaf tree
PRED_NAMES = "zero left top avg0 select gradient weighted topright topleft leftleft avg1 avg2 avg3 avg4".split()
for p in range(14):
    case("pred_%02d_%s" % (p, PRED_NAMES[p]), "single-leaf tree, predictor %d (%s), 11x9 RGB, no transform" % (p, PRED_NAMES[p]),
         Frame(11, 9, tree=L(p)))

case("leaf_zero_const", "single-leaf Zero predictor with all-zero residuals: IsSingleValueAndAdvance fast path, offset 7 multiplier 3",
     Frame(10, 6, tree=L(0, 7, 0, 2), zero_bias=1.0))
case("leaf_zero_plain", "single-leaf Zero predictor, multiplier 1 offset 0: plain fast track", Frame(10, 6, tree=L(0)))
case("leaf_zero_mul", "single-leaf Zero predictor with multiplier (mul_log 3, mul_bits 2 -> 24) and offset -5", Frame(10, 6, tree=L(0, -5, 3, 2)))
case("leaf_gradient_off", "single-leaf gradient with offset 4: not the very-fast gradient track", Frame(11, 9, tree=L(5, 4)))
case("leaf_gradient_mul", "single-leaf gradient with multiplier 5: generic slow track", Frame(11, 9, tree=L(5, 0, 0, 4)))
case("leaf_wp_wide", "single-leaf weighted predictor on width>8: WP fast track", Frame(20, 6, tree=L(6)))
case("leaf_wp_narrow", "single-leaf weighted predictor on width<=8: slowest track without NEC", Frame(7, 6, tree=L(6)))
case("leaf_max_mul", "single leaf with largest legal multiplier exponent: mul_log 30 requires mul_bits 0 (bits < 2^1-1 = 1)", Frame(6, 4, tree=L(0, 0, 30, 0), zero_bias=1.0))

# --- one split per property
for p in range(16):
    a, b = [(5, 1), (6, 2), (1, 5), (7, 10), (5, 6), (12, 13), (2, 3)][p % 7]
    case("prop_%02d_split" % p, "MA tree with one split on property %d, leaves use predictors %d/%d" % (p, a, b),
         Frame(12, 10, tree=S(p, 0 if p not in (2, 3) else 4, L(a), L(b))))
for p in range(16, 24):
    case("prop_%02d_prevchan" % p, "MA tree splitting on previous-channel property %d (channel %d, kind %d); channels 1..2 see it, channel 0 reads 0" % (p, (p - 16) // 4, (p - 16) % 4),
         Frame(12, 10, tree=S(p, 0, L(5), L(1))))
case("prop_prevchan_big", "split on property 255 (max allowed) and 40: previous-channel properties beyond the channels present read as 0",
     Frame(12, 10, tree=S(255, 0, L(5), S(40, 3, L(2), L(1)))))
case("prop_ec_refs", "RGB + 2 same-size extra channels, tree on previous-channel properties up to 30 (extra channels see 5 previous)",
     Frame(12, 10, extras=[Extra(), Extra(typ=1)], tree=S(28, 1, L(5), S(27, -2, L(4), S(16, 0, L(1), L(6))))))

# --- structural fast paths
case("tree_gradient_lut", "gradient-only tree on property 9: gradient LUT fast track", Frame(12, 8, tree=S(9, 0, S(9, 10, L(5), L(5)), S(9, -10, L(5), L(5)))))
case("tree_gradient_lut_wide", "gradient-only tree whose split exceeds the LUT range (>8192): LUT conversion fails, falls to slow track",
     Frame(12, 8, tree=S(9, 9000, L(5), L(5))))
case("tree_gradient_lut_off", "gradient-only tree with a leaf offset: LUT disabled (HAS_OFFSETS false)", Frame(12, 8, tree=S(9, 0, L(5, 1), L(5))))
case("tree_wp_lut", "WP-only tree on property 15 (WP error): WP LUT fast track, width>8", Frame(14, 8, tree=S(15, 0, S(15, 5, L(6), L(6)), L(6))))
case("tree_wp_lut_narrow", "WP-only tree, width<=8: no WP fast track, slowest path", Frame(7, 8, tree=S(15, 0, L(6), L(6))))
case("tree_wp_lut_range", "WP-only tree with split beyond LUT range", Frame(14, 8, tree=S(15, 20000, L(6), L(6))))
case("tree_wp_mixed", "tree with both the weighted predictor and non-WP predictors: slowest track with NEC", Frame(14, 8, tree=S(15, 0, L(6), L(5))))
case("tree_static_channel", "tree only splits on the channel id (property 0): FilterTree collapses it per channel; channels use predictors 1,2,5",
     Frame(10, 6, tree=S(0, 0, S(0, 1, L(5), L(2)), L(1))))
case("tree_static_group", "tree only splits on group id (property 1) in a 2-group image (136 wide)",
     Frame(136, 3, ncolor=1, tree=S(1, 0, L(5), L(2))))
case("tree_static_both", "static properties 0 and 1 mixed with a dynamic split in a multi-group image",
     Frame(136, 3, tree=S(0, 0, S(1, 0, L(5), L(1)), S(7, 5, L(5), L(2)))))
for i in range(6):
    rr = random.Random(100 + i)
    mw = bool(i % 2)
    case("tree_random_%d" % i, "random deep MA tree (seed %d, depth 6, %s): all properties and predictors incl. %s" % (100 + i, "with multipliers/offsets" if i >= 3 else "plain", "WP" if True else ""),
         Frame(13 + i, 9 + i, extras=[Extra()] if i >= 3 else [], tree=rand_tree(rr, 6, 24, range(14), maxmul=2 if i >= 3 else 0, offsets=i >= 3, p_leaf=0.1)))
case("tree_deep_chain", "degenerate chain tree of depth 40 splitting alternately on properties 2 and 3 (y/x) with nested valid ranges",
     Frame(8, 8, ncolor=1, tree=(lambda: __import__("functools").reduce(lambda acc, k: S(2 + (k % 2), k * 2 - 100, L(5), acc), range(40), L(1)))()))

# --- weighted predictor parameter headers
wpsets = {
    "p1": dict(p1C=0, p2C=0, p3Ca=0, p3Cb=0, p3Cc=0, p3Cd=0, p3Ce=0, w0=0, w1=0, w2=0, w3=0),
    "max": dict(p1C=31, p2C=31, p3Ca=31, p3Cb=31, p3Cc=31, p3Cd=31, p3Ce=31, w0=15, w1=15, w2=15, w3=15),
    "mix": dict(p1C=5, p2C=20, p3Ca=1, p3Cb=30, p3Cc=12, p3Cd=3, p3Ce=9, w0=2, w1=15, w2=0, w3=7),
    "w0only": dict(w0=15, w1=0, w2=0, w3=0),
    "w3only": dict(w0=0, w1=0, w2=0, w3=15),
    "defaultvals": dict(),
}
for k, d in wpsets.items():
    case("wp_header_%s" % k, "WPHeader all_default=false with parameters %s, weighted predictor everywhere (w>8)" % d,
         Frame(14, 10, tree=L(6), ghdr=Hdr(wp=d), spread=6))
case("wp_header_narrow", "non-default WPHeader with weighted predictor in an 3-wide image", Frame(3, 5, tree=L(6), ghdr=Hdr(wp=wpsets["mix"]), spread=6))
case("wp_prop_header", "weighted predictor property (15) in tree with non-default WPHeader", Frame(14, 10, tree=S(15, -2, S(15, 3, L(5), L(6)), L(6)), ghdr=Hdr(wp=wpsets["mix"]), spread=8))
case("wp_big_residuals", "weighted predictor with large residual swings (spread 400) to exercise error accumulation and clamping", Frame(16, 12, tree=L(6), spread=400, zero_bias=0.1))

# --------------------------------------------------------------- RCT
def rct_case(name, purpose, t, b=0, **kw):
    case(name, purpose, Frame(kw.pop("W", 6), kw.pop("H", 4), tree=kw.pop("tree", L(5)), ghdr=Hdr(transforms=[rct(b, t)]), **kw))


for t in range(7):
    rct_case("rct_type%d_perm%d" % (t, t % 6), "RCT type %d (%s) with permutation %d: rct_type=%d" % (
        t, ["permute only", "third -= first", "second += first", "second += first, third += first", "second += avg(first,third)", "second avg, third += first", "YCoCg"][t], t % 6, (t % 6) * 7 + t), (t % 6) * 7 + t)
for perm in (1, 2, 3, 4, 5):
    rct_case("rct_permonly_perm%d" % perm, "RCT with type 0 and permutation %d (pure channel permutation, rct_type=%d)" % (perm, perm * 7), perm * 7)
rct_case("rct_ycocg_perm5", "RCT YCoCg (type 6) with the last permutation BGR: rct_type=41 (max valid)", 41)
rct_case("rct_noop_type0", "RCT rct_type=0: explicit no-op", 0)
rct_case("rct_on_alpha_offset", "RCT with begin_c=1 on a 4-channel image (RGB + alpha): transforms channels 1..3 which includes the alpha channel", 17, b=1, extras=[Extra()])
rct_case("rct_wide_group", "RCT inside a multi-group image (group-level decode, global transform moved to groups)", 6, W=140, H=2)
rct_case("rct_noshift_vs_ec", "invalid: RCT over channels with different shapes (colour + subsampled extra channel)", 6, b=1, extras=[Extra(dim_shift=3)])
rct_case("rct_bad_type42", "invalid: rct_type 42 (>= 42) is rejected: Invalid transform RCT type", 42)
rct_case("rct_bad_begin", "invalid: RCT begin_c=2 on a 3-channel image: range 2..4 exceeds the channel count (transform.cc: Invalid channel range)", 6, b=2)
rct_case("rct_bad_begin_far", "invalid: RCT begin_c=1000 far out of range", 6, b=1000)
case("rct_gray", "invalid: RCT on a 1-channel image: needs 3 channels (transform.cc: Invalid channel range)", Frame(6, 4, ncolor=1, ghdr=Hdr(transforms=[rct(0, 6)])))
case("rct_twice", "two RCTs chained (YCoCg then a permutation-only) on the same channels", Frame(6, 4, ghdr=Hdr(transforms=[rct(0, 6), rct(0, 14)])))

# ------------------------------------------------------------ palette
def pal_resid(ncolvals, lo, hi, cmax=255):
    def f(n):
        out = [zz(rng.randint(0, cmax)) for _ in range(min(n, ncolvals))]
        out += [zz(rng.randint(lo, hi)) for _ in range(n - len(out))]
        return out
    return f


def pal_case(name, purpose, transforms, nmeta_vals, lo, hi, **kw):
    kw.setdefault("tree", L(0))
    case(name, purpose, Frame(kw.pop("W", 8), kw.pop("H", 6), ghdr=Hdr(transforms=transforms), resid=pal_resid(nmeta_vals, lo, hi, kw.pop("cmax", 255)), **kw))


pal_case("pal_rgb_8", "palette on RGB, 8 explicit colours, no deltas, indices in range", [pal(0, 3, 8)], 24, 0, 7)
pal_case("pal_rgb_implicit", "palette with 4 colours; indices run beyond into the implicit 4x4x4 and 5x5x5 colour cubes and negative (delta palette) indices", [pal(0, 3, 4)], 12, -200, 260, W=16, H=12)
pal_case("pal_rgb_negative_wrap", "palette indices far below zero so the delta-palette index wraps modulo 143", [pal(0, 3, 4)], 12, -400, -1, W=12, H=8)
pal_case("pal_gray_single", "palette over one channel (num_c=1) of an RGB image: nb==1 per-row path", [pal(0, 1, 5)], 5, 0, 6)
pal_case("pal_one_color", "palette with a single colour", [pal(0, 3, 1)], 3, 0, 0)
pal_case("pal_zero_colors", "palette with nb_colors=0: every index is implicit (empty palette channel, width 0)", [pal(0, 3, 0)], 0, -20, 150)
pal_case("pal_two_channels", "palette over channels 1..2 (num_c=2 is not representable, use 3-channel + extra): begin_c=1 num_c=3 over G,B,alpha", [pal(1, 3, 6)], 18, 0, 7, extras=[Extra()])
pal_case("pal_four_channels", "palette with num_c=4 over RGB+alpha", [pal(0, 4, 6)], 24, -3, 9, extras=[Extra()])
pal_case("pal_big_nb_colors", "palette with 300 colours (nb_colors selector 1: >=256)", [pal(0, 1, 300)], 300, 0, 310, W=12, H=4)
pal_case("pal_huge_nb_colors", "palette with 5400 colours (nb_colors selector 3)", [pal(0, 1, 5400)], 5400, 0, 5500, W=10, H=3, cmax=255)
for dp in (0, 1, 5, 6, 11):
    pal_case("pal_delta_pred%d" % dp, "delta palette: 3 delta entries + 4 colours with palette predictor %d%s" % (dp, " (weighted, default WPHeader)" if dp == 6 else ""),
             [pal(0, 3, 4, 3, dp)], 21, -5, 8, W=10, H=8)
case("pal_delta_wp_header", "delta palette with weighted predictor and a custom WPHeader in the group header",
         [pal(0, 3, 4, 3, 6)], 21, -5, 8, W=10, H=8, ghdr=None) if False else None
case("pal_delta_wp_header", "delta palette with weighted predictor and a custom WPHeader",
     Frame(10, 8, tree=L(0), ghdr=Hdr(wp=wpsets["mix"], transforms=[pal(0, 3, 4, 3, 6)]), resid=pal_resid(21, -5, 8)))
pal_case("pal_delta_only", "palette consisting only of delta entries (nb_colors=0, nb_deltas=5, predictor gradient)", [pal(0, 3, 0, 5, 5)], 15, -6, 9)
pal_case("pal_delta_many", "palette with nb_deltas=300 (selector 2), predictor 2 (top)", [pal(0, 1, 2, 300, 2)], 302, -300, 5, W=9, H=5, cmax=40)
pal_case("pal_delta_gray_pred", "delta palette over 1 channel predictor select(4) reading rows above", [pal(0, 1, 6, 2, 4)], 8, -2, 7, W=10, H=7)
pal_case("pal_big_images", "palette in a multi-group (140x3) image", [pal(0, 3, 8)], 24, 0, 8, W=140, H=3)
case("pal_chain_meta", "palette on RGB then a second palette over the first palette's meta channel (palette of palette)",
     Frame(8, 6, tree=L(0), ghdr=Hdr(transforms=[pal(0, 3, 6), pal(0, 1, 5)]), resid=pal_resid(15 + 18, 0, 5)))
case("pal_three_stage", "palette per channel (3 palettes) then one palette over the two metas of equal shape",
     Frame(8, 6, tree=L(0), ghdr=Hdr(transforms=[pal(0, 1, 5), pal(2, 1, 5), pal(0, 2, 4)]), resid=pal_resid(40, 0, 5)))
case("pal_with_rct", "RCT on 3 channels followed by palette on the first channel only", Frame(8, 6, tree=L(0), ghdr=Hdr(transforms=[rct(0, 6), pal(0, 1, 4)]), resid=pal_resid(4, 0, 5)))
case("pal_with_alpha_pal", "palette on RGB, then a palette on the remaining alpha channel (begin_c=2 non-meta)",
     Frame(8, 6, tree=L(0), extras=[Extra()], ghdr=Hdr(transforms=[pal(0, 3, 4), pal(2, 1, 3)]), resid=pal_resid(15, 0, 4)))
case("pal_bad_numc_overflow", "invalid: palette begin_c=1 num_c=3 on a 3-channel image: channel range 1..3 out of range (transform.cc: Invalid channel range)", Frame(8, 6, tree=L(0), ghdr=Hdr(transforms=[pal(1, 3, 4)]), resid=pal_resid(12, 0, 3)))
case("pal_bad_begin", "invalid: palette begin_c=40 beyond the channel count (transform.cc: Invalid channel range)", Frame(8, 6, tree=L(0), ghdr=Hdr(transforms=[pal(40, 1, 4)]), resid=pal_resid(12, 0, 3)))
case("pal_bad_pred14", "invalid: palette d_pred=14 (Best, encoder only): Invalid predictor", Frame(8, 6, tree=L(0), sim=False, ghdr=Hdr(transforms=[pal(0, 3, 4, 0, 14)]), resid=pal_resid(12, 0, 3)))
case("pal_bad_pred15", "invalid: palette d_pred=15 (Variable): Invalid predictor", Frame(8, 6, tree=L(0), sim=False, ghdr=Hdr(transforms=[pal(0, 3, 4, 0, 15)]), resid=pal_resid(12, 0, 3)))
case("pal_bad_mixed_shapes", "invalid: palette over channels with different shapes (colour channel + subsampled extra channel)", Frame(8, 6, tree=L(0), extras=[Extra(dim_shift=3)], ghdr=Hdr(transforms=[pal(2, 2, 4)]), resid=pal_resid(8, 0, 3)))
case("pal_bad_meta_nonmeta", "invalid: second palette spans the palette meta channel and a normal channel (begin_c=0 num_c=3 after a first palette) (transform.cc: transforming mix of meta and nonmeta)",
     Frame(8, 6, tree=L(0), extras=[Extra()], ghdr=Hdr(transforms=[pal(0, 1, 4), pal(0, 3, 4)]), sim=False, resid=pal_resid(40, 0, 3)))
case("pal_group_header", "palette declared in the group header of a multi-group image with its own tree (use_global_tree=false)",
     Frame(140, 2, no_global_tree=True, ghdr=Hdr(ugt=False, tree=L(0), transforms=[pal(0, 3, 6)]), resid=pal_resid(18, 0, 6)))
case("pal_alpha_extra", "palette on a colour-only gray image next to alpha", Frame(9, 5, ncolor=1, extras=[Extra()], tree=L(0), ghdr=Hdr(transforms=[pal(0, 2, 5)]), resid=pal_resid(10, 0, 6)))

# ------------------------------------------------------------ squeeze
def sq_case(name, purpose, transforms, **kw):
    W, H = kw.pop("W", 20), kw.pop("H", 18)
    kw.setdefault("ghdr", Hdr(transforms=transforms))
    case(name, purpose, Frame(W, H, **kw))


sq_case("sq_default_rgb", "default squeeze of 20x18 RGB: chroma channels squeezed first (not in place), then 3 in-place rounds", [sq()])
sq_case("sq_default_gray_wide", "default squeeze of a wide 40x6 gray image (horizontal first)", [sq()], W=40, H=6, ncolor=1)
sq_case("sq_default_gray_tall", "default squeeze of a tall 6x40 gray image (vertical first)", [sq()], W=6, H=40, ncolor=1)
sq_case("sq_default_tiny", "default squeeze of a 5x5 image: no squeeze steps are generated (transform with an empty effective list)", [sq()], W=5, H=5)
sq_case("sq_default_odd", "default squeeze of an odd-sized 23x17 RGB image (rounding up halves)", [sq()], W=23, H=17)
sq_case("sq_default_with_alpha", "default squeeze of RGB+alpha 18x18 (4 channels)", [sq()], W=18, H=18, extras=[Extra()])
sq_case("sq_explicit_h", "explicit single horizontal in-place squeeze of channel 0 (gray)", [sq((1, 1, 0, 1))], W=11, H=5, ncolor=1)
sq_case("sq_explicit_v", "explicit single vertical in-place squeeze of channel 0 (gray)", [sq((0, 1, 0, 1))], W=11, H=7, ncolor=1)
sq_case("sq_explicit_not_in_place", "explicit squeeze with in_place=0: residuals are appended at the end of the channel list", [sq((1, 0, 0, 3), (0, 0, 0, 3))], W=9, H=9)
sq_case("sq_explicit_range", "explicit squeezes of different channel ranges: all three, then only channels 1..2, then channel 2", [sq((1, 1, 0, 3), (0, 1, 1, 2), (1, 1, 2, 1))], W=13, H=11)
sq_case("sq_explicit_numc_big", "squeeze num_c=5 over RGB + 2 extras (num_c selector 3: u4+4)", [sq((1, 1, 0, 5))], W=9, H=7, extras=[Extra(), Extra(typ=1)])
sq_case("sq_ec_subsampled", "squeeze channels of different shapes separately: RGB, and an extra channel with dim_shift=3",
        [sq((1, 1, 0, 3), (0, 1, 3, 1))], W=40, H=24, extras=[Extra(dim_shift=3)])
sq_case("sq_ec_default_subsampled", "default squeeze with an extra channel of different size: default params span all channels so channel shapes must match; here they do not (invalid at the squeeze, but only if checked)",
        [sq()], W=40, H=24, extras=[Extra(dim_shift=3)])
sq_case("sq_then_rct", "RCT before squeeze (RCT first in the list, squeeze applied after on the three channels)", [rct(0, 6), sq()], W=12, H=10)
sq_case("sq_after_palette", "palette then default squeeze: squeeze acts on the index channel; the palette meta channel is left alone", [pal(0, 3, 6), sq()], W=20, H=12, tree=L(0), resid=pal_resid(18, 0, 6))
sq_case("sq_on_meta_in_place", "squeeze on the palette meta channel (begin_c 0 < nb_meta_channels) in place", [pal(0, 3, 16), sq((1, 1, 0, 1))], W=8, H=6, tree=L(0), resid=pal_resid(48, 0, 15))
sq_case("sq_on_meta_not_in_place", "invalid: squeeze of a meta channel with in_place=0 (meta channels require in-place residuals)", [pal(0, 3, 16), sq((1, 0, 0, 1))], W=8, H=6, tree=L(0), resid=pal_resid(48, 0, 15))
sq_case("sq_meta_nonmeta_mix", "invalid: squeeze spanning the meta channel and normal channels (squeeze.cc: mix of meta and nonmeta channels)", [pal(0, 1, 8), sq((1, 1, 0, 3))], W=8, H=6, tree=L(0), resid=pal_resid(8, 0, 7))
sq_case("sq_bad_begin", "invalid: squeeze begin_c=7 on a 3-channel image (squeeze.cc: Invalid channel range)", [sq((1, 1, 7, 1))], W=9, H=9)
sq_case("sq_bad_range", "invalid: squeeze begin_c=1 num_c=3 exceeds the 3 channels (squeeze.cc: Invalid channel range)", [sq((1, 1, 1, 3))], W=9, H=9)
sq_case("sq_empty_channel", "invalid: second squeeze covers the zero-width residual of the first (Squeezing empty channel)", [sq((1, 1, 0, 1), (1, 1, 0, 2))], W=1, H=4, ncolor=1)
sq_case("sq_too_many", "invalid: 32 horizontal squeezes of one channel push the shift above 30 (Too many squeezes: shift > 30)", [sq(*[(1, 1, 0, 1)] * 32)], W=3, H=1, ncolor=1)
sq_case("sq_many_ok", "30 horizontal squeezes of the same channel: the maximum legal shift", [sq(*[(1, 1, 0, 1)] * 30)], W=3, H=1, ncolor=1)
sq_case("sq_inconsistent", "invalid: 8 non-in-place horizontal squeezes make a channel with shift 8 after a >group-size channel: tile_dim 0 (Inconsistent transforms)",
        [sq(*[(1, 0, 0, 1)] * 8)], W=300, H=1, ncolor=1, gss=0)
sq_case("sq_inconsistent_ok", "7 non-in-place horizontal squeezes of a 300-wide channel: the largest shift that still leaves tile_dim 1",
        [sq(*[(1, 0, 0, 1)] * 7)], W=300, H=1, ncolor=1, gss=0)
sq_case("sq_groups", "default squeeze of a 300x2 gray image (group size 128): residual channels are decoded per group", [sq()], W=300, H=2, ncolor=1, gss=0)
sq_case("sq_groups_rgb", "default squeeze of a 300x5 RGB image with a global tree splitting on channel and group", [sq()], W=300, H=5, gss=0,
        tree=S(1, 0, S(0, 3, L(5), L(6)), S(15, 0, L(5), L(2))))
sq_case("sq_lf_groups", "explicit H,V x3 squeeze of a 1030x1 gray image: the 3x3-shifted base channel is >128 wide and decoded in the LF groups (2 of them)",
        [sq(*([(1, 1, 0, 1), (0, 1, 0, 1)] * 3))], W=1030, H=1, ncolor=1, gss=0)
sq_case("sq_group_hdr_squeeze", "squeeze declared in group headers only (global has no transforms); channels > 128 wide so groups apply it to their own tiles",
        [], W=140, H=2, ncolor=1, gss=0, group_hdrs={0: Hdr(transforms=[sq()]), 1: Hdr(transforms=[sq((0, 1, 0, 1)),])})
sq_case("sq_group_own_tree", "per-group trees: use_global_tree=false in the group headers of a 2-group image, group 1 has its own multi-leaf tree",
        [], W=140, H=2, ncolor=1, gss=0, group_hdrs={0: Hdr(), 1: Hdr(ugt=False, tree=S(7, 0, L(5), L(1)))})
sq_case("sq_global_tree_missing", "invalid: the global header has has_global_tree=false while a group asks to use it (No global tree available)",
        [], W=140, H=2, ncolor=1, gss=0, no_global_tree=True, ghdr=Hdr(ugt=False, tree=L(5)), group_hdrs={0: Hdr(), 1: Hdr()})


# ------------------------------------------------------- LZ77 / fast paths
case("lz_rle_gradient", "fjxl-style stream: single gradient leaf, LZ77 with a Huffman code whose lz77 context is single-symbol (HuffRleOnly): gradient RLE very fast track",
     Frame(12, 6, tree=L(5), tree_hybrid="(4,0,0)", hybrid="(0,0,0)", code_extra=" lz77=(224,7,4,0,0) map=[1 0] prefix alphabet[0]=2 lengths[0]=[0 1]", resid=lambda n: lz_resid(n)))


LZ = dict(code_extra=" lz77=(224,7,4,0,0)", hybrid="(0,0,0)", resid=lambda n: lz_resid(n, runlen=(500, 4000), lits=(1, 2)))


def balanced(lo, hi, depth, prop=3):
    if depth == 0:
        return L(5)
    mid = (lo + hi) // 2
    return S(prop, mid, balanced(mid + 1, hi, depth - 1, prop), balanced(lo, mid, depth - 1, prop))


# ------------------------------------------------- invalid / extreme trees
case("tree_ok_int_min_split", "split value INT32_MIN is legal (right child covers only that value)", Frame(8, 6, tree=S(9, -2**31, L(5), L(1))))
case("tree_ok_big_mul", "leaf with the largest legal multiplier ((2^31-2+1)<<0) and zero residuals", Frame(6, 4, tree=L(0, 0, 0, 2**31 - 2), zero_bias=1.0))
case("tree_ok_1023_nodes", "balanced tree with 1023 nodes (512 leaves) on property 3: just inside the tree size limit (1024 + pixels/16*channels)", Frame(8, 6, tree=balanced(-300, 300, 9)))
case("tree_bad_too_large", "invalid: balanced tree with 2047 nodes exceeds the size limit (Tree is too large)", Frame(8, 6, tree=balanced(-3000, 3000, 10)))
case("tree_bad_nested_left", "invalid: nested split on the same property outside the narrowed range (left child needs value > 5, gets 3): Invalid tree", Frame(8, 6, tree=S(9, 5, S(9, 3, L(5), L(5)), L(5))))
case("tree_bad_nested_right", "invalid: nested split on the right branch with a value above the parent split: Invalid tree", Frame(8, 6, tree=S(9, 5, L(5), S(9, 8, L(5), L(5)))))
case("tree_bad_split_max", "invalid: split value INT32_MAX leaves an empty left range: Invalid tree", Frame(8, 6, tree=S(9, 2**31 - 1, L(5), L(5))))
case("tree_bad_same_split_twice", "invalid: identical split repeated in the left child (range (5,max] vs value 5)", Frame(8, 6, tree=S(9, 5, S(9, 5, L(5), L(5)), L(5))))
case("tree_bad_property", "invalid: property index 257 (> 256): Invalid tree property value", Frame(8, 6, tree=S(256, 0, L(5), L(5))))
case("tree_bad_predictor14", "invalid: leaf predictor 14 (Best): Invalid predictor", Frame(8, 6, tree=L(14)))
case("tree_bad_predictor15", "invalid: leaf predictor 15 (Variable) (dec_ma.cc: Invalid predictor)", Frame(8, 6, tree=L(15)))
case("tree_bad_predictor_huge", "invalid: leaf predictor 1000", Frame(8, 6, tree=L(1000)))
case("tree_bad_mul_log31", "invalid: multiplier log 31: Invalid multiplier logarithm", Frame(8, 6, tree=L(5, 0, 31, 0)))
case("tree_bad_mul_bits", "invalid: mul_log 30 with mul_bits 1 (>= 2^(31-30)-1): Invalid multiplier", Frame(8, 6, tree=L(5, 0, 30, 1)))
case("tree_bad_mul_bits_max", "invalid: mul_log 0 with mul_bits 2^31-1: Invalid multiplier", Frame(8, 6, tree=L(5, 0, 0, 2**31 - 1)))
case("tree_bad_infinite", "invalid: the property context is its own cluster with the single symbol 1, i.e. an endless chain of splits: Infinite tree",
     Frame(8, 6, tree=L(5), tree_override="MaTree {\n  $inf %code { ctxs=6 hybrid=(4,0,0) map=[0 1 0 0 0 0] }\n  %symbols $inf { 1:1 }\n}\n"))
case("tree_ok_property_own_cluster", "single-leaf tree whose property context is its own single-symbol (0) cluster: degenerate but legal",
     Frame(8, 6, tree=L(5), tree_override="MaTree {\n  $pc %code { ctxs=6 hybrid=(4,0,0) map=[0 1 2 3 4 5] }\n  %symbols $pc { 1:0 2:5 3:0 4:0 5:0 }\n}\n"))
case("tree_bad_truncated_tree", "invalid: tree symbols end while nodes are still pending (split nodes without children): the tree reader keeps reading tokens from the following bits and the next entropy code is misparsed (dec_ans.cc: Invalid HybridUintConfig)",
     Frame(8, 6, tree=L(5), tree_override="MaTree {\n  $tt %code { ctxs=6 hybrid=(4,0,0) map=[0*6] prefix }\n  %symbols $tt { 1:4 0:0 1:5 0:0 }\n}\n"))
case("tr_bad_id3", "invalid: transform id 3 (Invalid transform ID)", Frame(6, 4, ghdr=Hdr(transforms=[("raw", "Transform { id: Val0123 3 }\n")])))
case("tr_many_noop", "20 no-op RCT transforms (num_transforms selector 3: u8+18)", Frame(6, 4, ghdr=Hdr(transforms=[rct(0, 0)] * 20)))
case("data_too_few_symbols", "invalid: the entropy stream holds 6 fewer residuals than the channel needs (encoding.cc: Truncated input)",
     Frame(8, 6, tree=L(5), resid=lambda n: residuals(n - 6)))
case("data_too_many_symbols", "invalid: 4 residuals too many (encoding.cc: ANS decode final state failed)",
     Frame(8, 6, tree=L(5), resid=lambda n: residuals(n + 4)))

# ------------------------------------------------------- bit depths
for b in (1, 2, 4, 10, 12, 16, 24, 31):
    case("bits_%d" % b, "integer %d-bit samples, RGB, gradient" % b, Frame(7, 5, bits=b, meta16=b <= 16, spread=max(1, min(3, 2 ** b // 4))))
case("bits_gray_8", "gray 8-bit modular (single colour channel)", Frame(9, 7, ncolor=1))
case("bits_gray_float", "gray float32 modular: rgb_from_gray float path", Frame(9, 7, ncolor=1, bits=32, flt=True, expbits=8, meta16=False))
for b, e in ((32, 8), (16, 5), (24, 7), (10, 3), (12, 2)):
    case("float_%d_e%d" % (b, e), "floating-point %d-bit samples with %d exponent bits (int_to_float conversion)" % (b, e), Frame(7, 5, bits=b, flt=True, expbits=e, meta16=False, spread=1000, zero_bias=0.05))
case("bits_big_values", "24-bit samples with modular_16_bit_buffer_sufficient=false and residuals up to 2^22", Frame(8, 6, bits=24, meta16=False, spread=4000000, zero_bias=0.0))
case("bits_big_values_wp", "24-bit samples, weighted predictor with huge residuals (WP error arithmetic)", Frame(12, 8, bits=24, meta16=False, tree=L(6), spread=4000000, zero_bias=0.0))
case("bits_big_values_pal", "24-bit palette (bit depth > 8 scaling of implicit palette entries)", Frame(8, 6, bits=24, meta16=False, tree=L(0), ghdr=Hdr(transforms=[pal(0, 3, 4)]), resid=pal_resid(12, -300, 200, cmax=1 << 22)))
case("bits_16_pal", "16-bit palette with delta entries (delta palette values scaled by 2^(depth-8))", Frame(8, 6, bits=16, tree=L(0), ghdr=Hdr(transforms=[pal(0, 3, 4, 3, 5)]), resid=pal_resid(21, -300, 200, cmax=60000)))
case("bits_12_squeeze", "12-bit default squeeze", Frame(20, 12, bits=12, ghdr=Hdr(transforms=[sq()])))

# ------------------------------------------------------ extra channels
case("ec_alpha_8", "RGB + 8-bit alpha, same size", Frame(9, 7, extras=[Extra()]))
case("ec_alpha_16", "RGB + 16-bit alpha (differs from colour bit depth)", Frame(9, 7, extras=[Extra(bits=16)]))
case("ec_float", "RGB + float32 extra channel", Frame(9, 7, extras=[Extra(typ=1, bits=32, flt=True, expbits=8)], spread=1000))
case("ec_float16", "RGB + half-float extra channel (depth type)", Frame(9, 7, extras=[Extra(typ=1, bits=16, flt=True, expbits=5)], spread=1000))
case("ec_spot", "RGB + spot colour channel (type 2)", Frame(9, 7, extras=[Extra(typ=2)]))
case("ec_many", "RGB + 5 extra channels of various types (alpha, depth, selection mask, black, thermal)", Frame(8, 6, extras=[Extra(), Extra(typ=1), Extra(typ=3), Extra(typ=4), Extra(typ=6)]))
for ds in (1, 2, 3):
    case("ec_dimshift%d" % ds, "RGB + alpha subsampled by dim_shift=%d (extra channel %d times smaller)" % (ds, 1 << ds), Frame(40, 33, extras=[Extra(dim_shift=ds)]))
case("ec_dimshift_big_gray", "gray 300x3 with a dim_shift=3 extra channel: the small channel is decoded in the group streams (it follows the first >128 channel)", Frame(300, 3, ncolor=1, gss=0, extras=[Extra(dim_shift=3)], **LZ))
case("ec_dimshift_groups_empty", "gray 300x140 + dim_shift=3 channel: only some groups have samples of the small channel; the others skip it",
     Frame(300, 140, ncolor=1, gss=0, extras=[Extra(dim_shift=3)], **LZ))

# ------------------------------------------------- groups and passes
case("mg_gray_6groups", "gray 300x140 in 6 groups (group size 128), all-constant residuals via LZ77 runs", Frame(300, 140, ncolor=1, gss=0, **LZ))
case("mg_rgb_rct_groups", "RGB 300x130 with RCT YCoCg declared in the global header, 6 groups", Frame(300, 130, gss=0, ghdr=Hdr(transforms=[rct(0, 6)]), **LZ))
case("mg_group_trees", "per-group trees: every group stream carries its own tree (use_global_tree=0) and code", Frame(140, 130, ncolor=1, gss=0, no_global_tree=True, ghdr=Hdr(ugt=False, tree=L(5)),
     group_hdrs={g: Hdr(ugt=False, tree=S(7, 0, L(5), L(1))) for g in range(4)}, **LZ))
case("mg_gss3", "group_size_shift 3 (1024 px groups) with an 1100x2 gray image: 2 groups", Frame(1100, 2, ncolor=1, gss=3, **LZ))
case("mg_pal_groups", "palette on RGB for a 300x130 image: index channel decoded in the group streams, meta channel in the global stream",
     Frame(300, 130, gss=0, tree=L(0), ghdr=Hdr(transforms=[pal(0, 3, 4)]), code_extra=" lz77=(224,7,4,0,0)", hybrid="(0,0,0)",
           resid=lambda n: (lambda v: v + lz_resid(n - len(v), runlen=(500, 4000), lits=(1, 2)))([zz(rng.randint(0, 255)) for _ in range(min(n, 12))] if n < 100 else [])))
case("pass2_squeeze", "2 passes with downsample 2 after pass 0; default squeeze of a 300x20 gray image so pass 0 holds shift 1..2 channels and pass 1 shift 0",
     Frame(300, 20, ncolor=1, gss=0, passes=2, ds=[(2, 0)], ghdr=Hdr(transforms=[sq()]), **LZ))
case("pass3_downsample", "3 passes with downsample 4 after pass 0 and 1 after pass 1, squeezed 300x20 gray", Frame(300, 20, ncolor=1, gss=0, passes=3, ds=[(4, 0), (1, 1)], ghdr=Hdr(transforms=[sq()]), **LZ))
case("pass2_plain", "2 passes without downsample info on a plain modular image: pass 0 has no channels, all data in pass 1", Frame(140, 3, ncolor=1, gss=0, passes=2, **LZ))


case("bits_gray_24", "gray 24-bit integer samples: rgb_from_gray conversion with the accurate (double) path for depth >= 23", Frame(9, 7, ncolor=1, bits=24, meta16=False, spread=100000))
for m in ((1, 0, 0), (1, 1, 0), (2, 0, 3)):
    case("ycbcr_modular_%d%d%d" % m, "modular frame with do_ycbcr and channel modes %s (the channels with the smaller mode are subsampled: channel hshift/vshift, all_same_shift=false)" % (m,), Frame(13, 11, ycbcr=m))
case("ycbcr_modular_squeeze", "do_ycbcr modular frame with 2x2 subsampled chroma and a default squeeze (channels of different shapes)", Frame(20, 18, ycbcr=(1, 0, 0), ghdr=Hdr(transforms=[sq()])))
case("ycbcr_modular_rct_bad", "invalid: RCT over YCbCr channels of different shapes", Frame(12, 10, ycbcr=(1, 0, 0), ghdr=Hdr(transforms=[rct(0, 6)])))

case("tree_bad_ans_final_state", "invalid: the ANS-coded MA tree stream carries one symbol more than the tree needs, so the final ANS state is wrong (dec_ma.cc: ANS decode final state failed)",
     Frame(8, 6, tree=L(5), tree_code="", tree_raw="      1:0 2:5 3:0 4:0 5:0 1:0"))
case("tree_ok_ans", "MA tree coded with ANS instead of prefix codes (a split and two leaves)", Frame(8, 6, tree=S(7, 0, L(5), L(1)), tree_code=""))
case("prop_prevchan_shape_mismatch", "previous-channel properties skip earlier channels of a different shape: RGB + two dim_shift=1 extra channels, tree on properties 16 and 20",
     Frame(16, 12, extras=[Extra(dim_shift=1), Extra(typ=1, dim_shift=1)], tree=S(16, 0, S(20, 1, L(5), L(2)), L(1))))
case("sq_own_tree_global", "global header with use_global_tree=0 and its own tree, on a squeezed 300x1 gray image whose first channel is small and second is wider than the group: the tree-size loop stops at the first oversized channel",
     Frame(300, 1, ncolor=1, gss=0, no_global_tree=True, ghdr=Hdr(ugt=False, tree=L(5), transforms=[sq((1, 0, 0, 1), (1, 0, 0, 1))]), group_hdrs={g: Hdr(ugt=False, tree=L(5)) for g in range(3)}, **LZ))
# cases pruned by greedy coverage ; the rest were redundant
DROP = ['bits_10', 'bits_12', 'bits_12_squeeze', 'bits_2', 'bits_31', 'bits_big_values', 'bits_big_values_pal', 'ec_alpha_8', 'ec_dimshift3', 'ec_dimshift_big_gray', 'ec_float', 'float_10_e3', 'float_24_e7', 'leaf_max_mul', 'leaf_wp_wide', 'leaf_zero_plain', 'mg_gray_6groups', 'mg_gss3', 'mg_pal_groups', 'pal_alpha_extra', 'pal_big_images', 'pal_big_nb_colors', 'pal_delta_gray_pred', 'pal_delta_many', 'pal_delta_only', 'pal_delta_pred0', 'pal_delta_pred1', 'pal_delta_wp_header', 'pal_one_color', 'pal_rgb_negative_wrap', 'pal_two_channels', 'pal_with_alpha_pal', 'pal_with_rct', 'prop_00_split', 'prop_01_split', 'prop_02_split', 'prop_03_split', 'prop_04_split', 'prop_05_split', 'prop_06_split', 'prop_07_split', 'prop_08_split', 'prop_09_split', 'prop_17_prevchan', 'prop_18_prevchan', 'prop_19_prevchan', 'prop_21_prevchan', 'prop_22_prevchan', 'prop_23_prevchan', 'rct_bad_begin_far', 'rct_noshift_vs_ec', 'rct_permonly_perm2', 'rct_permonly_perm4', 'rct_type2_perm2', 'rct_type5_perm5', 'rct_wide_group', 'sq_default_odd', 'sq_default_with_alpha', 'sq_ec_default_subsampled', 'sq_ec_subsampled', 'sq_explicit_numc_big', 'sq_explicit_range', 'sq_explicit_v', 'sq_group_hdr_squeeze', 'sq_then_rct', 'tr_many_noop', 'tree_bad_mul_bits_max', 'tree_bad_predictor_huge', 'tree_bad_same_split_twice', 'tree_ok_property_own_cluster', 'tree_random_1', 'tree_random_2', 'tree_random_4', 'tree_static_both', 'tree_wp_lut_range', 'tree_wp_mixed', 'wp_big_residuals', 'wp_header_defaultvals', 'wp_header_narrow', 'wp_header_p1', 'wp_header_w0only', 'wp_header_w3only', 'ycbcr_modular_110', 'ycbcr_modular_rct_bad']
for _n in DROP:
    CASES.pop(_n, None)

# ------------------------------------------- transforms in group headers
def exact_resid(*counts, ncol=8, lo=0, hi=4):
    """Residuals for streams whose sample count the simulation gets wrong
    (palettes in group headers): one count per stream, in stream order,
    cycling so that each rendering of the frame starts over."""
    calls = [0]
    pr = pal_resid(ncol, lo, hi)

    def f(n):
        calls[0] += 1
        return pr(counts[(calls[0] - 1) % len(counts)])
    return f


class Level10(Frame):
    """A frame in a container with a jxll box declaring level 10."""

    def text(s):
        return level10(Frame.text(s))


def level10(text):
    box = ('%output file\n%stream file {\n'
           '  $b0 Box { size: =bytes($b0) type: "JXL " x"0d0a870a" }\n'
           '  $b1 Box { size: =bytes($b1) type: "ftyp" x"6a786c20000000006a786c20" }\n'
           '  $b2 Box { size: =bytes($b2) type: "jxll" x"0a" }\n'
           '  $b3 Box { size: =bytes($b3) type: "jxlc" %splice cs[0, end] }\n}\n')
    return text.replace('%prelude "jxl-2024"\n', '%prelude "jxl-2024"\n' + box, 1)


def two_groups(a, b):
    return {0: Hdr(transforms=a), 1: Hdr(transforms=b)}


case("loc_sq_rct", "transforms in the group headers of a 140x4 RGB image (2 groups): group 0 applies RCT then default squeeze, group 1 a default squeeze",
     Frame(140, 4, gss=0, group_hdrs=two_groups([rct(0, 6), sq()], [sq()])))
case("loc_rct_types", "RCTs of types 1..6 (and a permutation) declared in the group headers of a 2-group RGB image",
     Frame(140, 3, gss=0, group_hdrs=two_groups([rct(0, t) for t in (1, 2, 3)], [rct(0, t) for t in (4, 5, 6, 30)])))
case("loc_pal_alpha", "palettes declared in group headers: group 0 over the alpha channel only (begin_c=3, the meta channel goes first so the channel order changes), group 1 over RGBA (num_c=4)",
     Frame(140, 2, gss=0, extras=[Extra()], tree=L(0), group_hdrs=two_groups([pal(3, 1, 3)], [pal(0, 4, 3)]), resid=exact_resid(1027, 36, ncol=3, hi=2)))
case("loc_many_level10", "9 transforms in a group header, above the Level 5 limit of 8 (Table M.1 nb_transforms) but within Level 10, declared by a jxll box",
     Level10(140, 2, gss=0, group_hdrs=two_groups([rct(0, 0)] * 9, [])))

# ------------------------------------------- multi-group palettes/squeeze
def pal_lz_resid(ncol):
    """ncol random palette colours, then LZ77 runs of zero-ish indices."""
    def f(n):
        out = [zz(rng.randint(0, 255)) for _ in range(min(n, ncol))]
        return out + (lz_resid(n - len(out), runlen=(50, 400), lits=(1, 3)) if n > len(out) else [])
    return f


LZX = dict(code_extra=" lz77=(224,7,4,0,0)", hybrid="(0,0,0)")
case("mg_pal_delta_pred1", "global delta palette (3 deltas, predictor 1 = left) over a 140x140 RGB image in 2x2 groups: delta prediction reads the left and top borders of neighbouring groups",
     Frame(140, 140, gss=0, tree=L(0), ghdr=Hdr(transforms=[pal(0, 3, 4, 3, 1)]), resid=pal_lz_resid(21), **LZX))
case("mg_pal_delta_wp", "global delta palette with the weighted predictor (6) over a 140x140 RGB image in 2x2 groups: WP state carried across group borders",
     Frame(140, 140, gss=0, tree=L(0), ghdr=Hdr(transforms=[pal(0, 3, 4, 3, 6)]), resid=pal_lz_resid(21), **LZX))
case("mg_sq_tall_257", "default squeeze of a 140x257 gray image in 128-px groups: the bottom group row is 1 pixel high",
     Frame(140, 257, ncolor=1, gss=0, ghdr=Hdr(transforms=[sq()]), **LZ))
case("mg_sq_130", "default squeeze of a 130x130 gray image in 128-px groups: 2-pixel right and bottom group strips",
     Frame(130, 130, ncolor=1, gss=0, ghdr=Hdr(transforms=[sq()]), **LZ))

def lz_far_resid(dists):
    """70 literals, then literals interleaved with lz copies at the given raw distance symbols."""
    def f(n):
        out, left, k = [], n, 70
        while left > 0:
            k = min(left, k)
            out += [zz(rng.randint(-3, 3)) for _ in range(k)]
            left -= k
            k = rng.randint(1, 3)
            if left >= 7:
                r = min(left, rng.randint(7, 60))
                out.append("lz(%d,%d)" % (r, rng.choice(dists)))
                left -= r
        return out
    return f


case("lz77_far_dist_prefix", "prefix-coded LZ77 copies at distances 1..61 (raw distance symbols >= 120) in a 16x8 image: copies that overlap their own output and wrap within a row",
     Frame(16, 8, tree=L(0), hybrid="(0,0,0)", code_extra=" lz77=(224,7,4,0,0) prefix", resid=lz_far_resid([120, 125, 160, 180])))

# Specialised decoders for particular tree shapes
case("st_zero_mul", "single Zero-predictor leaf with multiplier 12 and offset 3: per-pixel scaled residuals instead of a plain row read",
     Frame(12, 6, tree=L(0, 3, 1, 2)))
case("st_zero_mul_prefix", "single Zero-predictor leaf with multiplier 12 and offset 3, residuals prefix-coded",
     Frame(12, 6, tree=L(0, 3, 1, 2), code_extra=" prefix"))
case("st_grad_only_420_prefix", "tree splitting only on property 9 with Gradient leaves, prefix codes with hybrid uint config 4,2,0: gradient-only decoder with the 4,2,0 fast path",
     Frame(40, 6, tree=S(9, 3, S(9, 10, L(5), L(5)), L(5)), hybrid="(4,2,0)", code_extra=" prefix"))
case("st_wp_only_420_prefix", "tree splitting only on property 15 with Weighted leaves, prefix codes with hybrid uint config 4,2,0",
     Frame(40, 6, tree=S(15, -10, S(15, 3, L(6), L(6)), L(6)), hybrid="(4,2,0)", code_extra=" prefix"))
case("st_tree_single_same", "two-leaf tree whose leaves share one single-symbol distribution (residual 3 everywhere): single-symbol reader",
     Frame(12, 6, tree=S(9, 0, L(5), L(1)), hybrid="(4,0,0)", resid=lambda n: [3] * n))

# Variants with modular_16_bit_buffer_sufficient=false, picked by greedy
# coverage of jxl-rs, which keeps modular buffers as i32 instead of i16 then
# and has separate transform code for them.
M32 = ['sq_groups_rgb', 'rct_twice', 'sq_after_palette', 'bits_16_pal', 'sq_inconsistent_ok', 'prop_16_prevchan',
       'rct_type4_perm4', 'rct_on_alpha_offset', 'rct_type1_perm1', 'sq_lf_groups', 'loc_sq_rct', 'loc_rct_types', 'loc_pal_alpha',
       'mg_pal_delta_wp', 'mg_sq_tall_257', 'mg_sq_130',
       'st_zero_mul', 'st_grad_only_420_prefix', 'st_wp_only_420_prefix', 'st_tree_single_same']
for _n in M32:
    _p, _f = CASES[_n]
    _f = copy.copy(_f)
    _f.meta16 = False
    CASES[_n + "_m32"] = (_p + " (modular_16_bit_buffer_sufficient=false: 32-bit buffers)", _f)

if __name__ == "__main__":
    write_all(sys.argv[1:])
