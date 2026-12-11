#!/usr/bin/env python3
"""Generates corpus/cases/features/*.jxlt: patches, splines and noise.

Run from anywhere; rewrites the generated cases (keeping nothing else).  The
`# expect:` line is left as a placeholder; use `run.py bless` afterwards.
All images are tiny hand-shaped modular images (predictor 0, so the residual
is the pixel value), with the feature payloads written as live %symbols.
"""
import os
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "cases" / "features"

# ---------------------------------------------------------------- primitives


def zz(v):
    return f"zz({v})"


def fmt_syms(items, per=12, indent="            "):
    lines = []
    for i in range(0, len(items), per):
        lines.append(indent + " ".join(items[i:i + per]))
    return "\n".join(lines)


class Img:
    """Image-level parameters shared by every frame of a case."""

    def __init__(self, w=8, h=8, xyb=False, nec=0, ec_types=None, alpha_assoc=None):
        self.w, self.h, self.xyb, self.nec = w, h, xyb, nec
        # ec_types: list of enum ints (0 = alpha), default all alpha
        self.ec_types = ec_types if ec_types is not None else [0] * nec
        self.alpha_assoc = alpha_assoc or [False] * nec

    def header(self):
        s = ['  signature: x"ff0a"']
        if self.w % 8 == 0 and self.h % 8 == 0 and self.w <= 256 and self.h <= 256:
            s.append(f"  SizeHeader {{ small: true ysize_div8_minus_1: {self.h // 8 - 1} ratio: 0 xsize_div8_minus_1: {self.w // 8 - 1} }}")
        else:
            s.append(f"  SizeHeader {{ small: false ysize: {self.h} ratio: 0 xsize: {self.w} }}")
        s.append("  ImageMetadata {")
        s.append("    all_default: false")
        s.append("    extra_fields: false")
        s.append("    BitDepth { floating_point_sample: false bits_per_sample_int: 8 }")
        s.append("    modular_16_bit_buffer_sufficient: true")
        s.append(f"    num_extra_channels: {self.nec}")
        for t, a in zip(self.ec_types, self.alpha_assoc):
            if t == 0 and not a:
                s.append("    ExtraChannelInfo { all_default: true }")
            else:
                extra = f" alpha_associated: {'true' if a else 'false'}" if t == 0 else ""
                s.append(f"    ExtraChannelInfo {{ all_default: false type: {t} BitDepth {{ floating_point_sample: false bits_per_sample_int: 8 }} dim_shift: 0 name_length: 0{extra} }}")
        s.append(f"    xyb_encoded: {'true' if self.xyb else 'false'}")
        s.append("    ColorEncoding { all_default: true }")
        s.append("    extensions: 0")
        s.append("  }")
        s.append("  CustomTransformData { all_default: true }")
        s.append("  align")
        return "\n".join(s)


def modular_body(nch, w, h, fn, lb=''):
    """GlobalModular with a single-leaf zero-predictor tree.  fn(c, x, y)->pixel."""
    syms = []
    for c in range(nch):
        syms.append(f"<ch{c}>")
        for y in range(h):
            syms.extend(zz(fn(c, x, y)) for x in range(w))
    return f"""        GlobalModular {{
          has_global_tree: u1 true
          MaTree {{
            $t{lb} %code {{ ctxs=6 hybrid=(4,0,0) map=[0*6] prefix }}
            %symbols $t{lb} {{ 1:0 2:0 3:0 4:0 5:0 }}
          }}
          $d{lb} %code {{ ctxs=1 hybrid=(4,1,0) }}
          GroupHeader {{
            use_global_tree: u1 true
            WPHeader {{ all_default: u1 true }}
            num_transforms: U32[0 | 1 | u4+2 | u8+18] 0
          }}
          %symbols $d{lb} ctx=0 {{
{fmt_syms(syms)}
          }}
        }}"""


def default_pix(c, x, y):
    return (37 * c + 11 * x + 5 * y + 20) % 200


def frame(img, *, ftype=0, flags=0, w=None, h=None, custom=None, is_last=True,
          save=0, save_before_ct=None, features="", pix=default_pix,
          upsampling=1, ec_upsampling=None, group_shift=1, nch=None, blend_mode=0, name_len=0, label="f0",
          xyb_lf_default=True, extra_hdr=""):
    """One modular frame.  custom=(x0,y0,xsize,ysize) enables custom_size_or_origin."""
    fw, fh = (w or img.w), (h or img.h)
    if custom:
        fw, fh = custom[2], custom[3]
    h_ = ["    FrameHeader {", "      all_default: false",
          f"      frame_type: {ftype}", "      is_modular: true", f"      flags: {flags}"]
    if not img.xyb:
        h_.append("      do_ycbcr: false")
    h_.append(f"      upsampling: {upsampling}")
    for _ in range(img.nec):
        h_.append(f"      ec_upsampling: {ec_upsampling or upsampling}")
    h_.append(f"      group_size_shift: {group_shift}")
    if ftype != 2:
        h_.append("      Passes { num_passes: 1 }")
    if custom:
        h_.append("      custom_size_or_origin: true")
        if ftype in (0, 3):
            h_.append(f"      x0: {custom[0]} y0: {custom[1]}")
        h_.append(f"      xsize: {custom[2]} ysize: {custom[3]}")
    else:
        h_.append("      custom_size_or_origin: false")
    if ftype in (0, 3):
        partial = bool(custom) and (custom[0] > 0 or custom[1] > 0 or custom[0] + custom[2] < img.w
                                    or custom[1] + custom[3] < img.h)
        for _ in range(1 + img.nec):
            src = " source: 0" if partial and blend_mode == 0 else ""
            h_.append(f"      BlendingInfo {{ mode: {blend_mode}{src} }}")
    if ftype in (0, 3):
        h_.append(f"      is_last: {'true' if is_last else 'false'}")
    else:
        is_last = False
    if not is_last and ftype != 1:
        h_.append(f"      save_as_reference: {save}")
    if save_before_ct is not None:
        h_.append(f"      save_before_color_transform: {'true' if save_before_ct else 'false'}")
    h_.append(f"      name_length: {name_len}")
    h_.append("      LoopFilter { all_default: false gab: false epf_iters: 0 extensions: 0 }")
    h_.append(extra_hdr + "      extensions: 0")
    h_.append("    }")
    nchan = nch or (3 + img.nec)
    body = modular_body(nchan, fw, fh, pix, label)
    lf = "        LfChannelDequantization { all_default: u1 true }"
    return f"""  Frame {{
{chr(10).join(h_)}
    TOC {{ permuted: false align entry: =bytes($all{label}) align }}
    $all{label} All {{
      LfGlobal {{
{features}{lf}
{body}
      }}
      align
    }}
  }}"""


def case(name, purpose, img, frames, expect="# expect: PENDING"):
    txt = f"""{expect}
# purpose: {purpose}
%jxlt 1
%prelude "jxl-2024"
%stream cs {{
{img.header()}
{chr(10).join(frames)}
}}
"""
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.jxlt").write_text(txt)


# ---------------------------------------------------------------- patches


def patch_block(refs, nec=0, hybrid="(4,0,0)", lb='p'):
    """refs: list of dict(ref, x0, y0, w, h, pos=[(x,y)..], blend=fn(idx,j)->(mode,alpha,clamp)).
    Emits the Patches section (code + symbols)."""
    syms = [f"0:{len(refs)}"]
    for r in refs:
        syms.append(f"1:{r['ref']}")
        syms.append(f"3:{r['x0']}")
        syms.append(f"3:{r['y0']}")
        syms.append(f"2:{r['w'] - 1}")
        syms.append(f"2:{r['h'] - 1}")
        pos = r["pos"]
        syms.append(f"7:{r.get('count', len(pos)) - 1}")
        px = py = 0
        for i, (x, y) in enumerate(pos):
            if i == 0:
                syms.append(f"4:{x}")
                syms.append(f"4:{y}")
            else:
                syms.append(f"6:{zz(x - px)}")
                syms.append(f"6:{zz(y - py)}")
            px, py = x, y
            for j in range(nec + 1):
                bl = r.get("blend", lambda i, j: (2, 0, 0))(i, j)
                mode = bl[0]
                syms.append(f"5:{mode}")
                if mode >= 4 and nec > 1:
                    syms.append(f"8:{bl[1]}")
                if mode >= 3:
                    syms.append(f"9:{bl[2]}")
    return f"""        Patches {{
          $p{lb} %code {{ ctxs=10 hybrid={hybrid} map=[0*10] }}
          %symbols $p{lb} {{
{fmt_syms(syms, 10, "            ")}
          }}
        }}
"""


def raw_patch_block(syms, hybrid="(4,0,0)", lb='p'):
    return f"""        Patches {{
          $p{lb} %code {{ ctxs=10 hybrid={hybrid} map=[0*10] }}
          %symbols $p{lb} {{
{fmt_syms(syms, 10, "            ")}
          }}
        }}
"""


# ---------------------------------------------------------------- splines

INT_MIN_PACKED = 0xFFFFFFFF  # UnpackSigned(0xffffffff) == INT_MIN


def dct(v0=0, rest=None):
    d = [v0] + [0] * 31
    if rest:
        for i, v in enumerate(rest):
            d[i + 1] = v
    return d


def spline(start, cps, color=None, sigma=None):
    return dict(start=start, cps=cps,
                color=color or [dct(2), dct(8), dct(-3)],
                sigma=sigma if sigma is not None else dct(9))


def spline_block(splines, adj=0, lb="s", hybrid="(4,0,0)", n_override=None, raw=None, extra_syms=()):
    """Splines section.  cps are the (delta-of-delta) integers as stored."""
    syms = []
    n = len(splines) if n_override is None else n_override
    syms.append(f"2:{n - 1}")
    px = py = 0
    for i, sp in enumerate(splines):
        x, y = sp["start"]
        if i == 0:
            syms += [f"1:{x}", f"1:{y}"]
        else:
            syms += [f"1:{zz(x - px)}", f"1:{zz(y - py)}"]
        px, py = x, y
    syms.append(f"0:{zz(adj)}")
    for sp in splines:
        syms.append(f"3:{len(sp['cps'])}")
        for dx, dy in sp["cps"]:
            syms += [f"4:{zz(dx)}", f"4:{zz(dy)}"]
        for d in sp["color"] + [sp["sigma"]]:
            syms += [f"5:{v if isinstance(v, str) else zz(v)}" for v in d]
    if raw is not None:
        syms = raw
    syms = syms + list(extra_syms)
    return f"""        Splines {{
          $s{lb} %code {{ ctxs=6 hybrid={hybrid} map=[0*6] }}
          %symbols $s{lb} {{
{fmt_syms(syms, 12, "            ")}
          }}
        }}
"""


def noise_block(lut):
    assert len(lut) == 8
    return "        Noise { " + " ".join(f"lut: {v}" for v in lut) + " }\n"


FLAG_NOISE, FLAG_PATCHES, FLAG_SPLINES = 1, 2, 16

# ---------------------------------------------------------------- cases


def pix_ref(c, x, y):
    if c >= 3:  # extra channels: alpha-ish ramps
        return (60 * (c - 2) + 40 * x + 30 * y) % 256
    return (90 * c + 50 * x + 30 * y + 10) % 256


def pix_bg(c, x, y):
    if c >= 3:
        return (255 - 17 * x - 13 * y) % 256
    return (40 * c + 9 * x + 7 * y + 60) % 256


def ref_frame(img, slot, w, h, before_ct=True, pix=pix_ref, label=None, flags=0, features=""):
    return frame(img, ftype=2, custom=(0, 0, w, h), is_last=False, save=slot,
                 save_before_ct=before_ct, pix=pix, label=label or f"r{slot}",
                 flags=flags, features=features)


def last_frame(img, features="", flags=0, label="m", pix=pix_bg, **kw):
    return frame(img, flags=flags, features=features, label=label, pix=pix, **kw)


def uniq(name, purpose, img, frames):
    case(name, purpose, img, frames)


def gen_patches():
    P = "patch_"
    # 1. basic replace
    img = Img(8, 8)
    uniq(P + "replace_one", "dec_patch_dictionary.cc: one reference patch (4x4 from slot 1) replaced into an 8x8 modular frame at (2,2)",
         img, [ref_frame(img, 1, 4, 4),
               last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(2, 2)], blend=lambda i, j: (1, 0, 0))]), FLAG_PATCHES)])
    # 2. all 8 blend modes, no extra channels (alpha modes degrade to add/copy)
    img = Img(8, 8)
    for clamp in (0, 1):
        pos = [(0, 0), (2, 0), (4, 0), (6, 0), (0, 2), (2, 2), (4, 2), (6, 2)]
        uniq(P + f"modes_noalpha_clamp{clamp}",
             f"blending.cc PerformBlending: blend modes 0..7 (none, replace, add, mul, blend above/below, alpha-weighted add above/below) on an image without extra channels, clamp={clamp}",
             img, [ref_frame(img, 1, 2, 2),
                   last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=2, h=2, pos=pos,
                                                     blend=lambda i, j: (i, 0, clamp))]), FLAG_PATCHES)])
    # 3. delta coded positions, positive and negative, several rows
    img = Img(8, 8)
    pos = [(6, 0), (3, 1), (0, 3), (5, 3), (1, 5), (6, 6)]
    uniq(P + "delta_positions", "dec_patch_dictionary.cc: many positions of one reference rectangle, delta coded with positive and negative offsets (unpacked signed)",
         img, [ref_frame(img, 2, 2, 2),
               last_frame(img, patch_block([dict(ref=2, x0=0, y0=0, w=2, h=2, pos=pos, blend=lambda i, j: (1, 0, 0))]), FLAG_PATCHES)])
    # 4. several references from different slots, sub-rectangles
    img = Img(16, 16)
    refs = [dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(0, 0), (12, 12)], blend=lambda i, j: (1, 0, 0)),
            dict(ref=2, x0=2, y0=1, w=5, h=3, pos=[(8, 0), (1, 6)], blend=lambda i, j: (2, 0, 0)),
            dict(ref=3, x0=1, y0=3, w=1, h=1, pos=[(15, 15), (0, 15), (15, 0)], blend=lambda i, j: (3, 0, 1)),
            dict(ref=1, x0=1, y0=1, w=3, h=3, pos=[(6, 6)], blend=lambda i, j: (1, 0, 0))]
    uniq(P + "multi_ref_slots", "dec_patch_dictionary.cc: four reference rectangles taken from three slots (and slot 1 twice), patches touching all four image corners",
         img, [ref_frame(img, 1, 4, 4), ref_frame(img, 2, 8, 4, pix=lambda c, x, y: (c * 70 + x * 20 + y * 3) % 256),
               ref_frame(img, 3, 3, 5, pix=lambda c, x, y: (200 - c * 30 - x * 9 - y * 11) % 256),
               last_frame(img, patch_block(refs), FLAG_PATCHES)])
    # 5. patch exactly covering the image / the full reference
    img = Img(8, 8)
    uniq(P + "full_image", "dec_patch_dictionary.cc: reference patch as large as the image (position 0,0, edges coincide)",
         img, [ref_frame(img, 0, 8, 8),
               last_frame(img, patch_block([dict(ref=0, x0=0, y0=0, w=8, h=8, pos=[(0, 0)], blend=lambda i, j: (2, 0, 0))]), FLAG_PATCHES)])
    # 6. zero patches
    img = Img(8, 8)
    uniq(P + "zero_refs", "dec_patch_dictionary.cc: Patches section with num_ref_patch=0 (valid, empty dictionary)",
         img, [last_frame(img, patch_block([]), FLAG_PATCHES)])
    # 7. patches whose reference is itself a patched frame; patch of the saved regular frame
    img = Img(8, 8)
    uniq(P + "chained_refs", "dec_patch_dictionary.cc: a reference-only frame that itself uses patches, then used as a reference",
         img, [ref_frame(img, 1, 4, 4, label="r1"),
               ref_frame(img, 2, 8, 8, label="r2", flags=FLAG_PATCHES,
                         features=patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(0, 0), (4, 4)], blend=lambda i, j: (2, 0, 0))], lb="q")),
               last_frame(img, patch_block([dict(ref=2, x0=0, y0=0, w=8, h=8, pos=[(0, 0)], blend=lambda i, j: (3, 0, 0))]), FLAG_PATCHES)])
    # 8. regular frame saved before color transform used as a reference
    img = Img(8, 8)
    mid = frame(img, ftype=0, is_last=False, save=1, save_before_ct=True, label="mid", pix=pix_ref)
    uniq(P + "ref_regular_frame", "dec_patch_dictionary.cc: a regular (displayed) frame saved before the color transform (slot 1) used as patch source",
         img, [mid, last_frame(img, patch_block([dict(ref=1, x0=1, y0=1, w=3, h=3, pos=[(4, 4)], blend=lambda i, j: (1, 0, 0))]), FLAG_PATCHES)])
    # 9. XYB modular
    img = Img(8, 8, xyb=True)
    uniq(P + "xyb_modular", "stage_patches.cc: patches in an XYB-encoded modular frame",
         img, [ref_frame(img, 1, 4, 4), last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(0, 0), (4, 4)], blend=lambda i, j: (2, 0, 0))]), FLAG_PATCHES)])
    # 10. upsampling 2 with patches
    img = Img(16, 16)
    uniq(P + "upsampled_frame", "dec_frame.cc: patches in a frame with upsampling 2 (patch coordinates are in the upsampled-down frame grid)",
         img, [ref_frame(img, 1, 4, 4),
               frame(img, flags=FLAG_PATCHES, upsampling=2, w=8, h=8, label="m", pix=pix_bg,
                     features=patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(2, 2)], blend=lambda i, j: (1, 0, 0))]))])
    # 11. partial frame with origin
    img = Img(16, 16)
    uniq(P + "cropped_frame", "dec_patch_dictionary.cc: patches in a frame smaller than the image (custom size, origin 3,5); patch coordinates relative to the frame",
         img, [ref_frame(img, 1, 4, 4),
               frame(img, flags=FLAG_PATCHES, custom=(3, 5, 8, 8), label="m", pix=pix_bg,
                     features=patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(4, 4)], blend=lambda i, j: (1, 0, 0))]))])
    # 12. many patches of a 1x1 rectangle
    img = Img(16, 16)
    pos = [(x, y) for y in range(16) for x in range(16) if (x * 3 + y * 5) % 7 < 3]
    uniq(P + "many_positions", "dec_patch_dictionary.cc: ~100 positions of a 1x1 patch (patch tree with many y-intervals, ComputePatchTree)",
         img, [ref_frame(img, 1, 4, 4),
               last_frame(img, patch_block([dict(ref=1, x0=3, y0=2, w=1, h=1, pos=pos, blend=lambda i, j: (2, 0, 0))]), FLAG_PATCHES)])


def gen_patches_ec():
    P = "patch_"
    modes_c = [4, 5, 6, 7]
    modes_e = [0, 1, 2, 3, 4, 5, 6, 7]
    for assoc in (False, True):
        img = Img(16, 16, nec=1, alpha_assoc=[assoc])
        pos = []
        refs_blend = {}
        k = 0
        for mc in modes_c:
            for me in modes_e:
                pos.append(((k % 8) * 2, (k // 8) * 2))
                refs_blend[k] = (mc, me)
                k += 1
        # 32 combinations
        bl = lambda i, j: ((refs_blend[i][0] if j == 0 else refs_blend[i][1]), 0, i & 1)
        uniq(P + f"alpha_modes_1ec_{'premult' if assoc else 'straight'}",
             f"blending.cc: all alpha-based colour modes (4..7) crossed with all 8 extra-channel modes on one alpha channel ({'associated/premultiplied' if assoc else 'straight'} alpha), alternating clamp",
             img, [ref_frame(img, 1, 2, 2), last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=2, h=2, pos=pos, blend=bl)], nec=1), FLAG_PATCHES)])
    # no alpha among ECs (depth + selection mask): has_alpha false => modes 4..7 degrade
    img = Img(8, 8, nec=2, ec_types=[1, 3])
    pos = [(0, 0), (2, 0), (4, 0), (6, 0), (0, 2), (2, 2), (4, 2), (6, 2)]
    uniq(P + "alpha_modes_no_alpha_ec", "blending.cc PerformBlending: colour modes 4..7 on an image whose extra channels are depth+mask (no alpha): falls back to add/copy; EC modes with alpha_channel chosen (choose_alpha with 2 ECs)",
         img, [ref_frame(img, 1, 2, 2),
               last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=2, h=2, pos=pos,
                                                 blend=lambda i, j: ((i if j == 0 else 7 - i), j & 1, 1))], nec=2), FLAG_PATCHES)])
    # 3 ECs: alpha, depth, alpha; alpha selection
    img = Img(8, 8, nec=3, ec_types=[0, 1, 0], alpha_assoc=[False, False, True])
    pos = [(0, 0), (2, 0), (4, 0), (6, 0), (0, 2), (2, 2), (4, 2), (6, 2), (0, 4), (2, 4), (4, 4), (6, 4)]
    def bl3(i, j):
        mode = [4, 5, 6, 7][i % 4] if j in (0, 1) else [4, 5, 6, 7, 2, 1, 3, 0][(i + j) % 8]
        return (mode, (i + j) % 3, (i // 2) & 1)
    uniq(P + "alpha_select_3ec", "dec_patch_dictionary.cc: three extra channels (alpha, depth, associated alpha); each patch channel selects its alpha channel via PatchAlphaChannel context (incl. the non-alpha channel 1)",
         img, [ref_frame(img, 1, 2, 2), last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=2, h=2, pos=pos, blend=bl3)], nec=3), FLAG_PATCHES)])
    # XYB with alpha
    img = Img(8, 8, xyb=True, nec=1)
    uniq(P + "xyb_alpha_blend", "stage_patches.cc: alpha blended patches in an XYB modular frame with one alpha channel",
         img, [ref_frame(img, 1, 4, 4), last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(1, 1), (3, 3)], blend=lambda i, j: (4 if i == 0 else 6, 0, 0))], nec=1), FLAG_PATCHES)])
    # extra channels, none blend mode on EC, patches only change colour
    img = Img(8, 8, nec=1)
    uniq(P + "ec_mode_none", "dec_patch_dictionary.cc: patch replaces colour but leaves the alpha extra channel untouched (EC blend mode None)",
         img, [ref_frame(img, 1, 4, 4), last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(2, 2)], blend=lambda i, j: (1 if j == 0 else 0, 0, 0))], nec=1), FLAG_PATCHES)])
    # padding
    img = Img(7, 7)
    uniq("patch_bad_modular_no_padding", "dec_patch_dictionary.cc: Invalid patch position: modular frames have no padding, so a 2x2 patch at (6,6) in a 7x7 frame is out of bounds (it would fit a VarDCT frame padded to 8x8)",
         img, [ref_frame(img, 1, 3, 3), last_frame(img, patch_block([dict(ref=1, x0=0, y0=0, w=2, h=2, pos=[(6, 6)], blend=lambda i, j: (1, 0, 0))]), FLAG_PATCHES)])


def gen_patches_invalid():
    P = "patch_bad_"
    base = lambda img: [ref_frame(img, 1, 4, 4)]

    def one(name, purpose, syms, img=None, frames=None, hybrid="(4,0,0)", flags=FLAG_PATCHES, **kw):
        img = img or Img(8, 8)
        fr = frames if frames is not None else base(img)
        uniq(P + name, purpose, img, fr + [last_frame(img, raw_patch_block(syms, hybrid), flags, **kw)])

    ok_head = lambda ref=1, x0=0, y0=0, w=4, h=4, count=1: [f"0:1", f"1:{ref}", f"3:{x0}", f"3:{y0}", f"2:{w - 1}", f"2:{h - 1}", f"7:{count - 1}"]
    one("ref_not_saved", "dec_patch_dictionary.cc: Invalid reference frame ID (slot 2 never saved)",
        ok_head(ref=2) + ["4:2", "4:2", "5:1"])
    one("ref_slot_out_of_range", "dec_patch_dictionary.cc: Invalid reference frame ID (id 5 >= kMaxNumReferenceFrames)",
        ok_head(ref=5) + ["4:2", "4:2", "5:1"])
    img = Img(8, 8)
    one("ref_after_color_transform", "dec_patch_dictionary.cc: Patches cannot use frames saved post color transforms (reference-only frame saved after the colour transform)",
        ok_head() + ["4:2", "4:2", "5:1"], img=img, frames=[ref_frame(img, 1, 8, 8, before_ct=False)])
    one("ref_rect_x_overflow", "dec_patch_dictionary.cc: Invalid position specified in reference frame (x0 + width > reference width)",
        ok_head(x0=2) + ["4:2", "4:2", "5:1"])
    one("ref_rect_y_overflow", "dec_patch_dictionary.cc: Invalid position specified in reference frame (y0 + height > reference height)",
        ok_head(y0=1) + ["4:2", "4:2", "5:1"])
    one("ref_rect_too_wide", "dec_patch_dictionary.cc: Invalid position specified in reference frame (patch wider than reference, 5 > 4)",
        ok_head(w=5) + ["4:2", "4:2", "5:1"])
    one("ref_rect_too_high", "dec_patch_dictionary.cc: Invalid position specified in reference frame (patch higher than reference, 6 > 4)",
        ok_head(h=6) + ["4:2", "4:2", "5:1"])
    one("pos_x_out", "dec_patch_dictionary.cc: Invalid patch position (4x4 patch at x=5 in an 8 wide frame)",
        ok_head() + ["4:5", "4:0", "5:1"])
    one("pos_y_out", "dec_patch_dictionary.cc: Invalid patch position (4x4 patch at y=5 in an 8 high frame)",
        ok_head() + ["4:0", "4:5", "5:1"])
    one("delta_x_negative", "dec_patch_dictionary.cc: Invalid patch: negative x coordinate (second position delta x = -1 from x=0)",
        ok_head(count=2) + ["4:0", "4:0", "5:1", f"6:{zz(-1)}", "6:0", "5:1"])
    one("delta_y_negative", "dec_patch_dictionary.cc: Invalid patch: negative y coordinate (second position delta y = -3 from y=2)",
        ok_head(count=2) + ["4:0", "4:2", "5:1", "6:0", f"6:{zz(-3)}", "5:1"])
    one("delta_pos_out", "dec_patch_dictionary.cc: Invalid patch position (delta-coded second position leaves the frame on the right)",
        ok_head(count=2) + ["4:0", "4:0", "5:1", f"6:{zz(5)}", "6:0", "5:1"])
    img16 = Img(8, 8)
    one("patch_larger_than_frame", "dec_patch_dictionary.cc: Invalid patch position (10x10 patch from a 16x16 reference does not fit an 8x8 frame)",
        ["0:1", "1:1", "3:0", "3:0", "2:9", "2:9", "7:0", "4:0", "4:0", "5:1"], img=img16, frames=[ref_frame(img16, 1, 16, 16)])
    one("too_many_ref_patches", "dec_patch_dictionary.cc: Too many patches in dictionary (num_ref_patch 2000 > 1024 + 64/4)",
        ["0:2000"])
    one("count_too_large", "dec_patch_dictionary.cc: Too many patches in dictionary (one reference with 5000 positions > 4 * (1024 + 64/4))",
        ok_head(count=5000))
    # total exceeds max_patches: two refs with 2100 positions each (all at the same place)
    pos = ["4:0", "4:0", "5:1"] + ["6:0", "6:0", "5:1"] * 2099
    one("total_patches_too_many", "dec_patch_dictionary.cc: Too many patches in dictionary (second reference pushes the total over 4160)",
        ["0:2"] + ok_head(count=2100)[1:] + pos + ok_head(count=2100)[1:], hybrid="(4,0,0)")
    nimg = Img(8, 8, nec=4)
    # 12 reference rectangles with growing position counts; next_size doubles each time
    syms, total, ns = ["0:13"], 0, 1
    counts = [2, 1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 1024]
    for k, c in enumerate(counts):
        syms += ["1:1", "3:0", "3:0", "2:0", "2:0", f"7:{c - 1}"]
        total += c
        if ns < total:
            ns = min(ns * 2, 4160)
        if ns * 5 > 16640:
            break
        syms += ["4:0", "4:0"] + ["5:0"] * 5
        syms += (["6:0", "6:0"] + ["5:0"] * 5) * (c - 1)
    one("blending_infos_too_many", "dec_patch_dictionary.cc: Too many patches in dictionary (next_size * (num_ec+1) > max_blending_infos: 12 references with doubling position counts and 4 extra channels)",
        syms, img=nimg, frames=[ref_frame(nimg, 1, 4, 4)])
    img16b = Img(8, 8)
    one("patch_taller_than_frame", "dec_patch_dictionary.cc: Invalid patch position (4x10 patch from a 16x16 reference does not fit the 8x8 frame vertically)",
        ["0:1", "1:1", "3:0", "3:0", "2:3", "2:9", "7:0", "4:0", "4:0", "5:1"], img=img16b, frames=[ref_frame(img16b, 1, 16, 16)])
    one("ans_final_state", "dec_patch_dictionary.cc: ANS checksum failure (an otherwise valid dictionary followed by one surplus encoded symbol)",
        ok_head() + ["4:2", "4:2", "5:1", "5:1"])
    one("blend_mode_8", "dec_patch_dictionary.cc: Invalid patch blend mode 8 (>= kNumPatchBlendModes)",
        ok_head() + ["4:2", "4:2", "5:8"])
    nimg = Img(8, 8, nec=2)
    one("alpha_channel_out_of_range", "dec_patch_dictionary.cc: Invalid alpha channel for blending: 2 out of 2 (blend-above colour mode with 2 extra channels)",
        ok_head() + ["4:2", "4:2", "5:4", "8:2", "9:0", "5:1", "5:1"], img=nimg, frames=[ref_frame(nimg, 1, 4, 4)])
    uimg = Img(16, 16, nec=1)
    uniq(P + "ec_upsampling_mismatch", "dec_frame.cc: Cannot use extra channels in patches if colour channels are subsampled differently from extra channels (upsampling 2, ec_upsampling 4)",
         uimg, [ref_frame(uimg, 1, 4, 4),
                frame(uimg, flags=FLAG_PATCHES, upsampling=2, ec_upsampling=4, w=8, h=8, label="m", pix=pix_bg,
                      features=patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(2, 2)], blend=lambda i, j: (1, 0, 0))], nec=1))])
    # patches flag with a truncated section is the generic truncation; leave to other areas


def path(start, pts):
    """Absolute control points after `start` -> stored delta-of-delta list."""
    out, (px, py), (dx0, dy0) = [], start, (0, 0)
    for x, y in pts:
        dx, dy = x - px, y - py
        out.append((dx - dx0, dy - dy0))
        px, py, dx0, dy0 = x, y, dx, dy
    return out


def wiggle(n, amp=3):
    return [((i * 7 + 3) % (2 * amp + 1) - amp) for i in range(n)]


def gen_splines():
    S = "spline_"
    sp1 = spline((2, 8), path((2, 8), [(6, 4), (10, 12), (14, 6)]))
    for name, xyb in (("xyb", True), ("rgb", False)):
        img = Img(16, 16, xyb=xyb)
        uniq(S + f"one_{name}", f"splines.cc: one spline with 3 control points (4 Catmull-Rom points) on a 16x16 {'XYB' if xyb else 'non-XYB (plain RGB)'} modular frame",
             img, [last_frame(img, spline_block([sp1]), FLAG_SPLINES, pix=lambda c, x, y: 30 + c * 20)])
    img = Img(16, 16, xyb=True)
    flat = lambda c, x, y: 30 + c * 20
    for adj in (-12, 5):
        uniq(S + f"adjust_{'neg' if adj < 0 else 'pos'}{abs(adj)}", f"splines.cc: quantization_adjustment {adj} (InvAdjustedQuant {'< 0 branch' if adj < 0 else '>= 0 branch'})",
             img, [last_frame(img, spline_block([sp1], adj=adj), FLAG_SPLINES, pix=flat)])
    # multiple splines, relative start
    spl = [spline((3, 3), path((3, 3), [(12, 3), (12, 12)]), color=[dct(1, [1, -1]), dct(10, [2]), dct(-2)], sigma=dct(8, [1])),
           spline((10, 14), path((10, 14), [(4, 14), (4, 5), (8, 2)]), color=[dct(-1), dct(-9, [0, 3]), dct(4, [1])], sigma=dct(12)),
           spline((1, 1), path((1, 1), [(3, 2)]), sigma=dct(5, [0, 0, 2]))]
    uniq(S + "multi", "splines.cc: three splines; starting points coded as absolute first, then signed deltas (negative and positive)",
         img, [last_frame(img, spline_block(spl), FLAG_SPLINES, pix=flat)])
    # many control points, all 32 DCT coefficients non-zero
    pts = [(2 + (i * 5) % 13, 2 + (i * 3 + (i // 2) * 4) % 13) for i in range(1, 12)]
    full = [[(k * 5 + c * 3) % 9 - 4 for k in range(32)] for c in range(3)]
    sig = [(k * 7) % 5 - 1 for k in range(32)]
    sig[0] = 10
    for c in range(3):
        full[c][0] = [3, 9, -4][c]
    uniq(S + "many_points_full_dct", "splines.cc: spline with 11 control points and all 32 colour and sigma DCT coefficients non-zero",
         img, [last_frame(img, spline_block([spline((1, 1), path((1, 1), pts), color=full, sigma=sig)]), FLAG_SPLINES, pix=flat)])
    # partly outside
    spl = [spline((2, 3), path((2, 3), [(-6, 4), (-12, 12)])),
           spline((20, 6), path((20, 6), [(14, 8), (8, 20)]), color=[dct(1), dct(12), dct(2)], sigma=dct(14)),
           spline((8, 0), path((8, 0), [(8, -9), (8, -15)]))]
    uniq(S + "partly_outside", "stage_splines.cc / splines.cc: splines starting or running outside the image (left, right, top) so segments are clipped per row and per span",
         img, [last_frame(img, spline_block(spl), FLAG_SPLINES, pix=flat)])
    spl = [spline((300, 300), path((300, 300), [(310, 305)])), spline((40, 2), path((40, 2), [(-90, -80)]))]
    uniq(S + "fully_outside", "splines.cc ComputeSegments: spline entirely below / right of the image (y1 <= y0, no segments) and one entirely above-left",
         img, [last_frame(img, spline_block(spl), FLAG_SPLINES, pix=flat)])
    uniq(S + "single_point", "splines.cc: spline without control-point deltas (a single point); degenerate arc length",
         img, [last_frame(img, spline_block([spline((8, 8), [])]), FLAG_SPLINES, pix=flat)])
    uniq(S + "two_points_short", "splines.cc ForEachEquallySpacedPoint: segment shorter than kDesiredRenderingDistance",
         img, [last_frame(img, spline_block([spline((8, 8), [(0, 0 + 0)] if False else [(1, 0)])]), FLAG_SPLINES, pix=flat)])
    uniq(S + "sigma_zero", "splines.cc ComputeSegments: all-zero sigma DCT (sigma == 0, segment skipped by the sanity check)",
         img, [last_frame(img, spline_block([spline((2, 8), path((2, 8), [(6, 4), (10, 12)]), sigma=dct(0))]), FLAG_SPLINES, pix=flat)])
    uniq(S + "sigma_negative", "splines.cc ComputeSegments: negative sigma (DC coefficient < 0); inv_sigma negative",
         img, [last_frame(img, spline_block([spline((2, 8), path((2, 8), [(6, 4), (10, 12)]), sigma=dct(-9))]), FLAG_SPLINES, pix=flat)])
    uniq(S + "sigma_varying", "splines.cc ContinuousIDCT: sigma and colours varying along the arc via AC coefficients",
         img, [last_frame(img, spline_block([spline((1, 8), path((1, 8), [(5, 3), (9, 13), (14, 8)]),
                                                    color=[dct(0, [5, -4, 3]), dct(6, [8, 0, -6, 4]), dct(0, [0, 7])], sigma=dct(8, [4, -3, 2]))]), FLAG_SPLINES, pix=flat)])
    uniq(S + "huge_intensity", "splines.cc ComputeSegments: very strong colour coefficients enlarge the maximum distance of each segment",
         img, [last_frame(img, spline_block([spline((4, 8), path((4, 8), [(12, 8)]), color=[dct(900), dct(-2500), dct(1700)], sigma=dct(6))]), FLAG_SPLINES, pix=flat)])
    big = spline((3000000, 3000000), [(1100000, 0)])
    uniq(S + "huge_area_warning", "splines.cc InitializeDrawCache: total estimated area above 8*pixels+2^25 but below the hard limit (JXL_WARNING only): a 1.1e6 px long spline far outside a 16x16 image",
         img, [last_frame(img, spline_block([big]), FLAG_SPLINES, pix=flat)])
    # combos
    ui = Img(16, 16, xyb=True)
    uniq(S + "upsampled_frame", "dec_frame.cc / stage_splines.cc: splines in a frame with upsampling 2 (draw cache is built for the upsampled size)",
         ui, [last_frame(ui, spline_block([sp1]), FLAG_SPLINES, upsampling=2, w=8, h=8, pix=flat)])
    uniq(S + "cropped_frame", "stage_splines.cc: splines in a frame with custom size/origin (spline coordinates are frame-relative)",
         ui, [last_frame(ui, spline_block([sp1]), FLAG_SPLINES, custom=(4, 3, 12, 12), pix=flat)])
    ni = Img(16, 16, xyb=True)
    uniq(S + "with_noise_and_patches", "dec_frame.cc: patches, splines and noise sections together in LfGlobal (flags 19)",
         ni, [ref_frame(ni, 1, 4, 4), last_frame(ni, patch_block([dict(ref=1, x0=0, y0=0, w=4, h=4, pos=[(10, 1)], blend=lambda i, j: (2, 0, 0))])
                                                  + spline_block([sp1], lb="z") + noise_block([20, 90, 200, 150, 40, 10, 5, 30]),
                                                  FLAG_NOISE | FLAG_PATCHES | FLAG_SPLINES, pix=flat)])
    ai = Img(16, 16, xyb=True, nec=1)
    uniq(S + "with_alpha", "stage_splines.cc: splines in an XYB image with an alpha extra channel (extra channel untouched)",
         ai, [last_frame(ai, spline_block([sp1]), FLAG_SPLINES, pix=flat)])


def gen_splines_invalid():
    S = "spline_bad_"
    flat = lambda c, x, y: 30 + c * 20
    full_tail = lambda n: ["5:0"] * 128  # 4 x 32 zero DCT coefficients

    def raw(name, purpose, syms, img=None, **kw):
        img = img or Img(8, 8, xyb=True)
        uniq(S + name, purpose, img, [last_frame(img, spline_block([], raw=syms), FLAG_SPLINES, pix=flat, **kw)])

    def one(name, purpose, spl, img=None, adj=0, **kw):
        img = img or Img(16, 16, xyb=True)
        uniq(S + name, purpose, img, [last_frame(img, spline_block(spl, adj=adj, **kw), FLAG_SPLINES, pix=flat)])

    good = lambda cps: spline((2, 2), cps)
    # 8x8 image: max control points = 32
    raw("too_many_splines", "splines.cc: Too many splines (num_splines 41 > max_control_points = 8*8/2 = 32)",
        ["2:40"])
    raw("too_many_splines_limit", "splines.cc: Too many splines (num_splines+1 == 33 > 32: the off-by-one boundary)",
        ["2:32"])
    one("start_x_out_of_range", "splines.cc: Spline coordinates out of bounds (starting x = 2^23)",
        [spline((1 << 23, 2), [(1, 0)])])
    one("start_y_out_of_range", "splines.cc: Spline coordinates out of bounds (starting y = 2^23)",
        [spline((2, 1 << 23), [(1, 0)])])
    one("start_delta_out_of_range", "splines.cc: Spline coordinates out of bounds (second starting point = first + delta lands at x = -2^23)",
        [spline((2, 2), [(1, 0)]), spline((-(1 << 23), 2), [(1, 0)])])
    img = Img(8, 8, xyb=True)
    raw("cp_count_exceeds_max", "splines.cc: Too many control points (one spline claims 40 > 32)",
        ["2:0", "1:2", "1:2", "0:0", "3:40"])
    raw("cp_total_exceeds_max", "splines.cc: Too many control points (running total 2 splines + 31 + 1 > 32)",
        ["2:1", "1:2", "1:2", f"1:{zz(1)}", f"1:{zz(1)}", "0:0", "3:31"] + ["4:2", "4:4"] * 31 + ["5:0"] * 128 + ["3:1"])
    one("cp_delta_out_of_bounds", "splines.cc: Spline delta-delta is out of bounds (control point delta 2^30)",
        [good([(1 << 30, 0)])])
    one("cp_delta_out_of_bounds_neg", "splines.cc: Spline delta-delta is out of bounds (control point delta -2^30)",
        [good([(0, -(1 << 30))])])
    one("weird_number_dct", "splines.cc: The weird number in spline DCT (UnpackSigned(0xffffffff) == INT_MIN in a colour DCT)",
        [spline((2, 2), [(1, 1)], color=[dct(0), [("%d" % INT_MIN_PACKED)] + [0] * 31, dct(0)])])
    one("weird_number_sigma", "splines.cc: The weird number in spline DCT (INT_MIN in the sigma DCT)",
        [spline((2, 2), [(1, 1)], sigma=[0] * 31 + ["%d" % INT_MIN_PACKED])])
    one("identical_control_points", "splines.cc InitializeDrawCache: identical successive control points (first control point delta (0,0) repeats the starting point)",
        [good([(0, 0)])])
    one("identical_control_points_later", "splines.cc InitializeDrawCache: identical successive control points (second delta-of-delta cancels the velocity)",
        [good([(3, 2), (-3, -2), (1, 1)])])
    one("delta_position_limit", "splines.cc Dequantize: Spline coordinates out of bounds (accumulated delta reaches 2^23)",
        [good([(1 << 23, 0)])])
    one("position_limit", "splines.cc Dequantize: Spline coordinates out of bounds (start 8000000 + delta 1000000 >= 2^23)",
        [spline((8000000, 2), [(1000000, 0)])])
    one("area_too_large", "splines.cc Dequantize: Too large total_estimated_area (long zig-zag with strong sigma)",
        [spline((4000000, 4000000), [(-3000000, -3000000), (6000000, 6000000), (-6000000, -6000000), (6000000, 6000000), (-6000000, -6000000),
                                       (6000000, 6000000), (-6000000, -6000000), (6000000, 6000000), (-6000000, -6000000)],
                sigma=dct(1000))])
    one("start_y_negative_out_of_range", "splines.cc: Spline coordinates out of bounds (second starting point y = -2^23)",
        [spline((2, 2), [(1, 0)]), spline((2, -(1 << 23)), [(1, 0)])])
    one("cp_first_delta_neg_limit", "splines.cc: Spline delta-delta is out of bounds (x delta-delta -2^30 on the first control point axis)",
        [good([(-(1 << 30), 0)])])
    one("cp_second_delta_limit", "splines.cc: Spline delta-delta is out of bounds (y delta-delta +2^30)",
        [good([(0, 1 << 30)])])
    one("delta_position_limit_neg_x", "splines.cc Dequantize: Spline coordinates out of bounds (accumulated delta x reaches -2^23)",
        [good([(-(1 << 23), 0)])])
    one("delta_position_limit_y", "splines.cc Dequantize: Spline coordinates out of bounds (accumulated delta y reaches 2^23)",
        [good([(0, 1 << 23)])])
    one("delta_position_limit_neg_y", "splines.cc Dequantize: Spline coordinates out of bounds (accumulated delta y reaches -2^23)",
        [good([(0, -(1 << 23))])])
    one("position_limit_neg_x", "splines.cc Dequantize: Spline coordinates out of bounds (start x -8000000 + delta -1000000 <= -2^23)",
        [spline((2, 2), [(1, 0)]), spline((-8000000, 2), [(-1000000, 0)])])
    one("position_limit_y", "splines.cc Dequantize: Spline coordinates out of bounds (start y 8000000 + delta 1000000 >= 2^23)",
        [spline((2, 8000000), [(0, 1000000)])])
    one("position_limit_neg_y", "splines.cc Dequantize: Spline coordinates out of bounds (start y -8000000 + delta -1000000 <= -2^23)",
        [spline((2, 2), [(1, 0)]), spline((2, -8000000), [(0, -1000000)])])
    # a stream with a surplus symbol: the final ANS state is wrong
    one("ans_final_state", "splines.cc: ANS checksum failure after the splines (one surplus symbol encoded after the last DCT coefficient)",
        [spline((2, 8), path((2, 8), [(6, 4)]))], extra_syms=["5:0"])
    # manhattan distance: needs > 2^32 + 1024*pixels; 256x4 image has 512 control points available
    wide = Img(256, 4, xyb=True)
    n = 300
    cps = [(8000000, 8000000)] + [((-1) ** i * -16000000, (-1) ** i * -16000000) for i in range(n - 1)]
    one("manhattan_distance_too_large", "splines.cc Dequantize: Too large manhattan_distance reached (300 zig-zag control points of 8e6 in x and y on a 256x4 image)",
        [spline((1, 1), cps)], img=wide)


def gen_noise():
    N = "noise_"
    ramp = lambda c, x, y: [150 * (x - 8), 60 * y + 40 * x, 10 * x][c % 3]
    img = Img(16, 16, xyb=True)
    luts = {
        "zero": [0] * 8,
        "tiny": [1] * 8,
        "max": [1023] * 8,
        "rising": [0, 100, 200, 300, 400, 500, 600, 700],
        "first_last": [1023, 0, 0, 0, 0, 0, 0, 1023],
        "photon_like": [20, 90, 200, 150, 40, 10, 5, 30],
    }
    why = {
        "zero": "stage_noise.cc: all-zero LUT, HasAny() false so AddNoiseStage returns early (noise is still generated and convolved)",
        "tiny": "stage_noise.cc: LUT entries of 1/1024 (below the 1e-3 HasAny threshold) so no noise is added",
        "max": "stage_noise.cc: LUT saturated at 1023/1024 for all intensities (strength clamped to 1)",
        "rising": "stage_noise.cc: LUT rising with intensity, interpolated between 8 points",
        "first_last": "stage_noise.cc: only the first and last LUT points non-zero (index clamping at both ends of the intensity range)",
        "photon_like": "stage_noise.cc: LUT shaped like a cjxl photon-noise table",
    }
    for k in (0, 3, 7):
        luts[f"only{k}"] = [1023 if i == k else 0 for i in range(8)]
        why[f"only{k}"] = f"stage_noise.cc: only LUT entry {k} non-zero (x/y intensity range around {k}/6 exercises its interpolation)"
    for k, lut in luts.items():
        uniq(N + f"lut_{k}", why[k] + " on a 16x16 XYB modular frame with an intensity ramp",
             img, [last_frame(img, noise_block(lut), FLAG_NOISE, pix=ramp)])
    rgb = Img(16, 16)
    uniq(N + "non_xyb", "stage_noise.cc: noise flag in a non-XYB (RGB) modular frame",
         rgb, [last_frame(rgb, noise_block(luts["photon_like"]), FLAG_NOISE, pix=ramp)])
    for up in (2, 4, 8):
        ui = Img(16, 16, xyb=True)
        uniq(N + f"upsampling{up}", f"dec_noise.cc PrepareNoiseInput: noise in a frame with upsampling {up} (noise generated per upsampled tile)",
             ui, [last_frame(ui, noise_block(luts["photon_like"]), FLAG_NOISE, upsampling=up, w=16 // up, h=16 // up, pix=ramp)])
    ai = Img(16, 16, xyb=True, nec=1)
    uniq(N + "with_alpha", "stage_noise.cc: noise on an XYB frame with an alpha extra channel",
         ai, [last_frame(ai, noise_block(luts["photon_like"]), FLAG_NOISE, pix=ramp)])
    ci = Img(32, 32, xyb=True)
    uniq(N + "cropped_frame", "dec_noise.cc: noise in a frame with custom origin (5,3): noise seeds depend on group position, not the origin",
         ci, [last_frame(ci, noise_block(luts["photon_like"]), FLAG_NOISE, custom=(5, 3, 20, 20), pix=ramp)])
    # frame indices feed the xorshift seed
    mi = Img(16, 16, xyb=True)
    f0 = frame(mi, is_last=False, save=0, save_before_ct=False, label="a", pix=ramp, flags=FLAG_NOISE, features=noise_block([512] * 8))
    f1 = frame(mi, is_last=False, save=0, ftype=2, save_before_ct=True, custom=(0, 0, 16, 16), label="b", pix=ramp, flags=FLAG_NOISE,
               features=noise_block(luts["rising"]))
    f2 = last_frame(mi, noise_block(luts["photon_like"]), FLAG_NOISE, pix=ramp, label="c")
    uniq(N + "three_frames", "xorshift128plus-inl.h: noise in three frames (visible, invisible reference-only, visible last) so each frame seeds the generator with different visible/non-visible frame indices",
         mi, [f0, f1, f2])


# ---- VarDCT frames, produced by `cjxl -d 1|2 -e 3 --epf=0 --gaborish=0` and `jxlt dump --pos=none`
# (W260 additionally with --collapse of every section but LfGlobal).  @FLAGS@ is the
# frame-header flags field, @FEATURES@ the place of Patches/Splines/Noise in LfGlobal.
VARDCT_G13 = r"""  Frame {
    FrameHeader {
      all_default: false
      frame_type: 0
      is_modular: false
      flags: @FLAGS@
      upsampling: 1
      x_qm_scale: 3
      b_qm_scale: 2
      Passes {
        num_passes: 1
      }
      custom_size_or_origin: false
      BlendingInfo {
        mode: 0
      }
      is_last: true
      name_length: 0
      LoopFilter {
        all_default: false
        gab: false
        epf_iters: 0
        extensions: 0
      }
      extensions: 0
    }
    TOC {
      permuted: false
      align
      entry: =bytes($f0s0)
      align
    }
    $f0s0 All {
      LfGlobal {
@FEATURES@        LfChannelDequantization {
          all_default: u1 true
        }
        Quantizer {
          global_scale: U32[u11+1 | u11+2049 | u12+4097 | u16+8193] 8813
          quant_lf: U32[16 | u5+1 | u8+1 | u16+1] 10
        }
        HfBlockContext {
          use_default: u1 false
          nb_lf_thr: u4 0
          nb_lf_thr: u4 0
          nb_lf_thr: u4 0
          nb_qf_thr: u4 0
          ContextMap {
            is_simple: false
            use_mtf: true
            $e0 %code { ctxs=1 hybrid=(2,0,1) prefix }
            %symbols $e0 ctx=0 {
              0 1 2 0 3 0 4 5 6 0 0 0 0 7 8 9 0 10 11 12 13 14 0 0 0 0 7 7 7 0 7 7 7 7 7 0 0 0 0
            }
          }
        }
        LfChannelCorrelation {
          all_default: u1 true
        }
        GlobalModular {
          has_global_tree: u1 true
          MaTree {
            $e1 %code { ctxs=6 hybrid=(4,2,0) map=[0*6] prefix }
            %symbols $e1 {
              <property=1> 1:2 <splitval> 0:4 <leaf> 1:0 <predictor> 2:1 <offset> 3:0 <mul_log> 4:0 <mul_bits> 5:0
              <leaf> 1:0 <predictor> 2:6 <offset> 3:0 <mul_log> 4:0 <mul_bits> 5:0
            }
          }
          $e2 %code { ctxs=2 hybrid=(4,2,0) map=[0 0] prefix alphabet[0]=35 lengths[0]=[1 0*7 4 0 4 0*6 5 5 0*3 4 5*3 0*3 4 5 5 0 0 5] }
        }
      }
      LfGroup <group=0> {
        LfCoefficients {
          extra_precision: u2 0
          GroupHeader {
            use_global_tree: u1 true
            WPHeader {
              all_default: u1 true
            }
            num_transforms: U32[0 | 1 | u4+2 | u8+18] 0 <channels=[2x2 2x2 2x2] meta=0>
          }
          %symbols $e2 ctx=1 {
            <Channel 0 2x2>
            446 234 218 23
            <Channel 1 2x2>
            25 182 173 69
            <Channel 2 2x2>
            57 82 51 55
          }
        }
        HfMetadata {
          nb_blocks: u2 3 <count=4>
          GroupHeader {
            use_global_tree: u1 true
            WPHeader {
              all_default: u1 true
            }
            num_transforms: U32[0 | 1 | u4+2 | u8+18] 0 <channels=[1x1/3,3 1x1/3,3 4x2 2x2] meta=0>
          }
          %symbols $e2 ctx=0 {
            <Channel 0 1x1>
            0
            <Channel 1 1x1>
            0
            <Channel 2 4x2>
            0 0 0 0 10 0 0 0
            <Channel 3 2x2>
            8 0 0 0
          }
        }
      }
      HfGlobal {
        DequantMatrices {
          all_default: u1 true
        }
        HfPass <pass=0> {
          used_orders: U32[95 | 19 | 0 | u13] 0x0
          $e3 %code frozen { ctxs=7425 hybrid=(4,2,0) map=[0*7425] log_alpha=7 hist[0]=[1696 512 256 64 256 128*4 64 32 64 32*3 64 128 32 64 32 64 64 32 32 0 32] } {
            EntropyCode <ctxs=7425> {
              lz77_enabled: false
              ContextMap {
                is_simple: true
                nbits: 0 <map=[0*7425]>
              }
              use_prefix_code: false
              log_alpha_size_minus_5: 2
              HybridUintConfig {
                split_exponent: u3 4
                msb_in_token: u3 2
                lsb_in_token: u2 0
              }
              AnsHistogram {
                is_simple: false
                is_flat: false
                shift: b"0" <0>
                alphabet_size_minus_3: b"10011110" <23>
                logcount: b"000" <10>
                logcount: b"000" <10>
                logcount: b"011" <9>
                logcount: b"010" <7>
                logcount: b"011" <9>
                logcount: b"101" <8>
                logcount: b"101" <8>
                logcount: b"101" <8>
                logcount: b"101" <8>
                logcount: b"010" <7>
                logcount: b"001" <6>
                logcount: b"010" <7>
                logcount: b"001" <6>
                logcount: b"001" <6>
                logcount: b"001" <6>
                logcount: b"010" <7>
                logcount: b"101" <8>
                logcount: b"001" <6>
                logcount: b"010" <7>
                logcount: b"001" <6>
                logcount: b"010" <7>
                logcount: b"010" <7>
                logcount: b"001" <6>
                logcount: b"001" <6>
                logcount: b"10001" <0>
                logcount: b"001" <6> <dist=[1696 512 256 64 256 128*4 64 32 64 32*3 64 128 32 64 32 64 64 32 32 0 32]>
              }
            }
          }
        }
      }
      PassGroup <pass=0 group=0> {
        HfCoefficients {
          %symbols $e3 {
            <nz c1 b0,0> 300:11 801:91 804:31 806:8 748:9 750:2 752:7 754:1 694:2 696:1 636:0 637:0 639:0 641:1
            582:0 583:1 <nz c0 b0,0> 307:7 3947:24 3950:25 3952:4 3892:7 3894:2 3834:2 3774:0 3775:0 3777:1
            <nz c2 b0,0> 307:3 3886:12 3826:15 3766:0 3767:6 <nz c1 b1,0> 135:9 801:61 744:35 746:13 748:3 750:8
            690:3 692:0 693:1 634:0 635:0 637:0 639:0 641:0 643:2 584:0 585:0 585:0 587:0 587:0 589:1
            <nz c0 b1,0> 112:4 3886:34 3888:19 3828:7 3768:0 3769:0 3771:2 <nz c2 b1,0> 52:6 3947:19 3950:7
            3890:1 3892:4 3832:4 3772:0 3773:0 3775:2 <nz c1 b0,1> 135:7 741:55 744:17 746:6 686:0 687:21 690:1
            630:0 631:0 633:1 574:0 575:0 577:0 579:0 581:0 583:1 <nz c0 b0,1> 112:5 3947:8 3888:11 3890:4
            3830:1 3770:4 <nz c2 b0,1> 52:4 3886:4 3888:41 3828:4 3768:4 <nz c1 b1,1> 120:8 741:43 744:17 746:5
            748:4 688:15 690:0 691:2 632:2 572:0 573:0 575:0 577:0 579:0 581:0 583:1 <nz c0 b1,1> 82:5 3947:16
            3888:17 3890:5 3830:1 3770:6 <nz c2 b1,1> 82:14 4065:10 4068:5 4012:0 4013:16 4016:4 4018:2 4020:6
            3962:6 3964:2 3966:0 3967:0 3969:2 3972:0 3973:0 3975:0 3977:0 3977:0 3979:0 3979:0 3981:0 3981:0
            3983:0 3983:1 3924:1 3924:1 3864:0 3863:0 3865:0 3865:0 3867:0 3867:1 3808:1
          }
        }
      }
      align
    }
  }
"""

VARDCT_W260 = r"""  Frame {
    FrameHeader {
      all_default: false
      frame_type: 0
      is_modular: false
      flags: @FLAGS@
      upsampling: 1
      x_qm_scale: 3
      b_qm_scale: 2
      Passes {
        num_passes: 1
      }
      custom_size_or_origin: false
      BlendingInfo {
        mode: 0
      }
      is_last: true
      name_length: 0
      LoopFilter {
        all_default: false
        gab: false
        epf_iters: 0
        extensions: 0
      }
      extensions: 0
    }
    TOC {
      permuted: false
      align
      entry: =bytes($f0s0)
      entry: =bytes($f0s1)
      entry: =bytes($f0s2)
      entry: =bytes($f0s3)
      entry: =bytes($f0s4)
      align
    }
    $f0s0 LfGlobal {
@FEATURES@      LfChannelDequantization {
        all_default: u1 true
      }
      Quantizer {
        global_scale: U32[u11+1 | u11+2049 | u12+4097 | u16+8193] 4957
        quant_lf: U32[16 | u5+1 | u8+1 | u16+1] 10
      }
      HfBlockContext {
        use_default: u1 false
        nb_lf_thr: u4 0
        nb_lf_thr: u4 0
        nb_lf_thr: u4 0
        nb_qf_thr: u4 0
        ContextMap {
          is_simple: false
          use_mtf: true
          $e0 %code { ctxs=1 hybrid=(2,0,1) prefix }
          %symbols $e0 ctx=0 {
            0 1 2 0 3 0 4 5 6 0 0 0 0 7 8 9 0 10 11 12 13 14 0 0 0 0 7 7 7 0 7 7 7 7 7 0 0 0 0
          }
        }
      }
      LfChannelCorrelation {
        all_default: u1 true
      }
      GlobalModular {
        has_global_tree: u1 true
        MaTree {
          $e1 %code { ctxs=6 hybrid=(4,2,0) map=[0*6] prefix }
          %symbols $e1 {
            <property=1> 1:2 <splitval> 0:4 <leaf> 1:0 <predictor> 2:1 <offset> 3:0 <mul_log> 4:0 <mul_bits> 5:0
            <leaf> 1:0 <predictor> 2:6 <offset> 3:0 <mul_log> 4:0 <mul_bits> 5:0
          }
        }
        EntropyCode <ctxs=2> {
          lz77_enabled: false
          ContextMap {
            is_simple: true
            nbits: 1
            cluster: u1 0
            cluster: u1 1 <map=[0 1]>
          }
          use_prefix_code: false
          log_alpha_size_minus_5: 2
          HybridUintConfig {
            split_exponent: u3 4
            msb_in_token: u3 2
            lsb_in_token: u2 0
          }
          HybridUintConfig {
            split_exponent: u3 4
            msb_in_token: u3 2
            lsb_in_token: u2 0
          }
          AnsHistogram {
            is_simple: true
            is_binary: true
            symbol: b"0" <0>
            symbol: b"1110000" <8>
            prob: 4056 <dist=[4056 0*7 40]>
          }
          AnsHistogram {
            is_simple: false
            is_flat: false
            shift: b"101" <2>
            alphabet_size_minus_3: b"10011101" <27>
            logcount: b"011" <9>
            logcount: b"000" <10>
            logcount: b"1110" <5>
            logcount: b"101" <8>
            logcount: b"010" <7>
            logcount: b"10001" <0>
            logcount: b"10001" <0>
            logcount: b"010" <7>
            logcount: b"1110" <5>
            logcount: b"010" <7>
            logcount: b"010" <7>
            logcount: b"101" <8>
            logcount: b"101" <8>
            logcount: b"010" <7>
            logcount: b"011" <9>
            logcount: b"101" <8>
            logcount: b"000" <10>
            logcount: b"101" <8>
            logcount: b"101" <8>
            logcount: b"011" <9>
            logcount: b"011" <9>
            logcount: b"010" <7>
            logcount: b"001" <6>
            logcount: b"1110" <5>
            logcount: b"001" <6>
            logcount: b"010" <7>
            logcount: b"001" <6>
            logcount: b"1110" <5>
            logcount: b"001" <6>
            logcount: b"001" <6>
            mantissa: u1 1 <dist=[256 864 16 128 64 0 0 64 16 64 64 128 128 64 256 128 768 128 128 256 256 64 32 16 32 64 32 16 32 32]>
          }
        }
      }
      align
    }
    $f0s1 LfGroup <group=0> {
      <collapsed>
      x"4cfa6b05 80e7ae89 63ff9074 f42edd24 7bc98c3b e8a43c80 c6923c78 37095dee"
      x"a089f3c5 f893a9e7 c49c0938 01f2824e 99462f6e 9b60f918 4334a2d2 a6ea9f3e"
      x"02668315 ff385544 61853ddc 8c2006ec 42b4dc5d 670f8013 76fce4d1 833e8492"
      x"facd829a 1a134111 4b2b82db 72aa100e ce2d3589 5702f372 2a400a1e de23453e"
      x"4c2b5fa1 5584790f 430774f3 c171f0b6 00c08202"
    }
    $f0s2 HfGlobal {
      <collapsed>
      x"1d002494 e0ceddc0 f2feeca0 0a12e78e 00459899 99397b06 430034fa 5fba9db1"
      x"29677ba5 e6c45293 1eb08000 82408880 140202eb 2c0f43e9 44c05dd0 d72014a0"
      x"1078659f f1cb70c6 0258b8e2 a995d7a2 f8511080 42186a60 201596bf e32ecb20"
      x"5f627c0a 102e5087 045462d8 79525050 505050d0 32c6c630 86311c75 9422638c"
      x"77b84484 648c6464 712c1ada 2423638c 44122262 8c513146 c5602856 424a0c72"
      x"74b45c44 849004"
    }
    $f0s3 PassGroup <pass=0 group=0> {
      <collapsed>
      x"20c2203d 57d0c785 365f8b68 13a45c9d 7d0a04c7 35394e3e a2928094 c39f037b"
      x"dbf70fe7 b9fdbbe7 77e8265d 38c608d4 ed07a3bb 0f978155 69817815 57b31868"
      x"5c536d46 dc6bca39 5684683c 5ca97c93 ecc59d9f 39730248 bdffee02 274c6e51"
      x"39c10d63 444dedd5 dc54b3de 56159a14 ffc90458 f64c34c4 6badc5bd ced6420a"
      x"fe1f83fa e4054603"
    }
    $f0s4 PassGroup <pass=0 group=1> {
      <collapsed>
      x"22900100 fa7a8344 04"
    }
  }
"""


def vardct(tpl, flags, features):
    return tpl.replace("@FLAGS@", str(flags)).replace("@FEATURES@", features)


def gen_vardct():
    V = "vardct_"
    lut = [20, 90, 200, 150, 40, 10, 5, 30]
    # pure VarDCT stream with its own header (13x13, xyb, default metadata)
    hdr = """  signature: x"ff0a"
  SizeHeader { small: false ysize: 13 ratio: 1 }
  ImageMetadata { all_default: true }
  CustomTransformData { all_default: true }
  align"""

    def whole(name, purpose, img, frames):
        case(name, purpose, img, frames)

    class H(Img):
        def header(self):
            return hdr
    img13 = H(13, 13, xyb=True)
    whole(V + "noise_photon", "stage_noise.cc/dec_noise.cc: noise in a VarDCT frame (13x13, padded to 16x16), photon-noise-like LUT",
          img13, [vardct(VARDCT_G13, FLAG_NOISE, noise_block(lut))])
    whole(V + "noise_max", "stage_noise.cc: saturated noise LUT in a VarDCT frame",
          img13, [vardct(VARDCT_G13, FLAG_NOISE, noise_block([1023] * 8))])
    whole(V + "noise_zero", "stage_noise.cc: all-zero noise LUT in a VarDCT frame",
          img13, [vardct(VARDCT_G13, FLAG_NOISE, noise_block([0] * 8))])
    sp = spline((1, 6), path((1, 6), [(4, 3), (8, 10), (11, 5)]), color=[dct(2), dct(8), dct(-3)], sigma=dct(9))
    whole(V + "splines", "stage_splines.cc: a spline on a VarDCT frame (colour correlation map applied to the spline colours)",
          img13, [vardct(VARDCT_G13, FLAG_SPLINES, spline_block([sp]))])
    sp2 = spline((10, 2), path((10, 2), [(3, 9), (-5, 12)]), color=[dct(-3), dct(-10, [3]), dct(5)], sigma=dct(11, [-2]))
    whole(V + "splines_multi_noise", "stage_splines.cc: two splines (one running off the bottom-left) plus noise on a VarDCT frame",
          img13, [vardct(VARDCT_G13, FLAG_SPLINES | FLAG_NOISE, spline_block([sp, sp2]) + noise_block(lut))])
    # patches on VarDCT: needs a reference frame (modular, before the colour transform)
    pimg = Img(13, 13, xyb=True)
    pos = [(0, 0), (3, 2), (7, 7), (11, 11), (0, 11), (11, 0)]
    whole(V + "patches_padding", "dec_patch_dictionary.cc: VarDCT frame (13x13, padded 16x16): a 2x2 patch at (14,14) lies in the padding and is accepted, while the same would be invalid in a modular frame",
          pimg, [ref_frame(pimg, 1, 4, 4),
                 vardct(VARDCT_G13, FLAG_PATCHES,
                        patch_block([dict(ref=1, x0=0, y0=0, w=2, h=2, pos=[(14, 14), (2, 3)], blend=lambda i, j: (2, 0, 0))]))])
    whole(V + "patches_all_modes", "stage_patches.cc: all eight patch blend modes on a VarDCT frame (no extra channels)",
          pimg, [ref_frame(pimg, 1, 4, 4),
                 vardct(VARDCT_G13, FLAG_PATCHES,
                        patch_block([dict(ref=1, x0=0, y0=0, w=2, h=2, pos=[(0, 0), (2, 0), (4, 0), (6, 0), (0, 2), (2, 2), (4, 2), (6, 2)],
                                          blend=lambda i, j: (i, 0, 1))]))])
    whole(V + "patches_splines_noise", "dec_frame.cc: patches, splines and noise together in a VarDCT LfGlobal",
          pimg, [ref_frame(pimg, 1, 4, 4),
                 vardct(VARDCT_G13, FLAG_PATCHES | FLAG_SPLINES | FLAG_NOISE,
                        patch_block([dict(ref=1, x0=1, y0=1, w=3, h=3, pos=[(8, 8)], blend=lambda i, j: (1, 0, 0))])
                        + spline_block([sp]) + noise_block(lut))])
    # multi-group (260 wide: two 256 groups)
    wimg = Img(260, 16, xyb=True)
    whole(V + "noise_two_groups", "dec_noise.cc / xorshift128plus-inl.h: noise in a VarDCT frame with two groups (260x16): per-group seeds and a row longer than one random batch",
          wimg, [vardct(VARDCT_W260, FLAG_NOISE, noise_block(lut))])
    wsp = spline((10, 3), path((10, 3), [(100, 8), (180, 5), (250, 12), (262, 6)]), sigma=dct(3))
    whole(V + "splines_two_groups", "stage_splines.cc: a long thin spline crossing the 256 px group boundary (segments left of the second group are skipped, the others clipped per group span)",
          wimg, [vardct(VARDCT_W260, FLAG_SPLINES, spline_block([wsp]))])
    whole(V + "patches_two_groups", "stage_patches.cc / dec_patch_dictionary.cc: patches straddling the x=256 group boundary",
          wimg, [ref_frame(wimg, 1, 8, 8),
                 vardct(VARDCT_W260, FLAG_PATCHES,
                        patch_block([dict(ref=1, x0=0, y0=0, w=8, h=8, pos=[(252, 4), (256, 0), (250, 8), (100, 8)], blend=lambda i, j: (2, 0, 0))]))])


def main():
    gen_patches()
    gen_patches_ec()
    gen_patches_invalid()
    gen_splines()
    gen_splines_invalid()
    gen_noise()
    gen_vardct()


if __name__ == "__main__":
    main()
