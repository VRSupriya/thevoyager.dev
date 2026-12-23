#!/usr/bin/env python3
"""Find and rank research papers for each Paper Room topic (config/paper-topics.yml).

For every topic it gathers candidates from four free sources, merges duplicates, scores each paper and writes
src/data/papers/<slug>.json (the topic page reads it at build time) plus src/data/papers/index.json.

Sources (a source that fails is listed under "failed" and skipped; it never stops the run):
  - OpenAlex: relevance search and most-cited search (citations, venue, abstract, references)
  - arXiv: relevance and newest preprints (needs 3 s between calls)
  - Hugging Face papers: community upvotes and linked code
  - Semantic Scholar (optional): influential citations and one-line TLDRs; set S2_API_KEY for reliable access

Ranking: every paper gets five signals between 0 and 1, and each list mixes them with its own weights.
  relevance  how well it matches the topic (best rank across sources, +bonus if the title names the topic)
  impact     citations per year since publication (log scale), blended with influential citations
  recency    fades over about two years
  buzz       Hugging Face upvotes (log scale)
  learner    survey or tutorial, readable in the Paper Room (arXiv HTML), code available

    python3 scripts/fetch_papers.py              # all topics
    python3 scripts/fetch_papers.py --topic rag  # one topic
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TOPICS = ROOT / "config/paper-topics.yml"
OUT = ROOT / "src/data/papers"
GUIDES = ROOT / "src/content/papers"
UA = "TheVoyagerPaperRoom/1.0 (+https://thevoyager.dev/papers/)"

WEIGHTS = {
    "start_here": {"relevance": 0.30, "impact": 0.25, "recency": 0.05, "buzz": 0.05, "learner": 0.35},
    "influential": {"relevance": 0.30, "impact": 0.55, "recency": 0.05, "buzz": 0.10, "learner": 0.0},
    "trending": {"relevance": 0.35, "impact": 0.10, "recency": 0.30, "buzz": 0.25, "learner": 0.0},
}
LIST_SIZE = 12
TRENDING_MAX_AGE = 1.5  # years
SURVEY = re.compile(
    r"^(an?\s+)?((comprehensive|systematic|brief|gentle)\s+)?(survey|review|overview|tutorial|introduction)\b"
    r"|[:,\u2014-]\s*(an?\s+)?((comprehensive|systematic|brief|gentle)\s+)?(survey|review|overview|tutorial)\b"
    r"|\b(survey|review|overview)\s+(of|on)\b", re.I)
ARXIV_ID = re.compile(r"(\d{4}\.\d{4,5})(?:v\d+)?")
ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}

failed: list[str] = []
_last_arxiv = 0.0


def get(url: str, data: bytes | None = None, headers: dict | None = None, tries: int = 3) -> bytes:
    h = {"User-Agent": UA, **(headers or {})}
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(float(e.headers.get("Retry-After") or 0) if (e.headers.get("Retry-After") or "").isdigit() else 0)
                time.sleep(10 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            if attempt < tries - 1:
                time.sleep(5)
                continue
            raise
    raise RuntimeError("unreachable")


def get_json(url: str, **kw):
    return json.loads(get(url, **kw))


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def short_authors(names: list[str]) -> list[str]:
    names = [n for n in names if n]
    return names[:4] + (["et al."] if len(names) > 4 else [])


def years_since(date: str | None, year: int | None) -> float:
    today = dt.date.today()
    try:
        d = dt.date.fromisoformat((date or "")[:10])
    except ValueError:
        d = dt.date(year or today.year, 7, 1)
    return max(0.0, (today - d).days / 365.25)


def abstract_from_index(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = {}
    for word, idxs in inv.items():
        for i in idxs:
            pos[i] = word
    return " ".join(pos[i] for i in sorted(pos))


def clip(s: str, n: int = 900) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


# ── sources ────────────────────────────────────────────────────────────────

OA_FIELDS = ("id,doi,display_name,publication_year,publication_date,cited_by_count,type,primary_location,"
             "locations,authorships,abstract_inverted_index,referenced_works")


def oa_arxiv_id(w: dict) -> str | None:
    doi = (w.get("doi") or "").lower()
    m = re.search(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", doi)
    if m:
        return m.group(1)
    for loc in w.get("locations") or []:
        for k in ("landing_page_url", "pdf_url"):
            u = (loc or {}).get(k) or ""
            if "arxiv.org" in u:
                m = ARXIV_ID.search(u)
                if m:
                    return m.group(1)
    return None


def oa_paper(w: dict) -> dict:
    src = ((w.get("primary_location") or {}).get("source") or {}).get("display_name")
    oa_url = None
    for loc in w.get("locations") or []:
        if (loc or {}).get("is_oa") and (loc.get("landing_page_url") or loc.get("pdf_url")):
            oa_url = loc.get("landing_page_url") or loc.get("pdf_url")
            break
    return {
        "arxiv": oa_arxiv_id(w),
        "doi": (w.get("doi") or "").replace("https://doi.org/", "") or None,
        "title": w.get("display_name") or "",
        "authors": short_authors([(a.get("author") or {}).get("display_name") for a in w.get("authorships") or []]),
        "year": w.get("publication_year"),
        "date": w.get("publication_date"),
        "venue": src if src and "arxiv" not in src.lower() else None,
        "abstract": clip(abstract_from_index(w.get("abstract_inverted_index"))),
        "citations": w.get("cited_by_count") or 0,
        "oa_url": oa_url,
        "openalex": w.get("id"),
        "refs": w.get("referenced_works") or [],
        "is_review": w.get("type") == "review",
    }


def openalex(query: str, sort: str, n: int = 50) -> list[dict]:
    params = {
        "search": query,
        "filter": "publication_year:>2009",
        "per-page": str(n),
        "select": OA_FIELDS,
    }
    if sort:
        params["sort"] = sort
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    return [oa_paper(w) for w in get_json(url).get("results", [])]


def openalex_by_ids(ids: list[str]) -> list[dict]:
    if not ids:
        return []
    short = [i.rsplit("/", 1)[-1] for i in ids][:50]
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
        {"filter": "openalex:" + "|".join(short), "per-page": "50", "select": OA_FIELDS})
    return [oa_paper(w) for w in get_json(url).get("results", [])]


def openalex_by_arxiv(arxiv_ids: list[str]) -> dict[str, dict]:
    """Citation counts for arXiv papers, looked up by their arXiv DOI (10.48550/arXiv.<id>)."""
    out: dict[str, dict] = {}
    for i in range(0, len(arxiv_ids), 40):
        chunk = arxiv_ids[i:i + 40]
        url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
            {"filter": "doi:" + "|".join(f"10.48550/arxiv.{a}" for a in chunk), "per-page": "50", "select": OA_FIELDS})
        for w in get_json(url).get("results", []):
            p = oa_paper(w)
            if p["arxiv"]:
                out[p["arxiv"]] = p
    return out


def arxiv_call(params: dict) -> list[dict]:
    global _last_arxiv
    wait = 5 - (time.time() - _last_arxiv)
    if wait > 0:
        time.sleep(wait)
    url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)
    try:
        data = get(url, tries=4)
    finally:
        _last_arxiv = time.time()
    root = ET.fromstring(data)
    out = []
    for e in root.findall("a:entry", ATOM):
        m = ARXIV_ID.search(e.findtext("a:id", "", ATOM))
        if not m:
            continue
        published = e.findtext("a:published", "", ATOM)
        out.append({
            "arxiv": m.group(1),
            "version": int(re.search(r"v(\d+)$", e.findtext("a:id", "", ATOM)).group(1))
            if re.search(r"v(\d+)$", e.findtext("a:id", "", ATOM)) else None,
            "title": re.sub(r"\s+", " ", e.findtext("a:title", "", ATOM)).strip(),
            "authors": short_authors([a.findtext("a:name", "", ATOM) for a in e.findall("a:author", ATOM)]),
            "year": int(published[:4]) if published else None,
            "date": published[:10] or None,
            "abstract": clip(e.findtext("a:summary", "", ATOM)),
            "comment": (e.findtext("arxiv:comment", "", ATOM) or "").strip() or None,
        })
    return out


def arxiv_search(query: str, sort: str, n: int = 40) -> list[dict]:
    return arxiv_call({"search_query": query, "sortBy": sort, "sortOrder": "descending", "max_results": str(n)})


def arxiv_by_ids(ids: list[str]) -> list[dict]:
    return arxiv_call({"id_list": ",".join(ids), "max_results": str(len(ids))}) if ids else []


def hf_search(query: str) -> list[dict]:
    url = "https://huggingface.co/api/papers/search?" + urllib.parse.urlencode({"q": query})
    out = []
    for item in get_json(url)[:40]:
        p = item.get("paper") or item
        if not ARXIV_ID.fullmatch(p.get("id", "")):
            continue
        out.append({
            "arxiv": p["id"],
            "title": re.sub(r"\s+", " ", p.get("title", "")).strip(),
            "authors": short_authors([a.get("name") for a in p.get("authors", [])]),
            "date": (p.get("publishedAt") or "")[:10] or None,
            "year": int(p["publishedAt"][:4]) if p.get("publishedAt") else None,
            "abstract": clip(p.get("summary", "")),
            "upvotes": p.get("upvotes") or 0,
            "code": p.get("githubRepo"),
        })
    return out


def hf_paper(arxiv: str) -> dict:
    p = get_json(f"https://huggingface.co/api/papers/{arxiv}", tries=2)
    return {"upvotes": p.get("upvotes") or 0, "code": p.get("githubRepo")}


def semantic_scholar(arxiv_ids: list[str]) -> dict[str, dict]:
    if not arxiv_ids:
        return {}
    headers = {"Content-Type": "application/json"}
    if os.environ.get("S2_API_KEY"):
        headers["x-api-key"] = os.environ["S2_API_KEY"]
    url = ("https://api.semanticscholar.org/graph/v1/paper/batch?"
           "fields=externalIds,citationCount,influentialCitationCount,tldr")
    body = json.dumps({"ids": [f"ARXIV:{a}" for a in arxiv_ids[:500]]}).encode()
    rows = json.loads(get(url, data=body, headers=headers, tries=2))
    out = {}
    for r in rows:
        if not r:
            continue
        a = (r.get("externalIds") or {}).get("ArXiv")
        if a:
            out[a] = {"citations": r.get("citationCount") or 0,
                      "influential": r.get("influentialCitationCount") or 0,
                      "tldr": ((r.get("tldr") or {}).get("text"))}
    return out


def attempt(label: str, fn, *a, default=None):
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001 - a failing source never stops the run
        failed.append(f"{label}: {type(e).__name__}: {str(e)[:120]}")
        print(f"  ! {label} failed: {e}", file=sys.stderr)
        return [] if default is None else default


# ── merge and score ────────────────────────────────────────────────────────

class Pool:
    def __init__(self) -> None:
        self.papers: list[dict] = []
        self.by_key: dict[str, dict] = {}

    def keys(self, p: dict) -> list[str]:
        ks = []
        if p.get("arxiv"):
            ks.append("arxiv:" + p["arxiv"])
        if p.get("doi"):
            ks.append("doi:" + p["doi"].lower())
        if p.get("title"):
            ks.append("t:" + norm_title(p["title"]))
        return ks

    def add(self, p: dict, source: str, rank: int | None = None, total: int | None = None) -> dict:
        existing = next((self.by_key[k] for k in self.keys(p) if k in self.by_key), None)
        if existing is None:
            existing = {"sources": [], "ranks": {}, "citations": 0, "upvotes": 0}
            self.papers.append(existing)
        for k, v in p.items():
            if v in (None, "", [], 0):
                continue
            if k == "citations":
                existing["citations"] = max(existing.get("citations", 0), v)
            elif k == "upvotes":
                existing["upvotes"] = max(existing.get("upvotes", 0), v)
            elif k in ("date", "year") and existing.get(k):
                existing[k] = min(existing[k], v)  # the first version is the paper's real age
            elif k in ("abstract",) and len(existing.get(k) or "") >= len(v):
                continue
            elif k in ("venue", "doi", "openalex", "oa_url", "refs") and existing.get(k):
                continue
            else:
                existing[k] = v if not existing.get(k) or k in ("arxiv", "version") else existing[k]
        if source not in existing["sources"]:
            existing["sources"].append(source)
        if rank is not None and total:
            existing["ranks"][source] = max(existing["ranks"].get(source, 0), 1 - rank / total)
        for k in self.keys(existing):
            self.by_key[k] = existing
        return existing


def score(pool: list[dict], topic: dict, guides: set[str]) -> None:
    must = [m.lower() for m in topic.get("must", [])]
    pins = set(topic.get("pin", []))
    for p in pool:
        age = years_since(p.get("date"), p.get("year"))
        p["age_years"] = round(age, 2)
        title = (p.get("title") or "").lower()
        hits = sum(len(re.findall(rf"\b{re.escape(m)}\b", (p.get("abstract") or "").lower())) for m in must)
        in_title = any(re.search(rf"\b{re.escape(m)}\b", title) for m in must)
        # On topic: pinned, the title names the topic, or the abstract keeps coming back to it.
        # `also`: words of which at least one must appear too (e.g. keeps "evaluation" to language models).
        text = f"{title} {(p.get('abstract') or '').lower()}"
        also_ok = not topic.get("also") or any(re.search(rf"\b{re.escape(a.lower())}\b", text) for a in topic["also"])
        p["on_topic"] = p.get("arxiv") in pins or ((in_title or hits >= 2) and also_ok)
        p["_in_title"] = in_title
        rel = max(p["ranks"].values(), default=0.0)
        if in_title:
            rel = min(1.0, rel + 0.15)
        if p.get("arxiv") in pins:
            rel = max(rel, 0.8)
        p["cites_per_year"] = round((p.get("citations") or 0) / max(0.5, age), 1)
        p["is_survey"] = bool(SURVEY.search(p.get("title") or "")) or bool(p.get("is_review"))
        p["readable_here"] = bool(p.get("arxiv"))
        p["has_guide"] = p.get("arxiv") in guides
        p["_rel"] = rel
    pool[:] = [p for p in pool if p["on_topic"] and p.get("title")]
    max_cpy = max((p["cites_per_year"] for p in pool), default=1) or 1
    max_inf = max((p.get("influential") or 0 for p in pool), default=1) or 1
    max_up = max((p.get("upvotes") or 0 for p in pool), default=1) or 1
    for p in pool:
        impact = math.log1p(p["cites_per_year"]) / math.log1p(max_cpy)
        if p.get("influential"):
            impact = 0.7 * impact + 0.3 * math.log1p(p["influential"]) / math.log1p(max_inf)
        p["signals"] = {
            "relevance": round(p["_rel"], 3),
            "impact": round(impact, 3),
            "recency": round(math.exp(-p["age_years"] / 2), 3),
            "buzz": round(math.log1p(p.get("upvotes") or 0) / math.log1p(max_up), 3),
            "learner": round(0.45 * p["is_survey"] + 0.35 * p["readable_here"] + 0.2 * bool(p.get("code")), 3),
        }


def ranked(pool: list[dict], kind: str) -> list[dict]:
    w = WEIGHTS[kind]
    rows = [p for p in pool if kind != "trending" or p["age_years"] <= TRENDING_MAX_AGE]
    if kind == "trending":
        # New and noteworthy: prefer new papers someone has noticed (upvotes or early citations).
        noticed = [p for p in rows if (p.get("upvotes") or 0) >= 1 or (p.get("citations") or 0) >= 3]
        for p in rows:
            p["noticed"] = p in noticed
    for p in rows:
        p.setdefault("scores", {})[kind] = round(sum(w[k] * p["signals"][k] for k in w), 4)
    rows.sort(key=lambda p: (kind == "trending" and p.get("noticed", False), p["scores"][kind]), reverse=True)
    return rows[:LIST_SIZE]


def pid(p: dict) -> str:
    if p.get("arxiv"):
        return p["arxiv"]
    if p.get("doi"):
        return "doi:" + p["doi"]
    return "t:" + norm_title(p["title"])[:60]


PUBLIC = ("arxiv", "version", "doi", "title", "authors", "year", "date", "venue", "abstract", "tldr", "citations",
          "influential", "cites_per_year", "upvotes", "code", "is_survey", "readable_here", "has_guide", "oa_url",
          "signals", "scores", "sources", "comment", "noticed")


def public(p: dict) -> dict:
    out = {k: p[k] for k in PUBLIC if p.get(k) not in (None, "", [])}
    out["id"] = pid(p)
    return out


# ── one topic ──────────────────────────────────────────────────────────────

def arxiv_query(topic: dict) -> str:
    if topic.get("arxiv_query"):
        return topic["arxiv_query"]
    words = [w for w in re.findall(r"[a-z0-9-]+", topic["query"].lower()) if len(w) > 2][:4]
    return " AND ".join(f"abs:{w}" for w in words)


def run_topic(topic: dict, guides: set[str]) -> dict:
    slug = topic["slug"]
    print(f"• {slug}", file=sys.stderr)
    pool = Pool()
    rel = attempt(f"{slug}/openalex-relevance", openalex, topic["query"], "")
    for i, p in enumerate(rel):
        pool.add(p, "openalex", i, len(rel))
    cited = attempt(f"{slug}/openalex-cited", openalex, topic["query"], "cited_by_count:desc", 40)
    for i, p in enumerate(cited):
        pool.add(p, "openalex-cited", i * 2 + 10, len(cited) * 3)  # most-cited is a weaker relevance signal
    for sort in ("relevance", "submittedDate"):
        rows = attempt(f"{slug}/arxiv-{sort}", arxiv_search, arxiv_query(topic), sort)
        for i, p in enumerate(rows):
            pool.add(p, "arxiv" if sort == "relevance" else "arxiv-new", i, len(rows) * (1 if sort == "relevance" else 2))
    rows = attempt(f"{slug}/huggingface", hf_search, topic["query"])
    for i, p in enumerate(rows):
        pool.add(p, "huggingface", i, len(rows))
    pins = topic.get("pin", [])
    for p in attempt(f"{slug}/arxiv-pins", arxiv_by_ids, pins):
        pool.add(p, "pinned")

    # The classic: the paper most often cited by the top relevance results.
    counts: dict[str, int] = {}
    for p in rel[:30]:
        for r in p.get("refs", []):
            counts[r] = counts.get(r, 0) + 1
    top_refs = sorted(counts, key=counts.get, reverse=True)[:12]
    for p in attempt(f"{slug}/openalex-classics", openalex_by_ids, top_refs):
        p["_cited_by_top"] = counts.get(p.get("openalex"), 0)
        pool.add(p, "cited-by-topic")

    papers = pool.papers
    # Fill in what each source lacks: arXiv versions, citations, upvotes, influential citations.
    arx = [p["arxiv"] for p in papers if p.get("arxiv")]
    missing_version = [a for a in arx if not next((p for p in papers if p.get("arxiv") == a), {}).get("version")]
    for i in range(0, len(missing_version), 50):
        for p in attempt(f"{slug}/arxiv-versions", arxiv_by_ids, missing_version[i:i + 50]):
            pool.add(p, "arxiv-meta")
    no_cites = [p["arxiv"] for p in papers if p.get("arxiv") and not p.get("citations")]
    for a, p in attempt(f"{slug}/openalex-arxiv", openalex_by_arxiv, no_cites, default={}).items():
        pool.add({**p, "refs": None}, "openalex")
    s2 = attempt(f"{slug}/semantic-scholar", semantic_scholar, arx, default={})
    for p in papers:
        extra = s2.get(p.get("arxiv") or "")
        if extra:
            p["citations"] = max(p.get("citations") or 0, extra["citations"])
            p["influential"] = extra["influential"]
            if extra.get("tldr"):
                p["tldr"] = extra["tldr"]
    # Upvotes and code for the arXiv papers Hugging Face search did not return (top 40 by relevance).
    need_hf = sorted((p for p in papers if p.get("arxiv") and "huggingface" not in p["sources"]),
                     key=lambda p: max(p["ranks"].values(), default=0), reverse=True)[:40]
    for p in need_hf:
        extra = attempt(f"{slug}/hf-{p['arxiv']}", hf_paper, p["arxiv"], default={})
        if extra:
            p["upvotes"] = max(p.get("upvotes") or 0, extra["upvotes"])
            p["code"] = p.get("code") or extra.get("code")
        time.sleep(0.6)
    failed[:] = [f for f in failed if "/hf-" not in f]  # a paper missing on Hugging Face is normal

    score(papers, topic, guides)
    lists = {k: ranked(papers, k) for k in WEIGHTS}

    on_topic_refs = [p for p in papers if p.get("_cited_by_top")]
    classic = max(on_topic_refs, key=lambda p: (p["_in_title"], p["_cited_by_top"]), default=None)
    if classic is None:
        classic = lists["influential"][0] if lists["influential"] else None
    path = []
    if classic:
        path.append(("The classic: where it started", classic))
    survey = next((p for p in lists["start_here"] if p["is_survey"] and p is not classic), None)
    if survey:
        path.append(("The map: a survey of the field", survey))
    for p in lists["influential"]:
        if len(path) >= 4:
            break
        if p is not classic and p is not survey and not p["is_survey"]:
            path.append(("A key step forward", p))
    newest = next((p for p in lists["trending"] if all(p is not q for _, q in path)), None)
    if newest:
        path.append(("Where it's going now", newest))

    return {
        "slug": slug,
        "title": topic["title"],
        "blurb": topic.get("blurb", ""),
        "query": topic["query"],
        "generated": dt.date.today().isoformat(),
        "candidates": len(papers),
        "classic": pid(classic) if classic else None,
        "reading_path": [{"why": why, "id": pid(p)} for why, p in path],
        "lists": {k: [pid(p) for p in v] for k, v in lists.items()},
        "papers": {pid(p): public(p) for p in
                   {id(p): p for v in [*lists.values(), [p for _, p in path]] for p in v}.values()},
        "weights": WEIGHTS,
        "failed": list(failed),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", help="only this topic slug")
    args = ap.parse_args()
    topics = (yaml.safe_load(TOPICS.read_text()) or {}).get("topics", [])
    if args.topic:
        topics = [t for t in topics if t["slug"] == args.topic]
        if not topics:
            ap.error(f"no topic {args.topic!r} in {TOPICS}")
    guides = {p.stem for p in GUIDES.glob("*.yaml")}
    OUT.mkdir(parents=True, exist_ok=True)
    index_path = OUT / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"topics": {}}
    for t in topics:
        failed.clear()
        data = run_topic(t, guides)
        if not any(data["lists"].values()):
            print(f"  ! {t['slug']}: no papers found; keeping the previous file", file=sys.stderr)
            continue
        (OUT / f"{t['slug']}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
        index["topics"][t["slug"]] = {"generated": data["generated"], "candidates": data["candidates"],
                                      "failed": data["failed"]}
        print(f"  ✓ {t['slug']}: {data['candidates']} candidates, failed sources: {len(data['failed'])}",
              file=sys.stderr)
    index["updated"] = dt.date.today().isoformat()
    index_path.write_text(json.dumps(index, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
