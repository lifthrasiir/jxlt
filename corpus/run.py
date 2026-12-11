#!/usr/bin/env python3
"""Runs the JXLT corpus against a libjxl decode harness.

  run.py check     [--no-hash] [CASE...]   compare verdicts with `# expect:`
  run.py bless     [CASE...]               rewrite `# expect:` from the harness
  run.py coverage  [--extra FILE...] [--uncovered PATH_SUBSTR] [CASE...]
  run.py agree     [--all] [CASE...]       dumper markers vs `# expect:`
  run.py --oxide check|coverage ...         the same against jxl-oxide
  run.py --jxlrs check|coverage ...         the same against jxl-rs

A case is a `.jxlt` file under corpus/cases; its first lines may hold
  # expect: ok WxH frames=N hash=H      or      # expect: error STAGE
followed by ` passN=VERDICT` for each extra harness pass that disagrees with
it (1: non-coalesced, 2: progressive, 3: boxes and JPEG reconstruction,
4/5: other output formats and color profiles).
  # purpose: free text
Environment:
  JXLT          the jxlt binary (default: target/release/jxlt)
  JXL_HARNESS   the harness binary (built from corpus/harness/jxl_decode.c)
  JXL_SRC       libjxl source root (for coverage reports)
  JXL_OXIDE_HARNESS  the jxl-oxide harness (corpus/harness/build-oxide.sh)
  JXL_RS_HARNESS     the jxl-rs harness (corpus/harness/build-jxlrs.sh)
  CORPUS_OUT    scratch directory (default: target/corpus)
"""

import argparse
import concurrent.futures as cf
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "corpus" / "cases"
JXLT = Path(os.environ.get("JXLT", ROOT / "target" / "release" / "jxlt"))
HARNESS = os.environ.get("JXL_HARNESS")
OUT = Path(os.environ.get("CORPUS_OUT", ROOT / "target" / "corpus"))
LLVM = Path(os.environ.get("LLVM_BIN", "/opt/homebrew/opt/llvm/bin"))
# Other decoders, measured against the recorded libjxl verdicts.
ALTS = {
    "oxide": dict(
        label="jxl-oxide", env="JXL_OXIDE_HARNESS", out="corpus-oxide",
        known="known-oxide-disagreements.txt",
        ignore=r"(/\.cargo/|^/rustc/|/proj/src/|jxl-oxide-(cli|tests|fuzz|wasm)/|/tests?/|/benches/)",
    ),
    "jxlrs": dict(
        label="jxl-rs", env="JXL_RS_HARNESS", out="corpus-jxlrs",
        known="known-jxlrs-disagreements.txt",
        ignore=r"(/\.cargo/|^/rustc/|/proj/src/|/(jxl_cli|jxl_cms|jxl-gainmap|jxl-image-rs-integration|fuzz)/|/src/tests/|/tests?/|/benches/)",
    ),
}
ALT = None  # one of ALTS, when running another decoder
EXPECT = re.compile(r"^# expect:[ \t]*(.*)$", re.M)


def cases(args):
    if args:
        return [Path(a).resolve() for a in args]
    return sorted(CASES.rglob("*.jxlt"))


def name_of(case):
    try:
        return str(case.relative_to(CASES))
    except ValueError:
        return str(case)


def assemble(case):
    out = OUT / "bin" / (name_of(case).replace("/", "__") + ".jxl")
    out.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([JXLT, "asm", case, "-o", out], capture_output=True, text=True)
    if p.returncode != 0:
        return None, p.stderr.strip()
    return out, None


def decode(jxl, profile=None):
    env = dict(os.environ)
    env["LLVM_PROFILE_FILE"] = profile or "/dev/null"
    try:
        # jxl-oxide and jxl-rs decode every case in a few seconds, except
        # when they hang (see known-*-disagreements.txt).
        p = subprocess.run([HARNESS, jxl], capture_output=True, text=True, env=env,
                           timeout=30 if ALT else 120)
    except subprocess.TimeoutExpired:
        return "timeout"
    lines = p.stdout.splitlines()
    if not lines:
        return f"crash rc={p.returncode}"
    verdict = lines[0]
    # Extra passes (non-coalesced, progressive, boxes/JPEG reconstruction)
    # are recorded only when they disagree with the main pass.
    main_ok = verdict.startswith("ok ")
    for l in lines[1:]:
        m = re.match(r"# pass (\d+): (\S+)", l)
        if m and m.group(2) != "skipped" and (m.group(2) == "ok") != main_ok:
            verdict += f" pass{m.group(1)}={m.group(2)}"
    return verdict


def strip_hash(v):
    return re.sub(r" hash=\S+", "", v)


def one(case, profile=None):
    jxl, err = assemble(case)
    if err:
        return case, None, f"asm-failed: {err}"
    return case, jxl, decode(jxl, profile)


def need_harness():
    if not HARNESS:
        sys.exit(f"set {ALT['env'] if ALT else 'JXL_HARNESS'} to the decode harness (see corpus/README.md)")


def alt_class(v):
    """What another decoder's and libjxl's verdicts are compared on: accept/reject
    (main pass and passes 1-3), size and frame count. Error stages, hashes
    and passes 4 and up (output options) differ between decoders by design."""
    v = re.sub(r" pass([4-9]|\d\d+)=\S+", "", strip_hash(v))
    if rejected(v):
        return "rejected"
    return v


def cmd_check(a):
    need_harness()
    if ALT:
        return cmd_check_alt(a)
    bad = 0
    todo = cases(a.cases)
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
        for case, _, got in ex.map(one, todo):
            m = EXPECT.search(case.read_text())
            want = m.group(1).strip() if m else None
            ok = want is not None and (strip_hash(got) == strip_hash(want) if a.no_hash else got == want)
            if not ok:
                bad += 1
                print(f"FAIL {name_of(case)}\n  want: {want}\n  got:  {got}")
    print(f"{len(todo) - bad}/{len(todo)} cases as expected")
    return 1 if bad else 0


def cmd_check_alt(a):
    """Lists cases where another decoder disagrees with the recorded libjxl verdict."""
    rows = []
    todo = cases(a.cases)
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
        for case, _, got in ex.map(one, todo):
            m = EXPECT.search(case.read_text())
            want = m.group(1).strip() if m else ""
            if alt_class(got) != alt_class(want) or re.search(r"panic|timeout|crash", got):
                rows.append((name_of(case), want, got))
    known, flaky = set(), set()
    kf = ROOT / "corpus" / ALT["known"]
    if kf.exists():
        for l in kf.read_text().splitlines():
            name, _, why = l.partition("#")
            if name.split():
                known.add(name.split()[0])
                if "nondeterministic" in why:
                    flaky.add(name.split()[0])
    new = 0
    for name, want, got in sorted(rows):
        tag = "" if name in known else "  NEW"
        new += bool(tag)
        print(f"{name}{tag}\n  libjxl: {want}\n  {ALT['label'] + ':':8}{got}")
    fixed = (known & {name_of(c) for c in todo}) - {r[0] for r in rows} - flaky
    for name in sorted(fixed):
        print(f"{name}  agrees now (listed in {kf.name})")
    print(f"{len(rows)}/{len(todo)} cases disagree, {new} not in {kf.name}")
    return 1 if new or fixed else 0


def cmd_bless(a):
    need_harness()
    if ALT:
        sys.exit(f"verdicts are libjxl's; bless without --{next(k for k, v in ALTS.items() if v is ALT)}")
    todo = cases(a.cases)
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
        for case, _, got in ex.map(one, todo):
            text = case.read_text()
            line = f"# expect: {got}"
            if EXPECT.search(text):
                text = EXPECT.sub(lambda _: line, text, count=1)
            else:
                text = line + "\n" + text
            case.write_text(text)
            print(f"{name_of(case)}: {got}")
    return 0


def rejected(want):
    """libjxl rejects the stream: the main pass fails, or one of passes 1-3
    (non-coalesced, progressive, boxes/JPEG reconstruction) does. Passes 4
    and 5 only change output options; their failures are API limits (e.g.
    blending XYB frames into a non-original color space), not invalidity."""
    return not want.startswith("ok ") or re.search(r" pass[123]=", want) is not None


MARKER = re.compile(r"<!([\w-]+)([^>]*)>")


def dump_markers(case):
    jxl, err = assemble(case)
    if err:
        return case, [("asm-failed", err)]
    p = subprocess.run([JXLT, "dump", "--pos=none", jxl], capture_output=True, text=True, errors="replace")
    if p.returncode != 0:
        return case, None
    return case, MARKER.findall(p.stdout)


def cmd_agree(a):
    """Lists cases where `jxlt dump` and the recorded libjxl verdict disagree:
    `missed` = libjxl rejects (in some pass) but the dumper marks nothing,
    `strict` = libjxl accepts everything but the dumper marks something."""
    rows = []
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
        for case, marks in ex.map(dump_markers, cases(a.cases)):
            m = EXPECT.search(case.read_text())
            want = m.group(1).strip() if m else ""
            rejects = rejected(want)
            if marks is None:
                rows.append(("crash", name_of(case), "jxlt dump failed"))
            elif rejects and not marks:
                rows.append(("missed", name_of(case), want))
            elif not rejects and marks:
                rows.append(("strict", name_of(case), " ".join(f"<!{k}{v[:60]}>" for k, v in marks[:2])))
            elif a.all:
                rows.append(("agree", name_of(case), want))
    known = set()
    kf = ROOT / "corpus" / "known-disagreements.txt"
    for l in kf.read_text().splitlines():
        l = l.split("#")[0].split()
        if len(l) >= 2:
            known.add((l[0], l[1]))
    new = 0
    for kind, name, what in sorted(rows):
        tag = "" if kind == "agree" or (kind, name) in known else "  NEW"
        new += bool(tag)
        print(f"{kind:7} {name:55} {what}{tag}")
    n = sum(r[0] != "agree" for r in rows)
    print(f"{n} disagreements, {new} not in known-disagreements.txt")
    return 1 if new else 0


def cmd_coverage(a):
    need_harness()
    src = Path(os.environ.get("JXL_SRC", ""))
    prof = OUT / "prof"
    shutil.rmtree(prof, ignore_errors=True)
    prof.mkdir(parents=True)
    todo = cases(a.cases) if not a.extra_only else []
    jobs = []
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
        for i, c in enumerate(todo):
            jobs.append(ex.submit(one, c, str(prof / f"c{i}.profraw")))
        for i, f in enumerate(a.extra or []):
            jobs.append(ex.submit(lambda f=f, i=i: (Path(f), f, decode(f, str(prof / f"x{i}.profraw")))))
        failures = [j.result() for j in jobs if j.result()[1] is None]
    for c, _, err in failures:
        print(f"ASM FAIL {name_of(c)}: {err}")
    raws = sorted(prof.glob("*.profraw"))
    if not raws:
        sys.exit("no profiles")
    merged = OUT / "merged.profdata"
    subprocess.run([LLVM / "llvm-profdata", "merge", "-sparse", "-o", merged, *raws], check=True)
    if ALT:
        ignore = ALT["ignore"]
    else:
        ignore = r"(third_party|harness|/enc_|_test|/cms/|simple_render_pipeline)"
    base = [LLVM / "llvm-cov", "export", HARNESS, f"-instr-profile={merged}", f"-ignore-filename-regex={ignore}"]
    data = json.loads(subprocess.run(base + ["-summary-only"], capture_output=True, text=True, check=True).stdout)
    t = data["data"][0]["totals"]
    print(f"files: {len(data['data'][0]['files'])}  "
          f"lines {t['lines']['covered']}/{t['lines']['count']} ({t['lines']['percent']:.1f}%)  "
          f"regions {t['regions']['covered']}/{t['regions']['count']} ({t['regions']['percent']:.1f}%)  "
          f"branches {t['branches']['covered']}/{t['branches']['count']} ({t['branches']['percent']:.1f}%)")
    rows = []
    for f in data["data"][0]["files"]:
        s = f["summary"]["lines"]
        rows.append((s["count"] - s["covered"], s["covered"], s["count"], f["filename"]))
    rows.sort(reverse=True)
    if a.table:
        for miss, cov, cnt, fn in rows[: a.table]:
            short = fn.split("/lib/jxl/")[-1] if "/lib/jxl/" in fn else re.sub(r"^.*/(crates|jxl-rs)/", "", fn)
            print(f"  {miss:6d} missed  {cov:6d}/{cnt:<6d} {short}")
    if a.uncovered:
        # Uncovered line ranges of matching files, for gap hunting.
        rep = subprocess.run(
            [LLVM / "llvm-cov", "show", HARNESS, f"-instr-profile={merged}", "-show-line-counts",
             f"-ignore-filename-regex={ignore}"] + [f for *_, f in rows if a.uncovered in f],
            capture_output=True, text=True).stdout
        out = OUT / "uncovered.txt"
        out.write_text(rep)
        print(f"annotated source written to {out}")
    (OUT / "summary.json").write_text(json.dumps(t))
    return 0


def main():
    global HARNESS, ALT, OUT
    ap = argparse.ArgumentParser()
    for k, v in ALTS.items():
        ap.add_argument(f"--{k}", action="store_true", help=f"run {v['label']}'s harness (${v['env']})")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--no-hash", action="store_true")
    c.add_argument("cases", nargs="*")
    b = sub.add_parser("bless")
    b.add_argument("cases", nargs="*")
    g = sub.add_parser("agree")
    g.add_argument("--all", action="store_true", help="also list agreeing cases")
    g.add_argument("cases", nargs="*")
    v = sub.add_parser("coverage")
    v.add_argument("--extra", nargs="*", help="extra .jxl files to include")
    v.add_argument("--extra-only", action="store_true")
    v.add_argument("--table", type=int, default=0, help="show the N files with most missed lines")
    v.add_argument("--uncovered", help="write annotated source of files matching this substring")
    v.add_argument("cases", nargs="*")
    a = ap.parse_args()
    chosen = [k for k in ALTS if getattr(a, k)]
    if len(chosen) > 1:
        sys.exit("choose one of " + ", ".join(f"--{k}" for k in ALTS))
    if chosen:
        ALT = ALTS[chosen[0]]
        HARNESS = os.environ.get(ALT["env"])
        if "CORPUS_OUT" not in os.environ:
            OUT = ROOT / "target" / ALT["out"]
    return {"check": cmd_check, "bless": cmd_bless, "coverage": cmd_coverage, "agree": cmd_agree}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
