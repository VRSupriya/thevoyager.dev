"""Lab, Step 1 (part 7): initialisation and learning rate. How much of "it trains" is decided before step 1?

    python3 run.py                         # ~14 short trainings (~8 min on 4 CPU cores)
    python3 run.py --results results.json  # also write the metrics the pass gates check (expected.json)
    python3 run.py --seed 2                # a second seed: how much do the numbers move?

Same character-level GPT as parts 4-6 (4 layers, 128 wide, 0.8M parameters, 64-character context), no dropout.
Studies:
  1. Loss at step 0 for four initialisations, measured before any training. A model that knows nothing should start
     near ln(V), the loss of a uniform guess. A bad init starts far above it, and the first steps are spent undoing it.
       std0.02       the part-1..6 default: every Linear and Embedding ~ N(0, 0.02^2)
       std0.02+scale as above, and the two residual-stream output projections of each block shrunk by 1/sqrt(2*layers)
                     (the GPT-2 trick: keeps the residual stream's variance from growing with depth)
       std0.5        a "too big" init
       torch default nn.Embedding N(0,1) and nn.Linear Kaiming-uniform, what you get if you write no init code
  2. Learning-rate sweep: the same recipe (warmup, cosine, AdamW, clipping) at six peak learning rates.
  3. The same sweep with clipping off, to see which failures clipping was hiding.
  4. Init x learning rate: does the bad init still train at the best learning rate?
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
p.add_argument("--batch", type=int, default=12)
p.add_argument("--iters", type=int, default=1000)
p.add_argument("--warmup", type=int, default=100)
p.add_argument("--eval_every", type=int, default=250)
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
LN_V = math.log(V)


def get_batch(src):
    ix = torch.randint(len(src) - a.block_size - 1, (a.batch,))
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


def lr_at(step, lr):
    if step < a.warmup:
        return lr * (step + 1) / a.warmup
    progress = (step - a.warmup) / max(1, a.iters - a.warmup)
    return lr * 0.1 + 0.5 * (lr * 0.9) * (1 + math.cos(math.pi * progress))


@torch.no_grad()
def loss_at_init(init):
    torch.manual_seed(a.seed)
    m = GPT(init)
    g = torch.Generator().manual_seed(5)
    losses = []
    for _ in range(a.eval_iters):
        ix = torch.randint(len(val_data) - a.block_size - 1, (a.batch,), generator=g)
        x = torch.stack([val_data[i:i + a.block_size] for i in ix])
        y = torch.stack([val_data[i + 1:i + 1 + a.block_size] for i in ix])
        losses.append(m(x, y)[1].item())
    return sum(losses) / len(losses)


def run(name, init, lr, clip):
    torch.manual_seed(a.seed)
    model = GPT(init)
    decay = [q for q in model.parameters() if q.dim() >= 2]
    no_decay = [q for q in model.parameters() if q.dim() < 2]
    opt = torch.optim.AdamW([{"params": decay, "weight_decay": 0.1}, {"params": no_decay, "weight_decay": 0.0}],
                            lr=lr, betas=(0.9, 0.99))

    @torch.no_grad()
    def evaluate():
        model.eval()
        v = sum(model(*get_batch(val_data))[1].item() for _ in range(a.eval_iters)) / a.eval_iters
        model.train()
        return v

    t0, curve, first_losses, peak_norm, nonfinite = time.time(), [], [], 0.0, False
    for step in range(a.iters + 1):
        if step % a.eval_every == 0 and step > 0:
            curve.append([step, round(evaluate(), 4)])
        if step == a.iters:
            break
        for g in opt.param_groups:
            g["lr"] = lr_at(step, lr)
        _, loss = model(*get_batch(train_data))
        if not math.isfinite(loss.item()):
            nonfinite = True
            break
        if step < 100:
            first_losses.append(loss.item())
        opt.zero_grad(set_to_none=True)
        loss.backward()
        gn = torch.nn.utils.clip_grad_norm_(model.parameters(), clip if clip else 1e9).item()
        if math.isfinite(gn):
            peak_norm = max(peak_norm, gn)
        opt.step()
    final = curve[-1][1] if curve and not nonfinite else float("nan")
    res = {"init": init, "lr": lr, "clip": clip, "val_loss": final, "diverged": nonfinite or not math.isfinite(final),
           "mean_loss_first_100": round(sum(first_losses) / max(1, len(first_losses)), 4), "peak_grad_norm": round(peak_norm, 3),
           "curve": curve, "seconds": round(time.time() - t0, 1)}
    print(f"{name:26s} val {final:7.3f}  first-100 mean {res['mean_loss_first_100']:.3f}  peak grad norm {peak_norm:8.2f}"
          f"{'  DIVERGED' if res['diverged'] else ''}  {res['seconds']:.0f}s", flush=True)
    return res


INITS = ["std0.02", "std0.02+scale", "std0.5", "torch default"]
print(f"vocabulary {V} characters, ln(V) = {LN_V:.3f} nats (loss of a uniform guess)\n\nStudy 1: loss at step 0")
init_loss = {}
for i in INITS:
    init_loss[i] = round(loss_at_init(i), 3)
    print(f"{i:14s} {init_loss[i]:.3f}  ({init_loss[i] - LN_V:+.3f} vs ln V)")

LRS = [1e-4, 3e-4, 1e-3, 3e-3, 1e-2, 3e-2]
print("\nStudy 2: learning-rate sweep, init std0.02, clipping 1.0")
sweep = {lr: run(f"lr {lr:g}", "std0.02", lr, 1.0) for lr in LRS}
print("\nStudy 3: same sweep, clipping off")
sweep_noclip = {lr: run(f"lr {lr:g}, no clip", "std0.02", lr, None) for lr in LRS}
best_lr = min((lr for lr in LRS if not sweep[lr]["diverged"]), key=lambda lr: sweep[lr]["val_loss"])
print(f"\nStudy 4: init x learning rate (best lr from study 2: {best_lr:g})")
init_runs = {i: run(f"{i} @ lr {best_lr:g}", i, best_lr, 1.0) for i in INITS if i != "std0.02"}
init_runs["std0.02"] = sweep[best_lr]


def ok(r):
    return None if r["diverged"] else r["val_loss"]


good = [lr for lr in LRS if not sweep[lr]["diverged"] and sweep[lr]["val_loss"] <= sweep[best_lr]["val_loss"] + 0.1]
metrics = {
    "ln_vocab": round(LN_V, 3),
    "init_loss_std002": init_loss["std0.02"], "init_loss_scaled": init_loss["std0.02+scale"],
    "init_loss_std05": init_loss["std0.5"], "init_loss_torch_default": init_loss["torch default"],
    "best_lr": best_lr, "best_val_loss": sweep[best_lr]["val_loss"],
    "val_loss_by_lr": {f"{lr:g}": ok(sweep[lr]) for lr in LRS},
    "val_loss_by_lr_noclip": {f"{lr:g}": ok(sweep_noclip[lr]) for lr in LRS},
    "peak_grad_norm_by_lr_noclip": {f"{lr:g}": sweep_noclip[lr]["peak_grad_norm"] for lr in LRS},
    "lrs_within_0.1_of_best": len(good), "lr_range_within_0.1_ratio": round(max(good) / min(good), 1),
    "val_loss_std05_at_best_lr": ok(init_runs["std0.5"]), "val_loss_torch_default_at_best_lr": ok(init_runs["torch default"]),
    "val_loss_scaled_at_best_lr": ok(init_runs["std0.02+scale"]),
    "first100_std002": init_runs["std0.02"]["mean_loss_first_100"], "first100_std05": init_runs["std0.5"]["mean_loss_first_100"],
    "first100_torch_default": init_runs["torch default"]["mean_loss_first_100"],
    "n_diverged_noclip": sum(sweep_noclip[lr]["diverged"] for lr in LRS),
    "n_diverged_clip": sum(sweep[lr]["diverged"] for lr in LRS),
}
metrics["slow_lr_penalty"] = round(sweep[1e-4]["val_loss"] - sweep[best_lr]["val_loss"], 4)
metrics["fast_lr_penalty"] = round(sweep[3e-2]["val_loss"] - sweep[best_lr]["val_loss"], 4)
metrics["std05_penalty"] = round(init_runs["std0.5"]["val_loss"] - sweep[best_lr]["val_loss"], 4)
metrics["torch_default_gain"] = round(sweep[best_lr]["val_loss"] - init_runs["torch default"]["val_loss"], 4)
metrics["clip_cost_at_1e-2"] = round(sweep[1e-2]["val_loss"] - sweep_noclip[1e-2]["val_loss"], 4)
metrics["init_gap_std05"] = round(init_loss["std0.5"] - LN_V, 3)
metrics["init_gap_std002"] = round(init_loss["std0.02"] - LN_V, 3)
print(json.dumps(metrics, indent=1))
if a.results:
    a.results.write_text(json.dumps({
        "lab": "lab/2026-12-06", "metrics": metrics,
        "config": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(a).items() if k not in ("results", "data")},
        "curve": [[lr, ok(sweep[lr]), ok(sweep_noclip[lr])] for lr in LRS],
        "curve_columns": ["peak lr", "val loss, clip 1.0", "val loss, no clip"],
        "runs": {"sweep": {f"{k:g}": v for k, v in sweep.items()}, "sweep_noclip": {f"{k:g}": v for k, v in sweep_noclip.items()},
                 "init_runs": init_runs, "init_loss": init_loss},
        "environment": {"python": platform.python_version(), "torch": torch.__version__, "platform": platform.platform(),
                        "threads": a.threads, "cpu_count": os.cpu_count()},
    }, indent=1))
