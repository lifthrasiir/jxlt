#!/usr/bin/env python3
"""Generator for corpus/cases/entropy/*.jxlt.  Usage: python3 corpus/gen/entropy.py [outdir]

The committed artifacts are the .jxlt files; the `# expect:` lines are written
afterwards with `corpus/run.py bless`.  Existing expect lines are preserved.
"""
import os, re, sys, itertools

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "cases", "entropy")

def tree_leaf(pred=5):
    return f"1:0 2:{pred} 3:0 4:0 5:0"

def zz(v):
    return 2 * v if v >= 0 else -2 * v - 1

def tree_by_channel(preds=(5, 5, 5)):
    """Three leaves, ctx = channel index (leaf order below is C0 then C1 then C2 after dump check)."""
    # node0: channel > 0 ? (node1) : leaf  ; node1: channel > 1 ? leafA : leafB
    s = "1:1 0:%d " % zz(0)
    s += "1:1 0:%d " % zz(1)
    s += " ".join(f"{tree_leaf(p)}" for p in preds[::-1])
    return s

DEFAULT_TREE_CODE = "ctxs=6 hybrid=(4,0,0) map=[0*6] prefix"

def case(name, purpose, dcode, dsyms, w=4, h=3, tree=None, tree_code=None, transforms=False,
         gss=1, leaf=None):
    """dcode: text of the `$d %code ...` line(s); dsyms: text inside %symbols $d ... { }
    (may include its own `ctx=0` prefix handling: pass full header via dsyms_header)."""
    tree = tree or tree_leaf()
    tree_code = tree_code or DEFAULT_TREE_CODE
    if transforms:
        ntr = ("1", """            Transform {
              id: Val0123 0
              begin_c: U32[u3 | u6+8 | u10+72 | u13+1096] 0
              rct_type: U32[6 | u2 | u4+2 | u6+10] 6
            }
""")
    else:
        ntr = ("0", "")
    if w <= 0: raise ValueError
    # size header: small form only if both <=256 and w multiple of 8 etc; use big form
    txt = f"""# purpose: {purpose}
%jxlt 1
%prelude "jxl-2024"
%stream cs {{
  signature: x"ff0a"
  SizeHeader {{ small: false ysize: {h} ratio: 0 xsize: {w} }}
  ImageMetadata {{
    all_default: false
    extra_fields: false
    BitDepth {{ floating_point_sample: false bits_per_sample_int: 8 }}
    modular_16_bit_buffer_sufficient: true
    num_extra_channels: 0
    xyb_encoded: false
    ColorEncoding {{ all_default: true }}
    extensions: 0
  }}
  CustomTransformData {{ all_default: true }}
  align
  Frame {{
    FrameHeader {{
      all_default: false
      frame_type: 0 is_modular: true flags: 0 do_ycbcr: false upsampling: 1
      group_size_shift: {gss}
      Passes {{ num_passes: 1 }}
      custom_size_or_origin: false
      BlendingInfo {{ mode: 0 }}
      is_last: true
      name_length: 0
      LoopFilter {{ all_default: false gab: false epf_iters: 0 extensions: 0 }}
      extensions: 0
    }}
    TOC {{ permuted: false align entry: =bytes($all) align }}
    $all All {{
      LfGlobal {{
        LfChannelDequantization {{ all_default: u1 true }}
        GlobalModular {{
          has_global_tree: u1 true
          MaTree {{
            $t %code {{ {tree_code} }}
            %symbols $t {{ {tree} }}
          }}
          {dcode}
          GroupHeader {{
            use_global_tree: u1 true
            WPHeader {{ all_default: u1 true }}
            num_transforms: U32[0 | 1 | u4+2 | u8+18] {ntr[0]}
{ntr[1]}          }}
          {dsyms}
        }}
      }}
      align
    }}
  }}
}}
"""
    return txt

CASES = {}
def add(name, *a, **k):
    assert name not in CASES, name
    CASES[name] = case(name, *a, **k)

def syms(vals, ctx=0):
    return f"%symbols $d ctx={ctx} {{ " + " ".join(str(v) for v in vals) + " }"

def n_syms(w=4, h=3):
    return 3 * w * h

# fixed residual patterns (packed, i.e. already zigzagged values)
def pat_small(n=36):
    return [(i * 7 + i // 5) % 6 for i in range(n)]

def write_all():
    os.makedirs(OUT, exist_ok=True)
    for name, txt in CASES.items():
        path = os.path.join(OUT, name + ".jxlt")
        expect = None
        if os.path.exists(path):
            m = re.match(r"# expect: .*\n", open(path).read())
            if m: expect = m.group(0)
        with open(path, "w") as f:
            if expect: f.write(expect)
            f.write(txt)
    for f in os.listdir(OUT):
        if f.endswith(".jxlt") and f[:-5] not in CASES:
            os.remove(os.path.join(OUT, f))
    print(len(CASES), "cases")


# ---- helpers for multi-context trees and hand-written headers
def tree_chain(n, prop=3, preds=None):
    """MA tree with n leaves, ctx of a pixel = min(property, n-1) when splitting on x (prop 3);
    stream order is breadth-first as libjxl decodes it."""
    preds = preds or [5] * n
    leaf = lambda k: tree_leaf(preds[k % len(preds)])
    split = lambda t: f"1:{prop + 1} 0:{zz(t)}"
    if n == 1:
        return leaf(0)
    out = [split(0)]
    for k in range(1, n - 1):
        out += [split(k), leaf(k - 1)]
    out += [leaf(n - 2), leaf(n - 1)]
    return " ".join(out)

def chain_ctx(x, n):
    """leaf id of a pixel with property value x in tree_chain(n) (leaf ids follow the BFS decode order)"""
    if n is None or n == 1: return 0 if n else x
    if x < n - 2: return x
    return n - 1 if x == n - 2 else n - 2

def ctx_syms(vals, w=4, h=3, n=None, order="x"):
    """symbols with explicit contexts: ctx = min(x, n-1) for pixel (x,y), 3 channels"""
    out = []
    i = 0
    for c in range(3):
        for y in range(h):
            for x in range(w):
                ctx = chain_ctx(x, n)
                out.append(f"{ctx}:{vals[i % len(vals)]}")
                i += 1
    return "%symbols $d { " + " ".join(out) + " }"

class Hdr:
    """Hand-written entropy header bits.  Fields are (bitstring in stream order, comment)."""
    def __init__(self):
        self.f = []
    def bit(self, v, c=""):
        self.f.append((str(int(bool(v))), c)); return self
    def put(self, n, v, c=""):
        assert 0 <= v < (1 << n) or n == 0, (n, v)
        self.f.append(("".join(str((v >> i) & 1) for i in range(n)), c)); return self   # LSB first
    def raw(self, bits, c=""):
        self.f.append((bits.replace(" ", ""), c)); return self
    def ext(self, other):
        self.f += other.f; return self
    def text(self, indent="  "):
        return "\n".join(f'{indent}b"{b}"' + (f"  # {c}" if c else "") if b else f"{indent}# {c}"
                         for b, c in self.f)
    def nbits(self):
        return sum(len(b) for b, _ in self.f)

def u32(h, v, ds, c=""):
    """write v as U32 with distributions ds = [(bits, offset)...] (bits==0: value=offset); picks the first fitting"""
    for sel, (nb, off) in enumerate(ds):
        if nb == 0 and v == off or nb and off <= v < off + (1 << nb):
            h.put(2, sel, f"{c} selector {sel}")
            if nb: h.put(nb, v - off, f"{c} value")
            return h
    raise ValueError((v, ds))

def u32_sel(h, sel, nb, val, c=""):
    h.put(2, sel, f"{c} selector"); 
    if nb: h.put(nb, val, c)
    return h

def varlen_u8(h, v, c=""):
    """DecodeVarLenUint8: 1 bit nonzero; 3 bits n; n bits"""
    if v == 0: return h.bit(0, f"{c} varlen8=0")
    n = v.bit_length() - 1
    h.bit(1, f"{c} varlen8 nonzero").put(3, n, "nbits")
    if n: h.put(n, v - (1 << n), "mantissa")
    return h

def varlen_u16(h, v, c=""):
    """DecodeVarLenUint16: 1 bit; 4 bits n; n bits; value = (1<<n)+bits ; n==0 -> 1"""
    if v == 0: return h.bit(0, f"{c} varlen16=0")
    n = v.bit_length() - 1
    h.bit(1, f"{c} varlen16 nonzero").put(4, n, "nbits")
    if n: h.put(n, v - (1 << n), "mantissa")
    return h

def hybrid_cfg(h, log_alpha, split, msb=0, lsb=0, c=""):
    nb = (log_alpha + 1 - 1).bit_length()          # CeilLog2(log_alpha+1)
    h.put(nb, split, f"{c} split_exponent")
    if split != log_alpha:
        nb2 = (split + 1 - 1).bit_length()
        h.put(nb2, msb, "msb_in_token")
        nb3 = (split - msb + 1 - 1).bit_length()
        h.put(nb3, lsb, "lsb_in_token")
    return h

def ctxmap_simple(h, entries):
    mx = max(entries)
    nb = mx.bit_length()
    assert nb <= 3 or True
    h.bit(1, "context map: simple").put(2, nb, "bits_per_entry")
    for e in entries:
        h.put(nb, e, f"map entry {e}") if nb else None
    return h

# ANS histogram logcount code: value 0..13 -> bits (from the libjxl lookup table)
_HUFF = [(3,10),(7,12),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2),
         (3,10),(5,0),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2),
         (3,10),(6,11),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2),
         (3,10),(5,0),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2),
         (3,10),(7,13),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2),
         (3,10),(5,0),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2),
         (3,10),(6,11),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2),
         (3,10),(5,0),(3,7),(4,3),(3,6),(3,8),(3,9),(4,5),(3,10),(4,4),(3,7),(4,1),(3,6),(3,8),(3,9),(4,2)]
LC = {}
for _i, (_n, _v) in enumerate(_HUFF):
    LC.setdefault(_v, "".join(str((_i >> j) & 1) for j in range(_n)))

def ans_shift(h, shift):
    log = 0
    while log < 3:
        if (shift + 1) >> (log + 1) == 0: break
        log += 1
    # shift+1 = (readbits(log) | 1<<log)
    for _ in range(log): h.bit(1)
    if log < 3: h.bit(0)
    h.put(log, shift + 1 - (1 << log), f"shift={shift}")
    return h

def pop_prec(code, shift):
    """bit count of the mantissa for logcount `code` (= v-1) and shift"""
    return min(max(shift - ((12 - code) >> 1), 0), code) if shift else 0

def ans_hist_emit(h, items, shift=13, c="", alphabet=None):
    """as ans_hist_general, but also writes the mantissas (taken from the integer counts in items)
    and returns the final counts."""
    h.bit(0, "is_simple=0").bit(0, "is_flat=0")
    ans_shift(h, shift)
    length = sum(1 if not isinstance(v, tuple) else v[1] + 4 for v in items)
    if alphabet is not None: length = alphabet
    lcs = [13 if isinstance(v, tuple) else (v.bit_length() if v else 0) for v in items]
    varlen_u8(h, length - 3, f"alphabet_size-3 = {length - 3}")
    for v, lc in zip(items, lcs):
        h.raw(LC[lc], f"logcount {lc}" + (f" (RLE, length {v[1]})" if lc == 13 else ""))
        if lc == 13: varlen_u8(h, v[1], "rle_length")
    # symbol position of every item
    posof = []; i = 0
    for v in items:
        posof.append(i); i += (v[1] + 4) if isinstance(v, tuple) else 1
    omit_idx = None; omit_log = -1
    for k, (v, lc) in enumerate(zip(items, lcs)):
        if lc != 13 and lc - 1 > omit_log: omit_log = lc - 1; omit_idx = k
    assert omit_idx is not None, "no omit position"
    counts = [0] * max(length, i)
    total = 0
    for k, (v, lc) in enumerate(zip(items, lcs)):
        p = posof[k]
        if lc == 13:
            prev = counts[p - 1] if p > 0 else 0
            for q in range(p, min(p + v[1] + 4, length)):
                counts[q] = prev; total += prev
            continue
        if k == omit_idx or lc == 0: continue
        code = lc - 1
        if shift == 0 or code == 0:
            assert v == 1 << code, (v, code)
            counts[p] = v
        else:
            bc = pop_prec(code, shift)
            extra = v - (1 << code)
            assert extra % (1 << (code - bc)) == 0, f"count {v} not representable at shift {shift}"
            h.put(bc, extra >> (code - bc), f"mantissa of {v}")
            counts[p] = v
        total += counts[p]
    rem = 4096 - total
    counts[posof[omit_idx]] = rem
    counts = counts[:length]
    while counts and counts[-1] == 0: counts.pop()
    return counts

def frozen_code(name, keys, hdr, kind="%code"):
    return f"{name} %code frozen {{ {keys} }} {{\n{hdr.text('    ')}\n  }}"

def ans_header(ctxs_hdr=None, log_alpha=5, hybrids=((4, 1, 0),), hists=(), lz77=None, lenhdr=None):
    h = Hdr()
    h.bit(0 if lz77 is None else 1, "lz77_enabled")
    if lz77 is not None:
        h.ext(lz77)
    if ctxs_hdr is not None:
        h.ext(ctxs_hdr)
    h.bit(0, "use_prefix_code=0").put(2, log_alpha - 5, "log_alpha_size-5")
    for hy in hybrids:
        hybrid_cfg(h, log_alpha, *hy, c="hybrid")
    for x in hists:
        h.ext(x)
    return h

def leaf_node(pred=5, off=0, mul_log=0, mul_bits=0):
    return f"1:0 2:{pred} 3:{zz(off)} 4:{mul_log} 5:{mul_bits}"
# ---- ANS histograms (live keys)
def ev(vals):          # make residuals non-negative signed values (packed value = 2*v)
    return [2 * v for v in vals]

def cyc(vals, n=36):
    return [vals[i % len(vals)] for i in range(n)]

add("ans_hist_single_symbol",
    "single-symbol simple ANS histogram (symbol 0, count 4096): zero-bit ANS stream, degenerate-symbol fast path",
    "$d %code { ctxs=1 hybrid=(4,1,0) }", syms([0]*36))
add("ans_hist_single_symbol_nonzero",
    "single-symbol simple ANS histogram whose only symbol is 5 (counts vector has 5 leading zeros)",
    "$d %code { ctxs=1 hybrid=(4,1,0) }", syms([10]*36))
add("ans_hist_simple_two",
    "simple two-symbol ANS histogram, symbols 0 and 2 with counts 2048/2048",
    "$d %code { ctxs=1 hybrid=(4,1,0) hist[0]=[2048 0 2048] }", syms(cyc([0, 2, 2, 0, 2])))
add("ans_hist_simple_two_skewed",
    "simple two-symbol ANS histogram with counts 4095/1 (rare symbol 3)",
    "$d %code { ctxs=1 hybrid=(4,1,0) hist[0]=[4095 0 0 0 1] }", syms([0]*17 + [4] + [0]*18))
add("ans_hist_simple_max_symbol",
    "simple two-symbol histogram with symbols 0 and 254 (largest simple symbols, log_alpha 8, DecodeVarLenUint8 long form)",
    "$d %code { ctxs=1 hybrid=(8,0,0) log_alpha=8 hist[0]=[3000 " + "0 " * 253 + "1096] }",
    syms(cyc([0, 0, 254, 0, 0, 0])))
for n, la in ((1, 5), (2, 5), (5, 5), (32, 5), (33, 6), (100, 7), (256, 8)):
    vals = cyc(list(range(0, n, max(1, n // 7)))[:8] or [0])
    se = {5: 5, 6: 6, 7: 7, 8: 8}[la]
    # tokens are < 2^la with split_exponent = la, so every value is its own token
    flat = "[" + " ".join(str(4096 // n + (i < 4096 % n)) for i in range(n)) + "]"
    ev_vals = [(v * 2) % n if n > 1 else 0 for v in vals]
    ev_vals = [v if v < n else 0 for v in ev_vals]
    add(f"ans_hist_flat_{n}",
        f"flat ANS histogram over {n} symbols (log_alpha {la})",
        f"$d %code {{ ctxs=1 hybrid=({se},0,0) log_alpha={la} hist[0]={flat} hist[0].method=flat }}",
        syms(ev_vals))

def quantize(target, shift):
    """target counts (sum 4096) -> counts representable by the general histogram with `shift`;
    the first maximal logcount is the omitted one and takes the remainder."""
    lc = lambda f: 0 if f == 0 else f.bit_length()
    out = list(target)
    for _ in range(8):
        lcs = [lc(f) for f in out]
        om = lcs.index(max(lcs))
        for i, f in enumerate(out):
            if i == om or lcs[i] <= 1: continue
            zeros = lcs[i] - 1
            bc = min(max(shift - ((12 - zeros) >> 1), 0), zeros)
            drop = zeros - bc
            extra = f - (1 << zeros)
            out[i] = (1 << zeros) + ((extra >> drop) << drop)
        out[om] = 4096 - sum(f for i, f in enumerate(out) if i != om)
        if [lc(f) for f in out] == lcs: break
    return out

TARGET = [1800, 900, 450, 330, 200, 150, 100, 77, 50, 20, 11, 8]
TARGET[0] += 4096 - sum(TARGET)
for sh in range(14):
    q = quantize(TARGET, sh)
    assert sum(q) == 4096 and all(x > 0 for x in q), (sh, q)
    add(f"ans_hist_general_shift{sh}",
        f"general ANS histogram with shift {sh} (12 symbols; mantissa bit counts follow GetPopulationCountPrecision)",
        f"$d %code {{ ctxs=1 hybrid=(4,1,0) hist[0]=[{' '.join(map(str, q))}] hist[0].shift={sh} }}",
        syms(cyc(list(range(12)) + [0, 0, 2, 0, 4, 0])))
# ---- hybrid uint configurations (live keys)
BIGV = [0, 1, 2, 3, 15, 16, 17, 255, 256, 1000, 65535, 65536, 1 << 20, (1 << 24) + 5, (1 << 31) - 1, 1 << 31, (1 << 32) - 1,
        7, 12345, 4000000000]
def hv_token(v, se, m, l):
    if v < (1 << se): return v
    n = v.bit_length() - 1
    mb = (v >> (n - m)) & ((1 << m) - 1)
    return (1 << se) + ((n - se) << (m + l)) + (mb << l) + (v & ((1 << l) - 1))

def hv_values(se, m, l, la):
    vs = [v for v in BIGV if hv_token(v, se, m, l) < (1 << la)]
    return cyc(vs, 36)

for se, m, l, la in [(0, 0, 0, 5), (1, 0, 0, 5), (1, 1, 0, 5), (2, 0, 2, 5), (3, 3, 0, 5), (3, 0, 3, 5), (4, 2, 2, 6), (5, 5, 0, 6),
                     (5, 0, 5, 6), (6, 3, 3, 7), (7, 7, 0, 8), (7, 0, 7, 8), (8, 0, 0, 8), (5, 0, 0, 5), (2, 2, 0, 5), (0, 0, 0, 8)]:
    add(f"hybrid_ans_{se}_{m}_{l}_la{la}",
        f"hybrid uint config (split_exponent {se}, msb {m}, lsb {l}) under log_alpha {la}, values up to 2^32-1 (token plus extra bits, up to 32 bits)",
        f"$d %code {{ ctxs=1 hybrid=({se},{m},{l}) log_alpha={la} }}", syms(hv_values(se, m, l, la)))
for se, m, l in [(0, 0, 0), (15, 0, 0), (12, 6, 6), (10, 5, 0), (14, 7, 7), (3, 1, 2)]:
    add(f"hybrid_prefix_{se}_{m}_{l}",
        f"hybrid uint config ({se},{m},{l}) with a prefix code (log_alpha 15): wide token alphabet and large values",
        f"$d %code {{ ctxs=1 hybrid=({se},{m},{l}) prefix }}", syms(hv_values(se, m, l, 15)))
add("ans_hist_hybrid_la8_split5",
    "log_alpha 8 histogram with hybrid split_exponent 5, msb 2, lsb 1: tokens above 32 carry extra bits",
    "$d %code { ctxs=1 hybrid=(5,2,1) log_alpha=8 }", syms(cyc([0, 1, 2, 33, 100, 1000, 70000, 5, 12], 36)))
# ---- ANS histograms with hand-written bits (RLE, omit position, limits)
def fz_ans(name, purpose, items, shift=13, vals=None, la=5, hybrid=(4, 1, 0), alphabet=None, w=4, h=3, keys_extra=""):
    hh = Hdr()
    counts = ans_hist_emit(hh, items, shift, alphabet=alphabet)
    hdr = ans_header(None, la, [hybrid], [hh])
    keys = f"ctxs=1 hybrid=({hybrid[0]},{hybrid[1]},{hybrid[2]}) log_alpha={la} hist[0]=[{' '.join(map(str, counts))}] {keys_extra}"
    nz = [i for i, c in enumerate(counts) if c]
    vals = vals if vals is not None else cyc(nz)
    add(name, purpose, frozen_code("$d", keys, hdr), syms(vals), w=w, h=h)
    return counts

fz_ans("ans_hist_rle_basic",
       "general ANS histogram using an RLE token (logcount 13): three equal counts 'repeated' by a run of length 4+1",
       [2000, 100, ('R', 1), 1000, 500, 64, 8, 0, 0, 0, 0], shift=13, vals=cyc(list(range(9))))

fz_ans("ans_hist_rle_long_run",
       "RLE token covering 254 positions: a 256-entry (log_alpha 8) histogram whose entries 2..255 all repeat the count of entry 1",
       [3000, 16, ('R', 250)], shift=13, la=8, hybrid=(8, 0, 0), vals=[0, 1, 2, 100, 200, 255] * 6)
fz_ans("ans_hist_rle_at_start",
       "RLE token as the very first logcount: the run copies prev=0, so the first positions have zero counts",
       [('R', 0), 4000, 90, 6], shift=13, vals=[4, 5, 6] * 12)
fz_ans("ans_hist_rle_two_runs",
       "two RLE tokens in one histogram, the second repeating the value produced by the first run",
       [3000, 20, ('R', 0), ('R', 1), 7, 3], shift=13, vals=cyc(list(range(0, 13))))
fz_ans("ans_hist_omit_last",
       "general ANS histogram whose omitted (first maximal) symbol is the last one",
       [1, 2, 4, 8, 16, 32, 3000], shift=13, vals=cyc(list(range(7))))
fz_ans("ans_hist_omit_tie_first",
       "two symbols share the maximal logcount: the first becomes the omitted symbol, the second is read with its mantissa",
       [3000, 1000, 1000, 8, 0, 4], shift=13, vals=cyc([0, 1, 2, 3, 5]))
fz_ans("ans_hist_alphabet_min3",
       "general ANS histogram with the minimal alphabet size 3 (alphabet_size_minus_3 = 0)",
       [4000, 90, 6], shift=13, vals=cyc([0, 1, 2]))
fz_ans("ans_hist_alphabet_max_la5",
       "general ANS histogram with 32 entries (log_alpha 5 limit), last entry used",
       [2000] + [20] * 30 + [76], shift=13, vals=cyc([0, 31, 5, 17, 30]), hybrid=(5, 0, 0))
fz_ans("ans_hist_alphabet_max_la6",
       "general ANS histogram with 64 entries (log_alpha 6)", la=6, hybrid=(6, 0, 0),
       items=[1000] + [10] * 62 + [2476 - 620 + 0], shift=13, vals=cyc([0, 63, 20]))
fz_ans("ans_hist_alphabet_max_la7",
       "general ANS histogram with 128 entries (log_alpha 7)", la=7, hybrid=(7, 0, 0),
       items=[1000] + [8] * 126 + [2088], shift=13, vals=cyc([0, 127, 64]))
fz_ans("ans_hist_alphabet_max_la8",
       "general ANS histogram with 256 entries (log_alpha 8), the largest ANS alphabet", la=8, hybrid=(8, 0, 0),
       items=[1000] + [8] * 254 + [2000], shift=13, vals=cyc([0, 255, 128]))
fz_ans("ans_hist_rle_past_alphabet_end",
       "RLE run of the maximal length (259 positions) that runs far past the alphabet size 8: libjxl silently truncates the run",
       [3000, 96, ('R', 255)], alphabet=8, shift=13, vals=cyc([0, 1, 2, 7]))

# ---- invalid ANS histograms
def fz_bad_ans(name, purpose, build, la=5, hybrid=(4, 1, 0), pre=None):
    hh = Hdr()
    build(hh)
    hdr = ans_header(None, la, [hybrid], [hh])
    keys = f"ctxs=1 hybrid=({hybrid[0]},{hybrid[1]},{hybrid[2]}) log_alpha={la} hist[0]=[4096]"
    add(name, purpose, frozen_code("$d", keys, hdr), syms([0] * 36))

def _simple_equal(h):
    h.bit(1, "is_simple").bit(1, "num_symbols=2")
    varlen_u8(h, 3, "symbol0"); varlen_u8(h, 3, "symbol1"); h.put(12, 100, "prob")
fz_bad_ans("bad_ans_simple_equal_symbols",
           "simple two-symbol ANS histogram naming the same symbol twice (dec_ans.cc ReadHistogram: symbols[0] == symbols[1] -> Invalid histogram bitstream)",
           _simple_equal)

def _simple_big_symbol(h):
    h.bit(1, "is_simple").bit(0, "num_symbols=1")
    varlen_u8(h, 40, "symbol 40")
fz_bad_ans("bad_ans_simple_symbol_beyond_alphabet",
           "simple single-symbol histogram with symbol 40 while log_alpha 5 allows 32 entries (dec_ans.cc: Alphabet size is too long)",
           _simple_big_symbol)

def _shift14(h):
    h.bit(0).bit(0)
    h.raw("111", "log=3").put(3, 6, "shift=(6|8)-1 = 13 +1 ... ")
fz_bad_ans("bad_ans_shift_too_large",
           "general ANS histogram with shift 14 (> ANS_LOG_TAB_SIZE+1 = 13): dec_ans.cc Invalid shift value",
           lambda h: (h.bit(0).bit(0).raw("111", "shift prefix log=3").put(3, 7, "shift = (7|8)-1 = 14"),
                      varlen_u8(h, 0, "alphabet 3"), [h.raw(LC[x], f"logcount {x}") for x in (12, 0, 0)]))

def _alpha_too_long(h):
    h.bit(0).bit(0)
    ans_shift(h, 13)
    varlen_u8(h, 30, "alphabet_size-3 = 30 -> 33 > 32")
    h.raw(LC[12]); [h.raw(LC[0]) for _ in range(32)]
fz_bad_ans("bad_ans_alphabet_exceeds_log_alpha",
           "general ANS histogram with 33 entries under log_alpha 5 (32 max): dec_ans.cc Alphabet size is too long",
           _alpha_too_long)

def _all_zero(h):
    h.bit(0).bit(0)
    ans_shift(h, 13)
    varlen_u8(h, 0, "alphabet 3")
    [h.raw(LC[0], "logcount 0") for _ in range(3)]
fz_bad_ans("bad_ans_no_omit_position",
           "general ANS histogram whose logcounts are all zero: no omitted symbol position (dec_ans.cc: omit_pos < 0 -> Invalid histogram)",
           _all_zero)

def _all_rle(h):
    h.bit(0).bit(0)
    ans_shift(h, 13)
    varlen_u8(h, 3, "alphabet 6")
    h.raw(LC[13], "RLE"); varlen_u8(h, 0, "rle_length 0 (covers 4 symbols)")
    h.raw(LC[0]); h.raw(LC[0])
fz_bad_ans("bad_ans_only_rle",
           "general ANS histogram consisting only of an RLE token: no omitted position (Invalid histogram)",
           _all_rle)

def _omit_then_rle(h):
    h.bit(0).bit(0)
    ans_shift(h, 13)
    varlen_u8(h, 3, "alphabet 6")
    h.raw(LC[1], "logcount 1"); h.raw(LC[12], "logcount 12 (omitted)"); h.raw(LC[13], "RLE directly after the omitted symbol")
    varlen_u8(h, 0, "rle_length 0")
fz_bad_ans("bad_ans_rle_after_omit",
           "RLE token directly after the omitted position (dec_ans.cc: Invalid histogram, logcounts[omit_pos + 1] == ANS_LOG_TAB_SIZE)",
           _omit_then_rle)

def _sum_over(h):
    h.bit(0).bit(0)
    ans_shift(h, 0)
    varlen_u8(h, 0, "alphabet 3")
    for lc in (12, 12, 12):
        h.raw(LC[lc], f"logcount {lc}")
fz_bad_ans("bad_ans_counts_exceed_total",
           "general ANS histogram (shift 0): three counts of 2048; the omitted one would get 4096-4096 = 0 (Invalid histogram count)",
           _sum_over)

def _sum_over2(h):
    h.bit(0).bit(0)
    ans_shift(h, 0)
    varlen_u8(h, 0, "alphabet 3")
    for lc in (12, 12, 12):
        h.raw(LC[lc], f"logcount {lc}")
fz_bad_ans("bad_ans_counts_exceed_total_la8",
           "general ANS histogram: explicit counts sum above 4096, so the omitted symbol's count would be <= 0 (dec_ans.cc: Invalid histogram count; shift 0, 6 symbols)",
           lambda h: (h.bit(0).bit(0), ans_shift(h, 0), varlen_u8(h, 3, "alphabet 6"),
                      [h.raw(LC[lc], f"logcount {lc}") for lc in (12, 12, 12, 12, 12, 12)]))
# ---- prefix codes
import heapq
CL_ORDER = [1, 2, 3, 4, 0, 5, 17, 6, 16, 7, 8, 9, 10, 11, 12, 13, 14, 15]
CL_BITS = {0: "00", 4: "10", 3: "01", 2: "110", 1: "1110", 5: "1111"}   # static code of code-length-code lengths

def canon(lengths):
    """canonical codes as bit strings (MSB first = stream order); symbols with length 0 get ''"""
    cnt = [0] * 16
    for l in lengths: cnt[l] += 1
    cnt[0] = 0
    nxt = [0] * 17; code = 0
    for l in range(1, 16):
        code = (code + cnt[l - 1]) << 1
        nxt[l] = code
    out = []
    for l in lengths:
        if l == 0: out.append(""); continue
        c = nxt[l]; nxt[l] += 1
        out.append(format(c, f"0{l}b"))
    return out

def huff(freqs, limit=15):
    """plain Huffman code lengths for dict/list of positive freqs (list index = symbol); single symbol -> length 1"""
    items = [(f, i) for i, f in enumerate(freqs) if f]
    if len(items) == 1: return {items[0][1]: 1}
    heap = [(f, i, (i,)) for f, i in items]; heapq.heapify(heap)
    depth = {i: 0 for _, i in items}; tie = 10 ** 6
    while len(heap) > 1:
        a = heapq.heappop(heap); b = heapq.heappop(heap)
        for s in a[2] + b[2]: depth[s] += 1
        tie += 1; heapq.heappush(heap, (a[0] + b[0], tie, a[2] + b[2]))
    assert max(depth.values()) <= limit, depth
    return depth

def prefix_tokens_sim(tokens, alphabet):
    """tokens: int 0..15 | ('r16', extra 0..3) | ('r17', extra 0..7).  Returns code lengths as libjxl decodes them,
    plus the space left (0 = complete)."""
    lengths = [0] * alphabet
    sym = 0; prev = 8; repeat = 0; rep_len = 0; space = 32768
    for t in tokens:
        if sym >= alphabet or space <= 0: break
        if isinstance(t, int):
            repeat = 0
            lengths[sym] = t; sym += 1
            if t: prev = t; space -= 32768 >> t
        else:
            kind, ex = t
            code_len = 16 if kind == "r16" else 17
            extra_bits = code_len - 14
            new_len = prev if code_len == 16 else 0
            if rep_len != new_len: repeat = 0; rep_len = new_len
            old = repeat
            if repeat > 0:
                repeat -= 2; repeat <<= extra_bits
            repeat += ex + 3
            delta = repeat - old
            if sym + delta > alphabet: return None, "repeat past end"
            for k in range(delta): lengths[sym + k] = rep_len
            sym += delta
            if rep_len: space -= delta << (15 - rep_len)
    return lengths, space

def prefix_code_hdr(tokens, alphabet, hskip=0, cl_lengths=None, c=""):
    """Complex prefix code (hskip 0/2/3).  cl_lengths: dict code-length-symbol -> length (0..5)."""
    h = Hdr()
    h.put(2, hskip, "hskip (0 = no skip, 2/3 skip that many code length code lengths)")
    def sym_of(t): return t if isinstance(t, int) else (16 if t[0] == "r16" else 17)
    if cl_lengths is None:
        freqs = [0] * 18
        for t in tokens: freqs[sym_of(t)] += 1
        cl_lengths = huff(freqs, 5)
    space = 32
    for i in range(hskip, 18):
        if space <= 0: break
        s = CL_ORDER[i]; v = cl_lengths.get(s, 0)
        h.raw(CL_BITS[v], f"code_length_code_length[{s}] = {v}")
        if v: space -= 32 >> v
    full = [cl_lengths.get(s, 0) for s in range(18)]
    codes = canon(full) if len(set(v for v in full if v)) >= 1 and sum(1 for v in full if v) > 1 else [""] * 18
    for t in tokens:
        s = sym_of(t)
        h.raw(codes[s], f"code length symbol {s}" if isinstance(t, int) else f"repeat code {s}")
        if not isinstance(t, int):
            h.put(2 if t[0] == "r16" else 3, t[1], "repeat extra bits")
    return h

def prefix_simple_hdr(symbols, alphabet, tree_select=None):
    h = Hdr()
    mb = (alphabet - 1).bit_length()
    h.put(2, 1, "simple code (hskip=1)").put(2, len(symbols) - 1, f"nsym-1 = {len(symbols) - 1}")
    for s in symbols: h.put(mb, s, f"symbol {s}")
    if len(symbols) == 4: h.bit(tree_select or 0, "tree_select")
    return h

def prefix_header(alpha_list, code_hdrs, hybrids=((4, 1, 0),), ctxs_hdr=None, lz77=None):
    h = Hdr()
    h.bit(0 if lz77 is None else 1, "lz77_enabled")
    if lz77 is not None: h.ext(lz77)
    if ctxs_hdr is not None: h.ext(ctxs_hdr)
    h.bit(1, "use_prefix_code=1")
    for hy in hybrids: hybrid_cfg(h, 15, *hy, c="hybrid")
    for a in alpha_list: varlen_u16(h, a - 1, f"alphabet_size-1 = {a - 1}")
    for ch in code_hdrs:
        if ch is not None: h.ext(ch)
    return h

def pfx(name, purpose, alphabet, hdr, lengths, vals, hybrid=(4, 1, 0), w=4, h=3):
    """valid prefix-coded case: single context; `lengths` is what libjxl decodes from `hdr`"""
    full = prefix_header([alphabet], [hdr] if alphabet > 1 else [], [hybrid])
    keys = (f"ctxs=1 hybrid=({hybrid[0]},{hybrid[1]},{hybrid[2]}) prefix alphabet[0]={alphabet} "
            f"lengths[0]=[{' '.join(map(str, lengths))}]")
    add(name, purpose, frozen_code("$d", keys, full), syms(vals), w=w, h=h)

def pfx_bad(name, purpose, alphabet, hdr, vals=None, hybrid=(4, 1, 0)):
    full = prefix_header([alphabet], [hdr] if alphabet > 1 else [], [hybrid])
    keys = f"ctxs=1 hybrid=({hybrid[0]},{hybrid[1]},{hybrid[2]}) prefix alphabet[0]=2 lengths[0]=[1 1]"
    add(name, purpose, frozen_code("$d", keys, full), syms(vals or [0, 1] * 18))

def complex_lengths(lengths, repeat_runs=False):
    """token list (literals up to the last nonzero length) for a complete length list"""
    last = max(i for i, l in enumerate(lengths) if l)
    return list(lengths[:last + 1])

def rep_chain(total, kind):
    """shortest list of consecutive repeat tokens whose accumulated repeat count equals `total`"""
    eb = 2 if kind == "r16" else 3
    def f(T, n):
        if n == 1:
            return [T - 3] if 0 <= T - 3 < (1 << eb) else None
        for ex in range(1 << eb):
            r = T - ex - 3
            if r < 0 or r % (1 << eb): continue
            prev = (r >> eb) + 2
            if prev < 3: continue
            sub = f(prev, n - 1)
            if sub is not None: return sub + [ex]
        return None
    for n in range(1, 10):
        r = f(total, n)
        if r is not None: return [(kind, e) for e in r]
    raise ValueError(total)
# live-key prefix codes (hskip 0, simple codes written by the assembler)
add("prefix_single_symbol",
    "prefix code with a single used symbol (alphabet 8, symbol 5): zero-bit code, 'simple' form with nsym 1",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=8 lengths[0]=[0 0 0 0 0 1] }", syms([5] * 36))
add("prefix_alphabet_one",
    "prefix code with alphabet size 1: no code bits at all are read for the histogram (dec_ans.cc: alphabet_sizes[c] == 1 branch)",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=1 lengths[0]=[1] }", syms([0] * 36))
add("prefix_simple_two",
    "simple prefix code with 2 symbols (3 and 7), symbols are sorted by the decoder",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=8 lengths[0]=[0 0 0 1 0 0 0 1] }", syms(cyc([3, 7, 7, 3, 3])))
add("prefix_simple_three",
    "simple prefix code with 3 symbols (lengths 1,2,2); the two 2-bit symbols are swapped into order by the decoder",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=16 lengths[0]=[0 0 2 0 0 0 0 0 0 1 0 0 0 0 0 2] }", syms(cyc([2, 9, 15, 9, 2, 9])))
add("prefix_simple_four_flat",
    "simple prefix code with 4 symbols of equal length 2 (tree_select = 0)",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=6 lengths[0]=[2 0 2 2 0 2] }", syms(cyc([0, 2, 3, 5, 5, 0])))
add("prefix_simple_four_skewed",
    "simple prefix code with 4 symbols of lengths 1,2,3,3 (tree_select = 1); symbols 2 and 3 of the 3-bit pair get sorted",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=4 lengths[0]=[3 1 3 2] }", syms(cyc([0, 1, 1, 3, 1, 2])))
add("prefix_complex_hskip0_small",
    "complex prefix code (hskip 0) for 5 symbols with lengths 1,2,3,4,4; all literal code lengths",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=5 lengths[0]=[4 1 2 3 4] }", syms(cyc([0, 1, 1, 2, 3, 1, 4])))
add("prefix_complex_deep_15",
    "complex prefix code with lengths 1,2,...,14,15,15: codewords up to 15 bits long, forcing second-level Huffman tables",
    "$d %code { ctxs=1 hybrid=(5,0,0) prefix alphabet[0]=16 lengths[0]=[1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 15] }",
    syms(cyc([0, 15, 14, 13, 12, 11, 10, 9, 8, 7, 1, 2, 3, 4, 5, 6])))
add("prefix_complex_flat_64",
    "complex prefix code over 64 symbols all of length 6",
    "$d %code { ctxs=1 hybrid=(6,0,0) prefix alphabet[0]=64 lengths[0]=[" + "6 " * 63 + "6] }", syms(cyc(list(range(0, 64, 5)))))
add("prefix_alphabet_explicit_larger_than_lengths",
    "prefix code whose alphabet (300) is larger than the used lengths: trailing zeros are implied by the early-complete code",
    "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=300 lengths[0]=[1 2 3 3] }", syms(cyc([0, 1, 2, 3, 1])))

# ---- prefix codes with hand-written headers
def runfill(lengths_tokens, alphabet):
    L, space = prefix_tokens_sim(lengths_tokens, alphabet)
    assert L is not None and space == 0, (L, space)
    return L

def pcase(name, purpose, alphabet, tokens, vals, hskip=0, cl=None, hybrid=(4, 1, 0)):
    L = runfill(tokens, alphabet)
    hdr = prefix_code_hdr(tokens, alphabet, hskip, cl)
    pfx(name, purpose, alphabet, hdr, L, vals, hybrid)

pcase("prefix_hskip2",
      "complex prefix code with hskip 2: the code length code lengths for symbols 1 and 2 are not stored (lengths 3 and 4 only)",
      12, [3, 3, 3, 3] + [4] * 8, cyc([0, 3, 4, 11, 5, 7]), hskip=2, cl={3: 1, 4: 1})
pcase("prefix_hskip3_single_cl",
      "complex prefix code with hskip = 3 whose code-length code has a single used symbol (length 4): the 16 code lengths take zero bits",
      16, [4] * 16, cyc([0, 15, 8, 3, 9]), hskip=3, cl={4: 1}, hybrid=(4, 0, 0))
pcase("prefix_hskip0_single_cl",
      "complex prefix code (hskip 0) whose code-length code has only one used symbol (length 2): four codes of length 2, no bits per length",
      4, [2, 2, 2, 2], cyc([0, 1, 2, 3, 3]), cl={2: 1})
pcase("prefix_repeat16_basic",
      "repeat code 16 after a literal 3: 1 + 6 + 1 = 8 symbols of length 3",
      8, [3, ("r16", 3), 3], cyc([0, 1, 2, 3, 4, 5, 6, 7]))
pcase("prefix_repeat16_chain",
      "two consecutive repeat-16 codes accumulate (3, then (3-2)*4+3 = 7 repeats): 8 symbols of length 3",
      8, [3, ("r16", 0), ("r16", 0)], cyc([7, 0, 3, 5]))
pcase("prefix_repeat16_initial_len8",
      "repeat code 16 at the very start repeats the initial previous length 8: 256 symbols of length 8 from chained repeats",
      256, rep_chain(256, "r16"), cyc([0, 255, 100, 7]), hybrid=(8, 0, 0))
pcase("prefix_repeat17_gap",
      "repeat code 17 (run of zero lengths) inside the code: symbols 2..9 unused",
      12, [2, 2, ("r17", 5), 2, 2], cyc([0, 1, 10, 11]), hybrid=(4, 0, 0))
pcase("prefix_repeat17_chain",
      "chained repeat-17 codes (10, then (10-2)*8+3+ex): a gap of 67 zero lengths between two symbols of length 1",
      69, [1] + rep_chain(67, "r17") + [1], cyc([0, 68, 68, 0]), hybrid=(7, 0, 0))
pcase("prefix_repeat_mixed_reset",
      "repeat 16, literal, repeat 17, repeat 16 with a changed previous length: every change of the repeated length resets the accumulated repeat",
      15, [4, ("r16", 2), 3, ("r17", 1), ("r16", 0), 3], cyc([0, 5, 6, 11, 14, 13]), hybrid=(4, 0, 0))
pcase("prefix_alphabet_32768",
      "prefix code over the maximal alphabet of 32768 symbols (1<<PREFIX_MAX_BITS): lengths 1 at symbols 0 and 32767, all others unused via chained repeat-17 codes",
      32768, [1] + rep_chain(32766, "r17") + [1], cyc([0, 32767, 32767, 0]), hybrid=(15, 0, 0))
pcase("prefix_alphabet_4096_flat",
      "prefix code over 4096 symbols of length 12 written with chained repeat-16 codes: large second-level Huffman tables",
      4096, [12] + rep_chain(4095, "r16"), cyc([0, 4095, 2048, 77, 1000, 3000]), hybrid=(12, 0, 0))

# ---- invalid prefix codes
def pbad(name, purpose, alphabet, hdr, hybrid=(4, 1, 0)):
    pfx_bad(name, purpose, alphabet, hdr, hybrid=hybrid)

pbad("bad_prefix_oversubscribed",
     "complex prefix code that over-subscribes the Kraft sum (length 1 repeated 4 times): dec_huffman.cc space != 0 -> Invalid huffman tree",
     8, prefix_code_hdr([1, ("r16", 0)], 8, 0, {1: 1, 16: 1}))
pbad("bad_prefix_undersubscribed",
     "complex prefix code with three length-2 codes only: incomplete (space != 0) -> Invalid huffman tree",
     3, prefix_code_hdr([2, 2, 2], 3, 0, {2: 1, 0: 1}))
pbad("bad_prefix_all_zero_lengths",
     "complex prefix code whose code lengths are all zero (space stays 32768) -> Invalid huffman tree",
     4, prefix_code_hdr([0, 0, 0, 0], 4, 0, {0: 1, 3: 1}))
pbad("bad_prefix_cl_incomplete",
     "code-length code lengths {3:2, 4:2}: two used symbols but Kraft sum 1/2 (num_codes != 1 && space != 0) -> Invalid huffman tree",
     4, prefix_code_hdr([3, 4, 4, 4], 4, 0, {3: 2, 4: 2}))
pbad("bad_prefix_cl_oversubscribed",
     "code-length code lengths {1:1, 2:2, 3:1} over-subscribe the 5-bit code (space < 0) -> Invalid huffman tree",
     4, prefix_code_hdr([1, 2, 3, 3], 4, 0, {1: 1, 2: 2, 3: 1}))
pbad("bad_prefix_repeat_past_alphabet",
     "repeat code 16 whose run (10 symbols) goes past the alphabet of 4 (dec_huffman.cc symbol + repeat_delta > num_symbols) (dec_ans.cc: Invalid huffman tree)",
     4, prefix_code_hdr([2, ("r16", 3)], 4, 0, {2: 1, 16: 1}))
pbad("bad_prefix_repeat17_past_alphabet",
     "repeat code 17 whose run of zeros goes past the alphabet (dec_ans.cc: Invalid huffman tree)",
     5, prefix_code_hdr([1, ("r17", 7)], 5, 0, {1: 1, 17: 1}))
pbad("bad_prefix_simple_symbol_out_of_range",
     "simple prefix code naming symbol 6 in an alphabet of 5 (dec_huffman.cc ReadSimpleCode: symbol >= alphabet_size) (dec_ans.cc: Invalid huffman tree)",
     5, prefix_simple_hdr([1, 6], 5))
pbad("bad_prefix_simple_duplicate_symbols",
     "simple prefix code with symbols 3 and 3 (ReadSimpleCode: duplicate symbol) (dec_ans.cc: Invalid huffman tree)",
     8, prefix_simple_hdr([3, 3], 8))
pbad("bad_prefix_simple_duplicate_in_four",
     "simple prefix code with four symbols where the first and last are equal (dec_ans.cc: Invalid huffman tree)",
     8, prefix_simple_hdr([1, 2, 3, 1], 8, 0))

def _too_big_alphabet():
    h = Hdr(); h.bit(0, "lz77_enabled").bit(1, "use_prefix_code")
    hybrid_cfg(h, 15, 4, 1, 0)
    varlen_u16(h, 32768, "alphabet_size-1 = 32768 -> 32769 > 1<<15")
    h.ext(prefix_simple_hdr([0, 1], 2))
    return h
add("bad_prefix_alphabet_too_large",
    "prefix alphabet size 32769 exceeds 1 << PREFIX_MAX_BITS (dec_ans.cc: Alphabet size is too long)",
    frozen_code("$d", "ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=2 lengths[0]=[1 1]", _too_big_alphabet()), syms([0, 1] * 18))

def _trunc():
    return prefix_code_hdr([0, 3], 32768, 0, {0: 1, 3: 1})
def _trunc_full():
    h = Hdr(); h.bit(0, "lz77_enabled").bit(1, "use_prefix_code")
    hybrid_cfg(h, 15, 4, 1, 0)
    varlen_u16(h, 32767, "alphabet_size-1 = 32767")
    h.ext(prefix_code_hdr([0, 3], 32768, 0, {0: 1, 3: 1}))
    return h
add("bad_prefix_header_runs_out",
    "complex prefix code over 32768 symbols whose code lengths (1 bit each) are not fully present: the reader runs out of bytes inside the code (decode.cc: frame out of bounds)",
    frozen_code("$d", "ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=2 lengths[0]=[1 1]", _trunc_full()), syms([0] * 36))

# simple prefix codes whose stored symbols are not in ascending order (the decoder sorts them)
def simple_unsorted(name, purpose, stored, alphabet, lens, tree_select=None):
    L = [0] * alphabet
    for s, l in zip(stored, lens): L[s] = l
    pfx(name, purpose, alphabet, prefix_simple_hdr(stored, alphabet, tree_select), L, cyc(stored[::-1]), hybrid=(4, 0, 0))
simple_unsorted("prefix_simple_two_unsorted", "simple prefix code with 2 symbols stored in descending order (11 then 4): decoder swaps them", [11, 4], 16, [1, 1])
simple_unsorted("prefix_simple_three_unsorted", "simple prefix code with 3 symbols stored as 9,5,2: the two 2-bit symbols are swapped by the decoder", [9, 5, 2], 16, [1, 2, 2])
simple_unsorted("prefix_simple_four_unsorted", "simple prefix code with 4 equal-length symbols stored as 12,3,9,1: decoder sorts all four", [12, 3, 9, 1], 16, [2, 2, 2, 2], 0)
simple_unsorted("prefix_simple_four_select_unsorted", "simple prefix code with 4 symbols and tree_select 1 (lengths 1,2,3,3), stored as 6,0,9,3: the two 3-bit symbols are swapped", [6, 0, 9, 3], 16, [1, 2, 3, 3], 1)
# ---- LZ77
def lzs(parts, w=4, h=3, ctx=0):
    """symbols with literals and copies; checks the total value count"""
    total = 0; out = []
    for p in parts:
        if isinstance(p, tuple) and p[1] is None:
            p = ("lz", 3 * w * h - total, p[2])
        if isinstance(p, tuple):
            out.append(f"{ctx}:lz({p[1]}, {p[2]})"); total += p[1]
        else:
            out.append(f"{ctx}:{p}"); total += 1
    assert total == 3 * w * h, total
    return "%symbols $d { " + " ".join(out) + " }"

def LZ(n, d): return ("lz", n, d)

def lzcase(name, purpose, parts, lz="224,3,0,0,0", w=4, h=3, extra="", hybrid="(4,1,0)", prefix=False, dist_extra=""):
    code = f"$d %code {{ ctxs=1 hybrid={hybrid} lz77=({lz}) {extra}{' prefix' if prefix else ''} }}"
    add(name, purpose, code, lzs(parts, w, h), w=w, h=h)

lzcase("lz77_basic_run",
       "LZ77 with min_symbol 224, min_length 3, length config (0,0,0): three literals then one copy of 33 values at distance code 1 (previous value, special distance {1,0})",
       [4, 8, 12, LZ(33, 1)])
lzcase("lz77_special_distances",
       "LZ77 special distance codes 0 ({0,1}: one row up = 4), 2 ({1,1}), 3 ({-1,1}), 4 ({0,2}) in a 4-wide image",
       [2, 4, 6, 8, 10, 12, 14, 16, LZ(4, 0), LZ(3, 2), LZ(3, 3), LZ(5, 4), 20, LZ(3, 5), 22, LZ(4, 6), LZ(None, 7)])
lzcase("lz77_special_distance_last",
       "LZ77 special distance code 119 ({8,7}: 8 + 7*4 = 36 > values decoded) is clamped to the number of decoded values",
       [2, 4, 6, 8, 10, 12, 14, 16, LZ(10, 119), 20, LZ(None, 119)])
lzcase("lz77_plain_distance",
       "LZ77 plain distances: distance code 120 means distance 1, 121 distance 2, 124 distance 5",
       [2, 4, 6, 8, 10, 12, LZ(3, 124), LZ(4, 121), LZ(4, 120), LZ(5, 123), 2, LZ(None, 122)])
lzcase("lz77_distance_before_start",
       "LZ77 copy whose distance (code 1000 -> 881) exceeds the values decoded so far: libjxl clamps it to the number decoded instead of failing",
       [2, 4, 6, LZ(5, 1000), LZ(10, 1000), 8, LZ(None, 1000)])
lzcase("lz77_copy_at_start",
       "LZ77 copy as the very first symbol: distance clamps to 0 and the window is zero-filled (dec_ans.h distance == 0 branch)",
       [LZ(6, 130), 2, LZ(4, 120), 4, LZ(None, 121)])
lzcase("lz77_overlapping_copy",
       "LZ77 copies that overlap their own source (distance 2 with length 12, distance 3 with length 15)",
       [2, 4, LZ(12, 121), 6, 8, 10, LZ(15, 122), 12, LZ(None, 120)])

base = [2, 4, 6, 8, 10, 12]
for ms in (8, 512, 4096, 1000, 30000):
    sel = 'Val' if ms in (224, 512, 4096) else 'BitsOffset(15, 8)'
    lzcase(f"lz77_min_symbol_{ms}",
           f"LZ77 with min_symbol {ms} (U32 selector {sel}); {'ANS' if ms < 256 else 'prefix code, since the length tokens exceed the ANS alphabet'}",
           base + [LZ(10, 121), LZ(None, 122)], lz=f"{ms},3,0,0,0", hybrid="(4,1,0)" if ms > 80 else "(2,0,0)",
           prefix=ms >= 256)
for ml in (4, 5, 8, 9, 100, 264):
    big = ml > 20; bw = 12 if ml == 100 else 24
    lzcase(f"lz77_min_length_{ml}",
           f"LZ77 min_length {ml} (U32 selector {'Val' if ml < 5 else 'BitsOffset(2,5)' if ml < 9 else 'BitsOffset(8,9)'})",
           base + [LZ(ml, 121), LZ(None, 122)], lz=f"224,{ml},0,0,0", w=bw if big else 4, h=bw if big else 3)
for i, (se, m, l) in enumerate([(0, 0, 0), (1, 0, 0), (2, 1, 1), (3, 3, 0), (4, 0, 4), (5, 2, 3), (7, 0, 0), (8, 0, 0)]):
    lzcase(f"lz77_length_hybrid_{se}_{m}_{l}",
           f"LZ77 length hybrid uint config (split_exponent {se}, msb {m}, lsb {l}) with copy lengths exercising extra bits",
           base + [LZ(3 + 7 * (se + 1), 121), LZ(None, 122)], lz=f"64,3,{se},{m},{l}", w=12, h=4, hybrid="(2,0,0)", extra="log_alpha=8")
# ---- LZ77 in other settings
W2 = dict(w=4, h=3)
lzcase("lz77_prefix_code",
       "LZ77 with a prefix code (not ANS): literals, distance-1 copy and a special-distance copy",
       [2, 4, 6, 8, LZ(10, 1), 10, LZ(8, 4), LZ(None, 121)], prefix=True)
lzcase("lz77_prefix_huff_rle_only",
       "LZ77 + prefix code with the distance context a single zero-bit symbol 1 and split_exponent 0 distance config: libjxl's 'Gradient RLE (fjxl)' fast track (IsHuffRleOnly)",
       [2, LZ(7, 1), 4, LZ(11, 1), 6, LZ(None, 1)],
       extra="map=[0 1] hybrid[1]=(0,0,0)", prefix=True)

lzcase("lz77_prefix_huff_rle_only_long",
       "same fjxl-style RLE fast track with larger runs: a 12x12 image made of three long runs of distance code 1",
       [2, LZ(100, 1), 4, LZ(200, 1), 6, LZ(None, 1)],
       extra="map=[0 1] hybrid[1]=(0,0,0)", prefix=True, w=12, h=12, lz="224,3,2,1,0")
def lz_raw(name, purpose, parts_text, lz="224,3,0,0,0", w=4, h=3, hybrid="(4,1,0)", extra="", prefix=False):
    code = f"$d %code {{ ctxs=1 hybrid={hybrid} lz77=({lz}) {extra}{' prefix' if prefix else ''} }}"
    add(name, purpose, code, "%symbols $d { " + parts_text + " }", w=w, h=h)

lz_raw("lz77_copy_past_end",
       "LZ77 copy longer than the remaining values (6 literals + copy of 40 for 36 samples): the leftover copy is ignored, libjxl only checks the ANS state",
       "0:2 0:4 0:6 0:8 0:10 0:12 0:lz(40, 121)")
lz_raw("bad_lz77_missing_values",
       "stream with fewer symbols than the image has samples (LZ77 enabled, only 20 values coded): decoding runs past the end of the ANS data (encoding.cc: Truncated input)",
       "0:2 0:4 0:6 0:8 0:lz(16, 1)")
lz_raw("bad_lz77_extra_value",
       "stream that codes one more value than the image has samples: the ANS state is not 0x130000 after the last sample (encoding.cc: ANS decode final state failed)",
       "0:2 0:4 0:6 0:8 0:lz(32, 1) 0:4")
lz_raw("bad_lz77_length_overflow",
       "LZ77 copy length 2^32+2 (token for 2^32-1 plus min_length 3 wraps to 2 < min_length): libjxl ends the copy and marks the reader unhealthy; the trailing literals then cannot be read, so the stream is rejected (encoding.cc: Truncated input)",
       "0:2 0:4 0:6 0:lz(4294967298, 121) 0:2", prefix=True)
lz_raw("bad_lz77_huff_rle_length_overflow",
       "fjxl-style RLE fast track (prefix code, single distance symbol 1) with a run token for 2^32-1+3: addend + min_length - 1 wraps, ReadHybridUintClusteredHuffRleOnly marks the reader unhealthy (encoding.cc: Truncated input)",
       "0:2 0:lz(4294967298, 1) 0:4", extra="map=[0 1] hybrid[1]=(0,0,0)", prefix=True)

lz_raw("lz77_prefix_rle_not_applicable",
       "prefix + LZ77 with a single-symbol distance code but split_exponent 2 for the distance config: IsHuffRleOnly is false, the generic LZ77 reader is used",
       "0:2 0:lz(7, 121) 0:4 0:lz(11, 121) 0:6 0:lz(13, 121)", extra="map=[0 1] hybrid[1]=(2,0,0)", prefix=True)
add("lz77_only_copies_zero_predictor",
    "single-leaf Zero predictor with LZ77 where the length histogram is a single symbol (a copy token): IsSingleValueAndAdvance must refuse because the symbol is >= min_symbol; the stream is twelve copies of length 3 from distance 1 (the first copy clamps to distance 0)",
    "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) log_alpha=8 }", "%symbols $d { " + " ".join(["0:lz(3, 120)"] * 12) + " }",
    tree=leaf_node(0))
# ---- context maps (multi-leaf trees: ctx = min(x, n-1))
def ctxcase(name, purpose, n, code_extra, vals=None, w=8, h=2, preds=None, tree_code=None, hybrid="(4,1,0)", code=None):
    vals = vals or [0, 2, 4, 6, 1, 3, 8, 10, 12]
    tree = tree_chain(n, preds=preds)
    dcode = code or f"$d %code {{ ctxs={n} hybrid={hybrid} {code_extra} }}"
    add(name, purpose, dcode, ctx_syms(vals, w, h, n), w=w, h=h, tree=tree, tree_code=tree_code)

ctxcase("ctxmap_identity_default", "context map left to the default (each context its own cluster): 4 leaves, simple map with 2 bits per entry", 4, "", w=4, h=3)
ctxcase("ctxmap_simple_1bit", "simple context map with 1 bit per entry: 4 contexts sharing 2 histograms (map [0 1 0 1])", 4, "map=[0 1 0 1]", w=4, h=3)
ctxcase("ctxmap_simple_2bit", "simple context map with 2 bits per entry: 6 contexts onto 4 clusters", 6, "map=[2 0 3 1 0 2]", w=6, h=2)
ctxcase("ctxmap_simple_3bit", "simple context map with 3 bits per entry and 8 clusters, the maximum for the simple form", 8, "map=[0 1 2 3 4 5 6 7]", w=8, h=2)
ctxcase("ctxmap_single_cluster", "context map sending all 5 contexts to one cluster (is_simple with 0 bits per entry, one histogram)", 5, "map=[0 0 0 0 0]", w=5, h=2)
ctxcase("ctxmap_entropy_no_mtf", "entropy-coded context map without move-to-front over 10 contexts and 5 clusters", 10, "map=[0 1 2 3 4 0 1 2 3 4] map.method=entropy", w=10, h=2)
ctxcase("ctxmap_entropy_mtf", "entropy-coded context map with move-to-front (use_mtf) over 12 contexts and 4 clusters", 12, "map=[1 1 1 0 0 2 2 3 3 3 0 1] map.method=entropy map.mtf=1", w=12, h=2)
ctxcase("ctxmap_entropy_mtf_runs", "entropy-coded context map with MTF and long runs of equal clusters (MTF yields mostly zeros)", 16, "map=[0 0 0 0 0 0 0 0 1 1 1 1 1 1 1 1] map.method=entropy map.mtf=1", w=16, h=2)
ctxcase("ctxmap_entropy_small_mtf", "entropy-coded context map with MTF for only 3 contexts", 3, "map=[2 0 1] map.method=entropy map.mtf=1", w=3, h=4)
ctxcase("ctxmap_default_entropy_9_clusters", "9 clusters: the default serialization switches from the simple to the entropy-coded context map", 9, "", w=9, h=2)
ctxcase("ctxmap_entropy_many_clusters", "entropy-coded context map with 40 contexts, 40 distinct clusters (identity), tokens needing more than 5 bits", 40, "map.method=entropy", w=40, h=1)
ctxcase("ctxmap_entropy_256_clusters", "context map with the maximum of 256 clusters (identity, entropy coded): 256 histograms, a 511-node MA tree", 256, "map.method=entropy", w=16, h=1)
ctxcase("ctxmap_entropy_256_clusters_mtf", "256 clusters with move-to-front coding of a reversed identity map", 256, "map=[" + " ".join(str(255 - i) for i in range(256)) + "] map.method=entropy map.mtf=1", w=16, h=1)
ctxcase("ctxmap_simple_with_prefix", "simple context map with prefix-coded histograms per cluster, 4 clusters for 6 contexts", 6, "map=[0 1 2 3 1 0] prefix", w=6, h=2)
ctxcase("ctxmap_different_hybrids", "per-cluster hybrid uint configurations (hybrid[0]=(4,0,0), hybrid[1]=(0,0,0), hybrid[2]=(5,2,1)) with a 3-entry context map",
        3, "map=[0 1 2] hybrid[0]=(4,0,0) hybrid[1]=(2,1,0) hybrid[2]=(5,2,1)", vals=[0, 2, 4, 20, 50, 7, 90, 300, 1000], w=3, h=4, hybrid="(4,1,0)")

# ---- invalid / unusual context maps and hybrid configs (hand-written headers)
def hist_single(sym):
    h = Hdr(); h.bit(1, "is_simple").bit(0, "one symbol"); varlen_u8(h, sym, f"symbol {sym}"); return h

def bad_ctx(name, purpose, n, ctxhdr, good_map=None, tail=True):
    nclusters = n
    hists = [hist_single(0) for _ in range(n)] if tail else []
    hdr = ans_header(ctxhdr, 5, [(4, 1, 0)] * n, hists)
    keys = f"ctxs={n} hybrid=(4,1,0) log_alpha=5 " + " ".join(f"hist[{k}]=[4096]" for k in range(n))
    add(name, purpose, frozen_code("$d", keys, hdr), ctx_syms([0], 4, 3, n), tree=tree_chain(n), w=4, h=3)

def _map_simple(entries, bits):
    h = Hdr(); h.bit(1, "is_simple").put(2, bits, "bits_per_entry")
    for e in entries: h.put(bits, e, f"map[..]={e}")
    return h

bad_ctx("bad_ctxmap_incomplete",
        "simple context map [0 2 0] uses cluster ids 0 and 2 but never 1: dec_context_map.cc VerifyContextMap 'Incomplete context map'",
        3, _map_simple([0, 2, 0], 2))
bad_ctx("bad_ctxmap_incomplete_big",
        "simple context map with cluster ids 0 and 7 only: 8 histograms announced, 2 present (Incomplete context map)",
        4, _map_simple([0, 7, 7, 0], 3))

def _nested_single(sym_token, hybrid, state, nents, la=8, mtf=0, extra_bits=0, c=""):
    h = Hdr(); h.bit(0, "is_simple=0 (entropy coded context map)").bit(mtf, "use_mtf")
    h.bit(0, "nested lz77_enabled=0").bit(0, "nested use_prefix_code=0").put(2, la - 5, "nested log_alpha_size-5")
    hybrid_cfg(h, la, *hybrid, c="nested hybrid")
    h.ext(hist_single(sym_token))
    h.put(32, state, "nested ans_state")
    for i in range(nents):
        if extra_bits: h.put(extra_bits, 0, "extra bits of the value")
    return h

bad_ctx("bad_ctxmap_cluster_id_256",
        "entropy-coded context map whose first value is 256: dec_context_map.cc 'Invalid cluster ID' (maxsym >= kMaxClusters)",
        3, _nested_single(129, (7, 0, 0), 0x130000, 3, extra_bits=8))
bad_ctx("bad_ctxmap_nested_final_state",
        "entropy-coded context map whose nested ANS stream starts with state 0x130001: the final-state check fails ('Invalid context map')",
        3, _nested_single(0, (4, 0, 0), 0x130001, 3))

def _nested_lz():
    h = Hdr(); h.bit(0, "is_simple=0").bit(0, "use_mtf=0")
    h.bit(1, "nested lz77_enabled=1")
    h.put(2, 0, "min_symbol = 224").put(2, 0, "min_length = 3")
    hybrid_cfg(h, 8, 0, 0, 0, c="lz77 length hybrid")
    return h
bad_ctx("bad_ctxmap_nested_lz77_small_map",
        "entropy-coded context map for only 2 contexts whose nested code enables LZ77: dec_ans.cc 'Using LZ77 when explicitly disallowed' (map size <= 2)",
        2, _nested_lz(), tail=False)

def _bad_hybrid(msb, lsb, split=4, la=5):
    h = Hdr(); h.bit(0, "lz77_enabled").bit(0, "use_prefix_code").put(2, la - 5, "log_alpha_size-5")
    h.put(la.bit_length(), split, "split_exponent")
    h.put(split.bit_length(), msb, "msb_in_token")
    h.put((split - msb).bit_length() if msb <= split else 3, lsb, "lsb_in_token")
    h.ext(hist_single(0)); return h
def bad_hybrid(name, purpose, h):
    add(name, purpose, frozen_code("$d", "ctxs=1 hybrid=(4,1,0) log_alpha=5 hist[0]=[4096]", h), syms([0] * 36))
bad_hybrid("bad_hybrid_msb_above_split",
           "HybridUintConfig with msb_in_token 5 > split_exponent 4 (dec_ans.cc DecodeUintConfig: Invalid HybridUintConfig)", _bad_hybrid(5, 0))
bad_hybrid("bad_hybrid_msb_plus_lsb_above_split",
           "HybridUintConfig with msb_in_token 2 + lsb_in_token 3 > split_exponent 4 (Invalid HybridUintConfig)", _bad_hybrid(2, 3))

def _split_above_alpha():
    h = Hdr(); h.bit(0, "lz77_enabled").bit(0, "use_prefix_code").put(2, 0, "log_alpha_size-5 = 0 (32 symbols)")
    h.put(3, 7, "split_exponent = 7 > log_alpha 5 (libjxl does not reject this)")
    h.put(3, 0, "msb_in_token").put(3, 0, "lsb_in_token")
    hh = Hdr(); counts = ans_hist_emit(hh, [2000, 1000, 600, 300, 150, 46], 13)
    h.ext(hh)
    return h, counts
_h, _c = _split_above_alpha()
add("hybrid_split_exponent_above_log_alpha",
    "ANS code (log_alpha 5) with hybrid split_exponent 7 > log_alpha: libjxl accepts it (every token < 32 is below split_token 128, so no extra bits)",
    frozen_code("$d", f"ctxs=1 hybrid=(5,0,0) log_alpha=5 hist[0]=[{' '.join(map(str, _c))}]", _h), syms(cyc([0, 1, 2, 3, 4, 5])))

def ctx_custom(per_ctx, n, w, h):
    """symbols whose values depend on the context: per_ctx[ctx] is a list cycled through"""
    out = []; cnt = [0] * n
    for c in range(3):
        for y in range(h):
            for x in range(w):
                k = chain_ctx(x, n)
                vals = per_ctx[k]
                out.append(f"{k}:{vals[cnt[k] % len(vals)]}"); cnt[k] += 1
    return "%symbols $d { " + " ".join(out) + " }"

add("ctxmap_prefix_mixed_codes",
    "three clusters with prefix codes of different shapes: a zero-bit single-symbol code, a 2-symbol simple code and a complex code",
    "$d %code { ctxs=3 hybrid=(4,1,0) prefix }", ctx_custom([[5], [0, 1, 1, 0], [0, 1, 2, 3, 4, 5, 6, 7, 8, 1, 1, 2]], 3, 6, 4),
    tree=tree_chain(3), w=6, h=4)
add("ctxmap_ans_mixed_histograms",
    "three clusters whose ANS histograms use all three encodings: simple (single symbol), flat, and general with shift 5",
    "$d %code { ctxs=3 hybrid=(4,1,0) hist[0]=[4096] hist[1]=[820 819 819 819 819] hist[1].method=flat "
    "hist[2]=[" + ' '.join(map(str, quantize([2000, 1000, 500, 300, 150, 100, 46], 5))) + "] hist[2].method=general hist[2].shift=5 }",
    ctx_custom([[0], [0, 1, 2, 3, 4], [0, 1, 2, 3, 4, 5, 6, 0, 0, 1]], 3, 6, 4), tree=tree_chain(3), w=6, h=4)
# ---- modular fast paths that depend on the entropy code shape
import subprocess, shutil
JXLT = os.path.join(HERE, "..", "..", "target", "release", "jxlt")

def expand(text):
    """fully frozen rendering of a case via `jxlt fmt --expand` (needs the built tool)"""
    r = subprocess.run([JXLT, "fmt", "--expand", "-"], input=text, capture_output=True, text=True)
    if r.returncode: raise RuntimeError(r.stderr)
    return r.stdout

def variant(name, purpose, base, edit):
    txt = expand(CASES[base])
    new = edit(txt)
    assert new != txt, name
    CASES[name] = f"# purpose: {purpose}\n" + new

# single leaf, Zero predictor: IsSingleValueAndAdvance / fast track / multiplier+offset paths
def zcase(name, purpose, dcode, vals, leaf=None, **k):
    add(name, purpose, dcode, syms(vals), tree=leaf_node(*(leaf or (0,))), **k)

zcase("fast_zero_single_ans",
      "Zero predictor, one leaf, single-symbol ANS histogram: the 'fastest track' fills each channel with one value without reading symbols",
      "$d %code { ctxs=1 hybrid=(4,1,0) }", [10] * 36)
zcase("fast_zero_single_ans_offset_mul",
      "Zero predictor, one leaf with offset 7 and multiplier (3+1)<<2 = 16, single-symbol histogram: constant channels value*16+7",
      "$d %code { ctxs=1 hybrid=(4,1,0) }", [4] * 36, leaf=(0, 7, 2, 3))
zcase("fast_zero_single_prefix",
      "Zero predictor, one leaf, single-symbol prefix code: IsSingleValueAndAdvance takes the prefix-code branch",
      "$d %code { ctxs=1 hybrid=(4,1,0) prefix alphabet[0]=8 lengths[0]=[0 0 0 1] }", [3] * 36)
zcase("fast_zero_single_with_extra_bits",
      "Zero predictor, one leaf, single-symbol histogram whose token carries extra bits (value 100 under hybrid (4,0,0)): not a single value, falls back to the regular fast track",
      "$d %code { ctxs=1 hybrid=(4,0,0) }", [100] * 36)
zcase("fast_zero_single_lz77",
      "Zero predictor, one leaf, single-symbol ANS histogram with LZ77 enabled but unused: single-value fast path fills the LZ77 window",
      "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) }", [10] * 36)
zcase("fast_zero_single_lz77_with_copy",
      "Zero predictor, one leaf, LZ77 enabled and a copy used: IsSingleValueAndAdvance must return false because the length symbol is not a literal",
      "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) }", [20] * 36)
CASES["fast_zero_single_lz77_with_copy"] = CASES["fast_zero_single_lz77_with_copy"].replace(
    syms([20] * 36), "%symbols $d { 0:10 0:10 0:lz(34, 1) }")
zcase("fast_zero_multi_plain",
      "Zero predictor, one leaf, ordinary histogram, multiplier 1 offset 0: the 'fast track' loop with UnpackSigned only",
      "$d %code { ctxs=1 hybrid=(4,1,0) }", cyc([0, 2, 4, 6, 8, 10, 12]))
zcase("fast_zero_multi_offset_mul",
      "Zero predictor, one leaf with offset -5 and multiplier 3<<0: the fast track with make_pixel()",
      "$d %code { ctxs=1 hybrid=(4,1,0) }", cyc([6, 8, 10, 12, 14, 16, 20]), leaf=(0, -5, 0, 2))
zcase("fast_zero_multi_lz77",
      "Zero predictor, one leaf, LZ77 enabled and used (template instantiation with uses_lz77 in the fast track)",
      "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) }", [0] * 36)
CASES["fast_zero_multi_lz77"] = CASES["fast_zero_multi_lz77"].replace(syms([0] * 36), "%symbols $d { 0:6 0:8 0:10 0:lz(12, 121) 0:4 0:lz(None, 1) }".replace("None", "20"))
zcase("fast_gradient_lz77",
      "Gradient predictor ('very fast track') with LZ77 enabled and a copy",
      "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) }", [0] * 36, leaf=(5,))
CASES["fast_gradient_lz77"] = CASES["fast_gradient_lz77"].replace(syms([0] * 36), "%symbols $d { 0:2 0:4 0:6 0:lz(10, 4) 0:8 0:lz(22, 1) }")

# ---- ANS-coded MA tree, LZ77 inside the tree stream, big window
TREE2 = "1:4 0:0 " + leaf_node(5) + " " + leaf_node(5)
add("tree_ans_coded",
    "MA tree coded with ANS (not prefix) over 6 contexts: DecodeTree's reader runs the ANS final-state check",
    "$d %code { ctxs=2 hybrid=(4,1,0) }", ctx_syms([0, 2, 4, 6, 8], 4, 3, 2),
    tree=TREE2, tree_code="ctxs=6 hybrid=(4,0,0) map=[0 1 2 3 4 5]", w=4, h=3)
add("tree_lz77_no_special_distances",
    "LZ77 in the MA tree stream (distance multiplier 0, so no special distance codes): the second leaf is a copy of the first leaf's five values (distance token 4 -> distance 5)",
    "$d %code { ctxs=2 hybrid=(4,1,0) }", ctx_syms([0, 2, 4, 6, 8], 4, 3, 2),
    tree="1:4 0:0 " + leaf_node(5) + " 1:lz(5, 4)", tree_code="ctxs=6 hybrid=(4,0,0) map=[0*7] lz77=(224,3,0,0,0)", w=4, h=3)
add("tree_lz77_prefix",
    "LZ77 in a prefix-coded MA tree stream, copy at distance token 4",
    "$d %code { ctxs=2 hybrid=(4,1,0) }", ctx_syms([0, 2, 4, 6, 8], 4, 3, 2),
    tree="1:4 0:0 " + leaf_node(5) + " 1:lz(5, 4)", tree_code="ctxs=6 hybrid=(4,0,0) map=[0*7] lz77=(224,3,0,0,0) prefix", w=4, h=3)
variant("bad_tree_ans_final_state",
        "ANS-coded MA tree stream with a corrupted initial state: DecodeTree fails 'ANS decode final state failed' (dec_ma.cc), seen through dec_ans.h CheckANSFinalState",
        "tree_ans_coded", lambda t: t.replace("ans_state: u32 0x", "ans_state: u32 0x1", 1))

def _xor_state(t, x=0x10):
    return re.sub(r"(\n\s+ans_state: u32 )0x([0-9a-f]+)", lambda m: m.group(1) + "0x" + format(int(m.group(2), 16) ^ x, "x"), t, count=1)
def _xor_refill(t, which=1, x=0x1):
    cnt = [0]
    def f(m):
        cnt[0] += 1
        return m.group(1) + "0x" + format(int(m.group(2), 16) ^ x, "x") if cnt[0] == which else m.group(0)
    return re.sub(r"(> u16 )0x([0-9a-f]+)", f, t)
variant("bad_ans_final_state_initial",
        "valid ANS-coded residuals but the initial 32-bit state has one bit flipped: decoding yields other symbols and the final state is not 0x130000 (encoding.cc: ANS decode final state failed)",
        "ans_hist_flat_100", _xor_state)
variant("bad_ans_final_state_refill",
        "valid ANS-coded residuals with one flipped bit in the second 16-bit refill word: the final state is wrong (encoding.cc: ANS decode final state failed)",
        "ans_hist_flat_100", lambda t: _xor_refill(t, 2, 0x100))
variant("bad_ans_state_zero",
        "ANS stream whose initial state is 0 (below the 2^16 normalization bound): the refill reads run past the end of the section (encoding.cc: Truncated input)",
        "ans_hist_flat_100", lambda t: re.sub(r"(\n\s+ans_state: u32 )0x[0-9a-f]+", r"\g<1>0x0", t, count=1))
variant("bad_ans_final_state_prefix_ok_control",
        "control: a prefix-coded stream has no ANS state, so the same single-bit corruption in the prefix data only changes symbols (decoded fine or fails on its own terms)",
        "prefix_complex_flat_64", lambda t: t) if False else None

# ---- LZ77 window larger than kWindowSize
add("lz77_window_clamp_1m",
    "LZ77 distance beyond the 2^20-value window: after 1.1 million values a copy with distance 1,099,881 is clamped to kWindowSize (1024x1024x3 image decoded by one reader)",
    "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) log_alpha=8 }",
    "%symbols $d { 0:2 0:4 0:lz(1100000, 1) 0:lz(2000000, 1100000) 0:lz(None, 121) }".replace("lz(None, 121)", "lz(%d, 121)" % (3 * 1024 * 1024 - 1100002 - 2000000)),
    w=1024, h=1024, gss=3)

zcase("fast_zero_lz77_offset_mul",
      "Zero predictor, one leaf with offset 3 and multiplier 2, LZ77 enabled and used: make_pixel branch of the LZ77 fast track",
      "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) }", [0] * 36, leaf=(0, 3, 1, 0))
CASES["fast_zero_lz77_offset_mul"] = CASES["fast_zero_lz77_offset_mul"].replace(syms([0] * 36), "%symbols $d { 0:6 0:8 0:10 0:lz(12, 121) 0:4 0:lz(20, 1) }")
zcase("fast_gradient_offset_single_leaf",
      "Gradient predictor with offset 5 in a single-leaf tree: the 'gradient very fast track' is not applicable, the generic path decodes",
      "$d %code { ctxs=1 hybrid=(4,1,0) }", cyc([0, 2, 4, 6, 8]), leaf=(5, 5, 0, 0))
zcase("fast_gradient_multiplier_single_leaf_lz77",
      "Gradient predictor with multiplier 4 in a single-leaf tree with LZ77 enabled: global_tree_is_all_gradient_noop is false (multiplier != 1)",
      "$d %code { ctxs=1 hybrid=(4,1,0) lz77=(224,3,0,0,0) }", cyc([0, 2, 4, 6, 8]), leaf=(5, 0, 2, 0))
# families are kept to representative members (the rest added no new decoder paths)
for _n in ["ans_hist_general_shift4", "ans_hist_general_shift5", "ans_hist_general_shift8", "ans_hist_general_shift9",
           "ans_hist_general_shift10", "ans_hist_general_shift11", "ans_hist_general_shift12",
           "ans_hist_flat_2", "ans_hist_flat_32", "ans_hist_flat_100",
           "lz77_min_symbol_4096", "lz77_min_symbol_1000", "lz77_min_length_5", "lz77_min_length_9",
           "lz77_length_hybrid_1_0_0", "lz77_length_hybrid_3_3_0", "lz77_length_hybrid_4_0_4", "lz77_length_hybrid_7_0_0",
           "hybrid_ans_1_0_0_la5", "hybrid_ans_2_0_2_la5", "hybrid_ans_3_3_0_la5", "hybrid_ans_5_0_5_la6", "hybrid_ans_6_3_3_la7",
           "hybrid_ans_7_7_0_la8", "hybrid_ans_5_0_0_la5", "hybrid_ans_2_2_0_la5", "hybrid_ans_0_0_0_la8",
           "hybrid_prefix_10_5_0", "hybrid_prefix_14_7_7", "hybrid_prefix_3_1_2"]:
    CASES.pop(_n, None)

write_all()
