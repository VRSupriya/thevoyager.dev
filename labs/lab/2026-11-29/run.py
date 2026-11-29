"""Lab, Step 1 (part 6): memorising versus learning. Train the small GPT on too little data, then fix it.

    python3 run.py                         # five trainings (~5 min on 4 CPU cores) and a memorisation probe
    python3 run.py --results results.json  # also write the metrics the pass gates check (expected.json)
    python3 run.py --seed 2                # a second seed: how much do the numbers move?

Runs (same character-level GPT and recipe as parts 4 and 5, plus optional dropout):
  full         all of the training text (1.0M characters), no dropout. The part-4/5 baseline.
  small        only the first 64K characters of it, no dropout: it sees every character ~24 times.
  small+drop   the same 64K characters with dropout 0.2.
  small+wd     the same 64K characters with weight decay 1.0 (10x the baseline's 0.1).
  tiny         only the first 4K characters, no dropout: ~380 passes over the data, enough to memorise it.
Validation is always the same held-out 10% of the text. Studies:
  1. Generalisation gap: train loss versus validation loss over time, and the best step versus the last step.
  2. Memorisation probe: give the model 32 characters taken from its own training data (or from validation), let it
     continue greedily for 32 characters, and count exact reproductions. That is what a training-data extraction
     attack does, at toy scale.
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
p.add_argument("--iters", type=int, default=2000)
p.add_argument("--lr", type=float, default=1e-3)
p.add_argument("--warmup", type=int, default=100)
p.add_argument("--clip", type=float, default=1.0)
p.add_argument("--small_chars", type=int, default=65536, help="size of the small training set")
p.add_argument("--eval_every", type=int, default=250)
p.add_argument("--eval_iters", type=int, default=50)
p.add_argument("--probe", type=int, default=200, help="prefixes per memorisation probe")
p.add_argument("--seed", type=int, default=1337)
p.add_argument("--threads", type=int, default=4)
p.add_argument("--data", type=Path, default=HERE / "input.txt", help="downloaded on first run")
p.add_argument("--results", type=Path, default=None, help="write metrics here (JSON)")
a = p.parse_args()
torch.set_num_threads(a.threads)

# ── Data ─────────────────────────────────────────────────────────────────────
if not a.data.exists():
    urllib.request.urlretrieve(DATA_URL, a.data)
text = a.data.read_text()
chars = sorted(set(text))
V = len(chars)
stoi = {c: i for i, c in enumerate(chars)}
data = torch.tensor([stoi[c] for c in text], dtype=torch.long)
n = int(0.9 * len(data))
full_train, val_data = data[:n], data[n:]
small_train = full_train[:a.small_chars]


def get_batch(src):
    ix = torch.randint(len(src) - a.block_size - 1, (a.batch,))
    x = torch.stack([src[i:i + a.block_size] for i in ix])
    y = torch.stack([src[i + 1:i + 1 + a.block_size] for i in ix])
    return x, y


# ── Model: the part-4 GPT with optional dropout ──────────────────────────────
class Attn(nn.Module):
    def __init__(self, C, H, drop):
        super().__init__()
        self.H = H
        self.qkv, self.proj, self.drop = nn.Linear(C, 3 * C, bias=False), nn.Linear(C, C, bias=False), nn.Dropout(drop)

    def forward(self, x):
        B, T, C = x.shape
        q, k, v = (t.view(B, T, self.H, C // self.H).transpose(1, 2) for t in self.qkv(x).split(C, dim=2))
        y = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        return self.drop(self.proj(y.transpose(1, 2).contiguous().view(B, T, C)))


class Block(nn.Module):
    def __init__(self, C, H, drop):
        super().__init__()
        self.ln1, self.ln2 = nn.LayerNorm(C), nn.LayerNorm(C)
        self.attn = Attn(C, H, drop)
        self.mlp = nn.Sequential(nn.Linear(C, 4 * C), nn.GELU(), nn.Linear(4 * C, C), nn.Dropout(drop))

    def forward(self, x):
        x = x + self.attn(self.ln1(x))
        return x + self.mlp(self.ln2(x))


class GPT(nn.Module):
    def __init__(self, drop):
        super().__init__()
        C = a.n_embd
        self.tok, self.pos, self.drop = nn.Embedding(V, C), nn.Embedding(a.block_size, C), nn.Dropout(drop)
        self.blocks = nn.Sequential(*[Block(C, a.n_head, drop) for _ in range(a.n_layer)])
        self.ln_f, self.head = nn.LayerNorm(C), nn.Linear(C, V, bias=False)
        for m in self.modules():
            if isinstance(m, (nn.Linear, nn.Embedding)):
                nn.init.normal_(m.weight, std=0.02)

    def forward(self, idx, targets=None):
        x = self.drop(self.tok(idx) + self.pos(torch.arange(idx.shape[1])))
        logits = self.head(self.ln_f(self.blocks(x)))
        loss = None if targets is None else F.cross_entropy(logits.reshape(-1, V), targets.reshape(-1))
        return logits, loss


def lr_at(step):
    if step < a.warmup:
        return a.lr * (step + 1) / a.warmup
    progress = (step - a.warmup) / max(1, a.iters - a.warmup)
    return a.lr * 0.1 + 0.5 * (a.lr * 0.9) * (1 + math.cos(math.pi * progress))


@torch.no_grad()
def probe(model, src, label):
    """Prefix of 32 characters from src; greedy-continue 32; share of exact reproductions and of correct characters."""
    g = torch.Generator().manual_seed(7)
    half = a.block_size // 2
    ix = torch.randint(len(src) - a.block_size, (a.probe,), generator=g)
    seqs = torch.stack([src[i:i + a.block_size] for i in ix])
    idx = seqs[:, :half].clone()
    for _ in range(half):
        nxt = model(idx)[0][:, -1].argmax(-1, keepdim=True)
        idx = torch.cat([idx, nxt], dim=1)
    ok = idx[:, half:] == seqs[:, half:]
    return {"exact": round(ok.all(dim=1).float().mean().item(), 4), "char_acc": round(ok.float().mean().item(), 4)}


def run(name, train_src, drop, wd):
    torch.manual_seed(a.seed)
    model = GPT(drop)
    decay = [q for q in model.parameters() if q.dim() >= 2]
    no_decay = [q for q in model.parameters() if q.dim() < 2]
    opt = torch.optim.AdamW([{"params": decay, "weight_decay": wd}, {"params": no_decay, "weight_decay": 0.0}], lr=a.lr, betas=(0.9, 0.99))

    @torch.no_grad()
    def evaluate():
        model.eval()
        out = {"train": sum(model(*get_batch(train_src))[1].item() for _ in range(a.eval_iters)) / a.eval_iters,
               "val": sum(model(*get_batch(val_data))[1].item() for _ in range(a.eval_iters)) / a.eval_iters}
        model.train()
        return out

    t0, curve = time.time(), []
    for step in range(a.iters + 1):
        if step % a.eval_every == 0 and step > 0:
            e = evaluate()
            curve.append([step, round(e["train"], 4), round(e["val"], 4)])
        if step == a.iters:
            break
        for g in opt.param_groups:
            g["lr"] = lr_at(step)
        _, loss = model(*get_batch(train_src))
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), a.clip)
        opt.step()
    model.eval()
    best = min(curve, key=lambda r: r[2])
    res = {"train_loss": curve[-1][1], "val_loss": curve[-1][2], "gap": round(curve[-1][2] - curve[-1][1], 4),
           "best_val": best[2], "best_step": best[0], "curve": curve,
           "probe_train": probe(model, train_src, "train"), "probe_val": probe(model, val_data, "val"),
           "seconds": round(time.time() - t0, 1)}
    print(f"{name:11s} train {res['train_loss']:.3f} val {res['val_loss']:.3f} gap {res['gap']:+.3f} | best val {best[2]:.3f} at step {best[0]} | "
          f"32-char continuation exact: train prefixes {res['probe_train']['exact']:.1%}, val prefixes {res['probe_val']['exact']:.1%} | {res['seconds']:.0f}s")
    return res


runs = {}
for name, src, drop, wd in [("full", full_train, 0.0, 0.1), ("small", small_train, 0.0, 0.1),
                            ("small+drop", small_train, 0.2, 0.1), ("small+wd", small_train, 0.0, 1.0),
                            ("tiny", full_train[:4096], 0.0, 0.1)]:
    runs[name] = run(name, src, drop, wd)

epochs = a.iters * a.batch * a.block_size / a.small_chars
r = runs
metrics = {
    "val_loss_full": r["full"]["val_loss"], "val_loss_small": r["small"]["val_loss"],
    "val_loss_small_drop": r["small+drop"]["val_loss"], "val_loss_small_wd": r["small+wd"]["val_loss"],
    "gap_full": r["full"]["gap"], "gap_small": r["small"]["gap"], "gap_small_drop": r["small+drop"]["gap"],
    "dropout_gain": round(r["small"]["val_loss"] - r["small+drop"]["val_loss"], 4),
    "wd_gain": round(r["small"]["val_loss"] - r["small+wd"]["val_loss"], 4),
    "small_best_step": r["small"]["best_step"], "small_early_stop_gain": round(r["small"]["val_loss"] - r["small"]["best_val"], 4),
    "memorised_train_small": r["small"]["probe_train"]["exact"], "memorised_val_small": r["small"]["probe_val"]["exact"],
    "memorised_train_full": r["full"]["probe_train"]["exact"], "memorised_train_small_drop": r["small+drop"]["probe_train"]["exact"],
    "gap_tiny": r["tiny"]["gap"], "val_loss_tiny": r["tiny"]["val_loss"], "train_loss_tiny": r["tiny"]["train_loss"],
    "memorised_train_tiny": r["tiny"]["probe_train"]["exact"], "memorised_val_tiny": r["tiny"]["probe_val"]["exact"],
    "characc_train_tiny": r["tiny"]["probe_train"]["char_acc"], "characc_val_tiny": r["tiny"]["probe_val"]["char_acc"],
    "characc_train_small": r["small"]["probe_train"]["char_acc"], "characc_val_small": r["small"]["probe_val"]["char_acc"],
    "characc_train_full": r["full"]["probe_train"]["char_acc"], "characc_val_full": r["full"]["probe_val"]["char_acc"],
    "small_epochs": round(epochs, 1),
}
print(json.dumps(metrics, indent=1))
if a.results:
    a.results.write_text(json.dumps({
        "lab": "lab/2026-11-29", "metrics": metrics,
        "config": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(a).items() if k not in ("results", "data")},
        "curve": [[s, r["small"]["curve"][i][1], r["small"]["curve"][i][2], r["small+drop"]["curve"][i][2], r["full"]["curve"][i][2], r["tiny"]["curve"][i][2]]
                  for i, (s, *_ ) in enumerate(r["small"]["curve"])],
        "curve_columns": ["step", "small train", "small val", "small+drop val", "full val", "tiny val"],
        "runs": r,
        "environment": {"python": platform.python_version(), "torch": torch.__version__, "platform": platform.platform(),
                        "threads": a.threads, "cpu_count": os.cpu_count()},
    }, indent=1))
