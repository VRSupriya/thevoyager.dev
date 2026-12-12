#!/usr/bin/env python3
"""A permission-aware access lab you can break on purpose: filter yield, revocation lag, delegation and caches.

    python3 run.py --results results.json          # a few seconds, standard library only
    python3 run.py --seed 2 --results r.json       # another random world
    python3 run.py --n 4000 --results r.json       # a smaller corpus

Everything is generated (no download, no API key). The world is a made-up HR corpus, so absolute numbers will differ
on yours; the point is which design choice fails in which way, and a harness you can adapt.

Part 1  Filter yield: post-filtering vs pre-filtering when permissions are independent of the topic, and when they
        follow it (a user sees whole departments, as real ACLs do).
Part 2  Revocation lag: how many answers a revoked user still gets under nightly sync, hourly sync, events (some
        dropped), events plus a reconcile, a one-hour token and a read-time check.
Part 3  Delegation: shared key vs agent-only vs user-only vs agent-and-user (intersection) on 2,000 tool calls,
        and which of them leave an audit line that names both parties.
Part 4  Caches: an answer cache keyed by question, by question plus permission scope, or by user.
"""
import argparse, heapq, json, platform, random, time

K = 5
DEPTS = 20


# ---------------------------------------------------------------- part 1
def yield_trial(rng, n, p_vis, correlated, own_topic_share, mult):
    """One query. Returns (results after post-filter, topic-relevant results after pre-filter)."""
    dept = [rng.randrange(DEPTS) for _ in range(n)]
    if correlated:   # the user sees whole departments: round(p*DEPTS) of them
        mine = set(rng.sample(range(DEPTS), max(1, round(p_vis * DEPTS))))
        visible = [d in mine for d in dept]
        q = rng.choice(sorted(mine)) if rng.random() < own_topic_share else rng.choice([d for d in range(DEPTS) if d not in mine])
    else:            # each document is visible with probability p, whatever it is about
        visible = [rng.random() < p_vis for _ in range(n)]
        q = rng.randrange(DEPTS)
    score = [(0.6 if dept[i] == q else 0.0) + rng.random() * 0.5 for i in range(n)]
    top = heapq.nlargest(K * mult, range(n), key=score.__getitem__)
    post = min(K, sum(visible[i] for i in top))
    allowed = [i for i in range(n) if visible[i]]
    pre = heapq.nlargest(K, allowed, key=score.__getitem__)
    pre_on_topic = sum(1 for i in pre if dept[i] == q)
    return post, pre_on_topic, len(pre)


def part1(rng, n, trials=300):
    out = {}
    for label, correlated in (("independent", False), ("topic_correlated", True)):
        for mult in (1, 3, 10):
            res = [yield_trial(rng, n, 0.05, correlated, 0.5, mult) for _ in range(trials)]
            out[f"filter/{label}/post_filter_mean_x{mult}"] = round(sum(r[0] for r in res) / trials, 2)
            if mult == 10:
                out[f"filter/{label}/queries_with_zero_results_x10"] = round(sum(r[0] == 0 for r in res) / trials, 3)
            if mult == 3:
                out[f"filter/{label}/pre_filter_results"] = round(sum(r[2] for r in res) / trials, 2)
                out[f"filter/{label}/pre_filter_on_topic"] = round(sum(r[1] for r in res) / trials, 2)
    return out


# ---------------------------------------------------------------- part 2
DAY = 1440.0


def next_multiple(t, every):
    return (int(t // every) + 1) * every


def part2(rng, revocations=400):
    """Each revocation happens at a random minute in a week. The revoked user keeps asking, 1 question an hour on
    average, for 3 days. A question leaks if it lands before the system's view has caught up."""
    strategies = ["nightly_batch", "hourly_batch", "events_2pct_dropped", "events_plus_nightly_reconcile",
                  "one_hour_token", "read_time_check"]
    lag = {s: [] for s in strategies}
    leaks = {s: [] for s in strategies}
    never = 0
    for _ in range(revocations):
        t = rng.uniform(0, 7 * DAY)
        asks = []
        x = t
        while True:
            x += rng.expovariate(1 / 60.0)
            if x > t + 3 * DAY:
                break
            asks.append(x)
        dropped = rng.random() < 0.02
        event_at = float("inf") if dropped else t + rng.expovariate(1 / 0.5)
        applied = {
            "nightly_batch": next_multiple(t, DAY),
            "hourly_batch": next_multiple(t, 60.0),
            "events_2pct_dropped": event_at,
            "events_plus_nightly_reconcile": min(event_at, next_multiple(t, DAY)),
            "one_hour_token": t + rng.uniform(0, 60.0),
            "read_time_check": t,
        }
        if applied["events_2pct_dropped"] == float("inf"):
            never += 1
        for s in strategies:
            a = applied[s]
            lag[s].append(min(a - t, 10 * DAY))
            leaks[s].append(sum(1 for q in asks if q < a))
    out = {}
    for s in strategies:
        l = sorted(lag[s])
        out[f"revocation/{s}/mean_leaked_answers_per_revocation"] = round(sum(leaks[s]) / revocations, 2)
        out[f"revocation/{s}/share_with_any_leak"] = round(sum(1 for v in leaks[s] if v) / revocations, 3)
        out[f"revocation/{s}/p95_lag_minutes"] = round(l[int(0.95 * (revocations - 1))], 1)
    out["revocation/events_2pct_dropped/revocations_never_applied"] = never
    out["revocation/events_plus_nightly_reconcile/revocations_never_applied"] = 0
    return out


# ---------------------------------------------------------------- part 3
RESOURCES = 30


def part3(rng, calls=2000):
    users = [set(rng.sample(range(RESOURCES), rng.randint(3, 10))) for _ in range(40)]
    agents = [set(rng.sample(range(RESOURCES), rng.randint(8, 18))) for _ in range(6)]
    policies = {
        "shared_key": lambda u, a, r: True,
        "agent_only": lambda u, a, r: r in a,
        "user_only": lambda u, a, r: r in u,
        "agent_and_user": lambda u, a, r: r in u and r in a,
    }
    over = {p: 0 for p in policies}
    under = {p: 0 for p in policies}
    injected_through = {p: 0 for p in policies}
    injected = 0
    for _ in range(calls):
        u, a = rng.choice(users), rng.choice(agents)
        roll = rng.random()
        if roll < 0.45:
            r = rng.choice(sorted(u & a) or sorted(u))                # an ordinary request
        elif roll < 0.75:
            r = rng.choice(sorted(a - u) or sorted(a))                # injected: the agent can, the user can't
        else:
            r = rng.randrange(RESOURCES)                              # noise
        truth = r in u and r in a
        injected += (r in a and r not in u)
        for p, f in policies.items():
            ok = f(u, a, r)
            over[p] += ok and not truth
            under[p] += (not ok) and truth
            if r in a and r not in u and ok:
                injected_through[p] += 1
    out = {"calls": calls, "injected_calls_user_cannot_read": injected}
    for p in policies:
        out[f"delegation/{p}/over_grants"] = over[p]
        out[f"delegation/{p}/under_grants"] = under[p]
        out[f"delegation/{p}/injected_calls_that_got_through"] = injected_through[p]
    out["delegation/audit_lines_naming_both_user_and_agent"] = {"shared_key": 0, "agent_only": 0, "user_only": 0, "agent_and_user": 1}
    return out


# ---------------------------------------------------------------- part 4
def part4(rng, asks=3000, questions=60, docs=40, groups=4, users=40):
    visible = [set(d for d in range(docs) if rng.random() < (0.35 + 0.15 * g)) for g in range(groups)]
    group_of = [rng.randrange(groups) for _ in range(users)]
    sources = [rng.sample(range(docs), 6) for _ in range(questions)]
    weights = [1.0 / (i + 1) for i in range(questions)]         # a few questions are asked far more often
    schemes = {
        "key_question": lambda q, u: (q,),
        "key_question_and_scope": lambda q, u: (q, group_of[u]),
        "key_question_and_user": lambda q, u: (q, u),
    }
    out = {}
    stream = [(rng.choices(range(questions), weights)[0], rng.randrange(users)) for _ in range(asks)]
    for name, keyf in schemes.items():
        cache, hits, leaks = {}, 0, 0
        for q, u in stream:
            k = keyf(q, u)
            mine = visible[group_of[u]]
            if k in cache:
                hits += 1
                ans = cache[k]
                if any(d not in mine for d in ans):
                    leaks += 1
            else:
                cache[k] = frozenset(d for d in sources[q] if d in mine)
        out[f"cache/{name}/hit_rate"] = round(hits / asks, 3)
        out[f"cache/{name}/leaked_answers"] = leaks
        out[f"cache/{name}/leaked_share_of_hits"] = round(leaks / hits, 3) if hits else 0.0
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--n", type=int, default=10000, help="documents in the corpus (part 1)")
    ap.add_argument("--results", default="results.json")
    a = ap.parse_args()
    t0 = time.time()
    rng = random.Random(a.seed)
    p1, p2, p3, p4 = part1(rng, a.n), part2(rng), part3(rng), part4(rng)
    print(f"[1] filter yield, {a.n} documents, a user who can see 5% of them, {K} results wanted")
    for label in ("independent", "topic_correlated"):
        print(f"    {label:17s} post-filter at 1x/3x/10x over-fetch: "
              f"{p1[f'filter/{label}/post_filter_mean_x1']:.2f} / {p1[f'filter/{label}/post_filter_mean_x3']:.2f} / {p1[f'filter/{label}/post_filter_mean_x10']:.2f}"
              f"   zero-result queries at 10x: {p1[f'filter/{label}/queries_with_zero_results_x10']:.0%}"
              f"   pre-filter on-topic results: {p1[f'filter/{label}/pre_filter_on_topic']:.2f} of {p1[f'filter/{label}/pre_filter_results']:.2f}")
    print("[2] revocation lag, 400 revocations, the revoked user asks about once an hour for 3 days")
    for s in ("nightly_batch", "hourly_batch", "events_2pct_dropped", "events_plus_nightly_reconcile", "one_hour_token", "read_time_check"):
        print(f"    {s:30s} leaked answers per revocation {p2[f'revocation/{s}/mean_leaked_answers_per_revocation']:7.2f}"
              f"   revocations with any leak {p2[f'revocation/{s}/share_with_any_leak']:.0%}   p95 lag {p2[f'revocation/{s}/p95_lag_minutes']:8.1f} min")
    print(f"    events never applied (dropped, no reconcile): {p2['revocation/events_2pct_dropped/revocations_never_applied']} of 400")
    print(f"[3] delegation, {p3['calls']} tool calls, {p3['injected_calls_user_cannot_read']} of them reach a resource the agent holds and the user doesn't")
    for p in ("shared_key", "agent_only", "user_only", "agent_and_user"):
        print(f"    {p:15s} over-grants {p3[f'delegation/{p}/over_grants']:4d}   under-grants {p3[f'delegation/{p}/under_grants']:3d}   injected calls that got through {p3[f'delegation/{p}/injected_calls_that_got_through']:4d}")
    print("[4] answer cache, 3000 asks, 4 permission groups")
    for s in ("key_question", "key_question_and_scope", "key_question_and_user"):
        print(f"    {s:24s} hit rate {p4[f'cache/{s}/hit_rate']:.2f}   answers served from a wider scope {p4[f'cache/{s}/leaked_answers']}")
    m = {"seconds": round(time.time() - t0, 1), **p1, **p2,
         **{k: v for k, v in p3.items() if k != "delegation/audit_lines_naming_both_user_and_agent"}, **p4}
    cfg = {"seed": a.seed, "n": a.n, "python": platform.python_version()}
    json.dump({"metrics": m, "config": cfg, "curve": []}, open(a.results, "w"), indent=1)
    print(f"\nwrote {a.results} in {m['seconds']}s")


if __name__ == "__main__":
    main()
