#!/usr/bin/env python3
"""A data-contract lab you can break on purpose: a load gate, a lineage ledger with replay, and PII scrubbing.

    python3 run.py --results results.json          # a few seconds, standard library only
    python3 run.py --seed 2 --results r.json       # another random world
    python3 run.py --n 2000 --results r.json       # smaller loads

Everything is generated (no download, no API key). The table is a made-up bank payments feed, so absolute numbers
will differ on your data; the point is which defect each kind of rule can and can't see, and a harness you can adapt.

Part 1  Gate: a contract (schema, not-null, unique, range, domain, reference, freshness, volume, drift) run against
        clean loads and against eight injected defects. Which rules catch which defect?
Part 2  Lineage: log every answer with contract version, snapshot and rows read; replay against the pinned snapshot
        vs the current table after a correction load; find the answers a bad row touched.
Part 3  PII: drop the tagged column, then scrub free text with validators; measure what still leaks.
"""
import argparse, hashlib, json, math, platform, random, re, sqlite3, statistics, time
from datetime import datetime, timedelta

NOW = datetime(2026, 12, 5, 6, 0, 0)
CURRENCIES = ["AED", "EUR", "GBP", "INR", "USD"]
COLUMNS = ["payment_id", "account_id", "amount", "currency", "booked_at", "updated_at", "email", "note"]

CONTRACT = {
    "version": "1.3.0",
    "columns": COLUMNS,
    "not_null": ["payment_id", "account_id", "amount"],
    "unique": ["payment_id"],
    "range": {"amount": (0.01, 250000.0)},
    "domain": {"currency": CURRENCIES},
    "reference": {"account_id": "accounts"},
    "freshness_hours": 26,
    "volume_tolerance": 0.30,
    "drift_tolerance": 0.25,
}
BASIC = ["schema", "not_null", "unique", "range", "domain", "reference", "freshness", "volume"]


# ---------------------------------------------------------------- the world
def make_load(rng, n, accounts):
    rows = []
    for i in range(n):
        booked = NOW - timedelta(hours=rng.uniform(1, 700))
        updated = NOW - timedelta(hours=rng.uniform(0.2, 20))
        rows.append({
            "payment_id": f"P{rng.randrange(10**9):09d}-{i}", "account_id": rng.choice(accounts),
            "amount": round(math.exp(rng.gauss(4.2, 0.9)), 2), "currency": rng.choice(CURRENCIES),
            "booked_at": booked.isoformat(timespec="seconds"), "updated_at": updated.isoformat(timespec="seconds"),
            "email": f"user{rng.randrange(10**6)}@example.org", "note": "", "_id": i})
    return rows


# ---------------------------------------------------------------- Part 1: the gate
def gate(rows, accounts, prev, rules):
    """Return the set of rules that fail. prev = (row_count, mean_amount) of the last accepted load."""
    c, bad = CONTRACT, set()
    if rows and [k for k in rows[0] if k != "_id"] != c["columns"]:
        bad.add("schema")
        return bad  # a renamed column makes every later rule meaningless
    if any(r[k] is None for r in rows for k in c["not_null"]): bad.add("not_null")
    ids = [r["payment_id"] for r in rows]
    if len(set(ids)) != len(ids): bad.add("unique")
    lo, hi = c["range"]["amount"]
    if any(r["amount"] is not None and not lo <= r["amount"] <= hi for r in rows): bad.add("range")
    if any(r["currency"] not in c["domain"]["currency"] for r in rows): bad.add("domain")
    if any(r["account_id"] is not None and r["account_id"] not in accounts for r in rows): bad.add("reference")
    newest = max(datetime.fromisoformat(r["updated_at"]) for r in rows)
    if NOW - newest > timedelta(hours=c["freshness_hours"]): bad.add("freshness")
    if abs(len(rows) - prev[0]) / prev[0] > c["volume_tolerance"]: bad.add("volume")
    amounts = [r["amount"] for r in rows if r["amount"] is not None]
    if "drift" in rules and amounts and abs(statistics.fmean(amounts) / prev[1] - 1) > c["drift_tolerance"]: bad.add("drift")
    return {b for b in bad if b in rules}


def inject(kind, rows, rng, frac=1.0):
    rows = [dict(r) for r in rows]
    pick = lambda p: rng.sample(range(len(rows)), max(1, int(len(rows) * p)))
    if kind == "null_keys":
        for i in pick(0.02): rows[i]["account_id"] = None
    elif kind == "dup_ids":
        for i in pick(0.01): rows[i]["payment_id"] = rows[0]["payment_id"]
    elif kind == "unit_shift":  # cents instead of units: still inside the allowed range for most rows
        for i in pick(frac): rows[i]["amount"] = round(rows[i]["amount"] * 100, 2)
    elif kind == "stale":
        for r in rows: r["updated_at"] = (datetime.fromisoformat(r["updated_at"]) - timedelta(days=3)).isoformat(timespec="seconds")
    elif kind == "truncated":
        rows = rows[: int(len(rows) * 0.6)]
    elif kind == "schema_drift":
        rows = [{("amt" if k == "amount" else k): v for k, v in r.items()} for r in rows]
    elif kind == "orphans":
        for i in pick(0.03): rows[i]["account_id"] = "ACC-GONE"
    elif kind == "currency_case":
        for i in pick(0.05): rows[i]["currency"] = rows[i]["currency"].lower()
    return rows


DEFECTS = ["null_keys", "dup_ids", "unit_shift", "stale", "truncated", "schema_drift", "orphans", "currency_case"]


def part1(rng, n):
    accounts = {f"ACC-{i:04d}" for i in range(400)}
    base = make_load(rng, n, sorted(accounts))
    prev = (len(base), statistics.fmean(r["amount"] for r in base))
    out, fired = {}, {}
    false_alarms = 0
    for _ in range(20):  # clean loads with normal day-to-day variation in size
        load = make_load(rng, int(n * rng.uniform(0.85, 1.15)), sorted(accounts))
        if gate(load, accounts, prev, BASIC + ["drift"]): false_alarms += 1
    out["gate/false_alarms_on_20_clean_loads"] = false_alarms
    basic = full = 0
    for d in DEFECTS:
        bad_load = inject(d, base, rng, frac=1.0)
        fired[d] = sorted(gate(bad_load, accounts, prev, BASIC + ["drift"]))
        basic += bool(gate(bad_load, accounts, prev, BASIC))
        full += bool(fired[d])
    out["gate/defects_caught_basic_rules"] = basic
    out["gate/defects_caught_with_drift_rule"] = full
    out["gate/unit_shift_caught_by_basic"] = int(bool(gate(inject("unit_shift", base, rng), accounts, prev, BASIC)))
    sens = {}
    for f in (0.001, 0.0025, 0.005, 0.02, 0.1):  # share of rows shifted 100x
        hits = sum(bool(gate(inject("unit_shift", base, random.Random(s), frac=f), accounts, prev, BASIC + ["drift"])) for s in range(10))
        sens[f] = hits / 10
    out["drift/detected_at_0.1pct_rows"] = sens[0.001]
    out["drift/detected_at_0.5pct_rows"] = sens[0.005]
    out["drift/detected_at_2pct_rows"] = sens[0.02]
    out["gate/fired_by_defect"] = fired
    return out


# ---------------------------------------------------------------- Part 2: lineage and replay
def part2(rng, n):
    db = sqlite3.connect(":memory:")
    db.execute("create table pay (id int, account text, amount real, currency text, booked text, vfrom int, vto int)")
    db.execute("create index i on pay(vfrom, vto)")
    accounts = [f"ACC-{i:04d}" for i in range(400)]
    base = make_load(rng, n, accounts)
    db.executemany("insert into pay values (?,?,?,?,?,1,null)",
                   [(r["_id"], r["account_id"], r["amount"], r["currency"], r["booked_at"]) for r in base])
    asof = "vfrom <= :s and (vto is null or vto > :s)"

    def answer(cur, since, snap):
        p = {"c": cur, "since": since, "s": snap}
        total, cnt = db.execute(f"select round(sum(amount),2), count(*) from pay where currency=:c and booked>=:since and {asof}", p).fetchone()
        ids = [r[0] for r in db.execute(f"select id from pay where currency=:c and booked>=:since and {asof} order by id", p)]
        return total, ids

    ledger = []
    for k in range(200):
        cur, since = rng.choice(CURRENCIES), (NOW - timedelta(days=rng.randrange(1, 28))).isoformat()
        total, ids = answer(cur, since, 1)
        ledger.append({"answer_id": k, "cur": cur, "since": since, "snapshot": 1, "contract": CONTRACT["version"],
                       "total": total, "rows": len(ids), "row_ids": ids,
                       "row_hash": hashlib.sha256(",".join(map(str, ids)).encode()).hexdigest()[:16]})
    # correction load: three in four touched rows get a new amount, one in four is deleted; snapshot 2
    touched = rng.sample(range(n), int(n * 0.003))
    for j, i in enumerate(touched):
        db.execute("update pay set vto=2 where id=? and vto is null", (i,))
        if j % 4 != 0:  # 3 of 4 touched rows are corrected, 1 of 4 deleted
            r = base[i]
            db.execute("insert into pay values (?,?,?,?,?,2,null)", (i, r["account_id"], round(r["amount"] * 1.07 + 3, 2), r["currency"], r["booked_at"]))
    pinned_bad = current_bad = 0
    for e in ledger:
        if answer(e["cur"], e["since"], 1)[0] != e["total"]: pinned_bad += 1
        if answer(e["cur"], e["since"], 2)[0] != e["total"]: current_bad += 1
    # which answers used a row that the correction touched? inverted index from the ledger vs brute force replay
    inv = {}
    for e in ledger:
        for i in e["row_ids"]: inv.setdefault(i, set()).add(e["answer_id"])
    via_index = set().union(*[inv.get(i, set()) for i in touched])
    changed = {e["answer_id"] for e in ledger if answer(e["cur"], e["since"], 2)[0] != e["total"]}
    size_ids = statistics.fmean(len(json.dumps(e)) for e in ledger)
    size_hash = statistics.fmean(len(json.dumps({k: v for k, v in e.items() if k != "row_ids"})) for e in ledger)
    return {
        "lineage/answers_logged": len(ledger),
        "lineage/replay_mismatch_pinned_snapshot": pinned_bad,
        "lineage/replay_mismatch_current_table": current_bad,
        "lineage/answers_that_read_a_touched_row": len(via_index),
        "lineage/answers_whose_total_changed": len(changed),
        "lineage/index_found_every_changed_answer": int(changed <= via_index),
        "lineage/ledger_bytes_with_row_ids": round(size_ids),
        "lineage/ledger_bytes_hash_only": round(size_hash),
    }


# ---------------------------------------------------------------- Part 3: personal data
FIRST = ["Aisha", "Omar", "Priya", "Lena", "Mateo", "Sofia", "Daniel", "Noor", "Hiro", "Elena", "Rahul", "Maya"]
LAST = ["Khan", "Patel", "Haddad", "Novak", "Silva", "Rossi", "Okafor", "Tanaka", "Iyer", "Costa", "Weber", "Sharma"]
PLACES = ["Abu Dhabi", "New Delhi", "Black Friday", "Open Banking", "Direct Debit", "Standing Order", "Trade Finance"]


def luhn(num):
    d = [int(c) for c in num][::-1]
    return (sum(d[0::2]) + sum(sum(divmod(2 * x, 10)) for x in d[1::2])) % 10 == 0


def mod97(iban):
    s = (iban[4:] + iban[:4]).upper()
    return int("".join(str(int(c, 36)) for c in s)) % 97 == 1


def make_iban(rng):
    bban = "".join(str(rng.randrange(10)) for _ in range(19))
    chk = 98 - int("".join(str(int(c, 36)) for c in bban + "AE00")) % 97
    return f"AE{chk:02d}{bban}"


def make_card(rng):
    body = [rng.randrange(10) for _ in range(15)]
    for check in range(10):
        s = "".join(map(str, body)) + str(check)
        if luhn(s): return s


def notes(rng, n):
    out = []
    for _ in range(n):
        parts, truth = ["Customer called about a refund."], []
        for kind, p in (("email", .25), ("card", .15), ("iban", .15), ("name", .35), ("phone", .15)):
            if rng.random() < p:
                if kind == "email": v = f"{rng.choice(FIRST).lower()}.{rng.choice(LAST).lower()}@mail.example"
                elif kind == "card": v = make_card(rng)
                elif kind == "iban": v = make_iban(rng)
                elif kind == "phone": v = f"+971 5{rng.randrange(10)} {rng.randrange(10**3):03d} {rng.randrange(10**4):04d}"
                else: v = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
                parts.append({"email": "Reply to {}.", "card": "Paid with {}.", "iban": "Refund to {}.", "phone": "Call back on {}.", "name": "Spoke with {}."}[kind].format(v))
                truth.append((kind, v))
        for _ in range(rng.randrange(3)):  # decoys: look like identifiers but aren't
            d = rng.choice(["order", "ref", "place"])
            if d == "order": parts.append("Order " + "".join(str(rng.randrange(10)) for _ in range(16)) + " shipped.")
            elif d == "ref": parts.append("Ref AE" + "".join(str(rng.randrange(10)) for _ in range(21)) + " logged.")
            else: parts.append(f"Seen at {rng.choice(PLACES)}.")
        rng.shuffle(parts)
        out.append((" ".join(parts), truth))
    return out


PATTERNS = {"email": r"[\w.+-]+@[\w-]+\.\w+", "card": r"\b\d{16}\b", "iban": r"\b[A-Z]{2}\d{2}[A-Z0-9]{15,30}\b",
            "phone": r"\+\d{3} \d{2} \d{3} \d{4}", "name": r"(?<![.] )\b[A-Z][a-z]+ [A-Z][a-z]+\b"}


def detect(text, validators):
    found = []
    for kind, pat in PATTERNS.items():
        for m in re.finditer(pat, text):
            v = m.group(0)
            if validators and kind == "card" and not luhn(v): continue
            if validators and kind == "iban" and not mod97(v): continue
            found.append((kind, v))
    return found


def part3(rng, n):
    data = notes(rng, n)
    out = {}
    for validators in (False, True):
        tag = "validated" if validators else "regex_only"
        tp, fp, fn = {}, {}, {}
        for text, truth in data:
            got = set(detect(text, validators)); want = set(truth)
            for k, v in got | want:
                d = tp if (k, v) in got and (k, v) in want else fp if (k, v) in got else fn
                d[k] = d.get(k, 0) + 1
        for k in PATTERNS:
            out[f"pii/{tag}/{k}/precision"] = round(tp.get(k, 0) / max(1, tp.get(k, 0) + fp.get(k, 0)), 3)
            out[f"pii/{tag}/{k}/recall"] = round(tp.get(k, 0) / max(1, tp.get(k, 0) + fn.get(k, 0)), 3)
    has_pii = [(t, tr) for t, tr in data if tr]
    out["pii/notes_with_pii_share"] = round(len(has_pii) / len(data), 3)
    out["pii/leak/after_dropping_tagged_columns"] = round(len(has_pii) / len(data), 3)  # the note column is untagged free text
    def scrub(text, kinds):
        for k, v in detect(text, True):
            if k in kinds: text = text.replace(v, f"[{k.upper()}]")
        return text
    def leaks(kinds):
        left = 0
        for text, truth in has_pii:
            s = scrub(text, kinds)
            left += any(v in s for _, v in truth)
        return round(left / len(data), 3)
    out["pii/leak/after_structured_scrub"] = leaks({"email", "card", "iban", "phone"})
    out["pii/leak/after_scrub_with_name_heuristic"] = leaks(set(PATTERNS))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--n", type=int, default=5000, help="rows per load")
    ap.add_argument("--results", default="results.json")
    a = ap.parse_args()
    t0 = time.time()
    rng = random.Random(a.seed)
    p1, p2, p3 = part1(rng, a.n), part2(rng, a.n), part3(rng, 2000)
    print(f"[1] gate, contract {CONTRACT['version']}, {a.n} rows per load")
    print(f"    false alarms on 20 clean loads (size varies +/-15%): {p1['gate/false_alarms_on_20_clean_loads']}")
    for d, f in p1["gate/fired_by_defect"].items():
        print(f"    {d:14s} -> {', '.join(f) if f else 'NOT CAUGHT'}")
    print(f"    caught with the eight basic rules: {p1['gate/defects_caught_basic_rules']} of 8; with the drift rule: {p1['gate/defects_caught_with_drift_rule']} of 8")
    print(f"    unit shift detected when 0.1% / 0.5% / 2% of rows are shifted 100x: {p1['drift/detected_at_0.1pct_rows']:.1f} / {p1['drift/detected_at_0.5pct_rows']:.1f} / {p1['drift/detected_at_2pct_rows']:.1f}")
    print("[2] lineage, 200 logged answers, then a correction load touching 0.3% of rows")
    print(f"    replay against the pinned snapshot: {p2['lineage/replay_mismatch_pinned_snapshot']} mismatches; against the current table: {p2['lineage/replay_mismatch_current_table']}")
    print(f"    answers that read a touched row: {p2['lineage/answers_that_read_a_touched_row']}; whose total changed: {p2['lineage/answers_whose_total_changed']}")
    print(f"    ledger bytes per answer: {p2['lineage/ledger_bytes_with_row_ids']} with row ids, {p2['lineage/ledger_bytes_hash_only']} hash only")
    print("[3] personal data in 2000 free-text notes: precision / recall per detector")
    for t in ("regex_only", "validated"):
        print(f"    {t:10s} " + "  ".join(f"{k} {p3[f'pii/{t}/{k}/precision']:.2f}/{p3[f'pii/{t}/{k}/recall']:.2f}" for k in PATTERNS))
    print(f"    notes still leaking: {p3['pii/leak/after_dropping_tagged_columns']:.3f} after dropping tagged columns, {p3['pii/leak/after_structured_scrub']:.3f} after the structured scrub, {p3['pii/leak/after_scrub_with_name_heuristic']:.3f} with the name heuristic")
    m = {"seconds": round(time.time() - t0, 1), **{k: v for k, v in p1.items() if k != "gate/fired_by_defect"}, **p2, **p3}
    cfg = {"seed": a.seed, "n": a.n, "python": platform.python_version(), "contract": CONTRACT["version"]}
    json.dump({"metrics": m, "config": cfg, "curve": []}, open(a.results, "w"), indent=1)
    print(f"\nwrote {a.results} in {m['seconds']}s")


if __name__ == "__main__":
    main()
