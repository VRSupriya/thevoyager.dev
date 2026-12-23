# 📄 Paper Room: how to write a paper guide

A guide sits next to the paper on `/papers/read/<arxiv id>/`. The paper is on the right; the guide is on the left.
Its one job: **make reading this paper easy and enjoyable for someone who has never read a research paper**, without
dumbing it down for experts. The reader should finish feeling "I can do this", not "I'm behind".

Read `config/voice.md` first. The same voice applies: a warm, honest senior friend. Plain words, short paragraphs.

## Which papers get guides

1. Papers in `data/papers/guide-queue.json` (requests), oldest first.
2. Otherwise, for each topic in `config/paper-topics.yml`, the papers in `src/data/papers/<topic>.json` under
   `reading_path` and the top 3 of `start_here`, that have an `arxiv` id and no guide yet.
3. Only papers with an arXiv HTML version (`https://arxiv.org/html/<id>v<version>` opens) can get a guide, because the
   reader shows that version and the guide links into its sections.

## Rules that are never broken

- **Read the whole paper** in its arXiv HTML version (the latest version; put it in `arxiv_version`), including
  the appendix headings and the limitations. Never write from memory or from a blog summary.
- **Every number you quote** (scores, sizes, speed-ups, costs) goes in `numbers:` with `where` (e.g. "Table 2") and
  must appear in the paper's text exactly as written there (`28.4`, not `28.40`). The checker searches the paper for it.
- **Link into the paper** with `[text](paper:ANCHOR)`, where ANCHOR is an `id` in the arXiv HTML: sections `S3`,
  subsections `S3.SS2`, sub-subsections `S3.SS2.SSS1`, figures `S3.F1`, tables `S5.T2`, equations `S3.E1`,
  appendix `A1`. Open the HTML and copy real ids; never guess. The reader jumps the paper to that spot.
- **Glossary:** the first time a guide uses a term a beginner may not know, write `[[id]]` or `[[id|shown text]]`.
  Use ids from `src/content/glossary.yaml`; add a new entry there when a term is missing (one or two plain sentences).
- **Math:** inline `$...$`, display `$$...$$` in text fields; `latex:` fields hold the bare formula (no `$`).
  Copy the paper's formula faithfully. Every formula gets a plain-English `reading` and a symbol table.
- **No invented facts:** if the paper doesn't say it, don't say it. Opinions are fine when marked as opinion
  ("I'd skim this part"). Later work may be mentioned in `read_next` only.
- **Don't copy the paper's figures or long passages.** Explain them; draw our own Mermaid diagram.
- No emoji in guide text.

## The parts (src/content/papers/<arxiv id>.yaml)

| Field | What it holds | Size |
|---|---|---|
| `arxiv`, `arxiv_version`, `title`, `authors`, `year`, `venue`, `topics`, `code`, `checked` | Facts about the paper. `authors`: up to 4 names, then "et al.". `topics`: slugs from `config/paper-topics.yml`. `code`: the official repository if the paper links one. `checked`: today. | |
| `read_minutes`, `difficulty` | Honest time for all three passes; 1 gentle, 2 moderate, 3 heavy. | |
| `tldr` | The paper in one sentence a curious teenager understands. | ≤ 40 words |
| `glance` | `problem`, `idea`, `result` (with a number), `why_it_matters` (to someone building today). | each ≤ 60 words |
| `prerequisites` | What to know first, each explained in 1–3 sentences right there. | 2–6 |
| `key_ideas` | The 3–6 ideas that matter, each at three depths: `simple` (an analogy, no jargon, ≤ 90 words), `practitioner` (how it works and what it means for building), `expert` (the precise mechanism, assumptions, how it relates to prior work). | 3–6 |
| `diagram`, `diagram_caption` | One Mermaid diagram of the method (flowchart or sequence). Keep it under ~15 nodes. | |
| `pass1` | `minutes` (5–10), `goal` (what you'll know after it), `steps`: exactly what to read in order, with paper links, and what to look for in each. | 3–7 steps |
| `sections` | Every main section in order: `anchor`, `title` (as in the paper), `importance` (`core` holds the main idea, `useful`, `skim`, `skip`), `get` (what to take from it), `explain` (optional plain walkthrough of the hard part). This is Pass 2. | all main sections |
| `figures` | The figures and tables worth reading, with `how_to_read`: what the axes, boxes or columns mean, and where to look first. | 1–4 |
| `math` | Key formulas: `name`, `anchor`, `latex`, `reading` (plain English, left to right), `symbols` (symbol, meaning), `example` (a tiny worked example with real, small numbers). Skip for papers without math. | 0–4 |
| `pass3` | `claims` (claim, the evidence in the paper, anchor), `limitations` (the paper's own, plus honest ones you see), `reviewer_questions` (what a sharp reviewer would ask), `try_it` (small hands-on ideas, using the code if any). | 2–5 each |
| `quiz` | 5 questions that check understanding, not memory. Answers explain why. | exactly 5 |
| `read_next` | 2–4 papers: earlier work it builds on and later work that built on it, each with why. | 2–4 |
| `numbers` | Every number quoted anywhere in the guide: `value` exactly as in the paper, `where`, `means`. | ≥ 3 |

## Check, then publish

```
python3 scripts/check_paper_guide.py src/content/papers/<id>.yaml --online
```

Fix everything it reports, then commit only the guide and `src/content/glossary.yaml`:
`git commit -m "paper: <id> <short title>"`. A fix after publishing goes in `corrections:` with the date.
