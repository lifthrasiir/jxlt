#!/usr/bin/env python3
"""Generator for corpus/cases/headers/*.jxlt (codestream header cases).

Usage: corpus/gen/headers.py [outdir]   (default: corpus/cases/headers)
Writes every generated case; `# expect:` lines are preserved from existing
files (run `run.py bless` afterwards for new ones).
"""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "cases", "headers")

SIZE_DEFAULT = "SizeHeader { small: false ysize: 3 ratio: 3 }"  # 4:3 -> 4x3
COLOR_DEFAULT = "ColorEncoding { all_default: true }"


def meta(body="", *, extra=None, depth="BitDepth { floating_point_sample: false bits_per_sample_int: 8 }",
         m16=True, nec=0, ecs="", xyb=False, color=COLOR_DEFAULT, tone="", ext="extensions: 0",
         ):
    """ImageMetadata. extra: text of extra_fields block (None -> extra_fields false)."""
    s = "ImageMetadata {\n all_default: false\n"
    if extra is None:
        s += " extra_fields: false\n"
    else:
        s += " extra_fields: true\n" + extra + "\n"
    s += " " + depth + "\n"
    s += f" modular_16_bit_buffer_sufficient: {'true' if m16 else 'false'}\n"
    s += f" num_extra_channels: {nec}\n" + ecs + "\n"
    s += f" xyb_encoded: {'true' if xyb else 'false'}\n"
    s += " " + color + "\n"
    if extra is not None:
        s += " " + (tone or "ToneMapping { all_default: true }") + "\n"
    s += " " + ext + "\n}"
    return s


def frame(w, h, nchan, *, nec=0, animation=None, ec_shift=(), ec_ups=None, upsampling=1, xyb=False, lab='all', last=True):
    """Modular frame with all-zero samples. animation: text of AnimationFrame fields or None."""
    s = "Frame {\n FrameHeader {\n  all_default: false\n  frame_type: 0 is_modular: true flags: 0 %s upsampling: %d\n" % ("" if xyb else "do_ycbcr: false", upsampling)
    if nec:
        for i in range(nec):
            s += "  ec_upsampling: %s\n" % ((ec_ups or {}).get(i, 1))
    gss = 3 if max(w, h) > 256 else 1
    s += "  group_size_shift: %d\n  Passes { num_passes: 1 }\n  custom_size_or_origin: false\n" % gss
    s += "  BlendingInfo { mode: 0 }\n"
    for i in range(nec):
        s += "  BlendingInfo { mode: 0 }\n"
    if animation is not None:
        s += "  AnimationFrame { %s }\n" % animation
    s += "  is_last: %s\n  name_length: 0\n  LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 0 }\n  extensions: 0\n }\n" % ("true" if last else "false")
    if not last:
        sb = "" if (animation is not None and animation != "duration: 0") else " save_before_color_transform: false"
        s = s.replace("  name_length: 0\n  LoopFilter", "  save_as_reference: 0%s\n  name_length: 0\n  LoopFilter" % sb)
    s += " TOC { permuted: false align entry: =bytes($%s) align }\n $%s All {\n  LfGlobal {\n   LfChannelDequantization { all_default: u1 true }\n   GlobalModular {\n    has_global_tree: u1 true\n" % (lab, lab)
    s += "    MaTree {\n     $t%s %%code { ctxs=6 hybrid=(4,0,0) map=[0*6] prefix }\n     %%symbols $t%s { 1:0 2:0 3:0 4:0 5:0 }\n    }\n" % (lab, lab)
    s += "    $d%s %%code { ctxs=1 hybrid=(4,1,0) }\n" % lab
    s += "    GroupHeader {\n     use_global_tree: u1 true\n     WPHeader { all_default: u1 true }\n     num_transforms: U32[0 | 1 | u4+2 | u8+18] 0\n    }\n"
    n = 0
    # channel sizes
    uw = (w + upsampling - 1) // upsampling
    uh = (h + upsampling - 1) // upsampling
    for c in range(nchan):
        n += uw * uh
    for i in range(nec):
        sh = ec_shift[i] if i < len(ec_shift) else 0
        sh += {1: 0, 2: 1, 4: 2, 8: 3}[(ec_ups or {}).get(i, 1)]
        n += ((uw + (1 << sh) - 1) >> sh) * ((uh + (1 << sh) - 1) >> sh)
    s += "    %%symbols $d%s ctx=0 { " % lab + " ".join("zz(%d)" % (60 + (i * 17 + (i // 7) * 11) % 120) for i in range(n)) + " }\n"
    s += "   }\n  }\n  align\n }\n}\n"
    return s


def doc(purpose, *, size=SIZE_DEFAULT, md=None, ctd="CustomTransformData { all_default: true }",
        fr=None, nchan=3, w=4, h=3, nec=0, raw_cs=None, **fkw):
    if md is None:
        md = meta()
    if fr is None:
        fkw.setdefault("xyb", "xyb_encoded: true" in md)
        fr = frame(w, h, nchan, nec=nec, **fkw)
    body = ('  signature: x"ff0a"\n  ' + size + "\n  " + md + "\n  " + ctd + "\n  align\n  " + fr)
    return ("# expect: pending\n# purpose: %s\n%%jxlt 1\n%%prelude \"jxl-2024\"\n%%stream cs {\n%s}\n" % (purpose, body))


CASES = {}


def case(name, text):
    assert name not in CASES, name
    CASES[name] = text


# Variants that add no coverage over a sibling case; only written with HEADERS_ALL=1.
REDUNDANT = set("""
size_large_ratio2 size_large_ratio3 size_large_ratio4 size_large_ratio5 size_large_ratio6
bitdepth_int1 bitdepth_int24 bitdepth_f_exp16_invalid bitdepth_f_bits64_invalid bitdepth_int64_invalid
color_prim_custom_zero color_xyb_709 color_xyb_dci tone_min_nan tone_lb_inf
ctd_mask_3_u4 ctd_mask_5 ctd_upsampling_all_u4 ctd_upsampling_all_u8 opsin_zero
icc_acescg icc_dci_p3 icc_itu2020 icc_itu709 icc_romm icc_generic_gray22 icc_adobe_rgb
icc_bad_command_big trunc_4 trunc_7 trunc_30 icc_hand_predict_w2_o2_stride icc_tag_size_overflow
""".split())


def emit():
    os.makedirs(OUT, exist_ok=True)
    keep = {n: t for n, t in CASES.items() if n not in REDUNDANT or os.environ.get("HEADERS_ALL")}
    for stale in os.listdir(OUT):
        if stale.endswith(".jxlt") and stale[:-5] not in keep:
            os.remove(os.path.join(OUT, stale))
    for name, text in keep.items():
        p = os.path.join(OUT, name + ".jxlt")
        if os.path.exists(p):
            old = open(p).read().split("\n", 1)[0]
            if old.startswith("# expect:") and "pending" not in old:
                text = old + "\n" + text.split("\n", 1)[1]
        open(p, "w").write(text)
    print(len(keep), "cases")



# ---------------------------------------------------------------- cases
RATIOS = {1: (1, 1), 2: (12, 10), 3: (4, 3), 4: (3, 2), 5: (16, 9), 6: (5, 4), 7: (2, 1)}


def ratio_w(r, h):
    n, d = RATIOS[r]
    return h * n // d


def fnum(x):
    return x


# ---- SizeHeader ----
case("base_rgb", doc("baseline: ImageMetadata with only required fields, 4x3 RGB zeros, modular"))
for r in RATIOS:
    h = 8
    w = ratio_w(r, h)
    n, d = RATIOS[r]
    case("size_small_ratio%d" % r,
         doc("SizeHeader small form (ysize_div8_minus_1) with fixed aspect ratio %d:%d -> %dx%d (headers.cc FixedAspectRatios)" % (n, d, w, h),
             size="SizeHeader { small: true ysize_div8_minus_1: 0 ratio: %d }" % r, w=w, h=h))
    h = 5
    w = ratio_w(r, h)
    case("size_large_ratio%d" % r,
         doc("SizeHeader non-small form with ratio %d (%d:%d), ysize 5 -> %dx5 (floor)" % (r, n, d, w),
             size="SizeHeader { small: false ysize: 5 ratio: %d }" % r, w=w, h=h))
case("size_small_xsize", doc("SizeHeader small form with ratio 0 and explicit xsize_div8_minus_1: 16x8",
     size="SizeHeader { small: true ysize_div8_minus_1: 0 ratio: 0 xsize_div8_minus_1: 1 }", w=16, h=8))
case("size_large_explicit", doc("SizeHeader non-small, ratio 0, explicit xsize 5 and ysize 3",
     size="SizeHeader { small: false ysize: 3 ratio: 0 xsize: 5 }", w=5, h=3))
case("size_tall_u13", doc("SizeHeader xsize/ysize U32 selector 1 (u13+1): 1x600 image",
     size="SizeHeader { small: false ysize: 600 ratio: 0 xsize: 1 }", w=1, h=600))
case("size_wide_u13", doc("SizeHeader xsize U32 selector 1 (u13+1): 600x1 image",
     size="SizeHeader { small: false ysize: 1 ratio: 0 xsize: 600 }", w=600, h=1))
case("size_noncanonical_sel2", doc("SizeHeader with non-canonical U32 selectors 2 (u18+1) and 3 (u30+1) for small values",
     size="SizeHeader { small: false ysize: Dim.2 3 ratio: 0 xsize: Dim.3 4 }", w=4, h=3))
case("size_noncanonical_sel1", doc("SizeHeader with non-canonical U32 selector 1 (u13+1) for ysize and xsize",
     size="SizeHeader { small: false ysize: Dim.1 2 ratio: 0 xsize: Dim.1 2 }", w=2, h=2))
case("size_u30_huge", doc("SizeHeader 2^30 x 2^30 (U32 selector 3): exceeds decoder size limits (size_constraints.h: Image too big)",
     size="SizeHeader { small: false ysize: 1073741824 ratio: 0 xsize: 1073741824 }", fr="", w=3, h=70000))
# ---- orientation / intrinsic size / preview ----
for o in range(1, 9):
    case("orientation_%d" % o, doc("ImageMetadata orientation %d (EXIF) on a 4x3 image: decoder applies the transposition" % o,
         md=meta(extra="orientation_minus_1: %d have_intrinsic_size: false have_preview: false have_animation: false" % (o - 1))))
case("intrinsic_size_small", doc("have_intrinsic_size with a small-form SizeHeader",
     md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: true SizeHeader { small: true ysize_div8_minus_1: 3 ratio: 5 } have_preview: false have_animation: false")))
case("intrinsic_size_large", doc("have_intrinsic_size with a non-small SizeHeader, explicit xsize",
     md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: true SizeHeader { small: false ysize: 1000 ratio: 0 xsize: 2000 } have_preview: false have_animation: false")))


# ---- preview ----
def prev_doc(purpose, pw, ph, pv, **kw):
    fr = frame(pw, ph, 3, lab="p", last=False) + "  " + frame(4, 3, 3)
    return doc(purpose, md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: false have_preview: true %s have_animation: false" % pv), fr=fr, **kw)

case("preview_nondiv8_ratio", prev_doc("preview: div8=false, ysize U32 sel0 (u6+1) 2, ratio 7 (2:1) -> 4x2 preview frame before the main frame",
     4, 2, "PreviewHeader { div8: false ysize: 2 ratio: 7 }"))
case("preview_nondiv8_xsize", prev_doc("preview: div8=false, ratio 0, explicit xsize/ysize selector 0: 5x3 preview",
     5, 3, "PreviewHeader { div8: false ysize: 3 ratio: 0 xsize: 5 }"))
case("preview_ysize_sel1", prev_doc("preview: div8=false, ysize U32 selector 1 (u8+65) = 70, xsize selector 0: 2x70",
     2, 70, "PreviewHeader { div8: false ysize: 70 ratio: 0 xsize: 2 }"))
case("preview_ysize_sel2", prev_doc("preview: div8=false, ysize U32 selector 2 (u10+321) = 330, ratio 0, xsize 1",
     1, 330, "PreviewHeader { div8: false ysize: 330 ratio: 0 xsize: 1 }"))
case("preview_xsize_sel1", prev_doc("preview: div8=false, xsize U32 selector 1 (u8+65) = 80, ysize 1",
     80, 1, "PreviewHeader { div8: false ysize: 1 ratio: 0 xsize: 80 }"))
case("preview_xsize_sel2", prev_doc("preview: div8=false, xsize U32 selector 2 (u10+321) = 330, ysize 1",
     330, 1, "PreviewHeader { div8: false ysize: 1 ratio: 0 xsize: 330 }"))
case("preview_div8", prev_doc("preview: div8=true, ysize_div8 = 1 (selector 2), ratio 0, xsize_div8 = 1: 8x8 preview",
     8, 8, "PreviewHeader { div8: true ysize_div8: 1 ratio: 0 xsize_div8: 1 }"))
case("preview_div8_ratio", prev_doc("preview: div8=true, ysize_div8 = 2, ratio 5 (16:9) -> 28x16",
     28, 16, "PreviewHeader { div8: true ysize_div8: 2 ratio: 5 }"))
case("preview_div8_sel3", prev_doc("preview: div8=true, ysize_div8 selector 3 (u9+33) = 33 (264 rows), xsize_div8 selector 3 = 33... kept to 8x264 via xsize_div8 = 1",
     8, 264, "PreviewHeader { div8: true ysize_div8: 33 ratio: 0 xsize_div8: 1 }"))
case("preview_div8_sel0", prev_doc("preview: div8=true, ysize_div8 selector 0 (const 16) = 128 rows, xsize_div8 = 1",
     8, 128, "PreviewHeader { div8: true ysize_div8: 16 ratio: 0 xsize_div8: 1 }"))
case("preview_div8_xsel0", prev_doc("preview: div8=true, ysize_div8 = 1, xsize_div8 selector 0 (const 16) = 128 columns",
     128, 8, "PreviewHeader { div8: true ysize_div8: 1 ratio: 0 xsize_div8: 16 }"))
case("preview_div8_sel1", prev_doc("preview: div8=true, xsize_div8 selector 1 (const 32) = 256 columns, ysize_div8 1",
     256, 8, "PreviewHeader { div8: true ysize_div8: 1 ratio: 0 xsize_div8: 32 }"))


# ---- animation ----
def anim_doc(purpose, ah, af="duration: 1", frames=None, **kw):
    return doc(purpose, md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: false have_preview: false have_animation: true AnimationHeader { %s }" % ah),
               animation=af, **kw)

case("anim_default_tps", anim_doc("AnimationHeader: tps 100/1 (selector 0 both), loops 0, no timecodes",
     "tps_numerator: 100 tps_denominator: 1 num_loops: 0 have_timecodes: false"))
case("anim_tps_1000_1001", anim_doc("AnimationHeader: tps 1000/1001 (selector 1 both), num_loops 5 (u3)",
     "tps_numerator: 1000 tps_denominator: 1001 num_loops: 5 have_timecodes: false"))
case("anim_tps_custom", anim_doc("AnimationHeader: tps numerator selector 2 (u10+1)=30, denominator selector 2 (u8+1)=7, num_loops selector 2 (u16)",
     "tps_numerator: 30 tps_denominator: 7 num_loops: 1000 have_timecodes: false", af="duration: 200"))
case("anim_tps_big", anim_doc("AnimationHeader: tps numerator selector 3 (u30+1), denominator selector 3 (u10+1), num_loops selector 3 (u32), duration u32",
     "tps_numerator: 1000000 tps_denominator: 1000 num_loops: 100000 have_timecodes: false", af="duration: 100000"))
case("anim_timecodes", anim_doc("AnimationHeader have_timecodes: frame header carries a 32-bit timecode",
     "tps_numerator: 100 tps_denominator: 1 num_loops: 0 have_timecodes: true", af="duration: 1 timecode: 0x01020304"))
case("anim_duration0", anim_doc("AnimationFrame duration 0 (selector 0)", "tps_numerator: 100 tps_denominator: 1 num_loops: 0 have_timecodes: false", af="duration: 0"))
case("anim_duration_u8", anim_doc("AnimationFrame duration selector 2 (u8)", "tps_numerator: 100 tps_denominator: 1 num_loops: 0 have_timecodes: false", af="duration: 77"))
case("anim_timecode_missing", anim_doc("have_timecodes set but frame omits the timecode: header misparsed, decoding fails later",
     "tps_numerator: 100 tps_denominator: 1 num_loops: 0 have_timecodes: true", af="duration: 1"))
case("anim_orientation_preview", doc("animation together with orientation 6 and an intrinsic size",
     md=meta(extra="orientation_minus_1: 5 have_intrinsic_size: true SizeHeader { small: true ysize_div8_minus_1: 0 ratio: 1 } have_preview: false have_animation: true AnimationHeader { tps_numerator: 100 tps_denominator: 1 num_loops: 0 have_timecodes: false }"),
     animation="duration: 3"))

# ---- bit depth ----
def bd(fl, bits, exp=None):
    if not fl:
        return "BitDepth { floating_point_sample: false bits_per_sample_int: %d }" % bits
    return "BitDepth { floating_point_sample: true bits_per_sample_float: U32[32 | 16 | 24 | u6+1] %d exponent_bits_per_sample_minus_1: %d }" % (bits, exp - 1)

for b in (10, 12, 16, 1, 24, 31):
    case("bitdepth_int%d" % b, doc("integer samples, bits_per_sample %d" % b, md=meta(depth=bd(False, b), m16=(b <= 16))))
case("bitdepth_int16_not_m16", doc("16-bit with modular_16_bit_buffer_sufficient=false", md=meta(depth=bd(False, 16), m16=False)))
case("bitdepth_int32_invalid", doc("bits_per_sample 32 integer: image_metadata.cc BitDepth: Invalid bits_per_sample > 31", md=meta(depth=bd(False, 32), m16=False)))
case("bitdepth_int64_invalid", doc("bits_per_sample 64 integer: Invalid bits_per_sample", md=meta(depth=bd(False, 64), m16=False)))
case("bitdepth_f32", doc("float32 samples (8 exponent bits)", md=meta(depth=bd(True, 32, 8), m16=False)))
case("bitdepth_f16", doc("float16 samples (5 exponent bits)", md=meta(depth=bd(True, 16, 5), m16=False)))
case("bitdepth_f24", doc("float24 samples (selector 2, 7 exponent bits)", md=meta(depth=bd(True, 24, 7), m16=False)))
case("bitdepth_bf16", doc("bfloat16-like: 16 bits, 8 exponent bits, 7 mantissa bits", md=meta(depth=bd(True, 16, 8), m16=False)))
case("bitdepth_f_custom", doc("float with explicit bits (selector 3): 12 bits, 4 exponent bits, 7 mantissa", md=meta(depth=bd(True, 12, 4), m16=False)))
case("bitdepth_f_min_mantissa", doc("float with the minimal 2 mantissa bits: 11 bits, 8 exponent bits", md=meta(depth=bd(True, 11, 8), m16=False)))
case("bitdepth_f_max_mantissa", doc("float with the maximal 23 mantissa bits: 32 bits, 8 exponent bits is the maximum; 31 bits, 7 exponent", md=meta(depth=bd(True, 31, 7), m16=False)))
case("bitdepth_f_exp1_invalid", doc("float with 1 exponent bit: image_metadata.cc Invalid exponent_bits_per_sample", md=meta(depth=bd(True, 16, 1), m16=False)))
case("bitdepth_f_exp9_invalid", doc("float with 9 exponent bits: Invalid exponent_bits_per_sample", md=meta(depth=bd(True, 32, 9), m16=False)))
case("bitdepth_f_exp16_invalid", doc("float with 16 exponent bits: Invalid exponent_bits_per_sample", md=meta(depth=bd(True, 32, 16), m16=False)))
case("bitdepth_f_mant1_invalid", doc("float with 1 mantissa bit (10 bits, 8 exponent): Invalid bits_per_sample", md=meta(depth=bd(True, 10, 8), m16=False)))
case("bitdepth_f_mant24_invalid", doc("float with 24 mantissa bits (33 bits, 8 exponent): Invalid bits_per_sample", md=meta(depth=bd(True, 33, 8), m16=False)))
case("bitdepth_f_bits64_invalid", doc("float with 64 bits: mantissa too large", md=meta(depth=bd(True, 64, 8), m16=False)))


# ---- extra channels ----
D8 = "BitDepth { floating_point_sample: false bits_per_sample_int: 8 }"


def eci(type_=0, depth=D8, dim_shift=None, name="", tail="", allnd=True):
    t = "ExtraChannelInfo { all_default: false type: %s %s " % (type_, depth)
    t += "dim_shift: %s " % ("0" if dim_shift is None else dim_shift)
    t += "name_length: %d %s " % (len(name.encode()), ('name: "%s"' % name) if name else "")
    return t + tail + " }"


def ec_doc(purpose, ecs, **kw):
    n = len(ecs)
    return doc(purpose, md=meta(nec=n, ecs="\n".join(ecs)), nec=n, **kw)

case("ec_alpha_default", ec_doc("one extra channel with all_default ExtraChannelInfo (8-bit alpha)", ["ExtraChannelInfo { all_default: true }"]))
case("ec_alpha_explicit", ec_doc("alpha ExtraChannelInfo spelled out, alpha_associated false", [eci(0, tail="alpha_associated: false")]))
case("ec_alpha_premul", ec_doc("alpha with alpha_associated (premultiplied) true", [eci(0, tail="alpha_associated: true")]))
case("ec_alpha_16bit", ec_doc("16-bit alpha channel with its own BitDepth",
     [eci(0, depth="BitDepth { floating_point_sample: false bits_per_sample_int: 16 }", tail="alpha_associated: false")]))
case("ec_alpha_float", ec_doc("float32 alpha channel (BitDepth floating point inside ExtraChannelInfo)",
     [eci(0, depth=bd(True, 32, 8), tail="alpha_associated: false")]))
case("ec_depth", ec_doc("depth extra channel", [eci(1)]))
case("ec_spot", ec_doc("spot colour extra channel with F16 colour (r,g,b,a) = (1, 0.5, 0.25, 0.75)", [eci(2, tail="spot_color: F16 1 spot_color: F16 0.5 spot_color: F16 0.25 spot_color: F16 0.75")]))
case("ec_selection_mask", ec_doc("selection mask extra channel", [eci(3)]))
case("ec_black", ec_doc("black (K) extra channel", [eci(4)]))
for sel, v in enumerate((1, 3, 5, 100)):
    case("ec_cfa_%d" % v, ec_doc("CFA extra channel, cfa_channel %d (selector %d)" % (v, sel), [eci(5, tail="cfa_channel: %d" % v)]))
case("ec_thermal", ec_doc("thermal extra channel", [eci(6)]))
case("ec_optional", ec_doc("optional extra channel (type 16, U32 selector 3)", [eci(16)]))
case("ec_name", ec_doc("extra channel with a 5-byte name (name_length selector 1)", [eci(0, name="alpha", tail="alpha_associated: false")]))
case("ec_name_long", ec_doc("extra channel with a 20-byte name (name_length selector 2, u5+16)", [eci(0, name="x" * 20, tail="alpha_associated: false")]))
case("ec_name_utf8", ec_doc("extra channel with a UTF-8 name (multi-byte characters)", [eci(0, name="α☃a", tail="alpha_associated: false")]))
case("ec_name_invalid_utf8", ec_doc("extra channel name that is not valid UTF-8 (bytes ff fe): libjxl does not validate the name encoding",
     ["ExtraChannelInfo { all_default: false type: 0 %s dim_shift: 0 name_length: 2 name: x\"fffe\" alpha_associated: false }" % D8]))
case("ec_name_long2", ec_doc("extra channel with a 60-byte name (name_length selector 3, u10+48)", [eci(0, name="n" * 60, tail="alpha_associated: false")]))
case("ec_dim_shift1", ec_doc("alpha extra channel with dim_shift 1 (selector 3, u3+1): half-resolution channel",
     [eci(0, dim_shift=1, tail="alpha_associated: false")], ec_shift=(1,)))
case("ec_dim_shift3", ec_doc("alpha extra channel with dim_shift 3 (selector 1): 1/8 resolution", [eci(0, dim_shift=3, tail="alpha_associated: false")], ec_shift=(3,)))
case("ec_dim_shift4", ec_doc("dim_shift 4 (selector 2) -> 1<<4 > 8: image_metadata.cc dim_shift too large", [eci(0, dim_shift=4, tail="alpha_associated: false")], ec_shift=(4,)))
case("ec_dim_shift8", ec_doc("dim_shift 8 (u3+1, selector 3): dim_shift too large", [eci(0, dim_shift=8, tail="alpha_associated: false")], ec_shift=(8,)))
case("ec_type_unknown", ec_doc("extra channel type 15 (kUnknown): image_metadata.cc Unknown extra channel", [eci(15)]))
case("ec_type_reserved", ec_doc("extra channel type 7, reserved0 (field_encodings.h: Invalid value 7 for ExtraChannel)", [eci(7)]))
case("ec_type_reserved14", ec_doc("extra channel type 14, reserved7 (field_encodings.h: Invalid value 14 for ExtraChannel)", [eci(14)]))
case("ec_type_17", ec_doc("extra channel type 17 (field_encodings.h: Invalid value 17 for ExtraChannel)", [eci(17)]))
case("ec_type_81", ec_doc("extra channel type 81, the largest selector 3 value (field_encodings.h: Value 81 too large for ExtraChannel)", [eci(81)]))
case("ec_two", ec_doc("alpha + depth extra channels", [eci(0, tail="alpha_associated: false"), eci(1)]))
case("ec_five", ec_doc("five extra channels of different types (num_extra_channels selector 2, u4+2)",
     [eci(0, tail="alpha_associated: false"), eci(1), eci(2, tail="spot_color: F16 0 spot_color: F16 1 spot_color: F16 0 spot_color: F16 1"), eci(3), eci(6)]))
case("ec_many_noncanon", doc("num_extra_channels using selector 3 (u12+1) non-canonically for 2 channels",
     md=meta(nec="U32[0 | 1 | u4+2 | u12+1].3 2", ecs="\n".join([eci(0, tail="alpha_associated: false"), eci(1)])), nec=2))


# ---- color encoding ----
def xy(x, y, sel=None):
    return "Customxy { x: =zz(%d) y: =zz(%d) }" % (x, y)


def ce(cs=0, wp=1, prim=1, tf=13, gamma=None, intent=1, white_xy=None, prim_xy=None, want_icc=False, wp_enc=True, prim_enc=True, tf_enc=True):
    t = "ColorEncoding { all_default: false want_icc: %s color_space: %d " % ("true" if want_icc else "false", cs)
    if not want_icc:
        if cs != 2:
            t += "white_point: %d " % wp
            if wp == 2:
                t += white_xy + " "
        if cs in (0, 3):
            t += "primaries: %d " % prim
            if prim == 2:
                t += " ".join(prim_xy) + " "
        if cs != 2:
            if gamma is not None:
                t += "CustomTransferFunction { have_gamma: true gamma: %d } " % gamma
            else:
                t += "CustomTransferFunction { have_gamma: false transfer_function: %d } " % tf
        t += "rendering_intent: %d " % intent
    return t + "}"


def cdoc(purpose, color, nchan=3, **kw):
    return doc(purpose, md=meta(color=color, **kw), nchan=nchan)


case("color_srgb_explicit", cdoc("ColorEncoding spelled out: RGB, D65, sRGB primaries, sRGB transfer, relative intent (not all_default)", ce()))
for name, wp in (("e", 10), ("dci", 11)):
    case("color_white_%s" % name, cdoc("ColorEncoding white_point %d (%s)" % (wp, name), ce(wp=wp)))
case("color_white_custom", cdoc("custom white point (x,y) = (0.3127, 0.3290): Customxy U32 selector 1 (zigzag-packed values in [2^19, 2^20))",
     ce(wp=2, white_xy=xy(312700, 329000))))
case("color_white_custom_neg", cdoc("custom white point with negative x: jxl_cms_internal.h Invalid white point (wx < 0), rejected when the header builds the ICC",
     ce(wp=2, white_xy=xy(-1000, 329000))))
case("color_white_custom_big", cdoc("custom white point x=2.0 (Customxy selector 3): wx > 1 is an Invalid white point",
     ce(wp=2, white_xy=xy(2000000, 2000000))))
case("color_white_custom_sel2", cdoc("custom white point (0.7, 0.7) (Customxy selector 2): valid per range check wx,wy in [0,1]",
     ce(wp=2, white_xy=xy(700000, 700000))))
case("color_white_custom_degenerate", cdoc("custom white point y = 0 (jxl_cms_internal.h: Invalid WhitePoint, wy must be > 0)",
     ce(wp=2, white_xy=xy(312700, 0))))
for name, prim in (("2100", 9), ("p3", 11)):
    case("color_prim_%s" % name, cdoc("primaries %d (%s)" % (prim, name), ce(prim=prim)))
case("color_prim_custom", cdoc("custom primaries (Rec.709 values) as Customxy",
     ce(prim=2, prim_xy=[xy(640000, 330000), xy(300000, 600000), xy(150000, 60000)])))
case("color_prim_custom_neg", cdoc("custom primaries with a negative y (ACES AP0-like blue primary), selector 0 and 1 of Customxy",
     ce(prim=2, prim_xy=[xy(734700, 265300), xy(0, 1000000), xy(10000, -77000)])))
case("color_prim_custom_sel3", cdoc("custom primaries with large coordinates (Customxy selector 3 for x=2.0)",
     ce(prim=2, prim_xy=[xy(2000000, 330000), xy(300000, 600000), xy(150000, 60000)])))
case("color_prim_custom_degenerate", cdoc("custom primaries all identical: singular matrix, ICC creation fails (matrix_ops.h: Matrix determinant is too close to 0)",
     ce(prim=2, prim_xy=[xy(640000, 330000)] * 3)))
case("color_prim_custom_zero", cdoc("custom primaries with y=0 values",
     ce(prim=2, prim_xy=[xy(640000, 0), xy(300000, 0), xy(150000, 0)])))
case("color_prim_invalid", cdoc("primaries enum 3 is not a valid Primaries value (field_encodings.h: Invalid value 3 for Primaries)", ce(prim=3)))
case("color_wp_invalid", cdoc("white_point enum 3 is not valid (field_encodings.h: Invalid value 3 for WhitePoint)", ce(wp=3)))
for name, tf in (("709", 1), ("linear", 8), ("pq", 16), ("dci", 17), ("hlg", 18)):
    case("color_tf_%s" % name, cdoc("transfer function %d (%s)" % (tf, name), ce(tf=tf)))
case("color_tf_unknown", cdoc("transfer function kUnknown (2) without ICC: color_encoding_internal.cc 'No ICC but tf unknown'", ce(tf=2)))
case("color_tf_invalid", cdoc("transfer function enum 3 is not valid (field_encodings.h: Invalid value 3 for TransferFunction)", ce(tf=3)))
for g in (10000000, 4545454, 1221):
    case("color_gamma_%d" % g, cdoc("custom gamma %d / 1e7" % g, ce(gamma=g)))
case("color_gamma_zero", cdoc("custom gamma 0: Invalid gamma", ce(gamma=0)))
case("color_gamma_too_small", cdoc("custom gamma 1220 (< 1e7/8192): Invalid gamma", ce(gamma=1220)))
case("color_gamma_too_big", cdoc("custom gamma 10000001 (> 1e7): Invalid gamma", ce(gamma=10000001)))
case("color_gamma_max24", cdoc("custom gamma 2^24-1: Invalid gamma", ce(gamma=16777215)))
for i in (0, 2, 3):
    case("color_intent_%d" % i, cdoc("rendering intent %d" % i, ce(intent=i)))
case("color_intent_invalid", cdoc("rendering_intent enum 4 is not valid (field_encodings.h: Invalid value 4 for RenderingIntent)", ce(intent=4)))
case("color_gray", cdoc("gray color space (no primaries), sRGB tf; 1 channel", ce(cs=1), nchan=1))
case("color_gray_linear", cdoc("gray color space with linear tf and custom white point", ce(cs=1, tf=8, wp=2, white_xy=xy(333333, 333333)), nchan=1))
case("color_gray_gamma", cdoc("gray with custom gamma, DCI white", ce(cs=1, gamma=4545454, wp=11, intent=3), nchan=1))
case("color_space_unknown_noicc", cdoc("color_space kUnknown (3) without ICC: 'No ICC but cs'", ce(cs=3)))
case("color_space_invalid", cdoc("color_space enum 4 is not valid (field_encodings.h: Invalid value 4 for ColorSpace)", ce(cs=4)))
case("color_space_xyb_perceptual", cdoc("color_space kXYB (2) in ColorEncoding with perceptual intent: implicit white point, no primaries, implicit gamma 1/3 transfer; builds an XYB ICC profile", ce(cs=2, intent=0)))
case("color_space_xyb_no_xyb_encoded", cdoc("color_space kXYB (2) with relative rendering intent: jxl_cms_internal.h: Only perceptual rendering intent implemented for XYB; dumper accepts it", ce(cs=2)))
case("color_xyb_cs_xyb", doc("xyb_encoded=true with ColorEncoding colour space kXYB and perceptual intent", md=meta(xyb=True, color=ce(cs=2, intent=0))))
case("color_xyb", doc("xyb_encoded=true with ColorEncoding all_default (sRGB output): opsin inverse in dec_xyb.cc", md=meta(xyb=True)))
case("color_xyb_p3", doc("xyb_encoded with display P3 primaries colour encoding", md=meta(xyb=True, color=ce(prim=11))))
case("color_xyb_linear", doc("xyb_encoded with linear transfer", md=meta(xyb=True, color=ce(tf=8))))
case("color_xyb_pq", doc("xyb_encoded with PQ transfer and 2100 primaries", md=meta(xyb=True, color=ce(prim=9, tf=16))))
case("color_xyb_hlg", doc("xyb_encoded with HLG transfer and 2100 primaries", md=meta(xyb=True, color=ce(prim=9, tf=18))))
case("color_xyb_gray", doc("xyb_encoded with gray colour space: 3 channels in frame still", md=meta(xyb=True, color=ce(cs=1)), nchan=3))
case("color_xyb_gamma", doc("xyb_encoded with custom gamma transfer", md=meta(xyb=True, color=ce(gamma=4545454))))
case("color_xyb_709", doc("xyb_encoded with BT.709 transfer", md=meta(xyb=True, color=ce(tf=1))))
case("color_xyb_dci", doc("xyb_encoded with DCI gamma 2.6 transfer", md=meta(xyb=True, color=ce(tf=17, prim=11, wp=11))))
case("color_xyb_custom_prim", doc("xyb_encoded with custom primaries and white point",
     md=meta(xyb=True, color=ce(prim=2, prim_xy=[xy(680000, 320000), xy(265000, 690000), xy(150000, 60000)], wp=2, white_xy=xy(312700, 329000)))))


# ---- ToneMapping ----
import struct


def f16(v):
    return "F16 0x%04x" % struct.unpack("<H", struct.pack("<e", v))[0]


def tm(it=255, mn=0, rel=False, lb=0):
    return "ToneMapping { all_default: false intensity_target: F16 %s min_nits: F16 %s relative_to_max_display: %s linear_below: F16 %s }" % (it, mn, "true" if rel else "false", lb)


def tdoc(purpose, tone, color=COLOR_DEFAULT, **kw):
    return doc(purpose, md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: false have_preview: false have_animation: false", tone=tone, color=color, **kw))

case("tone_default_explicit", tdoc("ToneMapping spelled out with default values (255 nits, min 0)", tm()))
case("tone_hdr", tdoc("ToneMapping intensity_target 1000, min_nits 0.5", tm(1000, 0.5)))
case("tone_pq", tdoc("PQ image with intensity_target 10000 nits", tm(10000, 0), color=ce(prim=9, tf=16)))
case("tone_hlg", tdoc("HLG image with intensity_target 1000 nits, linear_below 0", tm(1000, 0), color=ce(prim=9, tf=18)))
case("tone_relative", tdoc("ToneMapping relative_to_max_display with linear_below 0.5", tm(500, 0, True, 0.5)))
case("tone_abs_linear_below", tdoc("ToneMapping absolute linear_below 100 (allowed >1 when not relative)", tm(500, 1, False, 100)))
case("tone_min_eq_max", tdoc("ToneMapping min_nits == intensity_target (boundary of the min<=max check)", tm(100, 100)))
case("tone_xyb_pq", doc("xyb_encoded PQ with intensity_target 4000", md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: false have_preview: false have_animation: false", tone=tm(4000, 0), color=ce(prim=9, tf=16), xyb=True)))
case("tone_intensity_zero", tdoc("intensity_target 0: image_metadata.cc invalid intensity target", tm(0, 0)))
case("tone_intensity_neg", tdoc("intensity_target negative (F16 sign bit): invalid intensity target", tm(-1, 0)))
case("tone_min_gt_max", tdoc("min_nits 300 > intensity_target 255: invalid min vs max", tm(255, 300)))
case("tone_min_neg", tdoc("min_nits negative (image_metadata.cc: invalid min)", tm(255, -1)))
case("tone_lb_neg", tdoc("linear_below negative: invalid linear_below", tm(255, 0, False, -1)))
case("tone_lb_rel_gt1", tdoc("relative_to_max_display with linear_below 2 (>1): invalid linear_below", tm(255, 0, True, 2)))
case("tone_nan", tdoc("intensity_target F16 NaN: fields.cc F16 infinity or NaN are not supported", tm("0x7e00", 0)))
case("tone_inf", tdoc("intensity_target F16 +infinity: F16 infinity or NaN are not supported", tm("0x7c00", 0)))
case("tone_min_nan", tdoc("min_nits F16 NaN", tm(255, "0x7e01")))
case("tone_lb_inf", tdoc("linear_below F16 infinity", tm(255, 0, False, "0xfc00")))
case("tone_subnormal", tdoc("min_nits a subnormal F16 (0x0001) and linear_below -0 (0x8000): non-canonical F16 values accepted", tm(255, "0x0001", False, "0x8000")))

# ---- extensions ----
EXTRA0 = "orientation_minus_1: 0 have_intrinsic_size: false have_preview: false have_animation: false"
case("ext_meta_one", doc("ImageMetadata extension bit 0 set with an 8-bit unknown payload: fields.cc skips unknown extension bits",
     md=meta(ext='extensions: 1 extension_bits: 8 b"10110010"')))
case("ext_meta_zero_bits", doc("ImageMetadata extension bit 3 set with zero payload bits",
     md=meta(ext="extensions: 8 extension_bits: 0")))
case("ext_meta_two", doc("ImageMetadata extension bits 2 and 40 (U64 selector for 41-bit value) with 10 and 20 payload bits",
     md=meta(ext='extensions: 0x10000000004 extension_bits: 10 extension_bits: 20 b"1010101010" b"11110000111100001111"')))
case("ext_meta_big", doc("ImageMetadata extension with a 100-bit payload (extension_bits selector with chunks)",
     md=meta(ext='extensions: 1 extension_bits: 100 x"0123456789abcdef01234567" b"1010"')))
case("ext_meta_all_bits", doc("ImageMetadata with all 64 extension bits set, each with 0 payload bits",
     md=meta(ext="extensions: 0xffffffffffffffff " + " ".join("extension_bits: 0" for _ in range(64)))))
case("ext_meta_truncated", doc("ImageMetadata extension claims 1000 payload bits but the stream ends: truncated",
     md=meta(ext='extensions: 1 extension_bits: 1000 x"00"'), fr=""))
case("ext_meta_overflow", doc("ImageMetadata extension sizes 2^63 + 2^63 overflow: fields.cc Extension bits overflowed",
     md=meta(ext='extensions: 3 extension_bits: 0x8000000000000000 extension_bits: 0x8000000000000000'), fr=""))
case("ext_meta_huge", doc("ImageMetadata extension of 2^40 bits: skipping runs past the end of the stream",
     md=meta(ext='extensions: 1 extension_bits: 0x10000000000'), fr=""))
case("ext_ctd", doc("CustomTransformData with all_default false and mask 0, plus unknown extension? (CustomTransformData has no extensions: default mask only)",
     ctd="CustomTransformData { all_default: false custom_weights_mask: 0 }"))
case("ext_loopfilter_unknown", doc("LoopFilter extension bit set with 12 payload bits, FrameHeader without extensions: libjxl ReadVisitor keeps the nested extension position, so the outer EndExtensions fails (Read more extension bits than budgeted); a spec-conformant decoder would skip it",
     fr=frame(4, 3, 3).replace("LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 0 }", 'LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 2 extension_bits: 12 b"101010101010" }')))
case("ext_loopfilter_and_frame_unknown", doc("LoopFilter extension (12 bits) and FrameHeader extension (3 bits) both present: libjxl ReadVisitor does not reset total_extension_bits_ after the nested bundle, so the frame header skips 15 bits and misparses the TOC (a conformant decoder skips only 3)",
     fr=frame(4, 3, 3).replace("LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 0 }", 'LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 2 extension_bits: 12 b"101010101010" }').replace("  extensions: 0\n }\n TOC", '  extensions: 1 extension_bits: 3 b"101"\n }\n TOC')))
case("ext_frameheader_unknown", doc("FrameHeader extension bits 0 and 1 with 3 and 5 payload bits (skipped)",
     fr=frame(4, 3, 3).replace("  extensions: 0\n }\n TOC", '  extensions: 3 extension_bits: 3 extension_bits: 5 b"101" b"01101"\n }\n TOC')))


# ---- CustomTransformData ----
SQ16 = dict(size="SizeHeader { small: true ysize_div8_minus_1: 1 ratio: 1 }", w=16, h=16)

def wts(n, seed=0):
    return " ".join("upsampling%d_weights: %s" % (k, f16(((i * 7 + seed) % 11 - 5) * 0.01 + 0.03)) for i in range(n) for k in [{15: 2, 55: 4, 210: 8}[n]])


def ctd_text(mask, opsin=None):
    t = "CustomTransformData { all_default: false "
    if opsin is not None:
        t += opsin + " "
    t += "custom_weights_mask: %d " % mask
    for bit, n in ((1, 15), (2, 55), (4, 210)):
        if mask & bit:
            t += wts(n, bit) + " "
    return t + "}"

for up, mask in ((2, 1), (4, 2), (8, 4)):
    case("ctd_upsampling%d_weights" % up, doc("CustomTransformData with custom %dx upsampling kernel (mask %d) used by a frame with upsampling %d" % (up, mask, up),
         ctd=ctd_text(mask), upsampling=up, **(SQ16 if up > 2 else {})))
case("ctd_upsampling_all", doc("CustomTransformData with all three custom upsampling kernels (mask 7), frame upsampling 2",
     ctd=ctd_text(7), upsampling=2))
case("ctd_upsampling_all_u4", doc("all three custom kernels, frame upsampling 4", ctd=ctd_text(7), upsampling=4, **SQ16))
case("ctd_upsampling_all_u8", doc("all three custom kernels, frame upsampling 8", ctd=ctd_text(7), upsampling=8, **SQ16))
case("ctd_mask_unused", doc("custom 4x kernel supplied but the frame uses upsampling 1: kernel is parsed but unused", ctd=ctd_text(2)))
case("ctd_mask_5", doc("mask 5 (2x and 8x kernels only), frame upsampling 8", ctd=ctd_text(5), upsampling=8, **SQ16))
case("ctd_mask_3_u4", doc("mask 3 (2x and 4x kernels), frame upsampling 4 (default 8x unused)", ctd=ctd_text(3), upsampling=4, **SQ16))
case("upsampling_default2", doc("default 2x upsampling kernel (CustomTransformData all_default) on a 4x3 image from 2x2 data", upsampling=2))
case("upsampling_default4", doc("default 4x upsampling kernel", upsampling=4, **SQ16))
case("upsampling_default8", doc("default 8x upsampling kernel", upsampling=8, **SQ16))
case("upsampling_ec", doc("extra channel with its own ec_upsampling 2 while color upsampling is 1", md=meta(nec=1, ecs="ExtraChannelInfo { all_default: true }"), nec=1, ec_ups={0: 2}, ec_shift=(0,)))

# opsin inverse matrix (only present when xyb_encoded)
DEF_INV = [11.031566901960783, -9.866943921568629, -0.16462299647058826, -3.254147380392157, 4.418770392156863, -0.16462299647058826,
           -3.6588512862745097, 2.7129230470588235, 1.9459282392156863]
DEF_BIAS = [-0.0037930732552754493] * 3 + [1.0]
DEF_QB = [1 - 0.05465007330715401, 1 - 0.07005449891748593, 1 - 0.049935103337343655, 0.145]


def opsin(inv=None, bias=None, qb=None):
    inv = inv or DEF_INV
    bias = bias or DEF_BIAS
    qb = qb or DEF_QB
    t = "OpsinInverseMatrix { all_default: false "
    t += " ".join("inverse_matrix: " + f16(v) for v in inv) + " "
    t += " ".join("opsin_biases: " + f16(v) for v in bias[:3]) + " "
    t += " ".join("quant_biases: " + f16(v) for v in qb) + " }"
    return t

XYB = dict(xyb=True)
case("opsin_default_explicit", doc("xyb_encoded; OpsinInverseMatrix spelled out with (f16-rounded) default values",
     md=meta(xyb=True), ctd="CustomTransformData { all_default: false %s custom_weights_mask: 0 }" % opsin()))
case("opsin_all_default_nested", doc("xyb_encoded; CustomTransformData not all_default but nested OpsinInverseMatrix all_default",
     md=meta(xyb=True), ctd="CustomTransformData { all_default: false OpsinInverseMatrix { all_default: true } custom_weights_mask: 0 }"))
case("opsin_scaled", doc("xyb_encoded with inverse matrix scaled by 0.9: output darker",
     md=meta(xyb=True), ctd="CustomTransformData { all_default: false %s custom_weights_mask: 0 }" % opsin(inv=[v * 0.9 for v in DEF_INV])))
case("opsin_identity", doc("xyb_encoded with identity inverse matrix",
     md=meta(xyb=True), ctd="CustomTransformData { all_default: false %s custom_weights_mask: 0 }" % opsin(inv=[1, 0, 0, 0, 1, 0, 0, 0, 1])))
case("opsin_bias", doc("xyb_encoded with custom opsin biases (-0.01) and quant biases (0.5, 0.5, 0.5, 0.2)",
     md=meta(xyb=True), ctd="CustomTransformData { all_default: false %s custom_weights_mask: 0 }" % opsin(bias=[-0.01] * 3 + [1], qb=[0.5, 0.5, 0.5, 0.2])))
case("opsin_zero", doc("xyb_encoded with an all-zero inverse matrix",
     md=meta(xyb=True), ctd="CustomTransformData { all_default: false %s custom_weights_mask: 0 }" % opsin(inv=[0] * 9)))
case("opsin_and_upsampling", doc("xyb_encoded with custom opsin matrix and 2x kernel, frame upsampling 2",
     md=meta(xyb=True), ctd=ctd_text(1, opsin(inv=[v * 1.1 for v in DEF_INV])), upsampling=2))
case("opsin_not_xyb_misparse", doc("OpsinInverseMatrix fields written although xyb_encoded=false: they are not read (nested bundle is conditional), so the decoder misparses (dec_bit_reader.h: Non-zero padding bits)",
     ctd="CustomTransformData { all_default: false %s custom_weights_mask: 0 }" % opsin()))
case("ctd_f16_nan", doc("custom upsampling weight F16 NaN (fields.cc: F16 infinity or NaN are not supported)",
     ctd="CustomTransformData { all_default: false custom_weights_mask: 1 " + " ".join("upsampling2_weights: F16 0x7e00" for _ in range(15)) + " }"))
case("opsin_f16_inf", doc("opsin inverse matrix entry F16 infinity (fields.cc: F16 infinity or NaN are not supported)",
     md=meta(xyb=True), ctd="CustomTransformData { all_default: false OpsinInverseMatrix { all_default: false " + " ".join("inverse_matrix: F16 0x7c00" for _ in range(9)) + " " + " ".join("opsin_biases: F16 0" for _ in range(3)) + " " + " ".join("quant_biases: F16 0" for _ in range(4)) + " } custom_weights_mask: 0 }"))


# ---- ICC profiles from cjxl (needs magick, cjxl, macOS ColorSync profiles; skipped when unavailable) ----
import shutil, subprocess, tempfile

REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
JXLT = os.path.join(REPO, "target", "release", "jxlt")
PROFDIR = "/System/Library/ColorSync/Profiles"


def cjxl_icc_case(name, purpose, profile, gray=False):
    path = os.path.join(PROFDIR, profile + ".icc")
    if not (shutil.which("magick") and shutil.which("cjxl") and os.path.exists(path) and os.path.exists(JXLT)):
        return
    with tempfile.TemporaryDirectory() as d:
        png = os.path.join(d, "a.png")
        jxl = os.path.join(d, "a.jxl")
        src = ["gradient:black-white", "-colorspace", "Gray"] if gray else ["gradient:red-blue"]
        subprocess.run(["magick", "-size", "4x3"] + src + ["-depth", "8", "-profile", path, png], check=True, capture_output=True)
        subprocess.run(["cjxl", png, jxl, "-d", "0", "-e", "3"], check=True, capture_output=True)
        dump = subprocess.run([JXLT, "dump", jxl], check=True, capture_output=True, text=True).stdout
    case(name, "# expect: pending\n# purpose: %s\n%s" % (purpose, dump))

for nm, prof, gray, why in (
        ("display_p3", "Display P3", False, "Display P3 profile (parametric curves, chad/XYZ tags)"),
        ("adobe_rgb", "AdobeRGB1998", False, "Adobe RGB (1998): gamma 2.2 curv tags, XYZ tags"),
        ("acescg", "ACESCG Linear", False, "ACEScg linear profile with custom primaries"),
        ("dci_p3", "DCI(P3) RGB", False, "DCI P3 profile"),
        ("itu2020", "ITU-2020", False, "ITU-R BT.2020 profile (para or curv tags)"),
        ("itu709", "ITU-709", False, "ITU-R BT.709 profile"),
        ("romm", "ROMM RGB", False, "ROMM RGB (ProPhoto) profile"),
        ("generic_rgb", "Generic RGB Profile", False, "Generic RGB profile with large desc/mluc tags"),
        ("generic_gray", "Generic Gray Profile", True, "gray ICC profile (kTRC, gray colour space)"),
        ("generic_gray22", "Generic Gray Gamma 2.2 Profile", True, "gray gamma 2.2 ICC profile with long tag tables"),
        ("srgb", "sRGB Profile", False, "macOS sRGB profile that cjxl recognises as sRGB and stores without ICC")):
    cjxl_icc_case("icc_" + nm, "ICC: cjxl-encoded (entropy coded, lz77 + prediction commands) " + why + ", 4x3 lossless", prof, gray)


# ---- hand-encoded ICC streams (icc_codec.cc) ----
ICC_HEADER = bytes([0, 0, 0, 0, 0, 0, 0, 0, 4, 0, 0, 0, 109, 110, 116, 114, 82, 71, 66, 32, 88, 89, 90, 32, 0, 0, 0, 0, 0, 0, 0, 0,
                    0, 0, 0, 0, 97, 99, 115, 112, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                    0, 0, 0, 0, 0, 0, 246, 214, 0, 1, 0, 0, 0, 0, 211, 45] + [0] * 48)
TAG_STRINGS = [b"cprt", b"wtpt", b"bkpt", b"rXYZ", b"gXYZ", b"bXYZ", b"kXYZ", b"rTRC", b"gTRC", b"bTRC", b"kTRC", b"chad",
               b"desc", b"chrm", b"dmnd", b"dmdd", b"lumi"]
TYPE_STRINGS = [b"XYZ ", b"desc", b"text", b"mluc", b"para", b"curv", b"sf32", b"gbd "]
XYZ_TAGS = (b"rXYZ", b"gXYZ", b"bXYZ", b"kXYZ", b"wtpt", b"bkpt", b"lumi")


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def byte_kind1(b):
    if 97 <= b <= 122 or 65 <= b <= 90: return 0
    if 48 <= b <= 57 or b in (46, 44): return 1
    if b == 0: return 2
    if b == 1: return 3
    if b < 16: return 4
    if b == 255: return 6
    if b > 240: return 5
    return 7


def byte_kind2(b):
    if 97 <= b <= 122 or 65 <= b <= 90: return 0
    if 48 <= b <= 57 or b in (46, 44): return 1
    if b < 16: return 2
    if b > 240: return 3
    return 4


def icc_ctx(i, b1, b2):
    if i <= 128:
        return 0
    return 1 + byte_kind1(b1) + byte_kind2(b2) * 8


def predict_header(res, header, pos):
    if pos == 8 and len(res) >= 8:
        header[80:84] = res[4:8]
    if pos == 41 and len(res) >= 41:
        if res[40] == ord("A"): header[41:44] = b"PPL"
        if res[40] == ord("M"): header[41:44] = b"SFT"
    if pos == 42 and len(res) >= 42:
        if res[40] == ord("S") and res[41] == ord("G"): header[42:44] = b"I "
        if res[40] == ord("S") and res[41] == ord("U"): header[42:44] = b"NW"


def shuffle_perm(size, width):
    height = (size + width - 1) // width
    perm = []
    j = 0
    sidx = 0
    for i in range(size):
        perm.append(j)
        j += height
        if j >= size:
            sidx += 1
            j = sidx
    return perm  # decoded[i] = encoded[perm[i]]


def be32(b, p):
    return int.from_bytes(b[p:p + 4], "big") if p + 4 <= len(b) else 0


def linear_pred(data, start, i, stride, width, order):
    def pv(p1, p2, p3):
        return [p1, 2 * p1 - p2, 3 * p1 - 3 * p2 + p3][order]
    pos = start + i
    if width == 1:
        return pv(data[pos - stride], data[pos - 2 * stride], data[pos - 3 * stride]) & 255
    if width == 2:
        p = start + (i & ~1)
        g = lambda k: (data[p - stride * k] << 8) + data[p - stride * k + 1]
        return ((pv(g(1), g(2), g(3)) & 0xFFFF) >> (0 if (i & 1) else 8)) & 255
    p = start + (i & ~3)
    g = lambda k: (int.from_bytes(data[p - stride * k:p - stride * k + 4], "big") if p - stride * k + 4 <= pos else 0)
    pred = pv(g(1), g(2), g(3)) & 0xFFFFFFFF
    return (pred >> ((3 - (i & 3)) * 8)) & 255


def predict_icc(icc, bulk=None, trc=True, xyz=True, strings=True, types=True, bulk_min=24, bad_flags=None):
    """Encode an ICC profile in the JXL predicted form.
    bulk: None (insert) | ("shuffle", 2|4) | ("predict", width, order, stride|None) for large untyped runs."""
    icc = bytes(icc)
    osize = len(icc)
    data = bytearray()
    cmds = bytearray()
    header = bytearray(ICC_HEADER)
    header[0:4] = osize.to_bytes(4, "big")
    n = min(128, osize)
    for i in range(n):
        h = bytearray(header)
        predict_header(icc[:i], h, i)
        data.append((icc[i] - h[i]) & 255)
    if osize <= 128:
        return varint(osize) + varint(0) + bytes(data)
    numtags = be32(icc, 128)
    cmds += varint(numtags + 1)
    tags = [(icc[132 + 12 * k:136 + 12 * k], be32(icc, 136 + 12 * k), be32(icc, 140 + 12 * k)) for k in range(numtags)]
    prevstart, prevsize = 128 + numtags * 12, 0
    k = 0
    while k < numtags:
        sig, off, size = tags[k]
        consumed = 1
        if trc and sig == b"rTRC" and k + 2 < numtags and tags[k + 1] == (b"gTRC", off, size) and tags[k + 2] == (b"bTRC", off, size):
            code, consumed = 2, 3
        elif xyz and sig == b"rXYZ" and k + 2 < numtags and tags[k + 1][0] == b"gXYZ" and tags[k + 1][1] == off + size and \
                tags[k + 2][0] == b"bXYZ" and tags[k + 2][1] == off + 2 * size and tags[k + 1][2] == size and tags[k + 2][2] == size:
            code, consumed = 3, 3
        elif strings and sig in TAG_STRINGS:
            code = 4 + TAG_STRINGS.index(sig)
        else:
            code = 1
            data += sig
        expect_size = 20 if sig in XYZ_TAGS else prevsize
        flags = 0
        if off != prevstart + prevsize:
            flags |= 64
        if size != expect_size:
            flags |= 128
        cmds.append(code | flags)
        if flags & 64: cmds += varint(off)
        if flags & 128: cmds += varint(size)
        prevstart, prevsize = off, size
        k += consumed
    if numtags:
        cmds.append(0)
    # main content
    rest_start = 128 + 4 + 12 * numtags
    rest = icc[rest_start:]
    i = 0
    run = bytearray()
    res = bytearray(icc[:rest_start])

    def flush():
        nonlocal run, res
        if not run:
            return
        if bulk and len(run) >= bulk_min:
            if bulk[0] == "shuffle":
                w = bulk[1]
                cmds.append(2 if w == 2 else 3)
                cmds.extend(varint(len(run)))
                perm = shuffle_perm(len(run), w)
                enc = bytearray(len(run))
                for ii in range(len(run)):
                    enc[perm[ii]] = run[ii]
                data.extend(enc)
                res += run
                run = bytearray()
                return
            if bulk[0] == "predict":
                _, w, order, stride = bulk
                st = w if stride is None else stride
                if res and ((len(res) - 1) >> 2) >= st:
                    cmds.append(4)
                    cmds.append((w - 1) | (order << 2) | (16 if stride is not None else 0))
                    if stride is not None:
                        cmds.extend(varint(stride))
                    cmds.extend(varint(len(run)))
                    start = len(res)
                    r = bytearray()
                    tmp = bytearray(res)
                    for ii in range(len(run)):
                        pr = linear_pred(tmp, start, ii, st, w, order)
                        r.append((run[ii] - pr) & 255)
                        tmp.append(run[ii])
                    if w > 1:
                        perm = shuffle_perm(len(run), w)
                        enc = bytearray(len(run))
                        for ii in range(len(run)):
                            enc[perm[ii]] = r[ii]
                        r = enc
                    data.extend(r)
                    res += run
                    run = bytearray()
                    return
        cmds.append(1)
        cmds.extend(varint(len(run)))
        data.extend(run)
        res += run
        run = bytearray()

    while i < len(rest):
        ch = rest[i:i + 8]
        if types and len(ch) == 8 and ch[4:] == b"\0\0\0\0" and ch[:4] in TYPE_STRINGS:
            flush()
            idx = TYPE_STRINGS.index(ch[:4])
            if xyz and idx == 0 and len(rest) - i >= 20:
                cmds.append(10)
                data.extend(rest[i + 8:i + 20])
                res += rest[i:i + 20]
                i += 20
            else:
                cmds.append(16 + idx)
                res += ch
                i += 8
            continue
        run.append(rest[i])
        i += 1
    flush()
    return varint(osize) + varint(len(cmds)) + bytes(cmds) + bytes(data)


def unpredict_icc(enc):
    """Reference port of UnpredictICC (used to self-check the encoder above)."""
    pos = 0
    def rv(p, lim):
        v = 0
        for k in range(10):
            b = enc[p]; p += 1
            v |= (b & 0x7F) << (7 * k)
            if not b & 0x80: return v, p
        raise ValueError("varint")
    osize, pos = rv(0, len(enc)); csize, pos = rv(pos, len(enc))
    cpos = pos; cend = pos + csize; pos = cend
    res = bytearray(); header = bytearray(ICC_HEADER); header[0:4] = osize.to_bytes(4, "big")
    for i in range(129):
        if len(res) == osize:
            assert cpos == cend and pos == len(enc); return bytes(res)
        if i == 128: break
        h = bytearray(header); predict_header(res, h, i)
        res.append((enc[pos] + h[i]) & 255); pos += 1
    numtags, cpos = rv(cpos, cend)
    if numtags:
        numtags -= 1
        res += numtags.to_bytes(4, "big")
        pstart = 128 + numtags * 12; psize = 0
        while cpos < cend:
            cmd = enc[cpos]; cpos += 1
            code = cmd & 63
            if code == 0: break
            if code == 1: tag = bytes(enc[pos:pos + 4]); pos += 4
            elif code == 2: tag = b"rTRC"
            elif code == 3: tag = b"rXYZ"
            else: tag = TAG_STRINGS[code - 4]
            res += tag
            tsize = 20 if tag in XYZ_TAGS else psize
            if cmd & 64: tstart, cpos = rv(cpos, cend)
            else: tstart = pstart + psize
            res += tstart.to_bytes(4, "big")
            if cmd & 128: tsize, cpos = rv(cpos, cend)
            res += tsize.to_bytes(4, "big")
            pstart, psize = tstart, tsize
            if code == 2:
                for t in (b"gTRC", b"bTRC"): res += t + tstart.to_bytes(4, "big") + tsize.to_bytes(4, "big")
            if code == 3:
                res += b"gXYZ" + (tstart + tsize).to_bytes(4, "big") + tsize.to_bytes(4, "big")
                res += b"bXYZ" + (tstart + 2 * tsize).to_bytes(4, "big") + tsize.to_bytes(4, "big")
    while cpos < cend:
        cmd = enc[cpos]; cpos += 1
        if cmd == 1:
            n, cpos = rv(cpos, cend); res += enc[pos:pos + n]; pos += n
        elif cmd in (2, 3):
            n, cpos = rv(cpos, cend); blk = bytearray(enc[pos:pos + n]); perm = shuffle_perm(n, 2 if cmd == 2 else 4)
            res += bytes(blk[perm[k]] for k in range(n)); pos += n
        elif cmd == 4:
            fl = enc[cpos]; cpos += 1; w = (fl & 3) + 1; order = (fl & 12) >> 2
            stride = w
            if fl & 16: stride, cpos = rv(cpos, cend)
            n, cpos = rv(cpos, cend); blk = bytearray(enc[pos:pos + n])
            if w > 1:
                perm = shuffle_perm(n, w); blk = bytearray(blk[perm[k]] for k in range(n))
            start = len(res)
            for k in range(n): res.append((linear_pred(res, start, k, stride, w, order) + blk[k]) & 255)
            pos += n
        elif cmd == 10:
            res += b"XYZ \0\0\0\0" + enc[pos:pos + 12]; pos += 12
        else:
            res += TYPE_STRINGS[cmd - 16] + b"\0\0\0\0"
    assert pos == len(enc) and len(res) == osize, (pos, len(enc), len(res), osize)
    return bytes(res)


def icc_block(enc, hybrid="(8,0,0)", extra="", lz=None, enc_size=None, syms=None):
    """ICC { enc_size, entropy code and symbols } for the predicted stream `enc`."""
    n = len(enc)
    sy = []
    for i, b in enumerate(enc):
        c = icc_ctx(i, enc[i - 1] if i > 0 else 0, enc[i - 2] if i > 1 else 0)
        sy.append("%d:%d" % (c, b))
    if syms is not None:
        sy = syms
    lines = []
    for k in range(0, len(sy), 16):
        lines.append("   " + " ".join(sy[k:k + 16]))
    code = ("ctxs=41 hybrid=%s map=[0*" + ("42" if "lz77" in extra else "41") + "]%s") % (hybrid, (" " + extra) if extra else " log_alpha=8")
    return "ICC {\n  enc_size: U64 %d\n  $icc %%code { %s }\n  %%symbols $icc {\n%s\n  }\n }" % (n if enc_size is None else enc_size, code, "\n".join(lines))


def icc_doc(purpose, enc, color="ColorEncoding { all_default: false want_icc: true color_space: 0 }", nchan=3, **kw):
    ctd = "CustomTransformData { all_default: true }\n  " + icc_block(enc, **kw)
    return doc(purpose, md=meta(color=color), ctd=ctd, nchan=nchan)


def prof(name):
    return open(os.path.join(PROFDIR, name + ".icc"), "rb").read() if os.path.exists(os.path.join(PROFDIR, name + ".icc")) else None

GRAY = "ColorEncoding { all_default: false want_icc: true color_space: 1 }"


def icc_valid(name, purpose, profile, color=None, nchan=3, **kw):
    b = prof(profile)
    if b is None:
        return
    enc = predict_icc(b, **{k: v for k, v in kw.items() if k in ("bulk", "trc", "xyz", "strings", "types", "bulk_min")})
    assert unpredict_icc(enc) == b
    hk = {k: v for k, v in kw.items() if k in ("hybrid", "extra")}
    case(name, icc_doc(purpose, enc, nchan=nchan, **({"color": color} if color else {}), **hk))

icc_valid("icc_hand_p3", "hand-built ICC prediction stream for Display P3: tag-list commands (strings, XYZ triple, unknown tags), type-start commands, inserts", "Display P3")
icc_valid("icc_hand_trc", "ICC stream using the rTRC/gTRC/bTRC triple command and kCommandXYZ (ITU-709 profile)", "ITU-709")
icc_valid("icc_hand_no_tagcmds", "ICC stream with no string-tag, TRC/XYZ or type shortcuts: every tag is kCommandTagUnknown (4 keyword bytes in the data stream)", "Display P3",
          trc=False, xyz=False, strings=False, types=False)
icc_valid("icc_hand_shuffle2", "ICC stream where bulk runs use kCommandShuffle2", "AdobeRGB1998", bulk=("shuffle", 2))
icc_valid("icc_hand_shuffle4", "ICC stream where bulk runs use kCommandShuffle4", "ROMM RGB", bulk=("shuffle", 4))
icc_valid("icc_hand_predict_w1_o0", "ICC stream with kCommandPredict width 1, order 0", "Generic RGB Profile", bulk=("predict", 1, 0, None))
icc_valid("icc_hand_predict_w2_o1", "ICC stream with kCommandPredict width 2, order 1 (shuffled residuals)", "ITU-2020", bulk=("predict", 2, 1, None))
icc_valid("icc_hand_predict_w4_o2_stride", "ICC stream with kCommandPredict width 4, order 2 and explicit stride 8", "Generic RGB Profile", bulk=("predict", 4, 2, 8))
icc_valid("icc_hand_predict_w2_o2_stride", "ICC stream with kCommandPredict width 2, order 2 and explicit stride 6", "Generic RGB Profile", bulk=("predict", 2, 2, 6))
icc_valid("icc_hand_gray", "ICC stream for a gray profile (ColorEncoding color_space gray, 1 channel)", "Generic Gray Profile", color=GRAY, nchan=1)
icc_valid("icc_hand_gray_shuffle", "gray ICC profile, shuffle2 bulk, tag unknown commands", "Generic Gray Gamma 2.2 Profile", color=GRAY, nchan=1, bulk=("shuffle", 2), strings=False)
icc_valid("icc_hand_xyz_profile", "XYZ colour space ICC profile (Generic XYZ) declared as RGB-like colour encoding", "Generic XYZ Profile")
icc_valid("icc_hand_lab_profile", "Lab colour space ICC profile (Generic Lab)", "Generic Lab Profile")
_cm = prof("Generic CMYK Profile")
if _cm is not None:
    _cm = bytearray(_cm[:128] + bytes(4))
    _cm[0:4] = (132).to_bytes(4, "big")
    case("icc_hand_cmyk_header", icc_doc("ICC profile with a CMYK colour space header and an empty tag table, in an RGB-channel image (ICC parse reports cmyk)", predict_icc(bytes(_cm))))
def mini_cmyk_profile():
    """CMYK->Lab profile of ~2 KB: header of the system Generic CMYK profile, its wtpt tag, and an A2B0 lut8 with a 2x2x2x2 CLUT"""
    g = prof("Generic CMYK Profile")
    if g is None:
        return None
    ident = b"".join(struct.pack(">i", v) for v in (0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x10000))
    clut = bytearray()
    for i in range(16):
        ink = bin(i).count("1") / 4
        clut += bytes([round(255 * (1 - ink)), 128, 128])
    lut = b"mft1" + bytes(4) + bytes([4, 3, 2, 0]) + ident + bytes(range(256)) * 4 + bytes(clut) + bytes(range(256)) * 3
    tags = [(b"wtpt", g[1908:1928]), (b"A2B0", lut)]
    off = 128 + 4 + 12 * len(tags)
    table, body = b"", b""
    for sig, data in tags:
        table += struct.pack(">4sII", sig, off + len(body), len(data))
        body += data + bytes(-len(data) % 4)
    out = bytearray(g[:128] + struct.pack(">I", len(tags)) + table + body)
    out[0:4] = struct.pack(">I", len(out))
    return bytes(out)


_mc = mini_cmyk_profile()
if _mc is not None:
    case("icc_cmyk_no_black", icc_doc("small CMYK ICC profile (parsed as CMYK by the CMS) in an RGB image without a black extra channel: the output passes with a CMS cannot convert CMYK (dec_cache.cc: Cannot convert CMYK without black channel)", predict_icc(_mc)))
icc_valid("icc_hand_prefix_hybrid", "ICC stream with hybrid uint (4,1,0) code and prefix coding", "Display P3", hybrid="(4,1,0)", extra="prefix")
icc_valid("icc_hand_srgb", "macOS sRGB profile sent as raw ICC (want_icc) so the decoder must recognise it", "sRGB Profile")


# platform signatures that trigger ICCPredictHeader special cases
for nm, sig in (("msft", b"MSFT"), ("sgi", b"SGI "), ("sunw", b"SUNW")):
    b = prof("Display P3")
    if b is not None:
        b = b[:40] + sig + b[44:]
        enc = predict_icc(b)
        assert unpredict_icc(enc) == b
        case("icc_platform_" + nm, icc_doc("ICC stream whose platform signature is %r: header prediction special case in ICCPredictHeader" % sig.decode(), enc))


def raw(osize, cmds, data=b"", hdr=None, pad_to=None):
    enc = varint(osize) + varint(len(cmds)) + bytes(cmds) + (hdr if hdr is not None else bytes(128)) + bytes(data)
    if pad_to and len(enc) < pad_to:
        enc += bytes(pad_to - len(enc))
    return enc


def bad(name, purpose, enc, **kw):
    case(name, icc_doc(purpose, enc, **kw))

bad("icc_empty", "ICC stream decoding to an empty profile (osize 0): decode.cc fails with JXL_DEC_ERROR when the decoded ICC is empty (no message)", bytes([0, 0]))
bad("icc_header_only", "ICC profile of 100 bytes ending inside the 128-byte header prediction loop (valid end), but not a usable profile", varint(100) + varint(0) + bytes(100))
bad("icc_header_128", "ICC profile of exactly 128 bytes (header only, no tag table)", varint(128) + varint(0) + bytes(128))
bad("icc_trunc_varint_csize", "ICC stream (9 bytes) whose second varint is truncated: icc_codec.cc DecodeVarInt truncated input", bytes([5] + [0x80] * 8))
bad("icc_trunc_varint_10th", "ICC stream whose varint has 9 continuation bytes and no 10th byte: DecodeVarInt truncated input (10th byte)", bytes([5] + [0x80] * 9))
bad("icc_varint_11bytes", "ICC stream with a varint whose 10th byte still has the continuation bit: DecodeVarInt varint exceeds 10 bytes", bytes([0x80] * 10))
bad("icc_varint_over64", "ICC stream with a 10-byte varint whose last byte encodes bits above 2^64: DecodeVarInt value exceeds 2^64 - 1", bytes([0xff] * 9 + [0x02]))
bad("icc_varint_2p63", "ICC stream with osize varint = 2^63 (valid varint, not 32-bit): CheckIs32Bit", bytes([0x80] * 9 + [0x01]))
bad("icc_preamble_over64", "ICC stream longer than the 20-byte preamble with an over-long varint (icc_codec.cc: DecodeVarInt: value exceeds 2^64 - 1)", bytes([0xff] * 9 + [0x02]) + bytes(14))
bad("icc_preamble_2p63", "ICC stream longer than 20 bytes with osize = 2^63: CheckPreamble 32-bit check", bytes([0x80] * 9 + [0x01]) + bytes(14))
bad("icc_preamble_csize_big", "ICC stream with commands size larger than the stream (CheckOutOfBounds in CheckPreamble)", varint(300) + varint(1000) + bytes(30))
bad("icc_preamble_trunc", "ICC stream longer than 20 bytes whose second preamble varint has 10 continuation bytes (icc_codec.cc: DecodeVarInt: varint exceeds 10 bytes)", bytes([1]) + bytes([0x80] * 20))
bad("icc_too_large_output", "ICC stream announcing a 2^29-byte decoded profile: CheckPreamble Decoded ICC is too large", varint(1 << 29) + varint(0) + bytes(30))
case("icc_enc_size_huge", doc("ICC enc_size 2^28+1: icc_codec.cc Init Too large encoded profile (rejected before the entropy code is read)",
     md=meta(color="ColorEncoding { all_default: false want_icc: true color_space: 0 }"),
     ctd="CustomTransformData { all_default: true }\n  ICC { enc_size: U64 268435457 }"))
case("icc_enc_size_2p28", doc("ICC enc_size exactly 2^28 (the largest accepted) but no ICC data follows: the entropy code is read from the following frame bits and fails (dec_context_map.cc: Invalid context map)",
     md=meta(color="ColorEncoding { all_default: false want_icc: true color_space: 0 }"),
     ctd="CustomTransformData { all_default: true }\n  ICC { enc_size: U64 268435456 }"))
# command-level errors (header residuals all zero -> predicted header; osize 200)
bad("icc_bad_tagcode", "ICC command stream: tag command with tagcode 63 (> 20): icc_codec.cc Unknown tagcode", raw(300, [2, 63]))
bad("icc_bad_command", "ICC command stream: unknown main-content command 5: Unknown command", raw(300, [0, 5]))
bad("icc_bad_command_big", "ICC command stream: unknown main-content command 200", raw(300, [0, 200]))
bad("icc_bad_width3", "ICC kCommandPredict with width field 2 (width 3): Invalid width", raw(300, [0, 4, 2, 4], b"abcd"))
bad("icc_bad_order3", "ICC kCommandPredict with order 3: Invalid order", raw(300, [0, 4, 12, 4], b"abcd"))
bad("icc_bad_stride_small", "ICC kCommandPredict with explicit stride 1 < width 2: Invalid stride", raw(300, [0, 4, 17, 1, 4], b"abcd"))
bad("icc_bad_stride_big", "ICC kCommandPredict with stride 32 on a 128-byte result (stride*4 >= size): Invalid stride", raw(300, [0, 4, 16, 32, 4], b"abcd"))
bad("icc_stride_boundary", "ICC kCommandPredict with stride 31 on a 128-byte result (largest allowed): valid, but the profile as a whole is not usable", raw(128 + 4, [0, 4, 16, 31, 4], b"abcd"))
bad("icc_predict_truncated_cmd", "ICC kCommandPredict with only one command byte left: CheckOutOfBounds(cpos, 2, commands_end)", raw(300, [0, 4, 0]))
bad("icc_insert_too_long", "ICC kCommandInsert of 50 bytes with only 4 data bytes available: Out of bounds", raw(300, [0, 1, 50], b"abcd"))
bad("icc_shuffle_too_long", "ICC kCommandShuffle2 over more bytes than the data stream holds: Out of bounds", raw(300, [0, 2, 60], b"abcd"))
bad("icc_shuffle4_too_long", "ICC kCommandShuffle4 over more bytes than the data stream holds", raw(300, [0, 3, 60], b"abcd"))
bad("icc_xyz_short", "ICC kCommandXYZ with fewer than 12 data bytes: Out of bounds", raw(300, [0, 10], b"abcd"))
bad("icc_tag_unknown_short", "ICC kCommandTagUnknown with no keyword bytes left: Out of bounds", raw(300, [2, 1]))
bad("icc_not_all_data", "ICC stream with surplus data bytes after the last command: Not all data used", raw(132, [0, 1, 4], b"abcdEXTRA"))
bad("icc_not_all_commands", "ICC profile completed inside the header loop but with one command left: Not all commands used", varint(100) + varint(1) + bytes([0]) + bytes(100))
bad("icc_result_too_short", "ICC stream whose commands produce fewer bytes than osize: Invalid result size", raw(400, [0, 1, 4], b"abcd"))
bad("icc_result_too_long", "ICC stream whose commands produce more bytes than osize: Invalid result size", raw(130, [0, 1, 6], b"abcdef"))
bad("icc_numtags_overflow", "ICC tag count varint 2^32+2 (numtags-1 does not fit 32 bits): CheckIs32Bit", raw(300, list(varint((1 << 32) + 2))))
bad("icc_tag_offset_overflow", "ICC tag with an explicit offset of 2^33: CheckIs32Bit(tagstart)", raw(300, [2, 64 | 4] + list(varint(1 << 33))))
bad("icc_tag_size_overflow", "ICC tag with an explicit size of 2^33: CheckIs32Bit(tagsize)", raw(300, [2, 128 | 4] + list(varint(1 << 33))))
bad("icc_xyz_tags_overflow", "ICC kCommandTagXYZ with offset near 2^32 so that tagstart + 2*size overflows 32 bits", raw(400, [2, 64 | 128 | 3] + list(varint(0xFFFFFF00)) + list(varint(0x200))))
bad("icc_cmds_end_in_varint", "ICC tag command whose offset varint is cut off by the end of the command stream: truncated (icc_codec.cc: DecodeVarInt: truncated input)", raw(300, [2, 64 | 4]))
bad("icc_data_missing_header", "ICC stream shorter than the 128-byte predicted header: Out of bounds", varint(300) + varint(1) + bytes([0]) + bytes(50))
bad("icc_tag_loop_terminator", "ICC tag list of two tags (cprt, wtpt) closed by a zero command, followed by an insert command: main content after the tag list",
    raw(160, [3, 4, 5, 0, 1, 4], b"abcd"))


# highly compressible, huge ICC streams through LZ77 (icc_codec.cc: Corrupted stream / Malformed ICC)
lit = varint(70000) + varint(0)
lit = lit + bytes(21 - len(lit))
syms = ["%d:%d" % (icc_ctx(i, lit[i - 1] if i else 0, lit[i - 2] if i > 1 else 0), lit[i]) for i in range(21)] + ["0:lz(69979, 1)"]
case("icc_lz77_corrupted_stream", icc_doc("ICC stream of 70000 bytes coded in a few bits through LZ77: icc_codec.cc Corrupted stream (decoded size > 256 * used bytes, checked at 64 KiB)",
     b"", extra="lz77=(256,3,0,0,0) prefix", enc_size=70000, syms=syms))
lit = varint(10) + varint(0)
lit = lit + bytes(21 - len(lit))
syms = ["%d:%d" % (icc_ctx(i, lit[i - 1] if i else 0, lit[i - 2] if i > 1 else 0), lit[i]) for i in range(21)] + ["0:lz(69979, 1)"]
case("icc_lz77_malformed", icc_doc("ICC stream with osize 10 but enc_size 70000: CheckPreamble osize + 65536 < enc_size is Malformed ICC",
     b"", extra="lz77=(256,3,0,0,0) prefix", enc_size=70000, syms=syms))


_b = prof("Display P3")
if _b is not None:
    _e = predict_icc(_b)
    case("icc_ans_final_state", icc_doc("ICC enc_size one larger than the number of coded symbols: the ANS stream ends in a state other than 0x130000 (icc_codec.cc Corrupted ICC profile)",
         _e, enc_size=len(_e) + 1))
    case("icc_enc_size_short", icc_doc("ICC enc_size smaller than the number of coded symbols: the ANS final state check fails (Corrupted ICC profile)",
         _e, enc_size=len(_e) - 1))
    case("icc_prefix_extra_symbol", icc_doc("ICC prefix-coded stream with enc_size one larger than the symbols present: one more symbol is read from the following frame bits (icc_codec.cc: Not all data used)",
         _e, enc_size=len(_e) + 1, extra="prefix"))


# ---- signatures ----
def rawfile(purpose, body):
    return "# expect: pending\n# purpose: %s\n%%jxlt 1\n%%stream cs {\n  %s\n}\n" % (purpose, body)

case("sig_bad_marker", rawfile("codestream signature ff 0b instead of ff 0a: decode.cc JXL_SIG_INVALID", 'signature: x"ff0b"'))
case("sig_ff_only", rawfile("a single ff byte: not enough bytes to decide the signature", 'signature: x"ff"'))
case("sig_zero_junk", rawfile("first byte 00 starts a container but the 12-byte signature box does not match: JXL_SIG_INVALID", 'x"000000 0c 4a584c20 0d0a870b"'))
case("sig_zero_short", rawfile("container signature box cut short after 4 bytes: needs more bytes", 'x"0000000c"'))
case("sig_other", rawfile("first byte neither ff nor 00: not a JPEG XL file", 'x"89504e47"'))
case("sig_only", rawfile("valid codestream signature and nothing else: truncated before the headers", 'signature: x"ff0a"'))
case("sig_empty", rawfile("empty file", ''))
case("sig_header_cut", rawfile("signature and a cut-off SizeHeader (first header byte only)", 'signature: x"ff0a" x"00"'))


case("preview_orientation6", doc("preview together with orientation 6 (transposed): preview dimensions are swapped in basic info (decode.cc preview xsize/ysize with orientation > 4)",
     md=meta(extra="orientation_minus_1: 5 have_intrinsic_size: false have_preview: true PreviewHeader { div8: false ysize: 2 ratio: 7 } have_animation: false"),
     fr=frame(4, 2, 3, lab="p", last=False) + "  " + frame(4, 3, 3)))
case("preview_animation", doc("preview, animation and intrinsic size all present in ImageMetadata",
     md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: true SizeHeader { small: true ysize_div8_minus_1: 0 ratio: 2 } have_preview: true PreviewHeader { div8: false ysize: 2 ratio: 1 } have_animation: true AnimationHeader { tps_numerator: 100 tps_denominator: 1 num_loops: 0 have_timecodes: false }"),
     fr=frame(2, 2, 3, lab="p", last=False, animation="duration: 1") + "  " + frame(4, 3, 3, animation="duration: 1")))
case("preview_gray", doc("preview in a gray image (1 channel in the preview frame)",
     md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: false have_preview: true PreviewHeader { div8: false ysize: 2 ratio: 1 } have_animation: false", color=ce(cs=1)),
     fr=frame(2, 2, 1, lab="p", last=False) + "  " + frame(4, 3, 1)))
case("preview_missing_frame", doc("have_preview set but the stream goes straight to the main frame: the preview frame is misparsed (encoding.cc: ANS decode final state failed)",
     md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: false have_preview: true PreviewHeader { div8: false ysize: 2 ratio: 1 } have_animation: false")))
case("preview_only", doc("have_preview with a preview frame and no main frame: truncated",
     md=meta(extra="orientation_minus_1: 0 have_intrinsic_size: false have_preview: true PreviewHeader { div8: false ysize: 2 ratio: 1 } have_animation: false"),
     fr=frame(2, 2, 3, lab="p", last=False)))


PV = "orientation_minus_1: 0 have_intrinsic_size: false have_preview: true PreviewHeader { div8: false ysize: 2 ratio: 1 } have_animation: false"
case("preview_blend_invalid", doc("preview frame with blending mode add: frame_header.cc Preview is not compatible with blending",
     md=meta(extra=PV),
     fr=frame(2, 2, 3, lab="p", last=False).replace("BlendingInfo { mode: 0 }", "BlendingInfo { mode: 1 source: 0 }").replace("save_before_color_transform: false", "") + "  " + frame(4, 3, 3)))
case("preview_custom_size_invalid", doc("preview frame with custom_size_or_origin: Preview is not compatible with blending",
     md=meta(extra=PV),
     fr=frame(2, 2, 3, lab="p", last=False).replace("custom_size_or_origin: false", "custom_size_or_origin: true x0: =zz(0) y0: =zz(0) xsize: 2 ysize: 2") + "  " + frame(4, 3, 3)))


BASE_BYTES = bytes.fromhex("ff0a103010090802010008014b020003775a8c31c618638c31c618638c31c68661389663d5715a80004058c21aef014444c6850e14658a0d0b0aa401a51c81e4b4856b785e688d0051192ea84072")
for n, where in ((3, "inside the SizeHeader"), (4, "inside ImageMetadata (after 1 header byte)"), (5, "inside ImageMetadata (before the colour encoding)"),
                 (6, "after CustomTransformData: headers complete, no frame"), (7, "inside the frame header"), (9, "inside the TOC"), (30, "inside the section data")):
    case("trunc_%d" % n, rawfile("base_rgb cut after %d bytes, %s: fields.cc reads past the end (not enough bytes)" % (n, where), 'x"%s"' % BASE_BYTES[:n].hex()))
case("ext_meta_max", doc("ImageMetadata extension of 2^64-1 bits: fields.cc Invalid extension size, caused overflow (pos + bits overflows)",
     md=meta(ext='extensions: 1 extension_bits: 0xffffffffffffffff'), fr=""))

if __name__ == "__main__":
    emit()
