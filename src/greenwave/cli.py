"""Command line: greenwave {run,bench,attacks,export,all}."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .corridor import Corridor
from .sim import DEMANDS, STRATEGIES, Params, run


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="greenwave", description="Secure, queue-aware green corridors for ambulances")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="simulate one ambulance trip")
    r.add_argument("--strategy", choices=STRATEGIES, default="greenwave")
    r.add_argument("--demand", choices=list(DEMANDS), default="peak")
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--attacker", action="store_true", help="inject forged and replayed requests")
    r.add_argument("--events", action="store_true", help="print the event log")

    b = sub.add_parser("bench", help="paired benchmark of all strategies")
    b.add_argument("--seeds", type=int, default=300)
    b.add_argument("--workers", type=int, default=None)

    a = sub.add_parser("attacks", help="security evaluation of the request protocol")
    a.add_argument("--seeds", type=int, default=20)

    sub.add_parser("export", help="write web/data/*.json and results/RESULTS.md")

    al = sub.add_parser("all", help="bench + attacks + export")
    al.add_argument("--seeds", type=int, default=300)
    al.add_argument("--workers", type=int, default=None)

    args = ap.parse_args(argv)

    if args.cmd == "run":
        res = run(
            Corridor.load(),
            Params(demand=DEMANDS[args.demand], strategy=args.strategy, seed=args.seed, attacker=args.attacker),
        )
        print(f"strategy={res.strategy} demand={res.demand} seed={res.seed}")
        print(f"  ambulance trip      {res.amb_time_s:.0f} s  (empty-road time {res.free_time_s:.0f} s)")
        print(f"  stops               {res.stops}")
        print(f"  delay to others     {res.other_delay_veh_h:.2f} vehicle-hours")
        print(f"  junction hold time  {res.preempt_s:.0f} s")
        if args.attacker:
            print(f"  attack requests accepted: {res.attack_accepted}")
        if args.events:
            for e in res.events:
                print(f"  t={e['t']:>5}s  {e.get('j', ''):3s} {e['type']:8s} {e['msg']}")
        return

    from .attacks import evaluate
    from .bench import main_benchmark
    from .export import export_web, write_results_md

    t0 = time.time()
    if args.cmd in ("bench", "all"):
        bench = main_benchmark(seeds=args.seeds, out_dir=Path("results"), workers=args.workers)
        print(json.dumps(bench["summary"], indent=1))
    if args.cmd in ("attacks", "all"):
        atk = evaluate(seeds=getattr(args, "seeds", 20) if args.cmd == "attacks" else 20)
        print(json.dumps({k: v for k, v in atk.items() if k != "attacks"}, indent=1))
    if args.cmd in ("export", "all"):
        print(json.dumps(export_web(), indent=1))
        write_results_md()
        print("wrote results/RESULTS.md and web/data/")
    print(f"done in {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
