"""Benchmark: every strategy on the same traffic (paired seeds) at three demand levels."""

from __future__ import annotations

import json
import math
import random
import statistics as st
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from .corridor import Corridor
from .sim import DEMANDS, STRATEGIES, Params, Result, run

_CORRIDOR: Corridor | None = None


def _init() -> None:
    global _CORRIDOR
    _CORRIDOR = Corridor.load()


def _one(p: Params) -> dict:
    assert _CORRIDOR is not None
    r: Result = run(_CORRIDOR, p)
    return {
        "strategy": r.strategy,
        "demand": r.demand,
        "seed": r.seed,
        "amb_time_s": r.amb_time_s,
        "signal_delay_s": r.amb_time_s - r.free_time_s,
        "stops": r.stops,
        "other_delay_veh_h": r.other_delay_veh_h,
        "cross_delay_veh_h": r.cross_delay_veh_h,
        "preempt_s": r.preempt_s,
        "rejected": r.rejected,
        "requests": r.requests,
    }


def _ci95(xs: list[float], n_boot: int = 2000, seed: int = 0) -> tuple[float, float]:
    rng = random.Random(seed)
    means = sorted(st.fmean(rng.choices(xs, k=len(xs))) for _ in range(n_boot))
    return means[int(0.025 * n_boot)], means[int(0.975 * n_boot)]


def _pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def summarise(rows: list[dict]) -> dict:
    out: dict = {}
    by: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        by.setdefault((r["demand"], r["strategy"]), []).append(r)
    for demand in DEMANDS:
        base = {r["seed"]: r for r in by.get((demand, "none"), [])}
        out[demand] = {}
        for strat in STRATEGIES:
            rs = by.get((demand, strat))
            if not rs:
                continue
            amb = [r["amb_time_s"] for r in rs]
            delay = [r["signal_delay_s"] for r in rs]
            extra = [r["other_delay_veh_h"] - base[r["seed"]]["other_delay_veh_h"] for r in rs if r["seed"] in base]
            out[demand][strat] = {
                "runs": len(rs),
                "amb_time_mean_s": round(st.fmean(amb), 1),
                "amb_time_p90_s": round(_pct(amb, 0.9), 1),
                "signal_delay_mean_s": round(st.fmean(delay), 1),
                "signal_delay_ci95": [round(x, 1) for x in _ci95(delay)],
                "stops_mean": round(st.fmean(r["stops"] for r in rs), 2),
                "extra_delay_others_veh_h": round(st.fmean(extra), 2) if extra else None,
                "extra_delay_others_ci95": [round(x, 2) for x in _ci95(extra)] if extra else None,
                "junction_hold_s": round(st.fmean(r["preempt_s"] for r in rs), 1),
                "legit_requests": sum(r["requests"] for r in rs),
                "legit_rejected": sum(r["rejected"] for r in rs),
            }
    return out


def run_grid(params: list[Params], workers: int | None = None) -> list[dict]:
    with ProcessPoolExecutor(max_workers=workers, initializer=_init) as ex:
        return list(ex.map(_one, params, chunksize=8))


def main_benchmark(seeds: int = 300, out_dir: Path = Path("results"), workers: int | None = None) -> dict:
    grid = [
        Params(demand=DEMANDS[d], strategy=s, seed=seed) for d in DEMANDS for s in STRATEGIES for seed in range(seeds)
    ]
    rows = run_grid(grid, workers)
    summary = summarise(rows)

    # Sensitivity at peak demand (signing turned off for speed; it does not change traffic outcomes).
    sens: dict = {}
    base = Params(demand=DEMANDS["peak"], secure=False)
    variants: dict[str, dict[str, Any]] = {
        "peak, yield_frac=0.2 (traffic barely makes way)": {"yield_frac": 0.2},
        "peak, yield_frac=0.8 (traffic makes way well)": {"yield_frac": 0.8},
        "heavy, yield_frac=0.2": {"yield_frac": 0.2, "demand": DEMANDS["heavy"]},
        "heavy, queue estimate error 0%": {"queue_est_noise": 0.0, "demand": DEMANDS["heavy"]},
        "heavy, queue estimate error 50%": {"queue_est_noise": 0.5, "demand": DEMANDS["heavy"]},
        "heavy, queue estimate error 100%": {"queue_est_noise": 1.0, "demand": DEMANDS["heavy"]},
    }
    n_sens = max(50, seeds // 3)
    for label, kw in variants.items():
        strategies = ("none", "geofence", "greenwave")
        g = [replace(base, strategy=s, seed=seed, **kw) for s in strategies for seed in range(n_sens)]
        sm = summarise(run_grid(g, workers))
        demand = kw.get("demand", DEMANDS["peak"]).name
        keep = ("signal_delay_mean_s", "extra_delay_others_veh_h")
        sens[label] = {k: {m: v[m] for m in keep} for k, v in sm[demand].items()}
    # Can a bigger or smaller fixed radius do as well? (tuned for one demand level, wrong for another)
    for demand in ("peak", "heavy"):
        for radius in (150.0, 400.0, 600.0, 800.0):
            g = [
                replace(base, demand=DEMANDS[demand], strategy=s, seed=seed, geofence_m=radius)
                for s in ("none", "geofence")
                for seed in range(n_sens)
            ]
            sm = summarise(run_grid(g, workers))[demand]
            sens[f"{demand}, geofence radius {radius:.0f} m"] = {
                "geofence": {m: sm["geofence"][m] for m in ("signal_delay_mean_s", "extra_delay_others_veh_h")}
            }

    result = {"seeds": seeds, "summary": summary, "sensitivity": sens}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "benchmark.json").write_text(json.dumps(result, indent=1))
    return result
