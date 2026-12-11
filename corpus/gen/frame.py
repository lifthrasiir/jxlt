#!/usr/bin/env python3
"""Generator for corpus/cases/frame/*.jxlt (frame headers, composition, rendering).

The committed artifacts are the .jxlt files; this script only produces the
families (blend modes x channels, crops, passes, ...).  Run it, then
`python3 corpus/run.py bless corpus/cases/frame/*.jxlt`.
Existing `# expect:` lines are preserved on regeneration.
"""
import os, re, sys

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cases", "frame")
CASES = []   # (name, purpose, body)


def case(name, purpose, body):
    CASES.append((name, purpose, body))


def ind(s, n):
    p = " " * n
    return "\n".join(p + l if l.strip() else l for l in s.split("\n"))


# ---------------------------------------------------------------- metadata
class Meta:
    def __init__(self, w, h, ecs=(), anim=None, depth=8, xyb=False, intrinsic=None,
                 extra=None, ext=None, orientation=1, gray=False, preview=None, tf=None):
        self.tf = tf
        self.preview = preview
        self.orientation = orientation
        self.w, self.h = w, h
        self.ecs = list(ecs)          # dicts or None (all_default alpha)
        self.anim = anim              # dict(tps=(n,d), loops=, timecodes=)
        self.depth = depth
        self.xyb = xyb
        self.ext = ext
        self.extra = extra
        self.gray = gray

    @property
    def nec(self):
        return len(self.ecs)

    def text(self):
        m = self
        t = ["signature: x\"ff0a\""]
        t.append("SizeHeader { small: false ysize: %d ratio: 0 xsize: %d }" % (m.h, m.w))
        extra_fields = m.anim is not None or m.preview is not None or m.orientation != 1
        L = ["ImageMetadata {", "  all_default: false",
             "  extra_fields: %s" % ("true" if extra_fields else "false")]
        if extra_fields:
            L += ["  orientation_minus_1: %d" % (m.orientation - 1), "  have_intrinsic_size: false"]
            if m.preview:
                L += ["  have_preview: true", "  PreviewHeader { div8: false ysize: %d ratio: 0 xsize: %d }" % (m.preview[1], m.preview[0])]
            else:
                L += ["  have_preview: false"]
            L += ["  have_animation: %s" % ("true" if m.anim is not None else "false")]
        if m.anim is not None:
            a = m.anim
            n, d = a.get("tps", (1000, 1))
            L += ["  AnimationHeader {", "    tps_numerator: %d" % n, "    tps_denominator: %d" % d,
                  "    num_loops: %d" % a.get("loops", 0),
                  "    have_timecodes: %s" % ("true" if a.get("timecodes") else "false"), "  }"]
        L += ["  BitDepth { floating_point_sample: false bits_per_sample_int: %d }" % m.depth,
              "  modular_16_bit_buffer_sufficient: true",
              "  num_extra_channels: %d" % m.nec]
        for e in m.ecs:
            L += ind(ec_text(e), 2).split("\n")
        L += ["  xyb_encoded: %s" % ("true" if m.xyb else "false")]
        if m.tf is not None:
            if isinstance(m.tf, tuple):
                tfl = "CustomTransferFunction { have_gamma: true gamma: %d }" % m.tf[1]
            else:
                tfl = "CustomTransferFunction { have_gamma: false transfer_function: %d }" % m.tf
            L += ["  ColorEncoding { all_default: false want_icc: false color_space: 0 white_point: 1 primaries: 1 "
                  + tfl + " rendering_intent: 1 }"]
        elif m.gray:
            L += ["  ColorEncoding { all_default: false want_icc: false color_space: 1 "
                  "white_point: 1 primaries_xy: 0 tf: 0 rendering_intent: 0 }"]
        else:
            L += ["  ColorEncoding { all_default: true }"]
        if extra_fields:
            L += ["  ToneMapping { all_default: true }"]
        L += ["  extensions: %d" % (m.ext or 0)]
        if m.ext:
            L += ["  extension_bits: 8", "  x\"00\"" ] if False else []
        L += ["}", "CustomTransformData { all_default: true }", "align"]
        return "\n".join(t + L)


def ec_text(e):
    if e is None:
        return "ExtraChannelInfo { all_default: true }"
    L = ["ExtraChannelInfo {", "  all_default: false", "  type: %d" % e.get("type", 0),
         "  BitDepth { floating_point_sample: false bits_per_sample_int: %d }" % e.get("bits", 8),
         "  dim_shift: %d" % e.get("dim_shift", 0)]
    nm = e.get("name", "")
    L += ["  name_length: %d" % len(nm)]
    if nm:
        L += ['  name: "%s"' % nm]
    if e.get("type", 0) == 0:
        L += ["  alpha_associated: %s" % ("true" if e.get("assoc") else "false")]
    if e.get("type") == 2:   # spot
        L += ["  spot_color: F16 %s" % e.get("spot", "0.5"), "  spot_color: F16 0.25",
              "  spot_color: F16 0.125", "  spot_color: F16 1.0"]
    if e.get("type") == 5:   # CFA
        L += ["  cfa_channel: %d" % e.get("cfa", 1)]
    L += ["}"]
    return "\n".join(L)


# ---------------------------------------------------------------- frames
def dimdiv(a, b):
    return -(-a // b)


def bracket(passes, i):
    """GetDownsamplingBracket"""
    n, ds, lp = passes["num"], passes.get("downsample", []), passes.get("last_pass", [])
    mx, mn = 2, 3
    k = 0
    while True:
        for j in range(len(ds)):
            if k == lp[j]:
                mn = {8: 3, 4: 2, 2: 1, 1: 0}[ds[j]]
        if k == n - 1:
            mn = 0
        if k == i:
            return mn, mx
        mx = mn - 1
        k += 1


def runs(vals):
    """symbols with LZ77 for long runs"""
    out = []
    i = 0
    n = len(vals)
    while i < n:
        j = i
        while j < n and vals[j] == vals[i]:
            j += 1
        r = j - i
        out.append(sym(vals[i]))
        if r - 1 >= 3:
            out.append("lz(%d, 1)" % (r - 1))
        else:
            out += [sym(vals[i])] * (r - 1)
        i = j
    return out


def sym(v):
    return "zz(%d)" % v if v < 0 else str(v)


def fmt_syms(items):
    lines, cur = [], ""
    for s in items:
        if len(cur) + len(s) > 100:
            lines.append(cur)
            cur = ""
        cur += s + " "
    if cur:
        lines.append(cur)
    return "\n".join(l.rstrip() for l in lines)


def pix(c, x, y, seed):
    return (c * 37 + x * 11 + y * 5 + seed * 29) % 200 + 20


def frame(m, w=None, h=None, *, ft=0, modular=True, flags=0, ups=1, ec_ups=None, gss=1,
          passes=None, dc_level=1, crop=None, blend=(0, 0, False, 0), ec_blend=None,
          anim=None, last=True, save=0, save_before=False, name="", lf=None, ext=None,
          seed=0, val=None, perm=None, nopass_data=False, raw_hdr=None, trunc_sections=None,
          toc_extra=None, cut=False, lfg_prefix=None, ycbcr_modes=None, ycbcr=False, tree_off=0, alpha_val=None, empty=False):
    """One Frame { ... }.  Pixel data are explicit zero-predictor residuals.

    blend=(mode, alpha_channel, clamp, source); ec_blend=[(...)...] per extra channel.
    crop=(x0,y0,xs,ys) is custom_size_or_origin.
    passes=dict(num=, shift=[], downsample=[], last_pass=[])
    """
    w = w or m.w
    h = h or m.h
    nec = m.nec
    ec_ups = ec_ups or [ups] * nec
    # header
    H = []
    allfields = raw_hdr is None
    H.append("all_default: false")
    H.append("frame_type: %d" % ft)
    H.append("is_modular: %s" % ("true" if modular else "false"))
    H.append("flags: %d" % flags)
    if not m.xyb:
        H.append("do_ycbcr: %s" % ("true" if ycbcr else "false"))
    if ycbcr and not m.xyb and not (flags & 32):
        md = ycbcr_modes or (0, 0, 0)
        H.append("YCbCrChromaSubsampling { channel_mode: %d channel_mode: %d channel_mode: %d }" % tuple(md))
    if not (flags & 32):
        H.append("upsampling: %d" % ups)
        for i in range(nec):
            H.append("ec_upsampling: %d" % (ec_ups[i] >> (m.ecs[i] or {}).get("dim_shift", 0)))
    if modular:
        H.append("group_size_shift: %d" % gss)
    p = passes or dict(num=1)
    if ft != 2:
        H.append("Passes {")
        H.append("  num_passes: %d" % p["num"])
        if p["num"] != 1:
            ds = p.get("downsample", [])
            lp = p.get("last_pass", [])
            H.append("  num_downsample: %d" % len(ds))
            for i in range(p["num"] - 1):
                H.append("  shift: %d" % p.get("shift", [0] * p["num"])[i])
            for d in ds:
                H.append("  downsample: %d" % d)
            for l in lp:
                H.append("  last_pass: %d" % l)
        H.append("}")
    if ft == 1:
        H.append("dc_level: %d" % dc_level)
    fw, fh = w, h
    partial = False
    if ft != 1:
        if crop:
            x0, y0, fw, fh = crop
            H.append("custom_size_or_origin: true")
            if ft in (0, 3):
                H.append("x0: %d" % uns(x0))
                H.append("y0: %d" % uns(y0))
            H.append("xsize: %d" % fw)
            H.append("ysize: %d" % fh)
            if ft in (0, 3):
                partial = x0 > 0 or y0 > 0 or fw + x0 < w or fh + y0 < h
        else:
            H.append("custom_size_or_origin: false")
    replace_all = True
    if ft in (0, 3):
        bl = blend
        H += blend_lines(bl, nec, partial)
        replace_all = bl[0] == 0
        for i in range(nec):
            eb = (ec_blend[i] if ec_blend else (0, 0, False, 0))
            H += blend_lines(eb, nec, partial)
        if m.anim is not None:
            H.append("AnimationFrame {")
            H.append("  duration: %d" % (anim[0] if anim else 0))
            if m.anim.get("timecodes"):
                H.append("  timecode: %d" % (anim[1] if anim and len(anim) > 1 else 0))
            H.append("}")
        H.append("is_last: %s" % ("true" if last else "false"))
    is_last = last if ft in (0, 3) else False
    if ft != 1 and not is_last:
        H.append("save_as_reference: %d" % save)
    dur = anim[0] if anim else 0
    can_ref = (not is_last) and ft != 1 and (dur == 0 or save != 0)
    if ft != 1:
        if can_ref and blend[0] == 0 and not partial and ft in (0, 3):
            H.append("save_before_color_transform: %s" % ("true" if save_before else "false"))
        elif ft == 2:
            H.append("save_before_color_transform: %s" % ("true" if save_before else "false"))
    H.append("name_length: %d" % len(name.encode()))
    if name:
        H.append('name: "%s"' % name)
    H += loopfilter(lf, modular)
    H += ext_lines(ext)
    hdr = "\n".join(H) if raw_hdr is None else raw_hdr

    # dimensions
    dfw, dfh = fw, fh
    if ft == 1:
        dfw = dimdiv(w, 8 ** dc_level)
        dfh = dimdiv(h, 8 ** dc_level)
    cw, ch = dimdiv(dfw, ups), dimdiv(dfh, ups)
    gd = 128 << gss
    ngx, ngy = dimdiv(cw, gd), dimdiv(ch, gd)
    ng = ngx * ngy
    nlf = dimdiv(dimdiv(cw, 8), gd) * dimdiv(dimdiv(ch, 8), gd)
    npass = p["num"]
    chans = [(cw, ch)]
    chans = [(cw, ch)] * (1 if m.gray else 3)
    if ycbcr and ycbcr_modes:
        hs, vs = [0, 1, 1, 0], [0, 1, 0, 1]
        mh = max(hs[k] for k in ycbcr_modes)
        mv = max(vs[k] for k in ycbcr_modes)
        chans = [(dimdiv(cw, 1 << (mh - hs[ycbcr_modes[c]])), dimdiv(ch, 1 << (mv - vs[ycbcr_modes[c]]))) for c in range(3)]
    for i in range(nec):
        e = ec_ups[i]
        chans.append((dimdiv(dfw, e), dimdiv(dfh, e)))
    fn = val or (lambda c, x, y: pix(c, x, y, seed))
    nchan = len(chans)
    glob_c = [c for c in range(nchan) if chans[c][0] <= gd and chans[c][1] <= gd]
    grp_c = [c for c in range(nchan) if c not in glob_c]
    # sort order: channels bigger than group dim are in groups only if after meta channels... all are
    # processed in order; global channels are those from the start until the first big one.
    first_big = next((c for c in range(nchan) if chans[c][0] > gd or chans[c][1] > gd), nchan)
    glob_c = list(range(first_big))
    grp_c = list(range(first_big, nchan))

    def chan_vals(c, x0, y0, x1, y1):
        return [fn(c, x, y) for y in range(y0, y1) for x in range(x0, x1)]

    need_lz = False
    gsyms = []
    for c in glob_c:
        gsyms.append("<Channel %d %dx%d>" % (c, chans[c][0], chans[c][1]))
        v = chan_vals(c, 0, 0, chans[c][0], chans[c][1])
        gsyms += runs(v) if len(v) > 64 else [sym(x) for x in v]
    single = (ng == 1 and npass == 1)
    use_lz = any(len(chan_vals(c, 0, 0, *chans[c])) > 64 for c in glob_c) or bool(grp_c)
    code = "$@d %code { ctxs=1 hybrid=(4,1,0)" + (" lz77=(224,3,4,0,0)" if use_lz else "") + " }"
    lfg = list(lfg_prefix or [])
    lfg.append("LfChannelDequantization { all_default: u1 true }")
    lfg.append("GlobalModular {")
    lfg.append("  has_global_tree: u1 true")
    lfg.append("  MaTree {")
    lfg.append("    $@t %code { ctxs=6 hybrid=(4,0,0) map=[0*6] prefix }")
    lfg.append("    %%symbols $@t { 1:0 2:0 3:%s 4:0 5:0 }" % sym(tree_off))
    lfg.append("  }")
    lfg.append("  " + code)
    lfg.append("  GroupHeader {")
    lfg.append("    use_global_tree: u1 true")
    lfg.append("    WPHeader { all_default: u1 true }")
    lfg.append("    num_transforms: U32[0 | 1 | u4+2 | u8+18] 0")
    lfg.append("  }")
    if gsyms:
        lfg.append("  %symbols $@d ctx=0 {")
        lfg.append(ind(fmt_syms(gsyms), 4))
        lfg.append("  }")
    lfg.append("}")
    secs = []   # (label, kind text, body)
    if single:
        secs.append(("all", "All", "\n".join(lfg)))
    else:
        secs.append(("lfg", "LfGlobal", "\n".join(lfg)))
        for i in range(nlf):
            secs.append(("lfgrp%d" % i, "LfGroup", ""))
        secs.append(("hfg", "HfGlobal", ""))
        for ps in range(npass):
            mn, mx = bracket(p, ps)
            for g in range(ng):
                body = ""
                if grp_c and mn <= 0 <= mx:
                    gx, gy = g % ngx, g // ngx
                    xs0, ys0 = gx * gd, gy * gd
                    L = ["ModularGroup {", "  GroupHeader {", "    use_global_tree: u1 true",
                         "    WPHeader { all_default: u1 true }",
                         "    num_transforms: U32[0 | 1 | u4+2 | u8+18] 0", "  }",
                         "  %symbols $@d ctx=0 {"]
                    sy = []
                    for c in grp_c:
                        x1 = min(chans[c][0], xs0 + gd)
                        y1 = min(chans[c][1], ys0 + gd)
                        sy.append("<Channel %d %dx%d>" % (c, x1 - xs0, y1 - ys0))
                        sy += runs(chan_vals(c, xs0, ys0, x1, y1))
                    L.append(ind(fmt_syms(sy), 4))
                    L += ["  }", "}"]
                    body = "\n".join(L)
                secs.append(("p%dg%d" % (ps, g), "PassGroup", body))
    toc = ["TOC {"]
    toc.append("  permuted: %s" % ("true" if perm is not None else "false"))
    if perm is not None and isinstance(perm, tuple):
        order = list(range(len(secs)))
        toc.append(perm_code(len(secs), perm[1], perm[0]))
    elif perm is not None:
        order = lehmer_perm(perm, len(secs))
        toc.append(perm_code(len(secs), perm))
    if perm is not None:
        phys = [None] * len(secs)
        for i, k in enumerate(order):
            phys[k] = secs[i]
        secs = phys
    if cut:
        secs = []
    toc.append("  align")
    for lab, kind, _ in secs:
        toc.append("  entry: =bytes($@%s)" % lab)
    toc.append("  align")
    toc.append("}")
    out = ["Frame {", "  FrameHeader {", ind(hdr, 4), "  }", ind("\n".join(toc), 2)]
    if cut == "header":
        return "\n".join(["Frame {", "  FrameHeader {", ind(hdr, 4), "  }", "}"])
    for lab, kind, body in secs:
        out.append("  $@%s %s {" % (lab, kind))
        if body:
            out.append(ind(body, 4))
        out.append("    align" if body or True else "")
        out.append("  }")
    out.append("}")
    return "\n".join(out)


def f16(x):
    import struct
    if isinstance(x, str):
        return x
    return "0x%04x" % struct.unpack("<H", struct.pack("<e", x))[0]


def ext_lines(ext):
    """extensions field: ext = None | dict(bits=[n0, n1, ...]) with the set bit positions -> payload sizes"""
    if not ext:
        return ["extensions: 0"]
    mask = 0
    for pos in ext:
        mask |= 1 << pos
    L = ["extensions: %d" % mask]
    for pos in sorted(ext):
        L.append("extension_bits: %d" % ext[pos])
    for pos in sorted(ext):
        n = ext[pos]
        k = n
        while k > 0:
            c = min(k, 32)
            L.append("u%d %d" % (c, (0x5a5a5a5a if c == 32 else 1)))
            k -= c
    return L


def lf_block(gab=True, gabw=None, epf=2, weights=None, sigma=None, sfm=1.0, ext=None, modular=True, sharp=None):
    """LoopFilter bundle.  gabw=[x1,x2,y1,y2,b1,b2], weights=[c0,c1,c2,z1,z2], sigma=[p0,p2,border]"""
    L = ["LoopFilter {", "  all_default: false", "  gab: %s" % ("true" if gab else "false")]
    if gab:
        L.append("  gab_custom: %s" % ("true" if gabw else "false"))
        if gabw:
            for n, v in zip(("x_weight1 x_weight2 y_weight1 y_weight2 b_weight1 b_weight2").split(), gabw):
                L.append("  gab_%s: F16 %s" % (n, f16(v)))
    L.append("  epf_iters: %d" % epf)
    if epf > 0:
        if not modular:
            L.append("  epf_sharp_custom: false")
        L.append("  epf_weight_custom: %s" % ("true" if weights else "false"))
        if weights:
            for n, v in zip(("epf_channel_scale epf_channel_scale epf_channel_scale epf_pass1_zeroflush epf_pass2_zeroflush").split(), weights):
                L.append("  %s: F16 %s" % (n, f16(v)))
        L.append("  epf_sigma_custom: %s" % ("true" if sigma else "false"))
        if sigma:
            for n, v in zip(("epf_pass0_sigma_scale epf_pass2_sigma_scale epf_border_sad_mul").split(), sigma):
                L.append("  %s: F16 %s" % (n, f16(v)))
        if modular:
            L.append("  epf_sigma_for_modular: F16 %s" % f16(sfm))
    L += ind("\n".join(ext_lines(ext)), 2).split("\n")
    L.append("}")
    return "\n".join(L)


def lehmer_perm(leh, n):
    avail = list(range(n))
    out = []
    for i in range(n):
        out.append(avail.pop(leh[i] if i < len(leh) else 0))
    return out


def blen(v):
    return min(7, v.bit_length())


def perm_code(n, leh, end=None):
    syms = ["%d:%d" % (blen(n), len(leh) if end is None else end)]
    last = 0
    for v in leh:
        syms.append("%d:%d" % (blen(last), v))
        last = v
    return ("  $@pe %code { ctxs=8 hybrid=(3,2,0) map=[0*8] prefix }\n"
            "  %symbols $@pe { " + " ".join(syms) + " }")


def uns(v):
    """PackSigned"""
    return 2 * v if v >= 0 else -2 * v - 1


def blend_lines(bl, nec, partial):
    mode, alpha, clamp, src = bl
    L = ["BlendingInfo {", "  mode: %d" % mode]
    if nec > 0 and mode in (2, 3):
        L.append("  alpha_channel: %d" % alpha)
    if (nec > 0 and mode in (2, 3)) or mode == 4:
        L.append("  clamp: %s" % ("true" if clamp else "false"))
    if mode != 0 or partial:
        L.append("  source: %d" % src)
    L.append("}")
    return L


def loopfilter(lf, modular):
    if lf is None:
        return ["LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 0 }"]
    return lf if isinstance(lf, list) else [lf]


# ---------------------------------------------------------------- output
def at_end(f, extra):
    """append `extra` (jxlt text) to the last section of frame text f"""
    head, sep, tail = f.rpartition("    align\n  }")
    assert sep
    return head + "    align\n" + extra + "\n  }" + tail


def image(m, *frames):
    return "%jxlt 1\n%prelude \"jxl-2024\"\n%stream cs {\n" + ind(m.text() + "\n" + "\n".join(f.replace("@", "f%d_" % k) for k, f in enumerate(frames)), 2) + "\n}\n"


def write_all():
    os.makedirs(OUT, exist_ok=True)
    for name, purpose, body in CASES:
        path = os.path.join(OUT, name + ".jxlt")
        expect = "# expect: PENDING"
        if os.path.exists(path):
            first = open(path).readline()
            if first.startswith("# expect:"):
                expect = first.rstrip("\n")
        with open(path, "w") as f:
            f.write(expect + "\n# purpose: " + purpose + "\n" + body)
    print("wrote %d cases" % len(CASES))




# ================================================================ cases
def build():
    build_blend()
    build_basic()
    build_types()
    build_anim()
    build_groups()
    build_filters()
    build_render()
    build_flags()
    build_color()
    build_invalid()


def build_blend():
    # ---- blend modes: base frame (invisible, slot 0) + blended frame
    m = Meta(8, 8, ecs=[None, {"type": 1}])
    names = {0: "replace", 1: "add", 2: "blend", 3: "awadd", 4: "mul"}
    for cm in range(5):
        for em in range(5):
            if (cm == 0 and em == 0) or not (cm == em or cm == 0 or em == 0 or (cm, em) in ((2, 4), (3, 2))):
                continue
            clamp = (cm + em) % 2 == 1
            alpha = 0 if em != 4 else 1
            f0 = frame(m, last=False, save=0, seed=1)
            f1 = frame(m, blend=(cm, 0, clamp, 0),
                       ec_blend=[(em, 0, not clamp, 0), (em, alpha, clamp, 0)], seed=2)
            case("blend_color_%s_ec_%s" % (names[cm], names[em]),
                 "blending color=%s, extra channels=%s (alpha %s, clamp=%s) of a frame over reference slot 0"
                 % (names[cm], names[em], alpha, clamp), image(m, f0, f1))



def gv(c, x, y):
    """pixel function with long runs (for many-group images)"""
    return 20 + c * 30 + (x // 128) * 5 + (y // 128) * 9


def build_basic():
    m = Meta(8, 8)
    # upsampling factors
    for u in (2, 4, 8):
        case("ups%d_rgb" % u, "modular frame with upsampling %d (stage_upsampling %dx kernel)" % (u, u),
             image(m, frame(m, ups=u)))
    m1 = Meta(9, 7, ecs=[None])
    for u, eu in ((1, 2), (2, 4), (1, 8), (4, 8)):
        case("ec_ups_%d_%d" % (u, eu),
             "color upsampling %d with alpha extra channel upsampling %d (ec_upsampling >= upsampling)" % (u, eu),
             image(m1, frame(m1, ups=u, ec_ups=[eu])))
    m2 = Meta(9, 7, ecs=[{"type": 1, "dim_shift": 1}])
    case("ec_dim_shift1", "extra channel with dim_shift=1: ec_upsampling is stored shifted (>>1), total 2",
         image(m2, frame(m2, ups=1, ec_ups=[2])))
    case("ec_dim_shift1_ups2", "extra channel dim_shift=1 and color upsampling 2 (total ec upsampling 4)",
         image(m2, frame(m2, ups=2, ec_ups=[4])))
    # names
    for n, nm in (("short", "abc"), ("len16", "x" * 16), ("long", "frame-name-" * 8),
                  ("utf8", "caf\u00e9")):
        case("name_" + n, "frame name of %d bytes (NameLen U32 variants)" % len(nm.encode()),
             image(m, frame(m, name=nm)))
    # ycbcr flag on modular
    case("ycbcr_modular", "do_ycbcr=true on a modular frame (chroma subsampling bundle read, frame decodes)",
         image(m, frame(m, ycbcr=True, raw_hdr=None)))


def build_types():
    # ---- LF (DC) frames of level 1-3 followed by a regular frame
    m = Meta(64, 64)
    for lv in (1, 2, 3):
        dcs = [frame(m, ft=1, dc_level=l, seed=l) for l in range(1, lv + 1)]
        case("lf_frame_level%d" % lv,
             "LF frames of dc_level 1..%d (size ceil(w/8^level)) before the visible regular frame" % lv,
             image(m, *dcs, frame(m, seed=9)))
    case("lf_frame_use_dc_flag",
         "kUseDcFrame (flags=32) on a modular frame after a level-1 LF frame: upsampling is not read, dc_frames[0] is used",
         image(m, frame(m, ft=1, dc_level=1, seed=3), frame(m, flags=32, seed=4)))
    case("lf_frame_passes",
         "LF frame with 2 passes (not the last pass carries the data) then a regular frame",
         image(m, frame(m, ft=1, dc_level=1, passes=dict(num=2)), frame(m)))
    # ---- reference only
    m = Meta(8, 8)
    for slot in range(4):
        f0 = frame(m, ft=2, save=slot, seed=slot + 1)
        f1 = frame(m, blend=(1, 0, False, slot), seed=7)
        case("refonly_slot%d" % slot, "reference-only frame saved in slot %d, then blended (add) onto by a regular frame" % slot,
             image(m, f0, f1))
    case("refonly_crop_patch_source",
         "reference-only frame with a custom size (4x4, before color transform => allowed), then an unrelated regular frame",
         image(m, frame(m, ft=2, save=2, crop=(0, 0, 4, 4), save_before=True), frame(m)))
    case("refonly_crop_blend_source_invalid",
         "blending onto a 4x4 reference-only crop (saved before the color transform, so also an XYB-like reference): stage_blending.cc: Trying to blend XYB reference frame and non-XYB frame",
         image(m, frame(m, ft=2, save=2, crop=(0, 0, 4, 4), save_before=True), frame(m, blend=(1, 0, False, 2))))
    case("refonly_cropped_after_transform_invalid",
         "reference-only frame smaller than the canvas with save_before_color_transform=false: frame_header.cc: non-patch reference frame with invalid crop",
         image(m, frame(m, ft=2, save=2, crop=(0, 0, 4, 4), save_before=False), frame(m)))
    case("refonly_offset_after_transform_ok",
         "reference-only frame of full size with save_before_color_transform=false (allowed, no crop)",
         image(m, frame(m, ft=2, save=1, save_before=False), frame(m, blend=(1, 0, False, 1))))
    case("refonly_slot_overwrite",
         "two frames saved to the same slot; the second overwrites it, a regular frame blends over it",
         image(m, frame(m, ft=2, save=1, seed=1), frame(m, last=False, save=1, seed=2),
               frame(m, blend=(1, 0, False, 1), seed=3)))
    # ---- skip-progressive
    case("skip_progressive_frame", "frame_type 3 (SkipProgressive) as the visible last frame",
         image(m, frame(m, ft=3)))
    case("skip_progressive_ref", "SkipProgressive frame saved in slot 0 and blended by a regular frame",
         image(m, frame(m, ft=3, last=False, save=0, seed=1), frame(m, blend=(1, 0, False, 0), seed=2)))
    # ---- save_as_reference / save_before_color_transform with xyb
    mx = Meta(8, 8, xyb=True)
    for slot in (0, 3):
        for sb in (False, True):
            if sb:
                case("save_ref%d_before_xyb" % slot,
                     "XYB modular frame saved to slot %d before the color transform (never read: the last frame replaces)" % slot,
                     image(mx, frame(mx, last=False, save=slot, save_before=True, seed=1), frame(mx, seed=2)))
            else:
                case("save_ref%d_after_xyb" % slot,
                     "XYB modular frame saved to slot %d after the color transform, then blended (add) by a regular frame" % slot,
                     image(mx, frame(mx, last=False, save=slot, save_before=False, seed=1),
                           frame(mx, blend=(1, 0, False, slot), seed=2)))
    case("blend_xyb_before_ref_invalid",
         "blending onto a reference saved before the color transform: stage_blending.cc: Trying to blend XYB reference frame and non-XYB frame",
         image(mx, frame(mx, last=False, save=0, save_before=True, seed=1), frame(mx, blend=(1, 0, False, 0), seed=2)))
    case("blend_before_ref_nonxyb_invalid",
         "same as blend_xyb_before_ref_invalid in a non-XYB image (ib_is_in_xyb is just save_before_color_transform): stage_blending.cc: Trying to blend XYB reference frame 0 and non-XYB frame",
         image(Meta(8, 8), frame(Meta(8, 8), last=False, save=0, save_before=True, seed=1),
               frame(Meta(8, 8), blend=(1, 0, False, 0), seed=2)))
    # ---- preview frame
    mp = Meta(8, 8, preview=(4, 4))
    case("preview_frame", "image with a 4x4 preview frame before the 8x8 main frame",
         image(mp, frame(mp, w=4, h=4, seed=5), frame(mp, seed=6)))
    case("preview_frame_alpha", "preview frame in an image with an alpha channel",
         image(Meta(8, 8, preview=(4, 4), ecs=[None]), frame(Meta(8, 8, preview=(4, 4), ecs=[None]), w=4, h=4),
               frame(Meta(8, 8, preview=(4, 4), ecs=[None]))))
    # ---- crops (custom_size_or_origin) over a base frame
    m = Meta(8, 8, ecs=[None])
    crops = {
        "inside": (2, 2, 4, 4), "neg_origin": (-2, -3, 6, 6), "right_edge": (6, 0, 6, 8),
        "outside_right": (20, 0, 4, 4), "outside_left": (-10, 0, 4, 4), "outside_below": (0, 12, 8, 3),
        "outside_above": (1, -9, 8, 4), "bigger_than_canvas": (-4, -4, 16, 16), "one_pixel": (3, 4, 1, 1),
        "wide_strip": (0, 3, 8, 1),
    }
    keep = {"inside": (0,), "neg_origin": (0, 2), "right_edge": (0,), "outside_right": (2,), "outside_left": (0,),
            "outside_below": (2,), "outside_above": (2,), "bigger_than_canvas": (0,), "one_pixel": (0,), "wide_strip": (2,)}
    for n, c in crops.items():
        for bm in keep[n]:
            f0 = frame(m, last=False, save=0, seed=1)
            f1 = frame(m, crop=c, blend=(bm, 0, False, 0), ec_blend=[(bm, 0, False, 0)], seed=2)
            case("crop_%s_%s" % (n, "replace" if bm == 0 else "blend"),
                 "regular frame cropped to %dx%d at (%d,%d) on an 8x8 canvas, %s over slot 0"
                 % (c[2], c[3], c[0], c[1], "replace" if bm == 0 else "alpha blend"), image(m, f0, f1))
    # crop with upsampling and with passes
    case("crop_ups2", "cropped 5x3 frame at (1,2) with upsampling 2",
         image(m, frame(m, last=False, save=0), frame(m, crop=(1, 2, 5, 3), ups=2, ec_ups=[2], blend=(0, 0, False, 0))))
    # blend sources from different slots
    for src in (1, 3):
        case("blend_source_slot%d" % src, "blend (add) over slot %d, where slot 0..3 are filled by earlier frames" % src,
             image(m, frame(m, last=False, save=0, seed=1), frame(m, last=False, save=1, seed=2),
                   frame(m, last=False, save=2, seed=3), frame(m, last=False, save=3, seed=4),
                   frame(m, blend=(1, 0, False, src), ec_blend=[(1, 0, False, src)], seed=5)))
    # multiple alpha channels, alpha selection
    m2 = Meta(8, 8, ecs=[None, {"type": 0, "assoc": True}, {"type": 3, "name": "ch"}, {"type": 2, "spot": "0.5"}])
    for ac in range(4):
        case("blend_alpha_channel%d" % ac, "blend using extra channel %d as alpha (of 4 extra channels)" % ac,
             image(m2, frame(m2, last=False, save=0, seed=1),
                   frame(m2, blend=(2, ac, False, 0), ec_blend=[(2, ac, True, 0)] * 4, seed=2)))
    # blend after zero-duration frames, in animation
    # blend with unreferenced source slot (slot never written)
    case("blend_source_empty_slot", "add-blend onto a reference slot that was never written",
         image(m, frame(m, blend=(1, 0, False, 3))))
    case("blend_replace_partial_empty_slot", "partial replace frame over a never-written slot",
         image(m, frame(m, crop=(1, 1, 4, 4), blend=(0, 0, False, 2))))
    # blend of a frame with different color/ec upsampling
    case("blend_ups_mismatch", "blended frame is upsampled 2x while the base is not",
         image(m, frame(m, last=False, save=0, seed=1),
               frame(m, ups=2, ec_ups=[2], blend=(1, 0, False, 0), ec_blend=[(1, 0, False, 0)], seed=2)))


def build_anim():
    for n, a in (("tps100", dict(tps=(100, 1))), ("tps_ntsc", dict(tps=(30000, 1001))),
                 ("loops3", dict(loops=3)), ("loops_huge", dict(loops=70000))):
        m = Meta(8, 8, anim=a)
        case("anim_%s" % n, "3-frame animation, animation header %s" % a,
             image(m, frame(m, last=False, anim=(10,), seed=1), frame(m, last=False, anim=(1,), seed=2),
                   frame(m, anim=(300,), seed=3)))
    m = Meta(8, 8, anim=dict(timecodes=True))
    case("anim_timecodes", "animation with have_timecodes: each frame header carries a 32-bit timecode",
         image(m, frame(m, last=False, anim=(5, 0x01020304), seed=1), frame(m, anim=(0, 0xffffffff), seed=2)))
    m = Meta(8, 8, anim=dict(tps=(10, 1)))
    case("anim_zero_duration_frames",
         "zero-duration frames (not visible, composited into the next) then a final duration-0 frame (is_last => visible)",
         image(m, frame(m, last=False, anim=(0,), save=1, seed=1),
               frame(m, last=False, anim=(0,), blend=(1, 0, False, 1), save=2, seed=2),
               frame(m, anim=(0,), blend=(1, 0, False, 2), seed=3)))
    case("anim_duration_u32", "frame duration needing the 32-bit U32 variant",
         image(m, frame(m, last=False, anim=(70000,)), frame(m, anim=(0xfffffff0,), seed=2)))
    case("anim_duration_u8", "frame duration in the 8-bit U32 variant (2..255)",
         image(m, frame(m, last=False, anim=(255,)), frame(m, anim=(2,), seed=2)))
    m = Meta(8, 8, anim=dict(tps=(100, 1)), ecs=[None])
    case("anim_partial_frames_alpha",
         "animation of partial frames (different crops, blend over the previous frame saved in slot 1) with alpha",
         image(m, frame(m, last=False, anim=(5,), save=1, seed=1),
               frame(m, last=False, anim=(5,), save=1, crop=(1, 1, 5, 5), blend=(2, 0, False, 1), ec_blend=[(2, 0, False, 1)], seed=2),
               frame(m, last=False, anim=(5,), save=1, crop=(-3, 2, 6, 3), blend=(1, 0, False, 1), ec_blend=[(0, 0, False, 1)], seed=3),
               frame(m, anim=(5,), crop=(4, 4, 8, 8), blend=(3, 0, True, 1), ec_blend=[(3, 0, True, 1)], seed=4)))
    case("anim_all_modes", "animation cycling through every blend mode over the previous frame",
         image(m, frame(m, last=False, anim=(5,), save=1, seed=1),
               *[frame(m, last=False, anim=(5,), save=1, blend=(bm, 0, bm % 2 == 0, 1),
                       ec_blend=[(bm, 0, False, 1)], seed=bm + 2) for bm in range(1, 5)],
               frame(m, anim=(5,), seed=9)))
    # animation + non-animated metadata mismatch is not possible; frames without is_last at end are in invalid


def build_groups():
    # many groups
    def vf(c, x, y):
        return gv(c, x, y)
    for g, (w, h) in enumerate(((129, 129), (257, 3), (513, 2), (1025, 1))):
        m = Meta(w, h)
        case("groups_gss%d_%dx%d" % (g, w, h), "group_size_shift %d, %dx%d: several groups, one pass" % (g, w, h),
             image(m, frame(m, gss=g, val=vf)))
    m = Meta(1025, 1)
    case("groups_gss0_two_lf_groups", "group_size_shift 0 with width 1025: 9 groups, 2 LF groups",
         image(m, frame(m, gss=0, val=vf)))
    m = Meta(3, 259)
    case("groups_tall_gss1", "tall image 3x259 with group_size_shift 1: 2 groups vertically", image(m, frame(m, gss=1, val=vf)))
    m = Meta(130, 130, ecs=[None])
    case("groups_alpha_gss0", "130x130 with alpha, gss 0: color and alpha channels in the group sections",
         image(m, frame(m, gss=0, val=vf)))
    m = Meta(260, 260, ecs=[None])
    case("groups_ups2_gss0", "260x260 output through upsampling 2: 130x130 channels in 4 groups",
         image(m, frame(m, gss=0, ups=2, ec_ups=[2], val=vf)))
    # passes
    m = Meta(8, 8)
    for n, p in (("2", dict(num=2)), ("3_shift", dict(num=3, shift=[1, 2, 0])),
                 ("4_ds", dict(num=4, shift=[0, 0, 0, 0], downsample=[2], last_pass=[1])),
                 ("5_ds2", dict(num=5, downsample=[4, 1], last_pass=[0, 2])),
                 ("11", dict(num=11)),
                 ("6_ds3", dict(num=6, downsample=[8, 4, 2], last_pass=[0, 1, 3])),
                 ("6_ds4", dict(num=6, downsample=[8, 4, 2, 1], last_pass=[0, 1, 2, 3])),
                 ("3_ds_at0", dict(num=3, downsample=[1], last_pass=[0]))):
        case("passes_" + n, "modular frame with passes %s (data lands in the pass whose downsampling bracket has shift 0)" % p,
             image(m, frame(m, passes=p)))
    m = Meta(129, 129)
    case("passes_groups", "2 passes x 4 groups (gss 0)", image(m, frame(m, gss=0, passes=dict(num=2), val=gv)))
    case("passes_groups_ds", "3 passes x 4 groups with downsample 1 at pass 1",
         image(m, frame(m, gss=0, passes=dict(num=3, downsample=[1], last_pass=[1]), val=gv)))
    # permuted TOC
    m = Meta(129, 129)
    case("toc_permuted_groups", "permuted TOC over 4 groups (1 LfGlobal + LfGroup + HfGlobal + 4 pass groups)",
         image(m, frame(m, gss=0, val=gv, perm=[3, 0, 4, 1, 0, 1, 0])))
    case("toc_permuted_identity_end0", "permuted flag set but the permutation is empty (end=0 => identity)",
         image(m, frame(m, gss=0, val=gv, perm=[])))
    m = Meta(8, 8)
    case("toc_permuted_single_section", "permuted=true on a single-entry TOC (permutation of size 1)",
         image(m, frame(m, perm=[0])))
    m = Meta(129, 129)
    rev = [0, 0, 0, 3, 2, 1, 0]
    case("lf_epf_perm_reverse_groups",
         "default loop filter (gaborish + 2 EPF) with the 4 pass groups stored in reverse order: groups next to already-rendered groups copy their stored borders",
         image(m, frame(m, gss=0, lf="LoopFilter { all_default: true }", val=gv, perm=rev)))
    # LF frame with groups (dc groups)
    m = Meta(1100, 20)
    case("lf_frame_groups", "LF frame level 1 over a 1100x20 image (138x3 DC image), then regular frame with 9 groups",
         image(m, frame(m, ft=1, dc_level=1, gss=0, val=gv), frame(m, gss=0, val=gv)))


def build_filters():
    m = Meta(24, 20)
    case("lf_all_default", "LoopFilter all_default=true: gaborish on and 2 EPF iterations on a modular frame",
         image(m, frame(m, lf="LoopFilter { all_default: true }", val=lambda c, x, y: 20 + ((x * 7 + y * 13 + c * 3) % 5) * 40)))
    for it, gab in ((0, True), (1, False), (2, True), (3, True), (3, False)):
        case("lf_epf%d_%s" % (it, "gab" if gab else "nogab"),
             "modular frame, gaborish %s, %d EPF iterations, default weights" % ("on" if gab else "off", it),
             image(m, frame(m, lf=lf_block(gab=gab, epf=it), seed=it)))
    case("lf_gab_custom", "custom gaborish weights",
         image(m, frame(m, lf=lf_block(gab=True, gabw=[0.125, 0.0625, 0.25, 0.03125, 0.0625, 0.125], epf=0))))
    case("lf_epf_custom_weights", "EPF with custom channel scales and zero-flush thresholds",
         image(m, frame(m, lf=lf_block(epf=3, weights=[32, 4, 2, 0.5, 0.75]))))
    case("lf_epf_custom_sigma", "EPF with custom sigma scales and border SAD multiplier, sigma_for_modular 2",
         image(m, frame(m, lf=lf_block(epf=2, sigma=[0.5, 4, 0.5], sfm=2.0))))
    case("lf_epf_custom_all", "custom gaborish weights + EPF custom channel scales, zero-flush thresholds and sigma scales (valid; LoopFilter extensions are covered by ext_loopfilter_*)",
         image(m, frame(m, lf=lf_block(epf=1, gabw=[0.125, 0.0625, 0.125, 0.0625, 0.125, 0.0625],
                                       weights=[40, 5, 3.5, 0.5, 0.5], sigma=[1, 8, 1], sfm=0.5))))
    case("lf_epf_sigma_tiny", "epf_sigma_for_modular tiny but above 1e-8 (0x0400 = 6.1e-5)",
         image(m, frame(m, lf=lf_block(epf=2, sfm="0x0400"))))
    mf = Meta(40, 33, ecs=[None])
    case("lf_epf_alpha_ups2", "EPF + gaborish on an upsampled (2x) frame with an alpha channel, 40x33 canvas",
         image(mf, frame(mf, ups=2, ec_ups=[2], lf="LoopFilter { all_default: true }")))
    case("lf_epf_groups", "EPF + gaborish across several groups (gss 0, 130x131), group borders exercised",
         image(Meta(130, 131), frame(Meta(130, 131), gss=0, lf="LoopFilter { all_default: true }", val=gv)))
    case("lf_epf_passes", "EPF over a 2-pass frame",
         image(m, frame(m, passes=dict(num=2), lf="LoopFilter { all_default: true }")))
    case("frame_ext_header", "frame header extensions (bits 0 and 6, with payload)", image(m, frame(m, ext={0: 8, 6: 33})))
    case("frame_ext_large", "frame header extension with a 40-bit payload", image(m, frame(m, ext={2: 40})))


def build_render():
    # orientation (stage_write flips / transposes)
    for o in range(2, 9):
        m = Meta(9, 5, orientation=o, ecs=[None] if o % 2 else [])
        case("orientation_%d" % o, "orientation %d on a 9x5 image%s: the decoder re-orients the output (stage_write)" % (
            o, " with alpha" if o % 2 else ""), image(m, frame(m)))
    m = Meta(9, 5, orientation=6, anim=dict(tps=(100, 1)))
    case("orientation_animation", "rotated animation: orientation 6 on 2 frames (non-coalesced frames are oriented too)",
         image(m, frame(m, last=False, anim=(3,), seed=1), frame(m, anim=(3,), crop=(2, 1, 5, 3), blend=(2, 0, False, 0), seed=2)))
    m = Meta(24, 20)
    case("lf_epf_sigma_small_skips", "EPF with sigma_for_modular 0.125: per-block sigma below kMinSigma, the EPF stage copies the input",
         image(m, frame(m, lf=lf_block(epf=3, sfm=0.125))))
    # blend + passes (Flush paths) and skip-progressive
    m = Meta(8, 8, ecs=[None])
    case("passes2_blend_add", "2-pass frame blended (add) over slot 0: no early flush with blending",
         image(m, frame(m, last=False, save=0), frame(m, passes=dict(num=2), blend=(1, 0, False, 0), ec_blend=[(0, 0, False, 0)])))
    case("passes2_ec_blend_only", "2-pass frame, color replaced but the alpha channel add-blended (has_blending via the extra channel)",
         image(m, frame(m, last=False, save=0), frame(m, passes=dict(num=2), blend=(0, 0, False, 0), ec_blend=[(1, 0, False, 0)])))
    case("passes2_crop", "2-pass frame with a custom size (partial frame) over slot 0",
         image(m, frame(m, last=False, save=0), frame(m, passes=dict(num=2), crop=(2, 2, 4, 4))))
    case("skip_progressive_passes3", "SkipProgressive frame with 3 passes (no early flush)",
         image(m, frame(m, ft=3, passes=dict(num=3, shift=[1, 1, 0]))))
    mg = Meta(129, 129, ecs=[None])
    case("passes_groups_alpha_blend", "3 passes x 4 groups with alpha, blended (alpha) over a first frame",
         image(mg, frame(mg, gss=0, last=False, save=0, val=gv),
               frame(mg, gss=0, passes=dict(num=3), blend=(2, 0, False, 0), ec_blend=[(2, 0, False, 0)], val=lambda c, x, y: gv(c + 1, x, y))))
    # blend backgrounds
    case("blend_crop_background_invalid",
         "stage_blending.cc: Trying to use a 4x4 crop as a background (alpha channel source is a cropped reference-only frame)",
         image(m, frame(m, last=False, save=0), frame(m, ft=2, save=2, crop=(0, 0, 4, 4), save_before=True),
               frame(m, blend=(1, 0, False, 0), ec_blend=[(1, 0, False, 2)])))
    case("blend_ec_source_empty", "color blends onto slot 0 but the alpha channel onto the empty slot 3 (zeroes_ background)",
         image(m, frame(m, last=False, save=0), frame(m, blend=(1, 0, False, 0), ec_blend=[(1, 0, False, 3)])))
    case("blend_mixed_sources", "color source slot 1, alpha source slot 2 (different reference frames per channel)",
         image(m, frame(m, last=False, save=1, seed=1), frame(m, last=False, save=2, seed=2),
               frame(m, blend=(1, 0, False, 1), ec_blend=[(2, 0, False, 2)], seed=3)))


def build_flags():
    m = Meta(16, 16, ecs=[None])
    noise = ["NoiseParameters {"] + ["  lut: u10 %d" % v for v in (0, 100, 200, 300, 400, 600, 800, 1023)] + ["}"]
    case("flags_noise_modular", "modular frame with the kNoise flag: 8 noise LUT entries in LfGlobal, noise added by the render pipeline",
         image(m, frame(m, flags=1, lfg_prefix=noise)))
    case("flags_noise_ups2_alpha", "kNoise on a 2x upsampled frame with alpha (noise is generated at the upsampled resolution)",
         image(m, frame(m, flags=1, ups=2, ec_ups=[2], lfg_prefix=noise)))
    case("flags_noise_groups", "kNoise on a multi-group frame (noise seeds per group), gss 0",
         image(Meta(129, 129), frame(Meta(129, 129), gss=0, flags=1, lfg_prefix=noise, val=gv)))
    case("flags_skip_adaptive_dc", "kSkipAdaptiveDCSmoothing (128) on a modular frame: no effect", image(m, frame(m, flags=128)))
    case("flags_unknown_bits", "undefined flag bits (4|8|64|256) set: ignored by libjxl", image(m, frame(m, flags=4 | 8 | 64 | 256)))
    case("flags_high_bits", "flags U64 with bit 40 set (needs the 3rd U64 selector)", image(m, frame(m, flags=1 << 40)))


def build_color():
    # XYB modular frames with various transfer functions: from_linear stage and tone mapping
    for n, tf in (("srgb", 13), ("linear", 8), ("pq", 16), ("hlg", 18), ("709", 1), ("dci", 17), ("gamma", (0, 4500000))):
        m = Meta(8, 8, xyb=True, tf=tf)
        case("xyb_tf_" + n, "XYB-encoded modular frame in an image whose color encoding has transfer function %s (from_linear stage)" % n,
             image(m, frame(m)))
    m = Meta(8, 8, xyb=True, ecs=[None], tf=16)
    case("xyb_pq_blend", "XYB modular frames blended (alpha) in a PQ image: blending happens before the color transform",
         image(m, frame(m, last=False, save=0, seed=1), frame(m, blend=(2, 0, False, 0), ec_blend=[(2, 0, False, 0)], seed=2)))
    m = Meta(8, 8, xyb=True)
    case("xyb_ups4", "XYB modular frame, upsampling 4", image(m, frame(m, ups=4)))
    case("xyb_all_default_lf", "XYB modular frame with default loop filter", image(m, frame(m, lf="LoopFilter { all_default: true }")))
    m = Meta(16, 16, xyb=True, ecs=[None, {"type": 3}])
    case("xyb_two_frames_add", "XYB frames with alpha and a second extra channel, add-blended over slot 1",
         image(m, frame(m, last=False, save=1, seed=1),
               frame(m, blend=(1, 0, False, 1), ec_blend=[(1, 0, False, 1), (4, 0, True, 1)], seed=2)))
    # YCbCr channel modes on modular frames
    m = Meta(16, 16)
    for n, md in (("420", (2, 0, 2)), ("422", (1, 0, 1)), ("440", (3, 0, 3)), ("odd", (1, 2, 3))):
        case("ycbcr_modes_" + n, "do_ycbcr modular frame with chroma channel_mode %s" % (md,),
             image(m, frame(m, ycbcr=True, ycbcr_modes=md)))


def build_invalid():
    m = Meta(8, 8, ecs=[None])
    mf = Meta(8, 8)
    case("inv_ec_ups_lt_ups", "frame_header.cc: EC upsampling (1) < color upsampling (2)",
         image(m, frame(m, ups=2, ec_ups=[1])))
    m3 = Meta(8, 8, ecs=[{"type": 1, "dim_shift": 3}])
    case("inv_ec_ups_too_large", "frame_header.cc: EC upsampling too large (ec_upsampling 4 << dim_shift 3 = 32)",
         image(m3, frame(m3, ec_ups=[32])))
    case("inv_passes_nd_gt_np", "frame_header.cc: num_downsample 3 > num_passes 2",
         image(mf, frame(mf, passes=dict(num=2, downsample=[4, 2, 1], last_pass=[0, 1, 1]))))
    case("inv_passes_ds_not_decreasing", "frame_header.cc: downsample sequence should be decreasing",
         image(mf, frame(mf, passes=dict(num=4, downsample=[2, 2], last_pass=[0, 1]))))
    case("inv_passes_ds_increasing", "frame_header.cc: downsample sequence should be decreasing (1 then 2)",
         image(mf, frame(mf, passes=dict(num=4, downsample=[1, 2], last_pass=[0, 1]))))
    case("inv_passes_lp_not_increasing", "frame_header.cc: last_pass sequence should be increasing",
         image(mf, frame(mf, passes=dict(num=4, downsample=[4, 2], last_pass=[2, 1]))))
    case("inv_passes_lp_ge_np", "frame_header.cc: last_pass 3 >= num_passes 3",
         image(mf, frame(mf, passes=dict(num=3, downsample=[2], last_pass=[3]))))
    case("inv_blend_mode5", "frame_header.cc: Invalid blend_mode (5)", image(mf, frame(mf, blend=(5, 0, False, 0))))
    case("inv_blend_mode6_ec", "frame_header.cc: Invalid blend_mode (6) on an extra channel",
         image(m, frame(m, ec_blend=[(6, 0, False, 0)])))
    case("inv_blend_alpha_oob", "frame_header.cc: Invalid alpha channel for blending (alpha_channel 1, one extra channel)",
         image(m, frame(m, blend=(2, 1, False, 0))))
    case("inv_blend_alpha_oob_ec", "frame_header.cc: Invalid alpha channel for blending in an extra channel blending info",
         image(m, frame(m, ec_blend=[(3, 3, False, 0)])))
    case("inv_crop_zero_width", "frame_header.cc: Invalid crop dimensions for frame: zero width",
         image(mf, frame(mf, crop=(0, 0, 0, 4))))
    case("inv_crop_zero_height", "frame_header.cc: Invalid crop dimensions for frame: zero height",
         image(mf, frame(mf, crop=(1, 1, 4, 0))))
    mp = Meta(8, 8, preview=(4, 4))
    case("inv_preview_skip_progressive", "frame_header.cc: Only regular frame could be a preview",
         image(mp, frame(mp, w=4, h=4, ft=3), frame(mp)))
    case("inv_preview_crop", "frame_header.cc: Preview is not compatible with blending (custom_size_or_origin)",
         image(mp, frame(mp, w=4, h=4, crop=(0, 0, 4, 4)), frame(mp)))
    case("inv_preview_blend", "frame_header.cc: Preview is not compatible with blending (mode add)",
         image(mp, frame(mp, w=4, h=4, blend=(1, 0, False, 0)), frame(mp)))
    # loop filter
    for ch, vals in (("x", [-0.125, -0.125, 0.125, 0.0625, 0.125, 0.0625]),
                     ("y", [0.125, 0.0625, -0.125, -0.125, 0.125, 0.0625]),
                     ("b", [0.125, 0.0625, 0.125, 0.0625, -0.125, -0.125])):
        case("inv_gab_%s_zero_kernel" % ch,
             "loop_filter.cc: Gaborish %s weights lead to near 0 unnormalized kernel (1 + 4(w1+w2) = 0)" % ch,
             image(mf, frame(mf, lf=lf_block(gab=True, gabw=vals, epf=0))))
    case("inv_epf_sigma_zero", "loop_filter.cc: EPF: sigma for modular is too small (0)",
         image(mf, frame(mf, lf=lf_block(epf=1, sfm="0x0000"))))
    case("inv_epf_sigma_negative", "loop_filter.cc: EPF: sigma for modular is too small (negative)",
         image(mf, frame(mf, lf=lf_block(epf=1, sfm=-1.0))))
    # frame structure
    case("inv_use_dc_frame_without_lf", "kUseDcFrame but no LF frame was decoded (passes_state.cc: no frame was decoded with level 1)",
         image(mf, frame(mf, flags=32)))
    case("inv_use_dc_frame_level_missing", "kUseDcFrame with only a level-2 LF frame decoded, level 1 needed (passes_state.cc: no frame was decoded with level 1)",
         image(Meta(64, 64), frame(Meta(64, 64), ft=1, dc_level=2), frame(Meta(64, 64), flags=32)))
    case("inv_lf_frame_only", "stream ends after an LF frame (is_last never set, no visible frame): truncated",
         image(Meta(64, 64), frame(Meta(64, 64), ft=1, dc_level=1)))
    case("inv_refonly_only", "stream ends after a reference-only frame: no visible frame",
         image(mf, frame(mf, ft=2, save=0)))
    case("inv_missing_is_last", "single frame with is_last=false and nothing after it: truncated", image(mf, frame(mf, last=False)))
    case("inv_animation_missing_last", "animation whose final frame has is_last=false", image(
        Meta(8, 8, anim=dict()), frame(Meta(8, 8, anim=dict()), last=False, anim=(5,)), frame(Meta(8, 8, anim=dict()), last=False, anim=(5,))))
    # TOC
    f = frame(mf)
    case("toc_entry_beyond_end", "TOC entry larger than the remaining stream: truncated section",
         image(mf, f.replace("entry: =bytes($@all)", "entry: 100000")))
    case("toc_entry_zero", "TOC entry 0 for a section that needs data (quant_weights.cc: EOS during DecodeDC)",
         image(mf, f.replace("entry: =bytes($@all)", "entry: 0")))
    case("toc_entry_one_short", "TOC entry one byte smaller than the section's data (encoding.cc: Truncated input)",
         image(mf, f.replace("entry: =bytes($@all)", "entry: =bytes($@all)-1")))
    case("toc_entry_big_selector", "TOC entry in the 14-bit U32 range but the section is that long (padded with zeros)",
         image(mf, at_end(f, "    x\"" + "00" * 1100 + "\"")))
    case("section_trailing_garbage", "section data followed by unread garbage bytes inside the TOC entry (ignored)",
         image(mf, at_end(f, "    x\"deadbeef\"")))
    case("section_nonzero_padding", "non-zero padding bits at the end of the last section byte (libjxl's BitReader::Close does not check them; the dumper flags <!nonzero-pad>)",
         image(mf, f.rpartition("    align\n  }")[0] + "    u1 1\n    align\n  }" + f.rpartition("    align\n  }")[2]))
    case("toc_too_many_entries", "toc.cc: too many toc entries (65665 groups from a 8396801x1 image, group_size_shift 0)",
         image(Meta(8396801, 1), frame(Meta(8396801, 1), gss=0, cut=True)))
    case("toc_no_bytes_after_header",
         "toc.cc: Not enough bytes for TOC: the stream ends exactly at the end of the frame header (3-bit header extension pads it to a byte)",
         image(mf, frame(mf, cut="header", ext={0: 3})))
    case("toc_bit_budget_exceeded",
         "toc.cc: Not enough bytes for TOC: 13 TOC entries (1025x1, gss 0) cannot fit in the remaining bytes",
         image(Meta(1025, 1), frame(Meta(1025, 1), gss=0, cut=True)))
    m2 = Meta(129, 129)
    case("toc_perm_end_too_big", "coeff_order.cc: Invalid permutation size (end=8 > 7 entries)",
         image(m2, frame(m2, gss=0, val=gv, perm=(8, [0] * 7))))
    case("toc_perm_lehmer_oob", "coeff_order.cc: Invalid lehmer code (value 7 for position 0 of 7)",
         image(m2, frame(m2, gss=0, val=gv, perm=(7, [7, 0, 0, 0, 0, 0, 0]))))
    case("toc_perm_partial_end", "permutation with end < size: rest is identity",
         image(m2, frame(m2, gss=0, val=gv, perm=[2, 1, 0])))


if __name__ == "__main__":
    build()
    write_all()
