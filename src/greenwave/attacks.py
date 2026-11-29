"""Attack evaluation for the signed pre-emption protocol.

A legitimate ambulance drives the real corridor (with GPS noise and network latency)
while attackers try twelve different ways to get a green light. We count how many
requests of each kind the junction verifier accepts.
"""

from __future__ import annotations

import json
import random
import statistics as st
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from .corridor import Corridor
from .security import Dispatch, SignedRequest, VehicleCredential, Verifier

AMB_SPEED = 12.5


def _metres_to_deg(m: float) -> float:
    return m / 111_000


def _legit_stream(corridor: Corridor, cred: VehicleCredential, dispatch_id: str, t0_ms: int, rng: random.Random):
    """Yield (receive_time_ms, SignedRequest) for one drive along the corridor."""
    s, t_ms = 0.0, t0_ms
    while s < corridor.length:
        lat, lon, brg = corridor.point_at(s)
        stopped = rng.random() < 0.15  # waiting at a queue now and then
        fix_lat = lat + rng.gauss(0, _metres_to_deg(5))  # one GPS fix per second
        fix_lon = lon + rng.gauss(0, _metres_to_deg(5))
        for j in corridor.junctions:
            if 0 < j.s - s <= 1500:
                req = cred.sign(
                    dispatch_id=dispatch_id,
                    junction_id=j.id,
                    lat=fix_lat,
                    lon=fix_lon,
                    speed_mps=0.0 if stopped else AMB_SPEED + rng.gauss(0, 1),
                    heading_deg=brg + rng.gauss(0, 8),
                    ts_ms=t_ms,
                )
                yield t_ms + rng.randint(40, 900), req
        if not stopped:
            s += AMB_SPEED
        t_ms += 1000


def evaluate(seeds: int = 20, out_dir: Path | None = Path("results")) -> dict:
    corridor = Corridor.load()
    geo = corridor.junction_geo()
    js = corridor.junctions
    rows: dict[str, dict] = {}
    legit_total = legit_ok = 0
    latencies: list[float] = []
    legit_reasons: dict[str, int] = {}

    def tally(name: str, desc: str, decision, expect_reject: bool = True) -> None:
        r = rows.setdefault(name, {"description": desc, "attempts": 0, "accepted": 0, "reasons": {}})
        r["attempts"] += 1
        r["accepted"] += int(decision.accepted)
        r["reasons"][decision.reason.value] = r["reasons"].get(decision.reason.value, 0) + 1
        r["expected"] = "reject" if expect_reject else "accept (residual risk)"
        if name.startswith("A11"):
            r["expected"] = f"at most {int(v.cfg.max_rate_per_s)} per second"

    for seed in range(seeds):
        rng = random.Random(seed)
        v = Verifier(geo)
        amb = VehicleCredential.generate("UP14-AMB-108-0042")
        other_amb = VehicleCredential.generate("UP14-AMB-108-0077")
        revoked = VehicleCredential.generate("UP14-AMB-108-0013")
        for c in (amb, other_amb, revoked):
            v.register(c.vehicle_id, c.public_key())
        v.revoke(revoked.vehicle_id)
        t0 = 1_700_000_000_000 + seed * 10_000_000
        route_ids = tuple(j.id for j in js[:3])  # this dispatch only covers J1-J3
        v.open_dispatch(Dispatch("CAD-1", amb.vehicle_id, route_ids, t0 - 60_000, t0 + 3_600_000))
        # a second, genuinely dispatched ambulance whose unit misbehaves (flooding)
        v.open_dispatch(Dispatch("CAD-2", other_amb.vehicle_id, (js[2].id,), t0 - 60_000, t0 + 3_600_000))

        legit = list(_legit_stream(corridor, amb, "CAD-1", t0, rng))
        legit = [(t, r) for t, r in legit if r.request.junction_id in route_ids]
        captured = [r for _, r in legit]
        clone = VehicleCredential(amb.vehicle_id, amb.private_key, seq=10**6)  # cloned on-board unit
        forger = VehicleCredential.generate(amb.vehicle_id)  # attacker's own key, real vehicle's ID
        stranger = VehicleCredential.generate("DL3C-PRIVATE-CAR")
        j3 = js[2]
        lat3, lon3, brg3 = corridor.point_at(j3.s - 150)

        attacks: list[tuple[int, str, str, SignedRequest, bool]] = []
        for _ in range(30):
            ta = t0 + rng.randint(0, 250_000)
            common: dict[str, Any] = {"lat": lat3, "lon": lon3, "speed_mps": 12.0, "heading_deg": brg3, "ts_ms": ta}
            attacks.append(
                (
                    ta,
                    "A1 forged signature",
                    "Attacker's own key, claims a real ambulance ID",
                    forger.sign(dispatch_id="CAD-1", junction_id=j3.id, **common),
                    True,
                )
            )
            attacks.append(
                (
                    ta,
                    "A2 unknown vehicle",
                    "Home-made device, ID not in the registry",
                    stranger.sign(dispatch_id="CAD-1", junction_id=j3.id, **common),
                    True,
                )
            )
            cap = rng.choice(captured)
            attacks.append(
                (
                    cap.request.ts_ms + rng.randint(1_000, 2_500),
                    "A3 instant replay",
                    "Re-send a captured request 1-2.5 s later",
                    cap,
                    True,
                )
            )
            attacks.append(
                (
                    cap.request.ts_ms + 600_000,
                    "A4 late replay",
                    "Re-send a captured request 10 minutes later",
                    cap,
                    True,
                )
            )
            tampered = SignedRequest(
                replace(cap.request, junction_id=js[1].id if cap.request.junction_id != js[1].id else js[0].id),
                cap.signature,
            )
            attacks.append(
                (
                    cap.request.ts_ms + 500,
                    "A5 tampered request",
                    "Captured request with the junction changed",
                    tampered,
                    True,
                )
            )
            attacks.append(
                (
                    ta,
                    "A6 revoked unit",
                    "Valid signature from a revoked (lost/stolen) unit",
                    revoked.sign(dispatch_id="CAD-1", junction_id=j3.id, **common),
                    True,
                )
            )
            attacks.append(
                (
                    ta,
                    "A7 cloned unit, no dispatch",
                    "Cloned key used by an ambulance with no open case",
                    other_amb.sign(dispatch_id="CAD-9", junction_id=j3.id, **common),
                    True,
                )
            )
            lat5, lon5, brg5 = corridor.point_at(js[4].s - 150)
            attacks.append(
                (
                    ta,
                    "A8 off-route junction",
                    "Real ambulance asks for a junction not on its route",
                    clone.sign(
                        dispatch_id="CAD-1",
                        junction_id=js[4].id,
                        lat=lat5,
                        lon=lon5,
                        speed_mps=12.0,
                        heading_deg=brg5,
                        ts_ms=ta,
                    ),
                    True,
                )
            )
            far_lat, far_lon = lat3 + _metres_to_deg(3000), lon3
            attacks.append(
                (
                    ta,
                    "A9 cloned unit, elsewhere in the city",
                    "Cloned key used 3 km away while the real ambulance drives",
                    clone.sign(
                        dispatch_id="CAD-1",
                        junction_id=j3.id,
                        lat=far_lat,
                        lon=far_lon,
                        speed_mps=12.0,
                        heading_deg=brg3,
                        ts_ms=ta,
                    ),
                    True,
                )
            )
            side_lat, side_lon = j3.lat + _metres_to_deg(120) * 0.7, j3.lon + _metres_to_deg(120) * 0.7
            attacks.append(
                (
                    ta,
                    "A10 wrong approach",
                    "Request from the cross street / far side of the junction",
                    clone.sign(
                        dispatch_id="CAD-1",
                        junction_id=j3.id,
                        lat=side_lat,
                        lon=side_lon,
                        speed_mps=10.0,
                        heading_deg=(brg3 + 90) % 360,
                        ts_ms=ta,
                    ),
                    True,
                )
            )
        flood_t = t0 + 120_000
        for k in range(50):
            attacks.append(
                (
                    flood_t + k * 20,
                    "A11 flooding",
                    "50 requests in one second from one valid unit",
                    other_amb.sign(
                        dispatch_id="CAD-2",
                        junction_id=j3.id,
                        lat=lat3,
                        lon=lon3,
                        speed_mps=12.0,
                        heading_deg=brg3,
                        ts_ms=flood_t + k * 20,
                    ),
                    True,
                )
            )
        # residual risk: a cloned unit driving right next to the real ambulance
        for t, r in legit[10:40:3]:
            q = r.request
            attacks.append(
                (
                    t + 300,
                    "R1 cloned unit beside the real ambulance",
                    "Cloned key at the ambulance's own position (needs physical proximity)",
                    clone.sign(
                        dispatch_id="CAD-1",
                        junction_id=q.junction_id,
                        lat=q.lat,
                        lon=q.lon,
                        speed_mps=q.speed_mps,
                        heading_deg=q.heading_deg,
                        ts_ms=q.ts_ms + 300,
                    ),
                    False,
                )
            )

        events = [(t, "legit", "", r, False) for t, r in legit] + attacks
        events.sort(key=lambda e: e[0])
        for t, name, desc, req, expect_reject in events:
            t_start = time.perf_counter()
            d = v.verify(req, t)
            latencies.append((time.perf_counter() - t_start) * 1e6)
            if name == "legit":
                legit_total += 1
                legit_ok += int(d.accepted)
                if not d.accepted:
                    legit_reasons[d.reason.value] = legit_reasons.get(d.reason.value, 0) + 1
            else:
                tally(name, desc, d, expect_reject)
        assert v.audit.verify_chain()

    result = {
        "seeds": seeds,
        "legit": {
            "requests": legit_total,
            "accepted": legit_ok,
            "acceptance_rate": round(legit_ok / legit_total, 4),
            "rejected_because": legit_reasons,
        },
        "verify_latency_us": {
            "median": round(st.median(latencies), 1),
            "p99": round(sorted(latencies)[int(0.99 * len(latencies))], 1),
        },
        "attacks": dict(
            sorted(rows.items(), key=lambda kv: (kv[0][0], int("".join(c for c in kv[0].split()[0] if c.isdigit()))))
        ),
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "attacks.json").write_text(json.dumps(result, indent=1))
    return result
