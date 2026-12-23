#!/usr/bin/env python3
"""Check Paper Room guides (src/content/papers/<arxiv id>.yaml) before they are published.

Offline checks (always): required parts present, the right counts, every [[glossary term]] defined in
src/content/glossary.yaml, paper links written as (paper:ANCHOR), LaTeX braces balanced, no emoji.

With --online it also opens the paper's arXiv HTML version (the version the guide names) and checks that
the title matches, every anchor the guide points at exists in the paper, and every number listed under
`numbers:` really appears in the paper's text. A guide that fails is not published.

    python3 scripts/check_paper_guide.py src/content/papers/1706.03762.yaml --online
    python3 scripts/check_paper_guide.py --all
"""

from __future__ import annotations

import argparse
import html
import re
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PAPERS = ROOT / "src/content/papers"
GLOSSARY = ROOT / "src/content/glossary.yaml"

TERM = re.compile(r"\[\[([a-z0-9-]+)(?:\|[^\]]+)?\]\]")
PAPER_LINK = re.compile(r"\]\(paper:([A-Za-z0-9.]+)\)")
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
UA = "TheVoyagerPaperRoom/1.0 (guide checker)"


def words(s: str) -> int:
    return len(re.findall(r"\S+", s or ""))


def all_text(node) -> list[str]:
    """Every string in the guide, for the term, link and emoji checks."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [t for v in node.values() for t in all_text(v)]
    if isinstance(node, list):
        return [t for v in node for t in all_text(v)]
    return []


def anchors_used(g: dict) -> set[str]:
    found = {s.get("anchor") for s in g.get("sections", [])}
    found |= {f.get("anchor") for f in g.get("figures", [])}
    found |= {m.get("anchor") for m in g.get("math", [])}
    found |= {c.get("anchor") for c in (g.get("pass3") or {}).get("claims", [])}
    for t in all_text(g):
        found |= set(PAPER_LINK.findall(t))
    return {a for a in found if a}


def check_offline(path: Path, g: dict, glossary: dict) -> list[str]:
    errs: list[str] = []
    need = ["arxiv", "arxiv_version", "title", "authors", "year", "topics", "checked", "read_minutes", "difficulty",
            "tldr", "glance", "key_ideas", "pass1", "sections", "pass3", "quiz", "numbers"]
    for k in need:
        if g.get(k) in (None, "", []):
            errs.append(f"missing `{k}`")
    if errs:
        return errs
    if path.stem != str(g["arxiv"]):
        errs.append(f"file name {path.name} must be {g['arxiv']}.yaml")
    if words(g["tldr"]) > 40:
        errs.append(f"tldr is {words(g['tldr'])} words; keep it to 40")
    for k in ("problem", "idea", "result", "why_it_matters"):
        if not (g["glance"] or {}).get(k):
            errs.append(f"glance.{k} missing")
        elif words(g["glance"][k]) > 60:
            errs.append(f"glance.{k} is {words(g['glance'][k])} words; keep it to 60")
    if not 2 <= len(g.get("prerequisites", [])) <= 6:
        errs.append("prerequisites: give 2 to 6")
    ki = g["key_ideas"]
    if not 3 <= len(ki) <= 6:
        errs.append("key_ideas: give 3 to 6")
    for i, k in enumerate(ki, 1):
        for depth in ("simple", "practitioner", "expert"):
            if not k.get(depth):
                errs.append(f"key_ideas[{i}].{depth} missing")
        if words(k.get("simple", "")) > 90:
            errs.append(f"key_ideas[{i}].simple is {words(k['simple'])} words; keep the simple version to 90")
    p1 = g["pass1"]
    if not 3 <= len(p1.get("steps", [])) <= 7:
        errs.append("pass1.steps: give 3 to 7 steps")
    if len(g["sections"]) < 3:
        errs.append("sections: cover at least 3 sections of the paper")
    for s in g["sections"]:
        if s.get("importance") not in ("core", "useful", "skim", "skip"):
            errs.append(f"section {s.get('anchor')}: importance must be core, useful, skim or skip")
    if not any(s.get("importance") == "core" for s in g["sections"]):
        errs.append("sections: mark the section(s) that hold the main idea as core")
    if len(g["quiz"]) != 5:
        errs.append(f"quiz: exactly 5 questions (found {len(g['quiz'])})")
    if len(g["numbers"]) < 3:
        errs.append("numbers: list at least 3 numbers the guide quotes, with where they are in the paper")
    p3 = g["pass3"] or {}
    if len(p3.get("claims", [])) < 2:
        errs.append("pass3.claims: give at least 2 claims with their evidence")
    if not p3.get("limitations"):
        errs.append("pass3.limitations: give at least 1")
    for m in g.get("math", []):
        latex = m.get("latex", "")
        if latex.count("{") != latex.count("}"):
            errs.append(f"math '{m.get('name')}': unbalanced braces in latex")
        if not m.get("reading"):
            errs.append(f"math '{m.get('name')}': plain-English reading missing")
    text = all_text(g)
    for t in text:
        for term in TERM.findall(t):
            if term not in glossary:
                errs.append(f"[[{term}]] is not in src/content/glossary.yaml")
        if EMOJI.search(t):
            errs.append(f"emoji found in: {t[:60]!r}")
        if "](#" in t:
            errs.append(f"use (paper:ANCHOR) for links into the paper, not (#...): {t[:60]!r}")
    return sorted(set(errs))


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if attempt == 2:
                raise
            time.sleep(4)
    return ""


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s)


def check_online(g: dict) -> list[str]:
    errs: list[str] = []
    url = f"https://arxiv.org/html/{g['arxiv']}v{g['arxiv_version']}"
    try:
        page = fetch(url)
    except Exception as e:  # noqa: BLE001
        return [f"could not open {url}: {e}"]
    ids = set(re.findall(r'\bid="([^"]+)"', page))
    for a in sorted(anchors_used(g)):
        if a not in ids:
            errs.append(f"anchor {a} does not exist in {url}")
    m = re.search(r"<title>(.*?)</title>", page, re.S)
    if m and norm(html.unescape(m.group(1))).lower()[:40] != norm(g["title"]).lower()[:40]:
        errs.append(f"title differs from the paper: {html.unescape(m.group(1)).strip()!r}")
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S)
    # MathML keeps the readable form in alttext; keep it so numbers inside formulas are found.
    body = re.sub(r'<math[^>]*alttext="([^"]*)"[^>]*>.*?</math>', r" \1 ", body, flags=re.S)
    plain = norm(html.unescape(re.sub(r"<[^>]+>", " ", body)))
    squashed = plain.replace(" ", "")
    for n in g.get("numbers", []):
        v = norm(str(n.get("value", ""))).strip()
        if v and v not in plain and v.replace(" ", "") not in squashed:
            errs.append(f"number {v!r} ({n.get('where')}) not found in the paper's text")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--all", action="store_true", help="check every guide in src/content/papers")
    ap.add_argument("--online", action="store_true", help="also check anchors and numbers against arXiv")
    ap.add_argument("--glossary-extra", type=Path, action="append", default=[],
                    help="extra glossary YAML to accept terms from (terms waiting to be merged)")
    args = ap.parse_args()
    files = sorted(PAPERS.glob("*.yaml")) if args.all else args.files
    if not files:
        ap.error("give guide files or --all")
    glossary = yaml.safe_load(GLOSSARY.read_text()) or {}
    for extra in args.glossary_extra:
        glossary.update(yaml.safe_load(extra.read_text()) or {})
    bad = 0
    for f in files:
        try:
            g = yaml.safe_load(f.read_text())
        except yaml.YAMLError as e:
            print(f"✗ {f.name}: YAML error: {e}")
            bad += 1
            continue
        errs = check_offline(f, g, glossary)
        if not errs and args.online:
            errs = check_online(g)
        if errs:
            bad += 1
            print(f"✗ {f.name}")
            for e in errs:
                print(f"   - {e}")
        else:
            print(f"✓ {f.name}")
    print("all guides OK" if not bad else f"{bad} guide(s) need fixing")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
