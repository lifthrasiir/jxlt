#!/usr/bin/env python3
"""Generator for the vardct corpus area (corpus/cases/vardct/*.jxlt).

Builds small hand-written VarDCT frames in JXLT.  All AC symbols share one
entropy cluster, so the per-symbol contexts are irrelevant and every symbol is
written with ctx=0 (contexts belong to the semantic layer).  Cases derived from cjxl output
are produced by hand (dump, edit) and live only as .jxlt files.

Usage: python3 corpus/gen/vardct.py [outdir]   (default corpus/cases/vardct)
Verdicts (# expect:) are filled in afterwards with `run.py bless`.
"""
import os
import random
import re
import struct
import sys

# ----------------------------------------------------------------- tables
COVX = [1, 1, 1, 1, 2, 4, 1, 2, 1, 4, 2, 4, 1, 1, 1, 1, 1, 1, 8, 4, 8, 16, 8, 16, 32, 16, 32]
COVY = [1, 1, 1, 1, 2, 4, 2, 1, 4, 1, 4, 2, 1, 1, 1, 1, 1, 1, 8, 8, 4, 16, 16, 8, 32, 32, 16]
ORDER = [0, 1, 1, 1, 2, 3, 4, 4, 5, 5, 6, 6, 1, 1, 1, 1, 1, 1, 7, 8, 8, 9, 10, 10, 11, 12, 12]
ACS_TABLE = [0, 1, 2, 3, 4, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 10, 10, 11, 12, 12, 13, 14, 14, 15, 16, 16]
NAMES = ["dct8", "identity", "dct2x2", "dct4x4", "dct16x16", "dct32x32", "dct16x8", "dct8x16",
         "dct32x8", "dct8x32", "dct32x16", "dct16x32", "dct4x8", "dct8x4", "afv0", "afv1", "afv2",
         "afv3", "dct64x64", "dct64x32", "dct32x64", "dct128x128", "dct128x64", "dct64x128",
         "dct256x256", "dct256x128", "dct128x256"]
HSHIFT = [0, 1, 1, 0]
VSHIFT = [0, 1, 0, 1]


def fixf16(text):
    """Rewrite decimal F16 literals that are not exact binary16 values as 0x bit patterns."""
    def sub(m):
        v = float(m.group(1))
        try:
            b = struct.pack("<e", v)
        except OverflowError:
            b = struct.pack("<e", float("inf"))
        if struct.unpack("<e", b)[0] == v:
            return m.group(0)
        return "F16 0x%04x" % struct.unpack("<H", b)[0]
    return re.sub(r"F16 (-?[0-9][0-9.eE+-]*)\b", sub, text)


def zz(v):
    return 2 * v if v >= 0 else -2 * v - 1


def ceil_log2(x):
    return 0 if x <= 1 else (x - 1).bit_length()


def cdiv(a, b):
    return -(-a // b)


def wrap(items, indent, width=100):
    lines, cur = [], ""
    for t in items:
        t = str(t)
        if cur and len(cur) + 1 + len(t) > width:
            lines.append(indent + cur)
            cur = t
        else:
            cur = (cur + " " + t) if cur else t
    if cur:
        lines.append(indent + cur)
    return "\n".join(lines)


# ----------------------------------------------------------------- layouts
class Layout:
    """AC strategy layout (one LF group).  anchors: (x, y) -> (strategy, qf)."""

    def __init__(self, w8, h8):
        self.w8, self.h8 = w8, h8
        self.occ = [[False] * w8 for _ in range(h8)]
        self.anchors = {}

    def fits(self, x, y, s):
        cx, cy = COVX[s], COVY[s]
        if x + cx > self.w8 or y + cy > self.h8:
            return False
        if x // 32 != (x + cx - 1) // 32 or y // 32 != (y + cy - 1) // 32:
            return False
        return all(not self.occ[y + j][x + i] for j in range(cy) for i in range(cx))

    def place(self, x, y, s, qf):
        for j in range(COVY[s]):
            for i in range(COVX[s]):
                self.occ[y + j][x + i] = True
        self.anchors[(x, y)] = (s, qf)

    def raster(self):
        return [(x, y) + self.anchors[(x, y)] for y in range(self.h8) for x in range(self.w8)
                if (x, y) in self.anchors]


def auto_layout(w8, h8, chooser, qf):
    L = Layout(w8, h8)
    n = 0
    for y in range(h8):
        for x in range(w8):
            if L.occ[y][x]:
                continue
            c = chooser(x, y, n)
            c = c if isinstance(c, (list, tuple)) else [c]
            for s in list(c) + [0]:
                if L.fits(x, y, s):
                    L.place(x, y, s, qf(n))
                    break
            n += 1
    return L


def uniform(s):
    return lambda x, y, n: s


def cycle(lst):
    return lambda x, y, n: lst[n % len(lst)]


# ----------------------------------------------------------------- config
class Cfg:
    def __init__(self, **kw):
        self.w = 16
        self.h = 16
        self.xyb = True
        self.ycbcr = False
        self.modes = (0, 0, 0)
        self.flags = 0
        self.upsampling = 1
        self.x_qm = 3
        self.b_qm = 2
        self.passes = 1
        self.pass_shift = []
        self.downsample = []
        self.last_pass = []
        self.gab = True
        self.gab_custom = None
        self.epf = 1
        self.epf_sharp = None
        self.epf_weight = None
        self.epf_sigma = None
        self.loop_default = False
        self.global_scale = 3000
        self.quant_lf = 16
        self.lfdq = None
        self.blockctx = None  # dict(lf=[[..],[..],[..]], qf=[..], map=[..])
        self.lfcorr = None  # (colour_factor_text, base_x, base_b, xlf, blf)
        self.dequant = None  # text of the 17 QuantEncodings
        self.presets = 1
        self.used_orders = []  # per pass: (mask, text)
        self.layout = None
        self.chooser = uniform(0)
        self.qf = lambda i: 40
        self.nz = 2
        self.seed = 1
        self.ytox = 0
        self.ytob = 0
        self.lf_range = 40
        self.sharp = 0
        self.bits = 8
        self.extra_prec = 0
        self.raw_anchors = None  # list of (x, y, strategy, qf) in raster order, bypassing checks
        self.nb_override = None
        self.coef_raw = {}  # (pass, group) -> explicit symbols
        self.coef_extra = {}  # (pass, group) -> symbols appended
        self.hist_idx = {}  # group -> hist idx (default 0)
        self.acs_zz = True
        self.cm_entropy = False
        self.extra_hf_text = ""
        self.colorenc = None
        self.opsin = None
        self.fh_default = False
        self.lf_coef = True
        self.lf_bad = False  # LfCoefficients sub-stream with an invalid transform id
        self.meta_bad = False  # HfMetadata sub-stream with an invalid transform id
        self.pre_frames = ""
        self.ec = []  # extra channels: list of upsampling factors
        self.ec_info = "ExtraChannelInfo { all_default: true }"
        self.__dict__.update(kw)


def shifts(c):
    if not c.ycbcr:
        return [0, 0, 0], [0, 0, 0]
    mh = max(HSHIFT[m] for m in c.modes)
    mv = max(VSHIFT[m] for m in c.modes)
    return [mh - HSHIFT[m] for m in c.modes], [mv - VSHIFT[m] for m in c.modes]


def frame_dims(c):
    maxh = max(HSHIFT[m] for m in c.modes) if c.ycbcr else 0
    maxv = max(VSHIFT[m] for m in c.modes) if c.ycbcr else 0
    return cdiv(cdiv(c.w, c.upsampling), 8 << maxh) << maxh, cdiv(cdiv(c.h, c.upsampling), 8 << maxv) << maxv


def tf(b):
    return "true" if b else "false"


def header_text(c):
    return "\n".join([
        '%jxlt 1\n%prelude "jxl-2024"\n%stream cs {\n  signature: x"ff0a"',
        "  SizeHeader { small: false ysize: %d ratio: 0 xsize: %d }" % (c.h, c.w),
        "  ImageMetadata {\n    all_default: false\n    extra_fields: false",
        "    BitDepth { floating_point_sample: false bits_per_sample_int: %d }" % c.bits,
        "    modular_16_bit_buffer_sufficient: true\n    num_extra_channels: %d" % len(c.ec),
        "\n".join("    " + c.ec_info for _ in c.ec),
        "    xyb_encoded: %s" % tf(c.xyb),
        c.colorenc or "    ColorEncoding { all_default: true }", "    extensions: 0\n  }",
        c.opsin or "  CustomTransformData { all_default: true }", "  align"])


def frame_header_text(c):
    if c.fh_default:
        return "    FrameHeader { all_default: true }"
    L = ["    FrameHeader {", "      all_default: false", "      frame_type: 0", "      is_modular: false",
         "      flags: %d" % c.flags]
    if not c.xyb:
        L.append("      do_ycbcr: %s" % tf(c.ycbcr))
        if c.ycbcr and not (c.flags & 32):
            L.append("      YCbCrChromaSubsampling { channel_mode: %d channel_mode: %d channel_mode: %d }" % tuple(c.modes))
    if not (c.flags & 32):
        L.append("      upsampling: %d" % c.upsampling)
    if not (c.flags & 32):
        L += ["      ec_upsampling: %d" % u for u in c.ec]
    if c.xyb:
        L.append("      x_qm_scale: %d\n      b_qm_scale: %d" % (c.x_qm, c.b_qm))
    L += ["      Passes {", "        num_passes: %d" % c.passes]
    if c.passes != 1:
        L.append("        num_downsample: %d" % len(c.downsample))
        for i in range(c.passes - 1):
            L.append("        shift: %d" % (c.pass_shift[i] if i < len(c.pass_shift) else 0))
        for d in c.downsample:
            L.append("        downsample: %d" % d)
        for lp in c.last_pass:
            L.append("        last_pass: %d" % lp)
    L.append("      }")
    L.append("      custom_size_or_origin: false\n      BlendingInfo { mode: 0 }\n" + "".join("      BlendingInfo { mode: 0 }\n" for _ in c.ec) + "      is_last: true\n      name_length: 0")
    if c.loop_default:
        L.append("      LoopFilter { all_default: true }")
    else:
        L += ["      LoopFilter {", "        all_default: false", "        gab: %s" % tf(c.gab)]
        if c.gab:
            if c.gab_custom:
                L.append("        gab_custom: true")
                for n, v in zip(["x_weight1", "x_weight2", "y_weight1", "y_weight2", "b_weight1", "b_weight2"], c.gab_custom):
                    L.append("        gab_%s: F16 %s" % (n, v))
            else:
                L.append("        gab_custom: false")
        L.append("        epf_iters: %d" % c.epf)
        if c.epf > 0:
            if c.epf_sharp:
                L.append("        epf_sharp_custom: true")
                L += ["        epf_sharp_lut: F16 %s" % v for v in c.epf_sharp]
            else:
                L.append("        epf_sharp_custom: false")
            if c.epf_weight:
                L.append("        epf_weight_custom: true")
                for n, v in zip(["epf_channel_scale"] * 3 + ["epf_pass1_zeroflush", "epf_pass2_zeroflush"], c.epf_weight):
                    L.append("        %s: F16 %s" % (n, v))
            else:
                L.append("        epf_weight_custom: false")
            if c.epf_sigma:
                L.append("        epf_sigma_custom: true")
                for n, v in zip(["epf_quant_mul", "epf_pass0_sigma_scale", "epf_pass2_sigma_scale", "epf_border_sad_mul"],
                                c.epf_sigma):
                    L.append("        %s: F16 %s" % (n, v))
            else:
                L.append("        epf_sigma_custom: false")
        L.append("        extensions: 0\n      }")
    L.append("      extensions: 0\n    }")
    return "\n".join(L)


def blockctx_text(c):
    if c.blockctx is None:
        return "        HfBlockContext { use_default: u1 true }"
    b = c.blockctx
    L = ["        HfBlockContext {", "          use_default: u1 false"]
    for ch in range(3):
        thr = b.get("lf", [[], [], []])[ch]
        L.append("          nb_lf_thr: u4 %d" % len(thr))
        for t in thr:
            L.append("          lf_thr: U32[u4 | u8+16 | u16+272 | u32+65808] %d" % zz(t))
    qf = b.get("qf", [])
    L.append("          nb_qf_thr: u4 %d" % len(qf))
    for t in qf:
        L.append("          qf_thr: U32[u2 | u3+4 | u5+12 | u8+44] %d" % (t - 1))
    cm = b["map"]
    if b.get("entropy"):
        mtf = b.get("mtf", False)
        syms = cm
        if mtf:
            lst = list(range(256))
            syms = []
            for v in cm:
                i = lst.index(v)
                syms.append(i)
                lst.insert(0, lst.pop(i))
        L.append("          ContextMap {\n            is_simple: u1 false\n            use_mtf: u1 %s" % tf(mtf))
        L.append("            $cm %code { ctxs=1 hybrid=(4,2,0) }")
        L.append(sym_block(wrap(syms, "", 96).split("\n"), "            ", "$cm"))
    else:
        nb = max(cm).bit_length()
        assert nb <= 3
        L.append("          ContextMap {\n            is_simple: u1 true\n            nbits: u2 %d" % nb)
        if nb:
            L += ["            cluster: u%d %d" % (nb, v) for v in cm]
    L.append("          }\n        }")
    return "\n".join(L)


def lfglobal_text(c):
    L = []
    if c.lfdq:
        L.append("        LfChannelDequantization {\n          all_default: u1 false")
        L += ["          m_lf_unscaled: F16 %s" % v for v in c.lfdq]
        L.append("        }")
    else:
        L.append("        LfChannelDequantization { all_default: u1 true }")
    L.append("        Quantizer {\n          global_scale: U32[u11+1 | u11+2049 | u12+4097 | u16+8193] %d" % c.global_scale)
    L.append("          quant_lf: U32[16 | u5+1 | u8+1 | u16+1] %d\n        }" % c.quant_lf)
    L.append(blockctx_text(c))
    if c.lfcorr:
        cf, bx, bb, xl, bl = c.lfcorr
        L.append("        LfChannelCorrelation {\n          all_default: u1 false")
        L.append("          colour_factor: %s" % cf)
        L.append("          base_correlation_x: F16 %s\n          base_correlation_b: F16 %s" % (bx, bb))
        L.append("          x_factor_lf: u8 %d\n          b_factor_lf: u8 %d\n        }" % (xl, bl))
    else:
        L.append("        LfChannelCorrelation { all_default: u1 true }")
    L.append("        GlobalModular {\n          has_global_tree: u1 true")
    L.append("          MaTree {\n            $t %code { ctxs=6 hybrid=(4,2,0) map=[0*6] prefix }")
    L.append("            %symbols $t { 1:0 2:0 3:0 4:0 5:0 0:0 }\n          }")
    L.append("          $m %code { ctxs=1 hybrid=(4,2,0) }")
    if c.ec:
        r = random.Random(c.seed + 99)
        syms = []
        for i, u in enumerate(c.ec):
            ew, eh = cdiv(c.w, u), cdiv(c.h, u)
            assert ew <= 256 and eh <= 256
            syms.append("<Channel %d %dx%d>" % (i, ew, eh))
            syms += wrap([zz(r.randint(0, 255)) for _ in range(ew * eh)], "", 96).split("\n")
        L.append(modular_hdr("          "))
        L.append(sym_block(syms, "          "))
    L.append("        }")
    return "\n".join(L)


def modular_hdr(ind="        ", bad_transform=False):
    nt = ["  num_transforms: U32[0 | 1 | u4+2 | u8+18] 0"]
    if bad_transform:  # transform id 3 does not exist: the sub-stream fails to parse
        nt = ["  num_transforms: U32[0 | 1 | u4+2 | u8+18] 1", "  Transform { id: Val0123 3 }"]
    return "\n".join([ind + "GroupHeader {", ind + "  use_global_tree: u1 true",
                      ind + "  WPHeader { all_default: u1 true }"] + [ind + l for l in nt] + [ind + "}"])


def sym_block(lines, ind, code="$m", ctx=" ctx=0"):
    return ind + "%%symbols %s%s {\n" % (code, ctx) + "\n".join(ind + "  " + l for l in lines) + "\n" + ind + "}"


def val(f, i):
    return f(i) if callable(f) else f


def lfgroup_text(c, L, rect, gi=0):
    x0, y0, w8, h8 = rect
    rng = random.Random(c.seed * 7919 + 1 + gi)
    hs, vs = shifts(c)
    out = ["      LfCoefficients {\n        extra_precision: u2 %d" % c.extra_prec, modular_hdr(bad_transform=c.lf_bad)]
    if not c.lf_coef:
        out = []
    syms = []
    for ci, ch in enumerate([1, 0, 2]):
        cw, chh = w8 >> hs[ch], h8 >> vs[ch]
        syms.append("<Channel %d %dx%d>" % (ci, cw, chh))
        base = rng.randint(-c.lf_range, c.lf_range)
        vals = [zz(base + rng.randint(-3, 3) + (x + y)) for y in range(chh) for x in range(cw)]
        syms += wrap(vals, "", 96).split("\n")
    if c.lf_coef:
        out.append(sym_block(syms, "        "))
        out.append("      }")
    anchors = [a for a in L.raster() if x0 <= a[0] < x0 + w8 and y0 <= a[1] < y0 + h8]
    count = len(anchors)
    nb = ceil_log2(w8 * h8)
    ctw, cth = cdiv(w8, 8), cdiv(h8, 8)
    out.append("      HfMetadata {")
    if nb:
        out.append("        nb_blocks: u%d %d" % (nb, (count - 1) if c.nb_override is None else c.nb_override))
    out.append(modular_hdr(bad_transform=c.meta_bad))
    ms = ["<ytox %dx%d>" % (ctw, cth)]
    ms += wrap([zz(val(c.ytox, i)) for i in range(ctw * cth)], "", 96).split("\n")
    ms += ["<ytob %dx%d>" % (ctw, cth)]
    ms += wrap([zz(val(c.ytob, i)) for i in range(ctw * cth)], "", 96).split("\n")
    declared = count if c.nb_override is None else c.nb_override + 1
    ms += ["<acs %dx2>" % declared]
    ms += wrap([zz(a[2]) for a in anchors][:declared] + [0] * (declared - count), "", 96).split("\n")
    ms += wrap([zz(a[3]) for a in anchors][:declared] + [0] * (declared - count), "", 96).split("\n")
    ms += ["<epf %dx%d>" % (w8, h8)]
    ms += wrap([zz(val(c.sharp, i)) for i in range(w8 * h8)], "", 96).split("\n")
    out.append(sym_block(ms, "        "))
    out.append("      }")
    return "\n".join(out)


def dc_group_rects(c, w8, h8):
    return [(i * 256, j * 256, min(256, w8 - i * 256), min(256, h8 - j * 256))
            for j in range(cdiv(h8, 256)) for i in range(cdiv(w8, 256))]


def group_rects(c, w8, h8):
    xs, ys = cdiv(c.w, c.upsampling), cdiv(c.h, c.upsampling)
    gx, gy = cdiv(xs, 256), cdiv(ys, 256)
    return [(i * 32, j * 32, min(32, w8 - i * 32), min(32, h8 - j * 32)) for j in range(gy) for i in range(gx)]


def coef_symbols(c, L, rng, rect):
    x0, y0, rw, rh = rect
    syms = []
    hs, vs = shifts(c)
    for (x, y, s, qf) in L.raster():
        if not (x0 <= x < x0 + rw and y0 <= y < y0 + rh) or not (0 <= s < 27):
            continue
        cov = COVX[s] * COVY[s]
        size = cov * 64
        for ch in (1, 0, 2):
            if (x >> hs[ch]) << hs[ch] != x or (y >> vs[ch]) << vs[ch] != y:
                continue
            mx = min(c.nz(s, ch) if callable(c.nz) else c.nz, size - cov)
            n = rng.randint(0, mx) if mx > 0 else 0
            syms.append(n)
            if n:
                span = min(size - cov, max(n, 4 * n))
                k = 0
                for p in sorted(rng.sample(range(span), n)):
                    syms.extend([0] * (p - k))
                    syms.append(zz(rng.choice([1, -1, 2, -3, 5])))
                    k = p + 1
    return syms


def build(c):
    w8, h8 = frame_dims(c)
    if c.raw_anchors is not None:
        L = Layout(w8, h8)
        L.raster = lambda: c.raw_anchors
    else:
        L = c.layout if c.layout is not None else auto_layout(w8, h8, c.chooser, c.qf)
    nctx = (max(c.blockctx["map"]) + 1) if c.blockctx else 15
    nac = nctx * (37 + 458) * c.presets
    parts = [header_text(c), c.pre_frames, "  Frame {", frame_header_text(c)]
    rng = random.Random(c.seed)
    rects = group_rects(c, w8, h8)
    ng = len(rects)
    secs = [("lfg", "LfGlobal", lfglobal_text(c))]
    for gi, dr in enumerate(dc_group_rects(c, w8, h8)):
        secs.append(("lf%d" % gi, "LfGroup <group=%d>" % gi, lfgroup_text(c, L, dr, gi)))
    hg = []
    if c.dequant:
        hg += ["      DequantMatrices {\n        all_default: u1 false", c.dequant, "      }"]
    else:
        hg.append("      DequantMatrices { all_default: u1 true }")
    nb = ceil_log2(ng)
    if nb:
        hg.append("      num_hf_presets_minus_1: u%d %d" % (nb, c.presets - 1))
    else:
        assert c.presets == 1
    for p in range(c.passes):
        mask, otext = c.used_orders[p] if p < len(c.used_orders) else (0, "")
        hg.append("      HfPass <pass=%d> {" % p)
        hg.append("        used_orders: U32[95 | 19 | 0 | u13] 0x%x" % mask)
        if mask:
            hg.append(otext.replace("$o", "$o%d" % p))
        hg.append("        $ac%d %%code { ctxs=%d hybrid=(4,2,0) map=[0*%d] }\n      }" % (p, nac, nac))
    secs.append(("hfg", "HfGlobal", "\n".join(hg)))
    for p in range(c.passes):
        for g, rect in enumerate(rects):
            t = ["      HfCoefficients {"]
            if c.presets > 1:
                t.append("        hist_idx: u%d %d" % (ceil_log2(c.presets), c.hist_idx.get(g, 0)))
            syms = c.coef_raw.get((p, g))
            if syms is None:
                syms = coef_symbols(c, L, rng, rect)
            syms = list(syms) + list(c.coef_extra.get((p, g), []))
            t.append(sym_block(wrap(syms, "", 96).split("\n") if syms else [""], "        ", "$ac%d" % p))
            t.append("      }")
            secs.append(("pg%d_%d" % (p, g), "PassGroup <pass=%d group=%d>" % (p, g), "\n".join(t)))
    if c.passes == 1 and ng == 1:
        parts.append("    TOC { permuted: false align entry: =bytes($all) align }")
        parts.append("    $all All {\n" + "\n".join(s[2] for s in secs) + "\n      align\n    }")
    else:
        parts.append("    TOC {\n      permuted: false\n      align\n"
                     + "".join("      entry: =bytes($%s)\n" % s[0] for s in secs) + "      align\n    }")
        for s in secs:
            parts.append("    $%s %s {\n%s\n      align\n    }" % (s[0], s[1], s[2]))
    parts.append("  }\n}")
    return fixf16("\n".join(parts) + "\n")


def dc_frame_text(w8, h8, level=1, seed=3, lfdq=None, dims=None):
    """A modular LF frame (frame_type 1) holding the DC image of the next VarDCT frame.

    w8, h8: size in blocks of the frame it feeds (the DC image is w8 x h8 samples per channel)."""
    r = random.Random(seed)
    cw, ch = dims or (w8, h8)
    dq = ["        LfChannelDequantization { all_default: u1 true }"]
    if lfdq:
        dq = ["        LfChannelDequantization {\n          all_default: u1 false"] + \
             ["          m_lf_unscaled: F16 %s" % v for v in lfdq] + ["        }"]
    syms = []
    for c in range(3):
        syms.append("<Channel %d %dx%d>" % (c, cw, ch))
        syms += wrap([zz(r.randint(-300, 300) + 20 * x) for y in range(ch) for x in range(cw)], "", 96).split("\n")
    return "\n".join([
        "  Frame {", "    FrameHeader {", "      all_default: false", "      frame_type: 1", "      is_modular: true", "      flags: 0",
        "      upsampling: 1", "      group_size_shift: 2", "      Passes { num_passes: 1 }", "      dc_level: %d" % level,
        "      name_length: 0", "      LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 0 }",
        "      extensions: 0", "    }", "    TOC { permuted: false align entry: =bytes($dc) align }", "    $dc All {",
        "      LfGlobal {"] + dq + [
        "        GlobalModular {", "          has_global_tree: u1 true",
        "          MaTree {\n            $dt %code { ctxs=6 hybrid=(4,2,0) map=[0*6] prefix }",
        "            %symbols $dt { 1:0 2:0 3:0 4:0 5:0 0:0 }\n          }",
        "          $dm %code { ctxs=1 hybrid=(4,2,0) }",
        modular_hdr("          "), sym_block(syms, "          ", "$dm"), "        }", "      }", "      align", "    }", "  }"])


# --------------------------------------------------------- quant tables
def qt(mode, body=""):
    if not body:
        return "        QuantEncoding { mode: u3 %d }" % mode
    return "        QuantEncoding {\n          mode: u3 %d\n%s\n        }" % (mode, body)


def f16l(name, vals):
    return "\n".join("          %s: F16 %s" % (name, v) for v in vals)


def dct_params(bands, name="DctParams"):
    n = len(bands[0])
    L = ["          %s {" % name, "            num_distance_bands_minus_1: u4 %d" % (n - 1)]
    for ch in range(3):
        L += ["            distance_band: F16 %s" % v for v in bands[ch]]
    L.append("          }")
    return "\n".join(L)


def dequant_with(over):
    return "\n".join(over.get(i, qt(0)) for i in range(17))


def qt_id(w):
    return qt(1, "\n".join(f16l("idweight", r) for r in w))


def qt_dct2(w):
    return qt(2, "\n".join(f16l("dct2weight", r) for r in w))


def qt_dct4(mult, bnd):
    return qt(3, "\n".join(f16l("dct4multiplier", r) for r in mult) + "\n" + dct_params(bnd))


def qt_dct4x8(mult, bnd):
    return qt(4, f16l("dct4x8multiplier", mult) + "\n" + dct_params(bnd))


def qt_afv(w, bnd, bnd4):
    return qt(5, "\n".join(f16l("afv_weight", r) for r in w) + "\n" + dct_params(bnd) + "\n" + dct_params(bnd4, "DctParamsAfv4x4"))


def qt_dct(bnd):
    return qt(6, dct_params(bnd))


def qt_raw(den, tx, ty, fn=None, rng=None):
    """Raw table of 8*tx by 8*ty per channel; fn(c, x, y) gives the (positive) quantizer."""
    rng = rng or random.Random(5)
    fn = fn or (lambda c, x, y: 20 + 3 * c + (x + y) % 7 + rng.randint(0, 3))
    syms = []
    for c in range(3):
        syms.append("<Channel %d %dx%d>" % (c, 8 * tx, 8 * ty))
        syms += wrap([zz(fn(c, x, y)) for y in range(8 * ty) for x in range(8 * tx)], "", 96).split("\n")
    body = "          qtable_den: F16 %s\n" % den + modular_hdr("          ") + "\n" + sym_block(syms, "          ")
    return qt(7, body)


ID_W = [["1.0", "0.9", "0.8"], ["0.95", "0.85", "0.75"], ["1.1", "1.0", "0.7"]]
DCT2_W = [["0.9", "0.8", "0.7", "0.6", "0.5", "0.4"], ["1.0", "0.9", "0.8", "0.7", "0.6", "0.5"],
          ["0.5", "0.6", "0.7", "0.8", "0.9", "1.0"]]
DCT4_M = [["1.0", "1.2"], ["0.9", "1.1"], ["1.3", "0.8"]]
DCT4X8_M = ["1.0", "1.25", "0.8"]
AFV_W = [["0.9", "0.8", "0.7", "0.6", "0.5", "0.4", "0.3", "0.2", "0.1"],
         ["1.0", "0.9", "0.8", "0.7", "0.6", "0.5", "0.5", "0.5", "0.5"],
         ["0.5", "0.6", "0.7", "0.8", "0.9", "1.0", "0.25", "0.0", "1.0"]]


def bands(n, seed=0, first=50.0):
    r = random.Random(seed)
    return [["%g" % (first * r.choice([1.0, 2.0, 0.5]))] + ["%g" % r.choice([0.0, 0.5, -0.25, 1.0]) for _ in range(n - 1)]
            for _ in range(3)]


ORD_REP = {}
for _s in range(27):
    ORD_REP.setdefault(ORDER[_s], _s)

BIG_TO_SMALL = [24, 25, 26, 21, 22, 23, 18, 19, 20, 5, 10, 11, 4, 8, 9, 6, 7, 14, 15, 16, 17, 12, 13, 3, 2, 1, 0]


def orders(mask, seed=1, ends=None, extra_sym=None, bad_end=None, bad_lehmer=None, ans=False):
    """Text of the coefficient-order part of an HfPass; returns (mask, text).

    ends: max perm_end per class (default 6).  bad_end: class whose first channel gets an
    out-of-range perm_end; bad_lehmer: class whose first channel gets an out-of-range entry."""
    rng = random.Random(seed)
    syms = []
    for o in range(13):
        if not mask & (1 << o):
            continue
        rep = ORD_REP[o]
        llf = COVX[rep] * COVY[rep]
        size, skip = 64 * llf, llf
        for ch in range(3):
            syms.append("<CoeffOrder order=%d c=%d>" % (o, ch))
            if bad_end == o and ch == 0:
                syms.append(str(size - skip + 1))
                continue
            n = rng.randint(0, ends or 6)
            n = min(n, size - skip)
            if bad_lehmer == o and ch == 0:
                syms.append(str(max(n, 1)))
                syms.append(str(size - skip))  # first entry must be < size - skip
                syms += ["0"] * (max(n, 1) - 1)
                continue
            syms.append(str(n))
            for i in range(n):
                syms.append(str(rng.randint(0, size - skip - i - 1)))
    if extra_sym is not None:
        syms.append(str(extra_sym))
    return mask, "        $o %%code { ctxs=8 hybrid=(0,0,0) map=[0*8]%s }\n" % ("" if ans else " prefix") + sym_block(syms, "        ", "$o") 


def mix_chooser(offset=0, skip=()):
    order = [x for x in BIG_TO_SMALL if x not in skip]
    return lambda x, y, n: [order[(i + n + offset) % len(order)] for i in range(len(order))]


def write(outdir, name, purpose, text):
    path = os.path.join(outdir, name + ".jxlt")
    expect = "PENDING"
    if os.path.exists(path):
        for line in open(path):
            if line.startswith("# expect: "):
                expect = line[len("# expect: "):].strip()
                break
    with open(path, "w") as f:
        f.write("# expect: %s\n# purpose: %s\n" % (expect, purpose))
        f.write(text)


def rnd_qf(seed, lo=5, hi=120):
    r = random.Random(seed)
    return lambda i: r.randint(lo, hi)


def rnd_sharp(seed):
    r = random.Random(seed)
    return lambda i: r.randint(0, 7)


def cases(out):
    n = [0]
    made = []

    pruned = {"quantizer_scale_2048", "quantizer_scale_8193", "quantizer_lf_17", "quantizer_lf_257", "size_8x8", "size_65x3",
              "ycc_all_mode1", "ycc_cb_full_v", "ycc_mixed_231", "cenc_gray_gamma", "quant_dct8_bands2", "quant_dct8_bands3"}

    def emit(name, purpose, cfg):
        if name in pruned:  # redundant with a sibling case (same code paths)
            return
        write(out, name, purpose, cfg if isinstance(cfg, str) else build(cfg))
        made.append(name)

    D = dequant_with

    # ---------------------------------------------------------------- AC strategies
    for s in range(27):
        cx, cy = COVX[s], COVY[s]
        w, h = max(16, cx * 8), max(16, cy * 8)
        if cx * cy <= 4:
            w, h = 32, 16
        c = Cfg(w=w, h=h, chooser=uniform(s), nz=3, seed=100 + s, qf=lambda i: 30 + 5 * (i % 7))
        emit("acs_%02d_%s" % (s, NAMES[s]), "VarDCT image tiled with %s blocks and a few nonzero HF coefficients" % NAMES[s].upper(), c)
    emit("acs_mix_all_256", "256x256 image (one group) mixing all 27 AC strategies, random quant field, sharpness and CfL tiles",
         Cfg(w=256, h=256, chooser=mix_chooser(), nz=4, seed=7, qf=rnd_qf(1), sharp=rnd_sharp(2),
             ytox=lambda i: (i * 37) % 41 - 20, ytob=lambda i: (i * 11) % 31 - 15))
    emit("acs_mix_small_96", "96x96 image mixing the small AC strategies (DCT8, IDENTITY, DCT2x2/4x4, 4x8, 8x4, AFV, 16x8, 8x16, 16x16)",
         Cfg(w=96, h=96, chooser=mix_chooser(3, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20, 5, 10, 11, 8, 9]), nz=5, seed=8,
             qf=rnd_qf(3), sharp=rnd_sharp(4)))
    emit("acs_unaligned_dct16", "valid: a DCT16x16 block anchored at an odd block column (libjxl checks no alignment)",
         Cfg(w=32, h=16, raw_anchors=[(0, 0, 0, 40), (1, 0, 4, 40), (3, 0, 0, 40), (0, 1, 0, 40), (3, 1, 0, 40)]))
    emit("acs_unaligned_dct32", "valid: DCT32x32 anchored at (1,1) inside a 40x40 image, surrounded by DCT8 blocks",
         Cfg(w=40, h=40, chooser=lambda x, y, n: 5 if (x, y) == (1, 1) else 0))
    emit("acs_nb_blocks_surplus", "valid: HfMetadata declares more blocks than the layout uses (extra entries ignored)",
         Cfg(w=16, h=16, nb_override=3))

    # ---------------------------------------------------------------- invalid layouts
    emit("acsinv_overlap", "dec_modular.cc: Invalid AC strategy: block overlap (a DCT16x16 placed over an earlier tall block)",
         Cfg(w=24, h=24, raw_anchors=[(0, 0, 0, 40), (1, 0, 6, 40), (2, 0, 0, 40), (0, 1, 4, 40)]))
    emit("acsinv_x_overflow_image", "dec_modular.cc: Invalid AC strategy, x overflow (DCT32x32 in a 16x16 image)",
         Cfg(w=16, h=16, raw_anchors=[(0, 0, 5, 40)]))
    emit("acsinv_y_overflow_image", "dec_modular.cc: Invalid AC strategy, y overflow (DCT16x16 on the last block row)",
         Cfg(w=24, h=16, raw_anchors=[(0, 0, 0, 40), (1, 0, 0, 40), (2, 0, 0, 40), (0, 1, 4, 40)]))
    emit("acsinv_x_overflow_group", "dec_modular.cc: x overflow past the 32-block AC group edge although inside the image (264x16)",
         Cfg(w=264, h=16, raw_anchors=[(x, 0, 0, 40) for x in range(31)] + [(31, 0, 4, 40)]))
    emit("acsinv_y_overflow_group", "dec_modular.cc: y overflow past the AC group edge although inside the image (8x264)",
         Cfg(w=16, h=264, raw_anchors=[(x, y, 0, 40) for y in range(31) for x in range(2)] + [(0, 31, 4, 40)]))
    emit("acsinv_strategy_27", "dec_modular.cc: Invalid AC strategy (raw id 27 is the first unassigned value)",
         Cfg(w=16, h=16, raw_anchors=[(0, 0, 27, 40)]))
    emit("acsinv_strategy_negative", "dec_modular.cc: Invalid AC strategy (raw id -1)",
         Cfg(w=16, h=16, raw_anchors=[(0, 0, -1, 40)]))
    emit("acsinv_too_few_blocks", "dec_modular.cc: Corrupted stream (nb_blocks smaller than the number of anchors)",
         Cfg(w=16, h=16, nb_override=1))
    emit("acsinv_sharpness_8", "dec_modular.cc: Corrupted sharpness field (EPF sharpness 8 >= kEpfSharpEntries)",
         Cfg(w=16, h=16, sharp=lambda i: 8 if i == 2 else 0))
    emit("acsinv_sharpness_negative", "dec_modular.cc: Corrupted sharpness field (negative EPF sharpness)",
         Cfg(w=16, h=16, sharp=lambda i: -1 if i == 1 else 0))
    emit("acsinv_big_block_subsampled", "dec_modular.cc: AC strategy not compatible with chroma subsampling (DCT16x16 in 4:2:0 YCbCr)",
         Cfg(w=32, h=32, xyb=False, ycbcr=True, modes=(0, 1, 0), chooser=uniform(4)))

    # ---------------------------------------------------------------- quant field
    emit("qf_zero", "valid: quant field 0 everywhere (stored as raw_quant_field 1)", Cfg(w=32, h=32, qf=lambda i: 0))
    emit("qf_negative_clamped", "valid: negative quant field values are clamped to 0", Cfg(w=32, h=32, qf=lambda i: -7))
    emit("qf_max", "valid: quant field 255 (the maximum; raw 256)", Cfg(w=32, h=32, qf=lambda i: 255))
    emit("qf_over_range_clamped", "valid: quant field values above 255 are clamped (dec_modular.cc std::min(kQuantMax - 1, ..))",
         Cfg(w=32, h=32, qf=lambda i: 1000 + i))
    emit("qf_mixed_blocks", "valid: wide range of quant field values over mixed block sizes", Cfg(w=64, h=64, chooser=mix_chooser(5, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20]),
         qf=rnd_qf(9, 0, 255), seed=11))

    # ---------------------------------------------------------------- quantizer / LF
    for gs, name in [(1, "min"), (2048, "2048"), (2049, "2049"), (4097, "4097"), (8193, "8193"), (65536, "max")]:
        emit("quantizer_scale_%s" % name, "valid: global_scale=%d (U32 selector coverage), quant_lf=16" % gs,
             Cfg(w=24, h=24, global_scale=gs, nz=4, seed=gs % 97))
    for ql in [1, 17, 256, 257, 65536]:
        emit("quantizer_lf_%d" % ql, "valid: quant_lf=%d" % ql, Cfg(w=24, h=24, quant_lf=ql, global_scale=300 + ql % 50))
    emit("lfdq_custom", "valid: custom LfChannelDequantization (m_x/y/b_lf_unscaled = 1/8, 1/16, 1/32 x 128 ... )",
         Cfg(w=24, h=24, lfdq=["0.5", "0.25", "2.0"]))
    emit("lfdq_zero", "quant_weights.cc: Invalid dc_quant: coefficient is too small (zero m_lf_unscaled)",
         Cfg(w=24, h=24, lfdq=["0.5", "0.0", "2.0"]))
    emit("lfdq_negative", "quant_weights.cc: Invalid dc_quant: coefficient is too small (negative m_lf_unscaled)",
         Cfg(w=24, h=24, lfdq=["0.5", "0.25", "-2.0"]))
    emit("lfdq_tiny", "quant_weights.cc: Invalid dc_quant: smallest F16 subnormal / 128 is below the 1e-8 limit",
         Cfg(w=24, h=24, lfdq=["0.5", "0x0001", "2.0"]))
    emit("lfdq_small_ok", "valid: m_lf_unscaled = 2^-14 (/128 = 4.7e-7, just above the 1e-8 limit)",
         Cfg(w=24, h=24, lfdq=["0.5", "0x0400", "2.0"]))
    emit("lfdq_nan", "F16 NaN in m_lf_unscaled (fields.cc: F16 infinity or NaN are not supported)", Cfg(w=24, h=24, lfdq=["0.5", "0x7e00", "2.0"]))
    for k, v in [(0, 0), (1, 7)]:
        emit("qm_scale_x%d_b%d" % (v, k), "valid: x_qm_scale=%d b_qm_scale=%d" % (v, k),
             Cfg(w=24, h=24, x_qm=v, b_qm=k, nz=4, seed=21 + v))
    for ef in [1, 2, 3]:
        emit("lf_extra_precision_%d" % ef, "valid: LfCoefficients extra_precision=%d (LF scaled by 1/%d)" % (ef, 1 << ef),
             Cfg(w=24, h=24, extra_prec=ef))

    # ---------------------------------------------------------------- chroma from luma
    emit("cfl_tiles", "valid: per-tile ytox/ytob correlation over a 128x128 image (4 tiles of 64x64)",
         Cfg(w=128, h=128, ytox=lambda i: [-20, 0, 33, 127][i % 4], ytob=lambda i: [5, -90, 0, -128][i % 4], nz=3, seed=31))
    emit("cfl_clamped", "valid: ytox/ytob outside int8 are clamped (ConvertPlaneAndClamp)",
         Cfg(w=128, h=64, ytox=lambda i: [5000, -5000][i % 2], ytob=lambda i: [-300, 300][i % 2], nz=3, seed=32))
    emit("cfl_lf_custom", "valid: custom LfChannelCorrelation (colour_factor 256, base x -0.5, base b 0.75, lf factors 200/50)",
         Cfg(w=48, h=48, lfcorr=("U32[84 | 256 | u8+2 | u16+258] 256", "-0.5", "0.75", 200, 50), nz=3, seed=33))
    emit("cfl_lf_factor_small", "valid: colour_factor 5 (u8+2 distribution), base correlations 0",
         Cfg(w=48, h=48, lfcorr=("U32[84 | 256 | u8+2 | u16+258] 5", "0", "0", 0, 255), nz=3, seed=34))
    emit("cfl_lf_factor_big", "valid: colour_factor 1258 (u16+258 distribution), base correlations at +-4 (the limit)",
         Cfg(w=48, h=48, lfcorr=("U32[84 | 256 | u8+2 | u16+258] 1258", "4.0", "-4.0", 1, 2), nz=3, seed=35))
    emit("cfl_lf_default_explicit", "valid: LfChannelCorrelation not all_default but with default values (84, 0, 1, 127/... )",
         Cfg(w=48, h=48, lfcorr=("U32[84 | 256 | u8+2 | u16+258] 84", "0", "1.0", 127, 127), nz=3, seed=36))
    emit("cflinv_base_x_range", "chroma_from_luma.cc: Base X correlation is out of range (4.5 > 4)",
         Cfg(w=24, h=24, lfcorr=("U32[84 | 256 | u8+2 | u16+258] 84", "4.5", "0", 127, 127)))
    emit("cflinv_base_b_range", "chroma_from_luma.cc: Base B correlation is out of range (-5 < -4)",
         Cfg(w=24, h=24, lfcorr=("U32[84 | 256 | u8+2 | u16+258] 84", "0", "-5.0", 127, 127)))
    # ---------------------------------------------------------------- dequant matrices
    emit("quant_all_library", "valid: DequantMatrices not all_default, but all 17 tables use mode Library",
         Cfg(w=32, h=32, chooser=mix_chooser(0, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20]), dequant=D({}), nz=3, seed=41))
    emit("quant_id", "valid: IDENTITY table custom, mode ID (3x3 weights per channel)",
         Cfg(w=32, h=32, chooser=cycle([1, 0]), dequant=D({1: qt_id(ID_W)}), nz=4, seed=42))
    emit("quant_dct2", "valid: DCT2x2 table custom, mode DCT2 (6 weights per channel)",
         Cfg(w=32, h=32, chooser=cycle([2, 0]), dequant=D({2: qt_dct2(DCT2_W)}), nz=4, seed=43))
    emit("quant_dct4", "valid: DCT4x4 table custom, mode DCT4 (multipliers + distance bands)",
         Cfg(w=32, h=32, chooser=cycle([3, 0]), dequant=D({3: qt_dct4(DCT4_M, bands(6, 1))}), nz=4, seed=44))
    emit("quant_dct4x8", "valid: DCT4x8/8x4 table custom, mode DCT4X8",
         Cfg(w=32, h=32, chooser=cycle([12, 13, 0]), dequant=D({9: qt_dct4x8(DCT4X8_M, bands(4, 2))}), nz=4, seed=45))
    emit("quant_afv", "valid: AFV table custom, mode AFV (9 weights per channel + two DCT parameter sets)",
         Cfg(w=32, h=32, chooser=cycle([14, 15, 16, 17]), dequant=D({10: qt_afv(AFV_W, bands(5, 3), bands(3, 4))}), nz=4, seed=46))
    for nb in [1, 2, 3, 8, 16]:
        emit("quant_dct8_bands%d" % nb, "valid: DCT8 table in mode DCT with %d distance bands" % nb,
             Cfg(w=24, h=24, dequant=D({0: qt_dct(bands(nb, nb))}), nz=6, seed=50 + nb))
    for t, strategies, wh in [(4, [4], (32, 32)), (5, [5], (32, 32)), (6, [6, 7], (32, 32)), (7, [8, 9], (32, 32)),
                              (8, [10, 11], (64, 32)), (11, [18], (64, 64)), (12, [19, 20], (128, 64)),
                              (13, [21], (128, 128)), (14, [22, 23], (256, 128)), (15, [24], (256, 256)),
                              (16, [25, 26], (256, 256))]:
        emit("quant_dct_table%d" % t, "valid: quant table %d (%s) custom in mode DCT with %d bands" % (
            t, "/".join(NAMES[x].upper() for x in strategies), 3 + t % 5),
             Cfg(w=wh[0], h=wh[1], chooser=cycle(strategies), dequant=D({t: qt_dct(bands(3 + t % 5, t))}), nz=3, seed=60 + t))
    emit("quant_raw_small", "valid: RAW tables (modular-coded 8x8 per channel) for the tables of DCT8, IDENTITY, DCT2x2, DCT4x4, 4x8, AFV",
         Cfg(w=48, h=32, chooser=cycle([0, 1, 2, 3, 12, 14]), nz=4, seed=70,
             dequant=D({0: qt_raw("0.001", 1, 1), 1: qt_raw("0.002", 1, 1), 2: qt_raw("0.004", 1, 1), 3: qt_raw("0.0005", 1, 1),
                        9: qt_raw("0.001", 1, 1), 10: qt_raw("0.001", 1, 1)})))
    emit("quant_raw_large", "valid: RAW tables for DCT16x16 (16x16), DCT32x32 (32x32), DCT16x8 (16x8 per channel) and DCT32x8",
         Cfg(w=64, h=64, chooser=cycle([4, 5, 6, 8]), nz=4, seed=71,
             dequant=D({4: qt_raw("0.001", 2, 2), 5: qt_raw("0.001", 4, 4), 6: qt_raw("0.001", 1, 2), 7: qt_raw("0.001", 1, 4)})))
    allmix = {0: qt_dct(bands(6, 1)), 1: qt_id(ID_W), 2: qt_dct2(DCT2_W), 3: qt_dct4(DCT4_M, bands(5, 2)),
              4: qt_dct(bands(7, 3)), 5: qt_dct(bands(2, 4)), 6: qt_dct(bands(9, 5)), 7: qt_dct(bands(12, 6)),
              8: qt_dct(bands(4, 7)), 9: qt_dct4x8(DCT4X8_M, bands(8, 8)), 10: qt_afv(AFV_W, bands(6, 9), bands(4, 10)),
              11: qt_dct(bands(5, 11)), 12: qt_dct(bands(6, 12)), 13: qt_dct(bands(3, 13)), 14: qt_dct(bands(10, 14)),
              15: qt_dct(bands(16, 15)), 16: qt_dct(bands(13, 16))}
    emit("quant_all_custom_256", "valid: all 17 quant tables custom (ID, DCT2, DCT4, DCT4X8, AFV, DCT with 2..16 bands) on a 256x256 image mixing all strategies",
         Cfg(w=256, h=256, chooser=mix_chooser(), dequant=D(allmix), nz=3, seed=72, qf=rnd_qf(5)))
    # invalid tables
    emit("quantinv_id_zero", "quant_weights.cc: ID Quantizer is too small (idweight 0)",
         Cfg(w=16, h=16, dequant=D({1: qt_id([["1.0", "0.0", "1.0"], ID_W[1], ID_W[2]])})))
    emit("quantinv_dct2_zero", "quant_weights.cc: Quantizer is too small (dct2weight 0)",
         Cfg(w=16, h=16, dequant=D({2: qt_dct2([DCT2_W[0], DCT2_W[1], ["1.0", "1.0", "1.0", "1.0", "0.0", "1.0"]])})))
    emit("quantinv_dct4_mult_zero", "quant_weights.cc: DCT4 multiplier is too small",
         Cfg(w=16, h=16, dequant=D({3: qt_dct4([["1.0", "0.0"], DCT4_M[1], DCT4_M[2]], bands(4, 1))})))
    emit("quantinv_dct4x8_mult_zero", "quant_weights.cc: DCT4X8 multiplier is too small",
         Cfg(w=16, h=16, dequant=D({9: qt_dct4x8(["1.0", "1.0", "0.0"], bands(4, 1))})))
    emit("quantinv_dct4x8_seed_zero", "quant_weights.cc: Distance band seed is too small (DecodeDctParams of DCT4X8)",
         Cfg(w=16, h=16, dequant=D({9: qt_dct4x8(DCT4X8_M, [["0.0", "1.0"], ["1.0", "1.0"], ["1.0", "1.0"]])})))
    emit("quant_dct_seed_subnormal", "valid: distance band seed at the smallest F16 subnormal (6e-8, just above the 1e-8 limit)",
         Cfg(w=16, h=16, dequant=D({0: qt_dct([["1.0", "1.0"], ["0x0001", "1.0"], ["1.0", "1.0"]])})))
    emit("quantinv_dct_seed_negative", "quant_weights.cc: Distance band seed is too small (negative seed)",
         Cfg(w=16, h=16, dequant=D({0: qt_dct([["-1.0", "1.0"], ["1.0", "1.0"], ["1.0", "1.0"]])})))
    emit("quantinv_afv_seed_zero", "quant_weights.cc: Distance band seed is too small (second DctParams of AFV, the 4x4 set)",
         Cfg(w=16, h=16, dequant=D({10: qt_afv(AFV_W, bands(4, 1), [["1.0"], ["0.0"], ["1.0"]])})))
    for t, mode, nm in [(4, 1, "id"), (5, 2, "dct2"), (6, 3, "dct4"), (7, 4, "dct4x8"), (11, 5, "afv")]:
        emit("quantinv_mode_%s_on_large_table" % nm,
             "quant_weights.cc: Invalid mode (mode %d is only allowed for single-block tables, here table %d)" % (mode, t),
             Cfg(w=16, h=16, dequant=D({t: qt(mode)})))
    emit("quantinv_raw_den_zero", "quant_weights.cc: Invalid qtable_den (zero) -> modular DecodeQuantTable",
         Cfg(w=16, h=16, dequant=D({0: qt_raw("0.0", 1, 1)})))
    emit("quantinv_raw_den_negative", "modular DecodeQuantTable: Invalid qtable_den: value too small (negative)",
         Cfg(w=16, h=16, dequant=D({0: qt_raw("-0.5", 1, 1)})))
    emit("quantinv_raw_value_zero", "dec_modular.cc: Invalid raw quantization table (a zero entry)",
         Cfg(w=16, h=16, dequant=D({0: qt_raw("0.001", 1, 1, lambda c, x, y: 0 if (c, x, y) == (2, 7, 7) else 5)})))
    emit("quantinv_raw_value_negative", "dec_modular.cc: Invalid raw quantization table (a negative entry)",
         Cfg(w=16, h=16, dequant=D({0: qt_raw("0.001", 1, 1, lambda c, x, y: -3 if (c, x, y) == (0, 0, 0) else 5)})))
    emit("quantinv_raw_weight_tiny", "quant_weights.cc: Invalid quantization table (computed weight 1/(den*q) < 1e-8)",
         Cfg(w=16, h=16, dequant=D({0: qt_raw("0x7bff", 1, 1, lambda c, x, y: 400000)})))
    emit("quantinv_bands_underflow_used", "quant_weights.cc: Invalid distance bands (computed: bands decay below 1e-8) with DCT16x16 in use",
         Cfg(w=32, h=32, chooser=uniform(4), dequant=D({4: qt_dct([["1.0", "-60000.0", "-60000.0", "-60000.0"]] * 3)})))
    emit("quant_bands_underflow_unused", "valid: a quant table whose distance bands underflow is not computed when no block uses it",
         Cfg(w=32, h=32, chooser=uniform(0), dequant=D({4: qt_dct([["1.0", "-60000.0", "-60000.0", "-60000.0"]] * 3)})))
    emit("quantinv_afv_bands_zero_used", "quant_weights.cc: Invalid AFV bands (computed: afv_weights[5] = 0) with AFV in use",
         Cfg(w=32, h=32, chooser=uniform(14), dequant=D({10: qt_afv([r[:5] + ["0.0"] + r[6:] for r in AFV_W], bands(4, 1), bands(3, 2))})))
    emit("quantinv_afv_bands_underflow_used", "quant_weights.cc: Invalid AFV bands (computed: afv band product underflows)",
         Cfg(w=32, h=32, chooser=uniform(15),
             dequant=D({10: qt_afv([r[:5] + ["1.0", "-60000.0", "-60000.0", "-60000.0"] for r in AFV_W], bands(4, 1), bands(3, 2))})))
    emit("quant_afv_bad_unused", "valid: AFV table with invalid computed bands is fine when AFV blocks are absent",
         Cfg(w=32, h=32, chooser=uniform(0), dequant=D({10: qt_afv([r[:5] + ["0.0"] + r[6:] for r in AFV_W], bands(4, 1), bands(3, 2))})))
    # ---------------------------------------------------------------- block context map
    r = random.Random(77)
    emit("ctxmap_qf_thresholds", "valid: HF block context map with two qf thresholds (10, 40) and an 8-cluster simple context map",
         Cfg(w=64, h=64, blockctx=dict(qf=[10, 40], map=[r.randint(0, 7) for _ in range(3 * 13 * 3)]), nz=4, seed=81,
             chooser=mix_chooser(2, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20]), qf=rnd_qf(6, 1, 90)))
    emit("ctxmap_lf_thresholds", "valid: LF thresholds (1, 2 and 0 per channel) selecting among 6 DC contexts; simple context map",
         Cfg(w=64, h=64, blockctx=dict(lf=[[20], [-5, 5], []], map=[r.randint(0, 7) for _ in range(3 * 13 * 6)]), nz=4, seed=82,
             lf_range=30))
    emit("ctxmap_lf_and_qf_entropy", "valid: 3x1x1 LF thresholds x 3 qf thresholds with an entropy-coded context map (MTF), 12 clusters",
         Cfg(w=64, h=64, blockctx=dict(lf=[[0], [0], [0]], qf=[30, 60, 100], entropy=True, mtf=True,
                                       map=[r.randint(0, 11) for _ in range(3 * 13 * 8 * 4)]), nz=4, seed=83,
             qf=rnd_qf(7, 5, 120), chooser=mix_chooser(1, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20])))
    emit("ctxmap_entropy_no_mtf", "valid: entropy-coded block context map without MTF, 16 clusters (the maximum)",
         Cfg(w=48, h=48, blockctx=dict(qf=[20], entropy=True, mtf=False, map=[(i % 16) for i in range(3 * 13 * 2)]), nz=3, seed=84))
    emit("ctxmap_single_cluster", "valid: explicit block context map with a single context (nbits=0)",
         Cfg(w=32, h=32, blockctx=dict(map=[0] * 39), nz=3, seed=85))
    emit("ctxmap_max_dc_contexts", "valid: LF thresholds 3/3/3 give 64 DC contexts, the maximum (map of 2496 entries, entropy coded)",
         Cfg(w=32, h=32, blockctx=dict(lf=[[-20, 0, 20], [-10, 0, 10], [-5, 0, 5]], entropy=True, mtf=True,
                                       map=[(i * 7 // 13) % 9 for i in range(3 * 13 * 64)]), nz=3, seed=86))
    emit("ctxmapinv_too_many_contexts", "entropy_coder.cc: Invalid block context map: too many distinct contexts (17 clusters)",
         Cfg(w=16, h=16, blockctx=dict(entropy=True, map=list(range(17)) + [0] * (39 - 17))))
    emit("ctxmapinv_too_big", "entropy_coder.cc: Invalid block context map: too big (64 DC contexts x 2 qf buckets > 64)",
         Cfg(w=16, h=16, blockctx=dict(lf=[[-20, 0, 20], [-10, 0, 10], [-5, 0, 5]], qf=[10], entropy=True,
                                       map=[0] * (3 * 13 * 128))))
    emit("ctxmapinv_too_big_lf", "entropy_coder.cc: too big (15 thresholds on two channels: 16*16 DC contexts)",
         Cfg(w=16, h=16, blockctx=dict(lf=[list(range(15)), list(range(15)), []], entropy=True, map=[0] * 39)))

    # ---------------------------------------------------------------- loop filters
    mixsmall = mix_chooser(4, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20])
    for it in [0, 1, 2, 3]:
        emit("epf_iters%d_mixed" % it, "valid: EPF with %d iteration(s), gaborish on, random per-block sharpness, mixed block sizes" % it,
             Cfg(w=64, h=64, epf=it, chooser=mixsmall, qf=rnd_qf(10, 3, 100), sharp=rnd_sharp(11), seed=90 + it, nz=4))
    emit("epf_gab_off", "valid: EPF 2 iterations without gaborish", Cfg(w=48, h=48, gab=False, epf=2, sharp=rnd_sharp(12), seed=95))
    emit("epf_off_gab_off", "valid: neither EPF nor gaborish (LoopFilter not all_default)", Cfg(w=48, h=48, gab=False, epf=0, seed=96))
    emit("loopfilter_default", "valid: LoopFilter all_default (gaborish on, EPF 2 iterations)", Cfg(w=48, h=48, loop_default=True, seed=97))
    emit("gab_custom", "valid: custom gaborish weights per channel, EPF off",
         Cfg(w=48, h=48, gab_custom=["0.1", "0.0625", "0.2", "0.1", "-0.03125", "0.05"], epf=0, seed=98))
    emit("epf_sharp_lut", "valid: custom EPF sharpness LUT (8 entries), 2 iterations",
         Cfg(w=48, h=48, epf=2, epf_sharp=["0", "0.125", "0.25", "0.5", "1.0", "2.0", "4.0", "0.0625"], sharp=rnd_sharp(13), seed=99))
    emit("epf_weights_custom", "valid: custom EPF channel scales and pass 1/2 zero flush, 3 iterations",
         Cfg(w=48, h=48, epf=3, epf_weight=["40.0", "5.0", "3.5", "0.25", "0.5"], sharp=rnd_sharp(14), seed=100))
    emit("epf_sigma_custom", "valid: custom EPF sigma parameters (quant_mul, pass0/pass2 sigma scale, border SAD mul)",
         Cfg(w=48, h=48, epf=3, epf_sigma=["0.5", "0.9", "1.5", "2.0"], sharp=rnd_sharp(15), seed=101))
    emit("epf_all_custom_extreme", "valid: all EPF parameters custom with extreme values (zero scales, negative multipliers)",
         Cfg(w=48, h=48, epf=2, epf_sharp=["0"] * 8, epf_weight=["0", "0", "0", "0", "0"], epf_sigma=["0", "0", "0", "-1.0"],
             sharp=rnd_sharp(16), seed=102))

    # ---------------------------------------------------------------- passes
    emit("pass_2", "valid: 2 passes (num_downsample 0, shift 0), AC split across passes", Cfg(w=48, h=48, passes=2, nz=5, seed=110, chooser=mixsmall))
    emit("pass_3_progressive", "valid: 3 passes with shifts 1,0 and downsample 4,2 / last_pass 0,1 (like cjxl --progressive_ac)",
         Cfg(w=48, h=48, passes=3, pass_shift=[1, 0], downsample=[4, 2], last_pass=[0, 1], nz=6, seed=111, chooser=mixsmall))
    emit("pass_4_shifts", "valid: 4 passes with shifts 3,2,1 and no downsampling entries",
         Cfg(w=32, h=32, passes=4, pass_shift=[3, 2, 1], nz=5, seed=112))
    emit("pass_11_max", "valid: 11 passes (the maximum), num_downsample 3 with downsample 8,4,2 and last_pass 0,3,6",
         Cfg(w=24, h=24, passes=11, pass_shift=[0, 1, 2, 3, 0, 1, 2, 3, 0, 1], downsample=[8, 4, 2], last_pass=[0, 3, 6], nz=2, seed=113))
    emit("pass_downsample_count_max", "valid: num_downsample equal to num_passes (3 of 3), via the u1+3 distribution value 3",
         Cfg(w=24, h=24, passes=3, pass_shift=[0, 0], downsample=[4, 2, 1], last_pass=[0, 1, 2], nz=2, seed=114))
    emit("pass_orders_per_pass", "valid: 3 passes, each with a different set of custom coefficient orders (classes 0 | 1,4 | 2,3,5)",
         Cfg(w=48, h=48, passes=3, pass_shift=[1, 0], used_orders=[orders(0x1, 1), orders(0x12, 2), orders(0x2c, 3)],
             chooser=mix_chooser(0, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20]), nz=5, seed=115))
    emit("passinv_downsample_gt_passes", "frame_header.cc: num_downsample > num_passes", Cfg(w=16, h=16, passes=2, pass_shift=[0], downsample=[2, 2, 2], last_pass=[0, 0, 0]))
    emit("passinv_last_pass_oob", "frame_header.cc: last_pass >= num_passes", Cfg(w=16, h=16, passes=2, pass_shift=[0], downsample=[2], last_pass=[2]))
    emit("passinv_downsample_not_decreasing", "frame_header.cc: downsample sequence should be decreasing (2 then 4)",
         Cfg(w=16, h=16, passes=3, pass_shift=[0, 0], downsample=[2, 4], last_pass=[0, 1]))
    emit("passinv_last_pass_not_increasing", "frame_header.cc: last_pass sequence should be increasing (1 then 1)",
         Cfg(w=16, h=16, passes=3, pass_shift=[0, 0], downsample=[4, 2], last_pass=[1, 1]))
    emit("hfpresets_2groups", "valid: 2 HF histogram presets over 2 AC groups (264x24), group 1 selects preset 1",
         Cfg(w=264, h=24, presets=2, hist_idx={0: 0, 1: 1}, nz=3, seed=120))
    emit("hfpresets_3groups_4", "valid: 4 HF presets over 3 AC groups (528x24), selectors 3,0,2", 
         Cfg(w=528, h=24, presets=4, hist_idx={0: 3, 1: 0, 2: 2}, nz=3, seed=121))
    emit("hfpresetsinv_selector_oob", "dec_group.cc: Invalid histogram selector (3 presets, selector 3 fits the 2 bits but is out of range)",
         Cfg(w=528, h=24, presets=3, hist_idx={0: 0, 1: 1, 2: 3}, nz=3, seed=122))
    emit("multigroup_2x2", "valid: 2x2 AC groups (300x300) with mixed blocks, two passes", Cfg(w=300, h=300, passes=2, pass_shift=[1], nz=3, seed=123, chooser=mixsmall))
    # ---------------------------------------------------------------- coefficient orders
    allbig = mix_chooser(0)
    emit("order_all_classes_256", "valid: custom coefficient orders for all 13 order classes (used_orders=0x1fff) on a 256x256 image with every strategy",
         Cfg(w=256, h=256, chooser=allbig, used_orders=[orders(0x1fff, 5, ends=8)], nz=4, seed=130, qf=rnd_qf(2)))
    emit("order_dct8_only", "valid: custom order for DCT8 only (used_orders=1), explicit U32 selector 3 (u13) value",
         Cfg(w=24, h=24, used_orders=[orders(0x1, 6, ends=40)], nz=8, seed=131))
    emit("order_small_classes", "valid: custom orders for IDENTITY-class, DCT16x16, 16x8, 4x8-class blocks (0x16, 0x1 ... )",
         Cfg(w=64, h=64, used_orders=[orders(0x4f, 7)], chooser=mix_chooser(0, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20, 5, 10, 11, 8, 9]),
             nz=6, seed=132))
    emit("order_full_permutation", "valid: DCT8 order with the maximal perm_end (63 = size - skip) over a Lehmer code",
         Cfg(w=16, h=16, used_orders=[orders(0x1, 8, ends=63)], nz=6, seed=133))
    emit("orderinv_end_too_large", "coeff_order.cc: Invalid permutation size (perm_end 64 > size - skip for the DCT8 order)",
         Cfg(w=16, h=16, used_orders=[orders(0x1, 9, bad_end=0)]))
    emit("orderinv_lehmer_entry", "coeff_order.cc: Invalid lehmer code (first entry 63 >= size - skip - 0)",
         Cfg(w=16, h=16, used_orders=[orders(0x1, 10, bad_lehmer=0)]))
    emit("orderinv_ans_final_state", "coeff_order.cc: Invalid ANS stream (an unread trailing symbol leaves the final state wrong)",
         Cfg(w=16, h=16, used_orders=[orders(0x1, 11, extra_sym=5, ans=True)]))
    # ---------------------------------------------------------------- YCbCr / non-XYB
    for m, nm in [((0, 0, 0), "444"), ((0, 1, 0), "420"), ((0, 2, 0), "422"), ((0, 3, 0), "440"), ((1, 0, 1), "y_sub"),
                  ((1, 2, 3), "mixed_123"), ((2, 3, 1), "mixed_231"), ((3, 0, 0), "cb_full_v"), ((1, 1, 1), "all_mode1")]:
        emit("ycc_%s" % nm, "valid: non-XYB YCbCr VarDCT frame, chroma modes %s, 45x37 image of DCT8/IDENTITY/DCT4x8 blocks" % (m,),
             Cfg(w=45, h=37, xyb=False, ycbcr=True, modes=m, chooser=cycle([0, 0, 1, 12, 0, 13, 2]), nz=4, seed=140 + sum(m), qf=rnd_qf(20)))
    emit("ycc_444_big_blocks", "valid: YCbCr 4:4:4 frame with large block strategies", Cfg(w=64, h=64, xyb=False, ycbcr=True, modes=(0, 0, 0),
         chooser=mix_chooser(1, skip=[24, 25, 26, 21, 22, 23]), nz=3, seed=150))
    emit("ycc_420_gab_epf3", "valid: YCbCr 4:2:0 with EPF 3 iterations and custom sharpness", Cfg(w=40, h=40, xyb=False, ycbcr=True, modes=(0, 1, 0),
         epf=3, sharp=rnd_sharp(21), chooser=cycle([0, 1, 12, 13, 3]), nz=4, seed=151))
    emit("ycc_420_cfl", "valid: YCbCr 4:2:0 with CfL tiles and ytox/ytob", Cfg(w=80, h=80, xyb=False, ycbcr=True, modes=(0, 1, 0),
         ytox=lambda i: i * 9 - 20, ytob=lambda i: 15 - i * 7, nz=4, seed=152))
    emit("rgb_not_xyb", "valid: VarDCT frame with xyb_encoded false and do_ycbcr false (RGB coded directly)",
         Cfg(w=40, h=40, xyb=False, ycbcr=False, chooser=mix_chooser(0, skip=[24, 25, 26, 21, 22, 23, 18, 19, 20]), nz=4, seed=153))
    emit("ycc_dc_smoothing_off", "valid: YCbCr 4:2:0 frame with skip_adaptive_dc_smoothing", Cfg(w=48, h=48, xyb=False, ycbcr=True,
         modes=(0, 1, 0), flags=128, nz=3, seed=154))
    # ---------------------------------------------------------------- sizes, upsampling, flags
    for (w, h) in [(1, 1), (7, 9), (8, 8), (13, 11), (17, 33), (65, 3), (3, 65)]:
        emit("size_%dx%d" % (w, h), "valid: %dx%d VarDCT image (partial blocks on the right/bottom edge)" % (w, h),
             Cfg(w=w, h=h, nz=3, seed=160 + w + h, chooser=cycle([0, 1, 2, 4, 12])))
    emit("size_300x40_groups", "valid: 300x40 image spanning two AC groups, mixed blocks", Cfg(w=300, h=40, nz=3, seed=170, chooser=mixsmall))
    emit("size_40x300_groups", "valid: 40x300 image spanning two AC groups vertically", Cfg(w=40, h=300, nz=3, seed=171, chooser=mixsmall))
    for u in [2, 4, 8]:
        emit("upsampling_%d" % u, "valid: VarDCT frame with upsampling %d (coded at 1/%d resolution)" % (u, u),
             Cfg(w=48, h=48, upsampling=u, nz=3, seed=175 + u, chooser=mixsmall))
    emit("flag_skip_dc_smoothing", "valid: skip_adaptive_dc_smoothing flag (128) set, smooth LF gradient",
         Cfg(w=64, h=64, flags=128, nz=2, seed=180, lf_range=60))
    emit("dc_smoothing_default_big", "valid: adaptive LF smoothing active on a 128x128 image with varied LF values",
         Cfg(w=128, h=128, nz=2, seed=181, lf_range=100, chooser=mixsmall))
    # ---------------------------------------------------------------- final ANS state / symbol count problems
    emit("hfinv_ans_unread_symbol", "dec_group.cc: ANS checksum failure (one extra AC symbol is never read, final state != 0x130000)",
         Cfg(w=16, h=16, nz=2, seed=190, coef_extra={(0, 0): [3]}))
    emit("hfinv_nzeros_too_large", "dec_group.cc: Invalid AC: nzeros 64 too large for 1 8x8 blocks (DCT8, max is 63)",
         Cfg(w=8, h=8, coef_raw={(0, 0): [64, 0, 0, 0]}))
    emit("hfinv_nzeros_remaining", "dec_group.cc: Invalid AC: nzeros at end of block is 1 (only 62 coefficient tokens, 2 nonzero, nz says 3)",
         Cfg(w=8, h=8, coef_raw={(0, 0): [3, 2, 2] + [0] * 60 + [0] * 3 + [0]}))
    emit("hf_nzeros_max", "valid: DCT8 block whose three channels all have 63 nonzero coefficients (every position nonzero)",
         Cfg(w=8, h=8, coef_raw={(0, 0): ([63] + [2] * 63) * 3}))
    emit("hf_large_values", "valid: large coefficient values (hybrid-uint tokens with many extra bits)",
         Cfg(w=8, h=8, coef_raw={(0, 0): [3, 5000, 77777, 123456] + [2, 2, 2] + [3, 40, 30000, 1 << 20]}))
    # ---------------------------------------------------------------- colour encodings / opsin (dec_xyb.cc)
    def cenc(cs=0, wp=1, wpxy=None, pr=1, prxy=None, tf=13, gamma=None, intent=0):
        L = ["    ColorEncoding {", "      all_default: false", "      want_icc: false", "      color_space: %d" % cs,
             "      white_point: %d" % wp]
        if wpxy:
            L.append("      Customxy { x: %d y: %d }" % tuple(zz(v) for v in wpxy))
        if cs == 0:
            L.append("      primaries: %d" % pr)
            if prxy:
                for xy in prxy:
                    L.append("      Customxy { x: %d y: %d }" % tuple(zz(v) for v in xy))
        if gamma:
            L.append("      CustomTransferFunction { have_gamma: true gamma: u24 %d }" % gamma)
        else:
            L.append("      CustomTransferFunction { have_gamma: false transfer_function: %d }" % tf)
        L.append("      rendering_intent: %d\n    }" % intent)
        return "\n".join(L)

    cq = dict(w=40, h=40, nz=3, chooser=mixsmall, lf_range=3)
    emit("cenc_p3_d65", "valid: XYB VarDCT image with Display-P3 primaries (D65), sRGB transfer function (OutputEncodingInfo with non-sRGB primaries)",
         Cfg(colorenc=cenc(pr=11), seed=200, **cq))
    emit("cenc_rec2020_pq", "valid: XYB VarDCT image with Rec.2100 primaries and the PQ transfer function", Cfg(colorenc=cenc(pr=9, tf=16), seed=201, **cq))
    emit("cenc_rec2020_hlg", "valid: XYB VarDCT image with Rec.2100 primaries and the HLG transfer function", Cfg(colorenc=cenc(pr=9, tf=18), seed=202, **cq))
    emit("cenc_d50_custom_white", "valid: custom white point (D50: 0.3457, 0.3585) with sRGB primaries",
         Cfg(colorenc=cenc(wp=2, wpxy=(345700, 358500)), seed=203, **cq))
    emit("cenc_custom_primaries_gamma", "valid: custom primaries and a pure gamma 2.2 transfer function (gamma = 4545455 / 1e7 as 1/gamma)",
         Cfg(colorenc=cenc(pr=2, prxy=[(640000, 330000), (300000, 600000), (150000, 60000)], gamma=4545455), seed=204, **cq))
    emit("cenc_linear", "valid: linear sRGB output encoding", Cfg(colorenc=cenc(tf=8), seed=205, **cq))
    emit("cenc_709", "valid: BT.709 transfer function", Cfg(colorenc=cenc(tf=1, intent=1), seed=206, **cq))
    emit("cenc_dci", "valid: DCI white point with DCI-P3 primaries and the DCI transfer function", Cfg(colorenc=cenc(wp=11, pr=11, tf=17, intent=3), seed=207, **cq))
    emit("cenc_e_white", "valid: illuminant E white point with sRGB primaries", Cfg(colorenc=cenc(wp=10, intent=2), seed=208, **cq))
    emit("cenc_gray", "valid: grayscale colour encoding in an XYB VarDCT frame (still 3 coded channels)", Cfg(colorenc=cenc(cs=1), seed=209, **cq))
    emit("cenc_gray_e_white", "valid: grayscale with illuminant E (CanOutputToColorEncoding fails, linear gray fallback)", Cfg(colorenc=cenc(cs=1, wp=10), seed=210, **cq))
    emit("cenc_gray_gamma", "valid: grayscale with a gamma transfer function", Cfg(colorenc=cenc(cs=1, gamma=4545455), seed=211, **cq))
    emit("cenc_nonxyb_p3", "valid: non-XYB YCbCr VarDCT with P3 primaries", Cfg(colorenc=cenc(pr=11), xyb=False, ycbcr=True, modes=(0, 1, 0), seed=212, **dict(cq, chooser=cycle([0, 1, 12, 13]))))
    opsin = ("  CustomTransformData {\n    all_default: false\n    OpsinInverseMatrix {\n      all_default: false\n"
             + "".join("      inverse_matrix: F16 %s\n" % v for v in [11.0, -9.875, -0.1646, -3.254, 4.418, -0.1646, -3.66, 2.713, 1.946])
             + "".join("      opsin_biases: F16 %s\n" % v for v in [-0.0038, -0.0037, -0.0036])
             + "".join("      quant_biases: F16 %s\n" % v for v in [0.945, 0.93, 0.95, 0.145])
             + "    }\n    custom_weights_mask: u3 0\n  }")
    emit("cencinv_white_y_zero", "color_encoding_internal.cc: CreateICC fails while reading the header (custom white point with y = 0; jxl_cms_internal.h: Invalid WhitePoint)",
         Cfg(colorenc=cenc(wp=2, wpxy=(312700, 0)), seed=230, **cq))
    emit("cencinv_white_x_range", "color_encoding_internal.cc: CreateICC fails while reading the header (custom white point x = 1.5 > 1; jxl_cms_internal.h: Invalid white point)",
         Cfg(colorenc=cenc(wp=2, wpxy=(1500000, 329000)), seed=231, **cq))
    emit("cencinv_primaries_degenerate", "color_encoding_internal.cc: CreateICC fails while reading the header (the three custom primaries coincide; matrix_ops.h: Matrix determinant is too close to 0)",
         Cfg(colorenc=cenc(pr=2, prxy=[(300000, 300000), (300000, 300000), (300000, 300000)]), seed=232, **cq))
    emit("opsin_custom_matrix", "valid: custom OpsinInverseMatrix (inverse matrix, opsin biases and quant biases) in CustomTransformData",
         Cfg(opsin=opsin, seed=213, **cq))
    emit("opsin_custom_p3", "valid: custom OpsinInverseMatrix together with P3 primaries (non-default matrix adaptation)",
         Cfg(opsin=opsin, colorenc=cenc(pr=11), seed=214, **cq))
    emit("frame_header_all_default", "valid: FrameHeader all_default (upsampling 1, qm scales 3/2, EPF 2, gaborish) with a 1-pass VarDCT frame",
         Cfg(fh_default=True, epf=2, seed=215, **cq))

    emit("acsinv_dc_group_bad_stream", "dec_modular.cc: Failed to decode VarDCT DC group (LfCoefficients modular sub-stream with transform id 3)",
         Cfg(w=16, h=16, lf_bad=True))
    emit("acsinv_ac_metadata_bad_stream", "dec_modular.cc: Failed to decode AC metadata (HfMetadata modular sub-stream with transform id 3)",
         Cfg(w=16, h=16, meta_bad=True))
    # ---------------------------------------------------------------- DC frames (kUseDcFrame)
    w8c, h8c = 5, 3
    emit("dcframe_basic", "valid: LF frame (modular, 1/8 size) followed by a VarDCT frame with kUseDcFrame (flag 32): no LfCoefficients",
         Cfg(w=40, h=24, flags=32, lf_coef=False, nz=3, seed=220, pre_frames=dc_frame_text(5, 3, 1, 1, lfdq=["0.0625", "0.03125", "0.03125"])))
    emit("dcframe_with_blockctx", "valid: kUseDcFrame frame with LF thresholds in the block context (quant_dc is zero-filled)",
         Cfg(w=40, h=24, flags=32, lf_coef=False, nz=3, seed=221, blockctx=dict(lf=[[0], [0], [0]], map=[i % 5 for i in range(3 * 13 * 8)]),
             pre_frames=dc_frame_text(5, 3, 1, 2)))
    emit("dcframe_missing", "passes_state.cc: kUseDcFrame specified for dc_level 0, but no frame was decoded with level 1",
         Cfg(w=40, h=24, flags=32, lf_coef=False))
    emit("dcframe_wrong_level", "passes_state.cc: the preceding LF frame has dc_level 2, kUseDcFrame wants level 1 (no frame was decoded with level 1)",
         Cfg(w=40, h=24, flags=32, lf_coef=False, pre_frames=dc_frame_text(5, 3, 2, 3, dims=(1, 1))))
    # ---------------------------------------------------------------- extra channels in VarDCT frames
    emit("ec_alpha", "valid: VarDCT frame with one alpha extra channel (coded as modular in GlobalModular)",
         Cfg(w=40, h=32, ec=[1], seed=240, nz=3, chooser=mixsmall))
    emit("ec_alpha_upsampled", "valid: alpha channel with ec_upsampling 2 next to a non-upsampled colour frame (dec_cache.cc extra-channel upsampling stage)",
         Cfg(w=40, h=32, ec=[2], seed=241, nz=3))
    emit("ec_alpha_ec_ups_8", "valid: alpha channel with ec_upsampling 8",
         Cfg(w=64, h=48, ec=[8], seed=242, nz=3))
    emit("ec_two_channels", "valid: two extra channels with ec_upsampling 1 and 4 in a YCbCr 4:2:0 VarDCT frame",
         Cfg(w=48, h=48, ec=[1, 4], xyb=False, ycbcr=True, modes=(0, 1, 0), seed=243, nz=3, chooser=cycle([0, 12, 13, 1])))
    emit("ec_frame_upsampled_both", "valid: frame upsampling 2 together with ec_upsampling 2 (late extra-channel upsampling)",
         Cfg(w=48, h=48, upsampling=2, ec=[2], seed=244, nz=3))
    emit("ec_alpha_ec_ups_lt_frame", "frame_header.cc: ec_upsampling 1 below the frame upsampling 2 is invalid (EC upsampling must be >= the frame upsampling)",
         Cfg(w=48, h=48, upsampling=2, ec=[1], seed=245, nz=3))
    # ---------------------------------------------------------------- several LF groups (images wider/taller than 2048 pixels)
    emit("lfgroups_2056x8", "valid: 2056x8 image: two LF groups (257 blocks across) and nine AC groups", Cfg(w=2056, h=8, nz=2, seed=250, chooser=cycle([0, 0, 1, 12, 2, 0, 13]), lf_range=20))
    emit("lfgroups_8x2056", "valid: 8x2056 image: two LF groups vertically with mixed blocks", Cfg(w=8, h=2056, nz=2, seed=251, chooser=cycle([0, 6, 1, 0, 7]), lf_range=20))
    return made


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cases", "vardct")
    os.makedirs(out, exist_ok=True)
    made = cases(out)
    for f in os.listdir(out):
        if f.endswith(".jxlt") and f[:-5] not in made:
            os.remove(os.path.join(out, f))  # stale case of an earlier generator version
    print("wrote", len(made), "cases")
