"""Model use, time and cost per run, from the traces every run already writes (storage/**/trace.jsonl, one 'llm reply' event per call).

    ..\\.venv\\Scripts\\python scripts\\usage_report.py [--last 20] [--price-in 3.0 --price-out 15.0] [--csv out.csv]

Per run: model calls (and how many the cache answered), tokens in / out / thinking, seconds spent waiting for the model, the run's
wall time, and an estimated cost when prices per million tokens are given (thinking tokens are billed as output). Totals at the end."""
import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]                                  # the repository root: storage/ lives there


def runs(storage: Path):
    for f in storage.rglob("trace.jsonl"):
        calls = cached = t_in = t_out = t_think = 0
        model_s = wall = 0.0
        models = set()
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            wall = max(wall, float(e.get("t") or 0))
            if e.get("stage") == "llm" and e.get("event") == "reply":
                calls += 1
                cached += bool(e.get("cached"))
                t_in += int(e.get("tokens_in") or 0)
                t_out += int(e.get("tokens_out") or 0)
                t_think += int(e.get("tokens_thought") or 0)
                model_s += float(e.get("seconds") or 0)
                models.add(e.get("model") or "?")
        yield {"run": str(f.parent.relative_to(storage)), "modified": f.stat().st_mtime, "calls": calls, "cached": cached,
               "tokens_in": t_in, "tokens_out": t_out, "tokens_thought": t_think, "model_s": round(model_s, 1), "wall_s": round(wall, 1),
               "models": ", ".join(sorted(models))}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--storage", type=Path, default=ROOT / "storage")
    ap.add_argument("--last", type=int, default=20, help="the most recent N runs that called a model (0 = all)")
    ap.add_argument("--price-in", type=float, default=None, help="price per million input tokens")
    ap.add_argument("--price-out", type=float, default=None, help="price per million output tokens (thinking counted as output)")
    ap.add_argument("--csv", type=Path, default=None, help="also write every row to this CSV file")
    a = ap.parse_args()
    if not a.storage.is_dir():
        sys.exit(f"no storage folder at {a.storage}")
    rows = sorted((r for r in runs(a.storage) if r["calls"]), key=lambda r: r["modified"], reverse=True)
    rows = rows[: a.last] if a.last else rows
    priced = a.price_in is not None and a.price_out is not None
    for r in rows:
        if priced:
            r["cost"] = round((r["tokens_in"] * a.price_in + (r["tokens_out"] + r["tokens_thought"]) * a.price_out) / 1e6, 4)
    head = f"{'run':44} {'calls':>5} {'cache':>5} {'tok in':>9} {'tok out':>8} {'think':>8} {'model s':>8} {'wall s':>7}" + (f" {'cost':>8}" if priced else "")
    print(head)
    for r in rows:
        print(f"{r['run'][-44:]:44} {r['calls']:>5} {r['cached']:>5} {r['tokens_in']:>9} {r['tokens_out']:>8} {r['tokens_thought']:>8} "
              f"{r['model_s']:>8} {r['wall_s']:>7}" + (f" {r['cost']:>8.4f}" if priced else ""))
    tot = {k: sum(r[k] for r in rows) for k in ("calls", "cached", "tokens_in", "tokens_out", "tokens_thought", "model_s", "wall_s")}
    print(f"{'TOTAL (' + str(len(rows)) + ' runs)':44} {tot['calls']:>5} {tot['cached']:>5} {tot['tokens_in']:>9} {tot['tokens_out']:>8} "
          f"{tot['tokens_thought']:>8} {round(tot['model_s'], 1):>8} {round(tot['wall_s'], 1):>7}"
          + (f" {sum(r['cost'] for r in rows):>8.4f}" if priced else ""))
    if rows and not priced:
        print("(add --price-in and --price-out, per million tokens, for a cost estimate)")
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as h:
            w = csv.DictWriter(h, fieldnames=list(rows[0]) if rows else ["run"])
            w.writeheader()
            w.writerows(rows)
        print("written:", a.csv)


if __name__ == "__main__":
    main()
