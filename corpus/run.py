#!/usr/bin/env python3
"""Runs the JXLT corpus against a libjxl decode harness.

  run.py check     [--no-hash] [CASE...]   compare verdicts with `# expect:`
  run.py bless     [CASE...]               rewrite `# expect:` from the harness
  run.py coverage  [--extra FILE...] [--uncovered PATH_SUBSTR] [CASE...]

A case is a `.jxlt` file under corpus/cases; its first lines may hold
  # expect: ok WxH frames=N hash=H      or      # expect: error STAGE
  # purpose: free text
Environment:
  JXLT          the jxlt binary (default: target/release/jxlt)
  JXL_HARNESS   the harness binary (built from corpus/harness/jxl_decode.c)
  JXL_SRC       libjxl source root (for coverage reports)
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
EXPECT = re.compile(r"^# expect: (.*)$", re.M)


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
    p = subprocess.run([HARNESS, jxl], capture_output=True, text=True, env=env, timeout=120)
    lines = p.stdout.splitlines()
    return lines[0] if lines else f"crash rc={p.returncode}"


def strip_hash(v):
    return re.sub(r" hash=\S+", "", v)


def one(case, profile=None):
    jxl, err = assemble(case)
    if err:
        return case, None, f"asm-failed: {err}"
    return case, jxl, decode(jxl, profile)


def need_harness():
    if not HARNESS:
        sys.exit("set JXL_HARNESS to the decode harness (see corpus/README.md)")


def cmd_check(a):
    need_harness()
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


def cmd_bless(a):
    need_harness()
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
    ignore = r"(third_party|harness|/enc_|_test|/cms/)"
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
            short = fn.split("/lib/jxl/")[-1] if "/lib/jxl/" in fn else fn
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
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--no-hash", action="store_true")
    c.add_argument("cases", nargs="*")
    b = sub.add_parser("bless")
    b.add_argument("cases", nargs="*")
    v = sub.add_parser("coverage")
    v.add_argument("--extra", nargs="*", help="extra .jxl files to include")
    v.add_argument("--extra-only", action="store_true")
    v.add_argument("--table", type=int, default=0, help="show the N files with most missed lines")
    v.add_argument("--uncovered", help="write annotated source of files matching this substring")
    v.add_argument("cases", nargs="*")
    a = ap.parse_args()
    return {"check": cmd_check, "bless": cmd_bless, "coverage": cmd_coverage}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
