#!/usr/bin/env python3
"""Re-dump corpus cases whose text is a plain dump, after dumper changes;
list the rest for manual merging.

A case is regenerated when its field skeleton equals that of a fresh dump
(skeleton: field names and values, without annotations, positions,
encodings, %code/%symbols bodies, raw strings and jbrd box contents), it has
no comment lines besides the leading header, it is not in entropy/ (whose
frozen headers are hand-made on purpose), and the result stays under 200 KB.

usage: corpus/regen.py [--jxlt PATH] [--write] [CASE...]   (default: all cases)
"""
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import argparse
import glob
import os

ROOT = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("--jxlt", default=os.path.join(ROOT, "..", "target", "release", "jxlt"))
ap.add_argument("--write", action="store_true")
ap.add_argument("cases", nargs="*")
a = ap.parse_args()
jxlt, write = a.jxlt, a.write
cases = a.cases or sorted(glob.glob(os.path.join(ROOT, "cases", "*", "*.jxlt")))
tmp = tempfile.mkdtemp()

ENC = re.compile(r"^(\s*[A-Za-z_]\w*: )(?:u\d+|U32\[[^\]]*\]|U64|F16|Bool|be\d+|Varint|U8|Val0123)\s+")
ANNOT = re.compile(r'<(?:[^<>"]|"[^"]*")*>')
RAW = re.compile(r'[xb]"[^"]*"')


def run(*args):
    return subprocess.run(args, capture_output=True, text=True)


def collapsed(body):
    labels = []
    lines = body.split("\n")
    for i, l in enumerate(lines[:-1]):
        m = re.match(r"\s*(?:@\S+\s+)?\$(\w+)\s.*\{\s*$", l)
        if m and lines[i + 1].strip() == "<collapsed>":
            labels.append(m.group(1))
    return labels


def skeleton(text):
    out = []
    depth = 0
    skip = None  # (start depth, ends below it?)
    for line in text.split("\n"):
        line = RAW.sub("", ANNOT.sub("", ENC.sub(r"\1", line)))
        if skip is None:
            if re.search(r"%code\b", line) or line.strip().startswith("%symbols"):
                skip = (depth, False)
            elif 'type: "jbrd"' in line:
                skip = (depth, True)
            else:
                out.extend(t for t in line.split() if not t.startswith("@") and t not in ("{", "}"))
        depth += line.count("{") - line.count("}")
        if skip is not None and (depth < skip[0] if skip[1] else depth <= skip[0]):
            skip = None
    return out


def one(path):
    if "/entropy/" in path:
        return path, "manual (entropy)", None
    src = open(path).read()
    lines = src.split("\n")
    k = 0
    while k < len(lines) and lines[k].startswith("#"):
        k += 1
    header, body = "\n".join(lines[:k]) + "\n", "\n".join(lines[k:])
    if any(l.lstrip().startswith("#") for l in lines[k:]):
        return path, "manual (comments)", None
    jxl = f"{tmp}/{path.replace('/', '_')}.jxl"
    if run(jxlt, "asm", path, "-o", jxl).returncode:
        return path, "asm-fail", None
    col = collapsed(body)
    for pos in ["blocks", "none", "all"]:
        opts = [f"--pos={pos}"] + ([f"--collapse={','.join(col)}"] if col else [])
        new = run(jxlt, "dump", *opts, jxl).stdout
        if skeleton(new) == skeleton(body):
            if new == body:
                return path, "unchanged", None
            if len(new) > 200_000:
                return path, "manual (too large)", None
            return path, "regen", header + new
    return path, "manual (skeleton)", None


with ThreadPoolExecutor(max_workers=10) as ex:
    results = list(ex.map(one, cases))
by = {}
for path, kind, text in results:
    by.setdefault(kind, []).append(path)
    if kind == "regen" and write:
        open(path, "w").write(text)
for kind, paths in sorted(by.items()):
    print(f"{kind}: {len(paths)}")
    if kind != "regen":
        for p in paths:
            print("   ", p)
