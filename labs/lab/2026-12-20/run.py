"""Lab, Step 1 (part 9): Adam's second-moment half-life, counted in steps or in tokens.

    python3 run.py                         # ~12 short trainings (~9 min on 4 CPU cores)
    python3 run.py --results results.json  # also write the metrics the pass gates check (expected.json)

Same character-level GPT as parts 4-8 (4 layers, 128 wide, 0.8M parameters, 64-character context), no dropout.
Part 8 left one claim untested (Marek et al., 2025, arXiv 2507.07101): small batches train fine if Adam's beta2 is
set so its half-life is fixed in TOKENS, not steps. Adam averages squared gradients with decay beta2; the average
halves its memory after ln(0.5)/ln(beta2) steps. Change the batch and keep beta2, and that memory silently changes
length in tokens. Study:
  1. The arithmetic: beta2 per batch size for a fixed token half-life, anchored at batch 12, beta2 = 0.99.
  2. Equal token budget (768,000 tokens), batches 1, 3, 12, 48: beta2 fixed at 0.99 against beta2 matched in tokens.
  3. A second seed for batches 3 and 48, to see which differences survive.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import time
import urllib.request
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

DATA_URL = "https://raw.githubusercontent.com/karpathy/char-rnn/master/data/tinyshakespeare/input.txt"
HERE = Path(__file__).resolve().parent

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument("--n_layer", type=int, default=4)
p.add_argument("--n_head", type=int, default=4)
p.add_argument("--n_embd", type=int, default=128)
p.add_argument("--block_size", type=int, default=64)
p.add_argument("--base_batch", type=int, default=12)
p.add_argument("--base_iters", type=int, default=1000, help="steps at the base batch; sets the token budget")
p.add_argument("--lr", type=float, default=3e-3, help="peak learning rate at the base batch (best in part 7)")
p.add_argument("--eval_iters", type=int, default=50)
p.add_argument("--seed", type=int, default=1337)
p.add_argument("--seed2", type=int, default=2024, help="second seed for the key comparison")
p.add_argument("--beta2", type=float, default=0.99, help="Adam beta2 at the base batch")
p.add_argument("--threads", type=int, default=4)
p.add_argument("--data", type=Path, default=HERE / "input.txt", help="downloaded on first run")
p.add_argument("--results", type=Path, default=None, help="write metrics here (JSON)")
a = p.parse_args()
torch.set_num_threads(a.threads)

if not a.data.exists():
    urllib.request.urlretrieve(DATA_URL, a.data)
text = a.data.read_text()
chars = sorted(set(text))
V = len(chars)
stoi = {c: i for i, c in enumerate(chars)}
data = torch.tensor([stoi[c] for c in text], dtype=torch.long)
n = int(0.9 * len(data))
train_data, val_data = data[:n], data[n:]
TOKENS = a.base_batch * a.base_iters * a.block_size


def get_batch(src, B, gen=None):
    ix = torch.randint(len(src) - a.block_size - 1, (B,), generator=gen)
    x = torch.stack([src[i:i + a.block_size] for i in ix])
    y = torch.stack([src[i + 1:i + 1 + a.block_size] for i in ix])
    return x, y


class Attn(nn.Module):
    def __init__(self, C, H):
        super().__init__()
        self.H = H
        self.qkv, self.proj = nn.Linear(C, 3 * C, bias=False), nn.Linear(C, C, bias=False)

    def forward(self, x):
        B, T, C = x.shape
        q, k, v = (t.view(B, T, self.H, C // self.H).transpose(1, 2) for t in self.qkv(x).split(C, dim=2))
        y = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        return self.proj(y.transpose(1, 2).contiguous().view(B, T, C))


class Block(nn.Module):
    def __init__(self, C, H):
        super().__init__()
        self.ln1, self.ln2 = nn.LayerNorm(C), nn.LayerNorm(C)
        self.attn = Attn(C, H)
        self.mlp = nn.Sequential(nn.Linear(C, 4 * C), nn.GELU(), nn.Linear(4 * C, C))

    def forward(self, x):
        x = x + self.attn(self.ln1(x))
        return x + self.mlp(self.ln2(x))


class GPT(nn.Module):
    def __init__(self, init):
        super().__init__()
        C = a.n_embd
        self.tok, self.pos = nn.Embedding(V, C), nn.Embedding(a.block_size, C)
        self.blocks = nn.Sequential(*[Block(C, a.n_head) for _ in range(a.n_layer)])
        self.ln_f, self.head = nn.LayerNorm(C), nn.Linear(C, V, bias=False)
        if init != "torch default":
            std = 0.5 if init == "std0.5" else 0.02
            for m in self.modules():
                if isinstance(m, (nn.Linear, nn.Embedding)):
                    nn.init.normal_(m.weight, std=std)
            if init == "std0.02+scale":
                for b in self.blocks:
                    for w in (b.attn.proj.weight, b.mlp[2].weight):
                        nn.init.normal_(w, std=0.02 / math.sqrt(2 * a.n_layer))

    def forward(self, idx, targets=None):
        x = self.tok(idx) + self.pos(torch.arange(idx.shape[1]))
        logits = self.head(self.ln_f(self.blocks(x)))
        loss = None if targets is None else F.cross_entropy(logits.reshape(-1, V), targets.reshape(-1))
        return logits, loss



def init_model():
    m = GPT("std0.02")
    return m


@torch.no_grad()
def evaluate(model):
    model.eval()
    g = torch.Generator().manual_seed(5)
    v = sum(model(*get_batch(val_data, a.base_batch, g))[1].item() for _ in range(a.eval_iters)) / a.eval_iters
    model.train()
    return v


def grad_of(model, batches):
    """Gradient of the mean loss over `batches` (a list of micro-batches), each loss divided by len(batches)."""
    model.zero_grad(set_to_none=True)
    for x, y in batches:
        (model(x, y)[1] / len(batches)).backward()
    return torch.cat([q.grad.flatten() for q in model.parameters()])


def sq_norm_at(model, B, reps, gen):
    return sum(grad_of(model, [get_batch(train_data, B, gen)]).pow(2).sum().item() for _ in range(reps)) / reps


def lr_at(step, iters, lr, warmup):
    if step < warmup:
        return lr * (step + 1) / warmup
    progress = (step - warmup) / max(1, iters - warmup)
    return lr * 0.1 + 0.5 * (lr * 0.9) * (1 + math.cos(math.pi * progress))



def beta2_for(B, mode):
    """Fixed: 0.99 at every batch. Tokens: same half-life in tokens as batch 12 at 0.99, so beta2 = 0.99 ** (B / 12)."""
    return a.beta2 if mode == "fixed" else a.beta2 ** (B / a.base_batch)


def half_life_tokens(B, beta2):
    return math.log(0.5) / math.log(beta2) * B * a.block_size


def run(name, B, mode, seed):
    iters = TOKENS // (B * a.block_size)
    beta2 = beta2_for(B, mode)
    torch.manual_seed(seed)
    model = GPT("std0.02")
    decay = [q for q in model.parameters() if q.dim() >= 2]
    no_decay = [q for q in model.parameters() if q.dim() < 2]
    opt = torch.optim.AdamW([{"params": decay, "weight_decay": 0.1}, {"params": no_decay, "weight_decay": 0.0}],
                            lr=a.lr, betas=(0.9, beta2))
    warmup, t0, peak, bad = max(10, iters // 10), time.time(), 0.0, False
    for step in range(iters):
        for g in opt.param_groups:
            g["lr"] = lr_at(step, iters, a.lr, warmup)
        loss = model(*get_batch(train_data, B))[1]
        if not math.isfinite(loss.item()):
            bad = True
            break
        opt.zero_grad(set_to_none=True)
        loss.backward()
        peak = max(peak, torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0).item())
        opt.step()
    val = float("nan") if bad else evaluate(model)
    res = {"batch": B, "mode": mode, "seed": seed, "iters": iters, "beta2": round(beta2, 5),
           "half_life_tokens": round(half_life_tokens(B, beta2)), "val_loss": round(val, 4),
           "peak_grad_norm": round(peak, 3), "seconds": round(time.time() - t0, 1)}
    print(f"{name:26s} batch {B:3d} x {iters:5d} steps  beta2 {beta2:.5f}  half-life {res['half_life_tokens']:7,d} tokens"
          f"  val {val:6.3f}  {res['seconds']:.0f}s", flush=True)
    return res


print(f"vocabulary {V} characters; token budget {TOKENS:,} ({a.base_batch} sequences x {a.base_iters} steps x "
      f"{a.block_size} tokens)\n\nStudy 1: the arithmetic (half-life of Adam's second-moment average)")
BATCHES = [1, 3, 12, 48]
print(f"  {'batch':>5} {'steps':>6} {'beta2 fixed':>12} {'half-life (tokens)':>19} {'beta2 for equal tokens':>23} {'half-life':>10}")
for B in BATCHES:
    print(f"  {B:5d} {TOKENS // (B * a.block_size):6d} {a.beta2:12.5f} {half_life_tokens(B, a.beta2):19,.0f} "
          f"{beta2_for(B, 'tokens'):23.5f} {half_life_tokens(B, beta2_for(B, 'tokens')):10,.0f}")
hl_ratio = half_life_tokens(48, a.beta2) / half_life_tokens(1, a.beta2)

print("\nStudy 2: equal token budget, beta2 fixed or matched in tokens (seed %d)" % a.seed)
runs = {}
for B in BATCHES:
    runs[(B, "fixed", a.seed)] = run("beta2 fixed", B, "fixed", a.seed)
    if B == a.base_batch:
        runs[(B, "tokens", a.seed)] = runs[(B, "fixed", a.seed)]       # identical by construction
    else:
        runs[(B, "tokens", a.seed)] = run("beta2 matched in tokens", B, "tokens", a.seed)

print("\nStudy 3: second seed (%d) for batches 3, 12 and 48" % a.seed2)
for B in (3, 12, 48):
    runs[(B, "fixed", a.seed2)] = run("beta2 fixed", B, "fixed", a.seed2)
    if B == a.base_batch:
        runs[(B, "tokens", a.seed2)] = runs[(B, "fixed", a.seed2)]
    else:
        runs[(B, "tokens", a.seed2)] = run("beta2 matched in tokens", B, "tokens", a.seed2)


def v(B, mode, seed=None):
    return runs[(B, mode, a.seed if seed is None else seed)]["val_loss"]


def mean2(B, mode):
    return (v(B, mode, a.seed) + v(B, mode, a.seed2)) / 2


spread_fixed = max(v(B, "fixed") for B in BATCHES) - min(v(B, "fixed") for B in BATCHES)
spread_tokens = max(v(B, "tokens") for B in BATCHES) - min(v(B, "tokens") for B in BATCHES)
seed_diff_12 = abs(v(12, "fixed", a.seed) - v(12, "fixed", a.seed2))
metrics = {
    "half_life_ratio_48_vs_1_fixed_beta2": round(hl_ratio, 1),
    "beta2_tokens": {str(B): round(beta2_for(B, "tokens"), 5) for B in BATCHES},
    "half_life_tokens_fixed_beta2": {str(B): round(half_life_tokens(B, a.beta2)) for B in BATCHES},
    "val_loss_fixed": {str(B): v(B, "fixed") for B in BATCHES},
    "val_loss_tokens": {str(B): v(B, "tokens") for B in BATCHES},
    "val_loss_fixed_seed2": {str(B): v(B, "fixed", a.seed2) for B in (3, 12, 48)},
    "val_loss_tokens_seed2": {str(B): v(B, "tokens", a.seed2) for B in (3, 12, 48)},
    "gain_tokens_minus_fixed": {str(B): round(v(B, "fixed") - v(B, "tokens"), 4) for B in BATCHES},
    "gain_two_seed_mean": {str(B): round(mean2(B, "fixed") - mean2(B, "tokens"), 4) for B in (3, 48)},
    "gain_batch1_tokens_vs_fixed": round(v(1, "fixed") - v(1, "tokens"), 4),
    "gain_batch3_two_seed_mean": round(mean2(3, "fixed") - mean2(3, "tokens"), 4),
    "gain_batch48_two_seed_mean": round(mean2(48, "fixed") - mean2(48, "tokens"), 4),
    "spread_fixed": round(spread_fixed, 4), "spread_tokens": round(spread_tokens, 4),
    "seed_to_seed_diff_batch12": round(seed_diff_12, 4),
    "worst_val_loss": round(max(r["val_loss"] for r in runs.values()), 4),
    "peak_grad_norm_fixed": {str(B): runs[(B, "fixed", a.seed)]["peak_grad_norm"] for B in BATCHES},
    "peak_grad_norm_tokens": {str(B): runs[(B, "tokens", a.seed)]["peak_grad_norm"] for B in BATCHES},
}
print("\n" + json.dumps(metrics, indent=1))
if a.results:
    a.results.write_text(json.dumps({
        "lab": "lab/2026-12-20", "metrics": metrics,
        "config": {k: (str(x) if isinstance(x, Path) else x) for k, x in vars(a).items() if k not in ("results", "data")},
        "curve": [[B, v(B, "fixed"), v(B, "tokens")] for B in BATCHES],
        "curve_columns": ["batch (sequences)", "val loss, beta2 fixed", "val loss, beta2 matched in tokens"],
        "runs": [r for r in runs.values()],
        "environment": {"python": platform.python_version(), "torch": torch.__version__, "platform": platform.platform(),
                        "threads": a.threads, "cpu_count": os.cpu_count()},
    }, indent=1))
