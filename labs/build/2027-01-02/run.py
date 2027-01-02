#!/usr/bin/env python3
"""Serving lab: what fits on the GPUs, and what batching and paging do with it.

A step-level simulator of one model replica (a 72B grouped-query model on two 80 GB GPUs). It is a model, not a
benchmark: step time comes from memory-bandwidth arithmetic with assumed constants, and requests are generated.
Standard library only.

    python3 run.py --results results.json [--seed 7] [--rate 5] [--kv-bytes 1]
"""
import argparse, json, math, random, time
from collections import deque

# Qwen2.5-72B config: 80 layers, 8 KV heads, head dim 128, about 72e9 parameters
LAYERS, KV_HEADS, HEAD_DIM, PARAMS = 80, 8, 128, 72e9
GPU_MEM, GPU_BW, UTIL = 80e9, 3.35e12, 0.9     # H100 80 GB: memory, bandwidth, share a server may use
BW_EFF = 0.6            # assumed: share of peak bandwidth a real decode step reaches
PREFILL_MS = 0.2        # assumed: prefill cost per token for this node (compute bound)
BLOCK = 16              # tokens per KV block
MAX_LEN = 8192          # context the service promises
SYS_TOKENS = 1536       # shared system prompt (96 blocks)
MAX_SEQS = 256          # scheduler cap on running sequences


def kv_per_token(bytes_el):
    return 2 * LAYERS * KV_HEADS * HEAD_DIM * bytes_el


def pool_tokens(gpus, w_bytes, kv_bytes, overhead=0.0):
    free = gpus * GPU_MEM * UTIL * (1 - overhead) - PARAMS * w_bytes
    return max(0, int(free // kv_per_token(kv_bytes)))


def make_requests(rng, rate, horizon_s):
    reqs, t = [], 0.0
    while True:
        t += rng.expovariate(rate)
        if t > horizon_s:
            return reqs
        user = min(4000, int(rng.lognormvariate(math.log(600), 0.9)) + 20)
        out = min(1500, int(rng.lognormvariate(math.log(250), 0.8)) + 5)
        out = min(out, MAX_LEN - SYS_TOKENS - user)
        reqs.append({"arr": t * 1000.0, "user": user, "out": out})


def step_ms(ctx_tokens, gpus, w_bytes, kv_bytes):
    moved = PARAMS * w_bytes + ctx_tokens * kv_per_token(kv_bytes)
    return moved / (gpus * GPU_BW * BW_EFF) * 1000.0


def simulate(reqs, policy, gpus=2, w_bytes=1.0, kv_bytes=1.0, pool_scale=1.0):
    """policy: static | contig | paged | paged_prefix. Returns metrics."""
    pool = int(pool_tokens(gpus, w_bytes, kv_bytes) * pool_scale)
    total_blocks = pool // BLOCK
    shared = policy == "paged_prefix"
    paged = policy in ("paged", "paged_prefix")
    slots = min(MAX_SEQS, max(1, pool // MAX_LEN))          # contiguous reservation at max length
    free = total_blocks - (SYS_TOKENS // BLOCK if shared else 0)
    t, nxt = 0.0, 0
    waiting, running = deque(), []
    done_lat, done_ttft, out_tokens = [], [], 0
    preempt, busy_steps, batch_sum, used_sum = 0, 0, 0, 0.0
    n = len(reqs)
    for i, r in enumerate(reqs):
        r.update(id=i, ctx=0, done=0, first=None, blocks=0)

    def blocks_for(tokens):
        return -(-tokens // BLOCK)

    def prompt_tokens(r):
        return r["user"] if shared else SYS_TOKENS + r["user"]

    while len(done_lat) < n:
        while nxt < n and reqs[nxt]["arr"] <= t:
            waiting.append(reqs[nxt]); nxt += 1
        if not running and not waiting:
            t = reqs[nxt]["arr"]
            continue
        prefill = 0.0
        if policy == "static":
            if not running:
                while waiting and len(running) < slots:
                    r = waiting.popleft(); r["ctx"] = SYS_TOKENS + r["user"]
                    prefill += r["ctx"] * PREFILL_MS; running.append(r)
        else:
            while waiting and len(running) < MAX_SEQS:
                r = waiting[0]
                if paged:
                    need = blocks_for(prompt_tokens(r)) + 1
                    if free < need + max(1, total_blocks // 100):
                        break
                    free -= blocks_for(prompt_tokens(r)); r["blocks"] = blocks_for(prompt_tokens(r))
                elif len(running) >= slots:
                    break
                waiting.popleft()
                r["ctx"] = SYS_TOKENS + r["user"]
                prefill += prompt_tokens(r) * PREFILL_MS
                running.append(r)
        if not running:                       # nothing fits: wait for the next arrival
            t = reqs[nxt]["arr"] if nxt < n else t + 1
            continue
        if paged:                             # one token per sequence: allocate blocks, preempt when full
            i = 0
            while i < len(running):
                r = running[i]
                tokens_own = r["ctx"] + 1 - (SYS_TOKENS if shared else 0)
                if blocks_for(tokens_own) > r["blocks"]:
                    while free < 1:
                        v = running.pop()
                        free += v["blocks"]; v.update(blocks=0, ctx=0, done=0)
                        waiting.appendleft(v); preempt += 1
                        if v is r:
                            break
                    if running and i < len(running) and running[i] is r:
                        free -= 1; r["blocks"] += 1
                    else:
                        continue
                i += 1
        active = running if policy == "static" else running
        ctx_total = sum(r["ctx"] for r in active)
        dt = prefill + step_ms(ctx_total, gpus, w_bytes, kv_bytes)
        t += dt
        busy_steps += 1; batch_sum += len(running)
        used_sum += (sum(r["blocks"] for r in running) * BLOCK if paged else len(running) * MAX_LEN) / max(1, pool)
        finished = []
        for r in running:
            if policy == "static" and r["done"] >= r["out"]:
                continue                       # padded: still read, no new token
            r["ctx"] += 1; r["done"] += 1; out_tokens += 1
            if r["first"] is None:
                r["first"] = t
            if r["done"] >= r["out"] and policy != "static":
                finished.append(r)
        for r in finished:
            running.remove(r)
            if paged:
                free += r["blocks"]
            done_lat.append(t - r["arr"]); done_ttft.append(r["first"] - r["arr"])
        if policy == "static" and all(r["done"] >= r["out"] for r in running):
            for r in running:
                done_lat.append(t - r["arr"]); done_ttft.append(t - r["arr"])   # the batch answers together
            running = []
    def pct(xs, p):
        xs = sorted(xs); return xs[min(len(xs) - 1, int(p * len(xs)))]
    return {
        "slots_or_blocks": total_blocks if paged else slots,
        "throughput_tok_s": round(out_tokens / (t / 1000.0), 1),
        "p50_s": round(pct(done_lat, .5) / 1000, 2), "p95_s": round(pct(done_lat, .95) / 1000, 2),
        "ttft_p95_s": round(pct(done_ttft, .95) / 1000, 2),
        "mean_batch": round(batch_sum / max(1, busy_steps), 1),
        "preemptions": preempt, "makespan_s": round(t / 1000, 1), "requests": n,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results"); ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--rate", type=float, default=1.5, help="requests per second")
    ap.add_argument("--horizon", type=float, default=120.0, help="seconds of arrivals")
    ap.add_argument("--kv-bytes", type=float, default=1.0, help="bytes per KV element: 1 = fp8, 2 = bf16")
    a = ap.parse_args()
    t0 = time.time(); M = {}

    print("[1] memory sums (72B GQA model, 80 layers, 8 KV heads, head dim 128, 8,000-token sequences)")
    M["mem/kv_bytes_per_token_bf16"] = kv_per_token(2)
    M["mem/kv_bytes_per_token_fp8"] = kv_per_token(1)
    for wname, wb in (("bf16", 2.0), ("fp8", 1.0), ("int4", 0.5)):
        for kname, kb in (("bf16", 2.0), ("fp8", 1.0)):
            c = pool_tokens(2, wb, kb) // 8000
            M[f"mem/seqs_8k/w_{wname}_kv_{kname}"] = c
            print(f"    weights {wname:4s} cache {kname:4s}: {c:3d} sequences of 8,000 tokens on 2 GPUs")
    M["mem/seqs_8k/w_bf16_kv_fp8_4gpu"] = pool_tokens(4, 2.0, 1.0) // 8000
    print(f"    weights bf16 cache fp8 on 4 GPUs: {M['mem/seqs_8k/w_bf16_kv_fp8_4gpu']} sequences")

    rng = random.Random(a.seed)
    reqs = make_requests(rng, a.rate, a.horizon)
    lens = [SYS_TOKENS + r["user"] + r["out"] for r in reqs]
    mean_len = sum(lens) / len(lens)
    pad = sum(BLOCK * math.ceil(l / BLOCK) - l for l in lens) / len(lens)
    M["alloc/mean_final_len"] = round(mean_len)
    M["alloc/contig_used_share"] = round(mean_len / MAX_LEN, 3)
    M["alloc/paged_used_share"] = round(mean_len / (mean_len + pad), 4)
    print(f"[2] allocation, {len(reqs)} generated requests: mean final length {mean_len:.0f} tokens")
    print(f"    reserve {MAX_LEN} per sequence: {M['alloc/contig_used_share']:.1%} of the reservation is used at the end")
    print(f"    16-token blocks: {M['alloc/paged_used_share']:.2%} used (mean padding {pad:.1f} tokens)")

    print(f"[3] serving sim, {a.rate:g} requests/s for {a.horizon:g}s, fp8 weights, {'fp8' if a.kv_bytes == 1 else 'bf16'} cache, 2 GPUs")
    for pol in ("static", "contig", "paged", "paged_prefix"):
        r = simulate([dict(x) for x in reqs], pol, 2, 1.0, a.kv_bytes)
        for k, v in r.items():
            M[f"sim/{pol}/{k}"] = v
        print(f"    {pol:13s} {r['throughput_tok_s']:7.0f} tok/s  p50 {r['p50_s']:6.2f}s  p95 {r['p95_s']:6.2f}s  "
              f"ttft p95 {r['ttft_p95_s']:6.2f}s  batch {r['mean_batch']:5.1f}  preempt {r['preemptions']}")

    print("[4] precision sweep, paged + prefix sharing (speed and memory only; quality is not measured here)")
    for wname, wb, kname, kb in (("fp8", 1.0, "fp8", 1.0), ("fp8", 1.0, "bf16", 2.0),
                                 ("int4", 0.5, "fp8", 1.0), ("int4", 0.5, "bf16", 2.0)):
        r = simulate([dict(x) for x in reqs], "paged_prefix", 2, wb, kb)
        key = f"quant/w_{wname}_kv_{kname}"
        for k in ("throughput_tok_s", "p95_s", "mean_batch", "preemptions"):
            M[f"{key}/{k}"] = r[k]
        print(f"    weights {wname:4s} cache {kname:4s}: {r['throughput_tok_s']:7.0f} tok/s  p95 {r['p95_s']:6.2f}s  "
              f"batch {r['mean_batch']:5.1f}  preempt {r['preemptions']}")

    heavy = make_requests(random.Random(a.seed), a.rate * 3, a.horizon)
    print(f"[5] overload: {a.rate * 3:g} requests/s, {len(heavy)} requests")
    for pol in ("contig", "paged", "paged_prefix"):
        r = simulate([dict(x) for x in heavy], pol, 2, 1.0, a.kv_bytes)
        for k in ("throughput_tok_s", "p95_s", "mean_batch", "preemptions"):
            M[f"overload/{pol}/{k}"] = r[k]
        print(f"    {pol:13s} {r['throughput_tok_s']:7.0f} tok/s  p95 {r['p95_s']:6.2f}s  batch {r['mean_batch']:5.1f}  preempt {r['preemptions']}")
    for kname, kb in (("fp8", 1.0), ("bf16", 2.0)):
        r = simulate([dict(x) for x in heavy], "paged_prefix", 2, 1.0, kb)
        for k in ("throughput_tok_s", "p95_s", "mean_batch", "preemptions"):
            M[f"overload/kv_{kname}/{k}"] = r[k]
        print(f"    paged_prefix, {kname} cache: {r['throughput_tok_s']:7.0f} tok/s  p95 {r['p95_s']:6.2f}s  batch {r['mean_batch']:5.1f}  preempt {r['preemptions']}")

    print("[6] shrinking the cache pool (other tenants, activations, a bigger model), paged + prefix sharing, overload")
    for scale in (1.0, 0.25, 0.1, 0.05):
        r = simulate([dict(x) for x in heavy], "paged_prefix", 2, 1.0, a.kv_bytes, scale)
        for k in ("throughput_tok_s", "p95_s", "mean_batch", "preemptions"):
            M[f"pool/{scale:g}/{k}"] = r[k]
        print(f"    pool x{scale:<5g} {r['throughput_tok_s']:7.0f} tok/s  p95 {r['p95_s']:6.2f}s  batch {r['mean_batch']:5.1f}  preempt {r['preemptions']}")

    cfg = {"seed": a.seed, "rate": a.rate, "horizon_s": a.horizon, "kv_bytes": a.kv_bytes, "bw_eff": BW_EFF,
           "prefill_ms_per_token": PREFILL_MS, "block": BLOCK, "max_len": MAX_LEN, "shared_prefix": SYS_TOKENS}
    print(f"done in {time.time() - t0:.1f}s")
    if a.results:
        json.dump({"metrics": M, "config": cfg, "curve": []}, open(a.results, "w"), indent=1)


if __name__ == "__main__":
    main()
