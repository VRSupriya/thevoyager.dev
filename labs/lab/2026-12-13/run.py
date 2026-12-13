"""Lab, Step 1 (part 8): batch size, gradient accumulation and gradient noise.

    python3 run.py                         # ~10 short trainings plus gradient measurements (~8 min on 4 CPU cores)
    python3 run.py --results results.json  # also write the metrics the pass gates check (expected.json)

Same character-level GPT as parts 4-7 (4 layers, 128 wide, 0.8M parameters, 64-character context), no dropout.
Studies:
  1. Gradient accumulation: is 4 micro-batches of 3 sequences the same gradient as one batch of 12? Only if each
     micro-batch loss is divided by 4. We measure both, and the classic bug (forgetting the division).
  2. Gradient noise: how much of a gradient is signal and how much is sampling noise, at step 0 and after training?
     Estimated with the "simple noise scale" of McCandlish et al. (2018), arXiv 1812.06162.
  3. Batch size at an equal token budget: batch 3..48 sequences, steps scaled so every run sees the same tokens,
     once with a fixed peak learning rate and once with the rate scaled by sqrt(batch / 12).
  4. Batch size at an equal number of steps: what extra sequences per step buy when the step count is fixed.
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


def run(name, B, iters, lr):
    torch.manual_seed(a.seed)
    model = init_model()
    decay = [q for q in model.parameters() if q.dim() >= 2]
    no_decay = [q for q in model.parameters() if q.dim() < 2]
    opt = torch.optim.AdamW([{"params": decay, "weight_decay": 0.1}, {"params": no_decay, "weight_decay": 0.0}],
                            lr=lr, betas=(0.9, 0.99))
    warmup, t0, peak, bad = max(10, iters // 10), time.time(), 0.0, False
    for step in range(iters):
        for g in opt.param_groups:
            g["lr"] = lr_at(step, iters, lr, warmup)
        loss = model(*get_batch(train_data, B))[1]
        if not math.isfinite(loss.item()):
            bad = True
            break
        opt.zero_grad(set_to_none=True)
        loss.backward()
        peak = max(peak, torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0).item())
        opt.step()
    val = float("nan") if bad else evaluate(model)
    res = {"batch": B, "iters": iters, "lr": lr, "val_loss": round(val, 4), "tokens": B * iters * a.block_size,
           "peak_grad_norm": round(peak, 3), "seconds": round(time.time() - t0, 1)}
    print(f"{name:34s} batch {B:3d} x {iters:4d} steps  lr {lr:.4f}  val {val:6.3f}  {res['seconds']:.0f}s", flush=True)
    return res, model


print(f"vocabulary {V} characters; token budget {TOKENS:,} ({a.base_batch} sequences x {a.base_iters} steps x "
      f"{a.block_size} tokens)\n\nStudy 1: gradient accumulation")
torch.manual_seed(a.seed)
m = init_model()
x, y = get_batch(train_data, 12)
full = grad_of(m, [(x, y)])
accum = grad_of(m, [(x[i:i + 3], y[i:i + 3]) for i in range(0, 12, 3)])
m.zero_grad(set_to_none=True)
for i in range(0, 12, 3):               # the bug: each micro-batch loss left undivided
    m(x[i:i + 3], y[i:i + 3])[1].backward()
unscaled = torch.cat([q.grad.flatten() for q in m.parameters()])
accum_rel_diff = ((full - accum).abs().max() / full.abs().max()).item()
unscaled_ratio = (unscaled.norm() / full.norm()).item()
print(f"  4 x 3 vs 12: max |difference| / max |gradient| = {accum_rel_diff:.2e}\n"
      f"  4 x 3 without dividing the loss: gradient norm is {unscaled_ratio:.3f}x the full-batch norm")

BIG, SMALL = 96, 3


def noise_scale(model, reps_small=40, reps_big=8):
    g = torch.Generator().manual_seed(11)
    s_small, s_big = sq_norm_at(model, SMALL, reps_small, g), sq_norm_at(model, BIG, reps_big, g)
    g2 = (BIG * s_big - SMALL * s_small) / (BIG - SMALL)      # |true gradient|^2
    noise = (s_small - s_big) / (1 / SMALL - 1 / BIG)          # trace of the per-sequence covariance
    return {"sq_norm_batch3": s_small, "sq_norm_batch96": s_big, "true_sq_norm": g2, "noise": noise,
            "b_noise": noise / g2 if g2 > 0 else float("inf")}


print("\nStudy 3: equal token budget (steps = budget / batch), peak lr fixed vs scaled by sqrt(batch/12)")
BATCHES = [3, 6, 12, 24, 48]
fixed, scaled, trained = {}, {}, None
for B in BATCHES:
    iters = a.base_iters * a.base_batch // B
    fixed[B], mdl = run("fixed lr", B, iters, a.lr)
    if B == a.base_batch:
        trained = mdl
for B in BATCHES:
    if B == a.base_batch:
        scaled[B] = fixed[B]
        continue
    scaled[B], _ = run("lr x sqrt(batch/12)", B, a.base_iters * a.base_batch // B, a.lr * math.sqrt(B / a.base_batch))

print("\nStudy 2: gradient noise scale (batch 3 vs batch 96), at step 0 and after the 12 x 1000 run")
torch.manual_seed(a.seed)
ns_init, ns_trained = noise_scale(init_model()), noise_scale(trained)
for k, v in (("step 0", ns_init), ("trained", ns_trained)):
    print(f"  {k:8s} |g|^2 batch3 {v['sq_norm_batch3']:.3f}  batch96 {v['sq_norm_batch96']:.3f}  "
          f"true |G|^2 {v['true_sq_norm']:.3f}  noise scale {v['b_noise']:.1f} sequences")

print("\nStudy 4: equal steps (1000), batch 3 vs 12 vs 48")
steps_runs = {B: (fixed[B] if B == a.base_batch else None) for B in (3, 12, 48)}
for B in (3, 48):
    steps_runs[B], _ = run("equal steps", B, a.base_iters, a.lr)

best_B = min(BATCHES, key=lambda B: fixed[B]["val_loss"])
best_B_scaled = min(BATCHES, key=lambda B: scaled[B]["val_loss"])
metrics = {
    "token_budget": TOKENS,
    "accum_rel_diff": accum_rel_diff, "unscaled_norm_ratio": round(unscaled_ratio, 3),
    "val_loss_fixed_lr": {str(B): fixed[B]["val_loss"] for B in BATCHES},
    "val_loss_scaled_lr": {str(B): scaled[B]["val_loss"] for B in BATCHES},
    "seconds_fixed_lr": {str(B): fixed[B]["seconds"] for B in BATCHES},
    "peak_grad_norm_fixed_lr": {str(B): fixed[B]["peak_grad_norm"] for B in BATCHES},
    "best_batch_fixed_lr": best_B, "best_batch_scaled_lr": best_B_scaled,
    "spread_fixed_lr": round(max(fixed[B]["val_loss"] for B in BATCHES) - min(fixed[B]["val_loss"] for B in BATCHES), 4),
    "val_loss_equal_steps": {str(B): steps_runs[B]["val_loss"] for B in (3, 12, 48)},
    "equal_steps_gain_48_vs_3": round(steps_runs[3]["val_loss"] - steps_runs[48]["val_loss"], 4),
    "noise_scale_step0": round(ns_init["b_noise"], 1), "noise_scale_trained": round(ns_trained["b_noise"], 1),
    "grad_sq_norm_step0": {"batch3": round(ns_init["sq_norm_batch3"], 4), "batch96": round(ns_init["sq_norm_batch96"], 4)},
    "grad_sq_norm_trained": {"batch3": round(ns_trained["sq_norm_batch3"], 4), "batch96": round(ns_trained["sq_norm_batch96"], 4)},
}
print(json.dumps(metrics, indent=1))
if a.results:
    a.results.write_text(json.dumps({
        "lab": "lab/2026-12-13", "metrics": metrics,
        "config": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(a).items() if k not in ("results", "data")},
        "curve": [[B, fixed[B]["val_loss"], scaled[B]["val_loss"]] for B in BATCHES],
        "curve_columns": ["batch (sequences)", "val loss, fixed lr", "val loss, lr x sqrt(batch/12)"],
        "runs": {"fixed_lr": {str(k): v for k, v in fixed.items()}, "scaled_lr": {str(k): v for k, v in scaled.items()},
                 "equal_steps": {str(k): v for k, v in steps_runs.items()}, "noise_step0": ns_init, "noise_trained": ns_trained},
        "environment": {"python": platform.python_version(), "torch": torch.__version__, "platform": platform.platform(),
                        "threads": a.threads, "cpu_count": os.cpu_count()},
    }, indent=1))
