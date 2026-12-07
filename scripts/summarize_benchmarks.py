"""
scripts/summarize_benchmarks.py   (owner: Person 4)

Reads every result in docs/benchmarks/*.json and prints one table that you can
paste into the design report / README.

    python scripts/summarize_benchmarks.py
"""
import json
from pathlib import Path

folder = Path(__file__).resolve().parent.parent / "docs" / "benchmarks"
rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]

if not rows:
    raise SystemExit("No results yet. Run scripts/benchmark.py first.")

print("| Label | Protocol | Mode | Clients | Lost | Duplicates | Mean ms | Median ms | P95 ms | Msgs/s | Bytes/frame |")
print("|---|---|---|---|---|---|---|---|---|---|---|")
for r in rows:
    lat = r["latency_ms"]
    print(f"| {r['label']} | {r['protocol']} | {r['mode']} | {r['clients']} | {r['lost']} | {r.get('duplicates', 'n/a')} | "
          f"{lat['mean']} | {lat['median']} | {lat['p95']} | {r['throughput_deliveries_per_s']} | "
          f"{r['avg_frame_bytes_received']} |")
