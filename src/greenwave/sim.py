"""Mesoscopic corridor simulation: queues at each junction, one ambulance, four strategies.

Model (1-second steps):
* Each junction has three approaches: MAIN (the ambulance's direction of GT Road),
  OPP (the other direction, served in the same phase) and CROSS (the side street).
* Arrivals are Poisson in PCU (passenger car units). MAIN arrivals at junction i>1 are
  the vehicles released by junction i-1 (after the free-flow travel time) plus side
  inflow, so platoons and spill-over between closely spaced junctions are captured.
* A queue discharges at saturation flow once the green has run past the start-up loss.
* The ambulance cruises at `amb_speed`. If it meets a queue it joins it; in Indian
  mixed traffic part of the queue squeezes aside, modelled by `yield_frac` (the share
  of queued vehicles the ambulance can get past). It never runs a red.

Strategies:
* none      - status quo: fixed-time signals, no pre-emption.
* geofence  - today's automated green corridors: switch to green when the ambulance is
              within a fixed radius (250 m by default) of the junction.
* greenwave - this project: switch when the ambulance's ETA drops below the time the
              junction needs to show green AND flush the queue in front of it.
* manual    - police-run corridor: every junction on the route held green from dispatch
              until the ambulance has passed (upper bound for the ambulance, worst for
              everyone else).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from .corridor import Corridor
from .security import Dispatch, VehicleCredential, Verifier
from .signals import CROSS, MAIN, SignalController, Timing, webster_plan

STRATEGIES = ("none", "geofence", "greenwave", "manual")


@dataclass(frozen=True)
class Demand:
    name: str
    main_pcu_h: float  # per direction of GT Road
    cross_pcu_h: float  # side street, both directions combined


DEMANDS = {
    "offpeak": Demand("offpeak", 1100, 450),
    "peak": Demand("peak", 1700, 650),
    "heavy": Demand("heavy", 2100, 800),
}


@dataclass
class Params:
    demand: Demand = DEMANDS["peak"]
    strategy: str = "greenwave"
    seed: int = 0
    sat_flow_per_lane: float = 1800.0  # PCU/h/lane
    free_speed: float = 11.0  # m/s, general traffic (GT Road limit 40 km/h)
    amb_speed: float = 12.5  # m/s (45 km/h)
    pcu_spacing: float = 6.5  # metres of queue per PCU per lane
    yield_frac: float = 0.5  # share of a queue the ambulance gets past
    through_frac: float = 0.85  # share of upstream MAIN flow that continues to the next junction
    geofence_m: float = 250.0
    request_range_m: float = 1500.0
    queue_est_noise: float = 0.2  # relative error of the junction's queue estimate
    margin_s: float = 4.0
    max_lead_s: float = 60.0  # never ask for more than a minute of advance green
    max_extend_s: float = 60.0  # longest green extension granted (tuned on seeds 1000-1079, not the test seeds)
    max_hold_s: float = 150.0
    warmup_s: int = 900
    tail_s: int = 300  # keep simulating after arrival to measure recovery
    secure: bool = True  # route requests through the signed-request verifier
    attacker: bool = False  # inject forged/replayed requests during the run
    record: bool = False  # keep a per-second trace for the dashboard


@dataclass
class Approach:
    lanes: int
    rate_pcu_s: float
    sat_pcu_s: float
    queue: int = 0
    credit: float = 0.0
    delay_veh_s: float = 0.0

    def discharge(self, green: bool, green_elapsed: float, startup_lost: float) -> int:
        if not green or green_elapsed < startup_lost or self.queue == 0:
            self.credit = 0.0
            return 0
        self.credit += self.sat_pcu_s
        n = min(self.queue, int(self.credit))
        self.credit -= n
        self.queue -= n
        return n


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


@dataclass
class Result:
    strategy: str
    demand: str
    seed: int
    amb_time_s: float
    free_time_s: float
    stops: int
    queued_s: float  # seconds spent in (or creeping with) a queue
    other_delay_veh_h: float  # total queueing delay of all other vehicles in the window
    cross_delay_veh_h: float
    max_cross_queue: int
    preempt_s: float  # total seconds junctions spent held for the ambulance
    requests: int = 0
    rejected: int = 0
    attack_accepted: int = 0
    trace: dict | None = None
    events: list = field(default_factory=list)


def run(corridor: Corridor, p: Params) -> Result:
    if p.strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {p.strategy!r}")
    rng = random.Random(p.seed)  # traffic: identical across strategies for a given seed
    est_rng = random.Random(p.seed * 7919 + 1)  # estimator noise
    timing = Timing()
    js = corridor.junctions
    n = len(js)

    sat_lane = p.sat_flow_per_lane / 3600
    main_lanes = js[0].main_lanes
    cross_lanes = js[0].cross_lanes
    y_main = p.demand.main_pcu_h / (p.sat_flow_per_lane * main_lanes)
    y_cross = p.demand.cross_pcu_h / (p.sat_flow_per_lane * cross_lanes)
    plan = webster_plan(y_main, y_cross, timing)

    ctrls = [SignalController(plan, rng.randrange(plan.cycle), timing) for _ in js]
    for c in ctrls:
        c.sync(0)
    lam_main, lam_cross = p.demand.main_pcu_h / 3600, p.demand.cross_pcu_h / 3600
    main = [Approach(j.main_lanes, lam_main, sat_lane * j.main_lanes) for j in js]
    opp = [Approach(j.main_lanes, lam_main, sat_lane * j.main_lanes) for j in js]
    cross = [Approach(j.cross_lanes, lam_cross, sat_lane * j.cross_lanes) for j in js]
    # vehicles in transit between junctions: arrival time -> count
    transit: list[dict[int, int]] = [{} for _ in js]
    travel = [max(1, round((js[i].s - js[i - 1].s) / p.free_speed)) if i else 0 for i in range(n)]

    t_entry = p.warmup_s + rng.randrange(plan.cycle)
    free_time = corridor.length / p.amb_speed

    # --- security setup -----------------------------------------------------
    geo = corridor.junction_geo()
    verifier = Verifier(geo)
    cred = VehicleCredential.generate("UP14-AMB-108-0042")
    verifier.register(cred.vehicle_id, cred.public_key())
    dispatch_id = f"CAD-{p.seed:06d}"
    verifier.open_dispatch(
        Dispatch(dispatch_id, cred.vehicle_id, tuple(j.id for j in js), t_entry * 1000 - 60_000, 10**12)
    )
    captured: list = []  # legit requests an eavesdropper recorded (for replay)
    stolen_free = VehicleCredential.generate(cred.vehicle_id)  # attacker's own key, same claimed ID

    # --- state ---------------------------------------------------------------
    amb_s: float | None = None
    amb_mode = "waiting"
    amb_jidx = -1
    amb_ahead = 0.0
    amb_arrive: float | None = None
    stops = 0
    stopped = 0.0
    holding = [False] * n
    timed_out = [False] * n
    split_credit = [0.0] * n
    passed = [False] * n
    preempt_s = 0.0
    other_delay = 0.0
    cross_delay = 0.0
    max_cq = 0
    requests = rejected = attack_accepted = 0
    events: list[dict] = []
    trace: dict | None = {"t": [], "amb_s": [], "sig": [], "q": [], "hold": []} if p.record else None
    verified_pos: list[float | None] = [None] * n  # last authenticated ambulance position per junction
    t_end = 10**9
    t = 0

    def queue_back(i: int) -> float:
        return js[i].s - main[i].queue * p.pcu_spacing / main[i].lanes

    while t < t_end and t < t_entry + 3600:
        # 1. arrivals (always drawn in the same order -> paired comparisons across strategies)
        for i in range(n):
            if i == 0:
                main[i].queue += _poisson(rng, lam_main)
            else:
                main[i].queue += transit[i].pop(t, 0) + _poisson(rng, lam_main * (1 - p.through_frac))
            opp[i].queue += _poisson(rng, lam_main)
            cross[i].queue += _poisson(rng, lam_cross)

        # 2. ambulance enters
        if amb_mode == "waiting" and t >= t_entry:
            amb_s, amb_mode = 0.0, "moving"
            events.append({"t": t, "type": "dispatch", "msg": f"Ambulance {cred.vehicle_id} leaves Lal Kuan"})
            if p.strategy == "manual":
                for i in range(n):
                    ctrls[i].preempt(t)
                    holding[i] = True

        # 3. ambulance broadcasts signed requests to the next junctions in range
        if amb_mode in ("moving", "queued") and amb_s is not None and p.strategy in ("geofence", "greenwave"):
            lat, lon, brg = corridor.point_at(amb_s)
            gps_lat = lat + est_rng.gauss(0, 4e-5)  # one GPS fix per second, ~4 m noise
            gps_lon = lon + est_rng.gauss(0, 4e-5)
            speed = p.amb_speed if amb_mode == "moving" else 0.0
            for i in range(n):
                if passed[i] or js[i].s - amb_s > p.request_range_m:
                    continue
                requests += 1
                if p.secure:
                    sreq = cred.sign(
                        dispatch_id=dispatch_id,
                        junction_id=js[i].id,
                        lat=gps_lat,
                        lon=gps_lon,
                        speed_mps=speed,
                        heading_deg=brg,
                        ts_ms=t * 1000,
                    )
                    if len(captured) < 50:
                        captured.append(sreq)
                    d = verifier.verify(sreq, t * 1000 + est_rng.randint(50, 400))
                    if d.accepted:
                        verified_pos[i] = amb_s
                    else:
                        rejected += 1
                        events.append({"t": t, "type": "reject", "j": js[i].id, "msg": d.reason.value})
                else:
                    verified_pos[i] = amb_s

        # 3b. attacker: forged requests with a home-made key, and replays of captured ones
        if p.attacker and p.secure and t % 2 == 0 and t >= t_entry - 400:
            atk_j = js[min(2, n - 1)]
            lat, lon, brg = corridor.point_at(atk_j.s - 120)
            forged = stolen_free.sign(
                dispatch_id=dispatch_id,
                junction_id=atk_j.id,
                lat=lat,
                lon=lon,
                speed_mps=12.0,
                heading_deg=brg,
                ts_ms=t * 1000,
            )
            attempts = [("forged signature", forged)]
            if captured:
                attempts.append(("replayed request", captured[(t // 2) % len(captured)]))
            for label, a in attempts:
                d = verifier.verify(a, t * 1000)
                if d.accepted:
                    attack_accepted += 1
                if t % 20 == 0:
                    events.append(
                        {"t": t, "type": "attack", "j": a.request.junction_id, "msg": f"{label}: {d.reason.value}"}
                    )

        # 4. pre-emption decisions
        for i in range(n):
            c = ctrls[i]
            if passed[i]:
                continue
            vpos = verified_pos[i]
            if p.strategy in ("geofence", "greenwave") and vpos is not None:
                dist = js[i].s - vpos
                trigger = False
                if p.strategy == "geofence":
                    trigger = 0 <= dist <= p.geofence_m
                else:
                    # Queue the junction expects when green starts (detector estimate + arrivals
                    # during the switch), then the time to flush it before the ambulance arrives.
                    noise = 1 + est_rng.uniform(-p.queue_est_noise, p.queue_est_noise)
                    switch = c.time_to_main_green()
                    q_hat = max(0.0, main[i].queue * noise + lam_main * switch)
                    flush = timing.startup_lost + q_hat / main[i].sat_pcu_s
                    lead = min(p.max_lead_s, switch + flush + p.margin_s)
                    eta = dist / p.amb_speed
                    if c.is_green(MAIN):
                        # Green extension: hold the current green only if it would end
                        # before the ambulance (and the queue in front of it) gets through.
                        pass_time = max(eta, main[i].queue * noise / main[i].sat_pcu_s)
                        trigger = eta <= p.max_extend_s and c.main_green_left(t) < pass_time + p.margin_s
                    else:
                        trigger = eta <= lead
                if trigger and not holding[i] and not timed_out[i]:
                    action = "holding green" if c.is_green(MAIN) else "switching to green"
                    c.preempt(t)
                    holding[i] = True
                    events.append(
                        {"t": t, "type": "preempt", "j": js[i].id, "msg": f"{action}, ambulance {dist:.0f} m out"}
                    )
            if (
                p.strategy != "manual"
                and holding[i]
                and c.preempted_since is not None
                and t - c.preempted_since > p.max_hold_s
            ):
                c.release()
                holding[i] = False
                timed_out[i] = True
                events.append({"t": t, "type": "timeout", "j": js[i].id, "msg": "hold timed out"})

        # 5. signals advance, queues discharge
        for i in range(n):
            ctrls[i].step(t)
            c = ctrls[i]
            out = main[i].discharge(c.is_green(MAIN), c.green_elapsed(), timing.startup_lost)
            opp[i].discharge(c.is_green(MAIN), c.green_elapsed(), timing.startup_lost)
            cross[i].discharge(c.is_green(CROSS), c.green_elapsed(), timing.startup_lost)
            if i + 1 < n and out:
                split_credit[i] += out * p.through_frac
                through = int(split_credit[i])
                split_credit[i] -= through
                arr = t + travel[i + 1]
                transit[i + 1][arr] = transit[i + 1].get(arr, 0) + through
            if holding[i]:
                preempt_s += 1
            if amb_mode == "queued" and amb_jidx == i:
                amb_ahead -= out

        # 6. ambulance moves
        if amb_mode == "moving" and amb_s is not None:
            nxt = next((i for i in range(n) if not passed[i]), None)
            target = amb_s + p.amb_speed
            if nxt is not None and target >= queue_back(nxt) - 1:
                c = ctrls[nxt]
                if main[nxt].queue == 0 and c.is_green(MAIN):
                    amb_s = min(target, corridor.length)
                    if amb_s >= js[nxt].s:
                        passed[nxt] = True
                else:
                    amb_s = max(amb_s, queue_back(nxt))
                    amb_mode, amb_jidx = "queued", nxt
                    amb_ahead = (1 - p.yield_frac) * main[nxt].queue
                    stops += 1
            else:
                amb_s = min(target, corridor.length)
        elif amb_mode == "queued" and amb_s is not None:
            stopped += 1
            i = amb_jidx
            # creep forward (never faster than the ambulance can drive) as the queue ahead clears
            slot = js[i].s - max(0.0, amb_ahead) * p.pcu_spacing / main[i].lanes
            amb_s = max(amb_s, min(slot, amb_s + p.amb_speed))
            if amb_ahead <= 0 and ctrls[i].is_green(MAIN) and amb_s >= js[i].s - p.amb_speed:
                amb_mode, amb_s, passed[i] = "moving", js[i].s + 1, True

        # junctions the ambulance has cleared go back to normal (with recovery for the side street)
        for i in range(n):
            if passed[i] and holding[i]:
                ctrls[i].release()
                holding[i] = False
                events.append(
                    {"t": t, "type": "release", "j": js[i].id, "msg": "ambulance through, side street recovers"}
                )

        if amb_s is not None and amb_arrive is None and amb_s >= corridor.length - 0.5:
            amb_arrive = t + 1
            amb_mode = "arrived"
            t_end = t + p.tail_s
            events.append({"t": t, "type": "arrive", "msg": "Ambulance at District MMG Hospital"})

        # 7. delay bookkeeping (window: from ambulance entry to end of tail)
        if t >= t_entry:
            q_other = sum(a.queue for a in main) + sum(a.queue for a in opp) + sum(a.queue for a in cross)
            other_delay += q_other
            cross_delay += sum(a.queue for a in cross)
            max_cq = max(max_cq, max(a.queue for a in cross))

        if trace is not None and t >= t_entry - 60:
            trace["t"].append(t - t_entry)
            trace["amb_s"].append(None if amb_s is None else round(amb_s, 1))
            trace["sig"].append("".join(c.colour(MAIN) + c.colour(CROSS) for c in ctrls))
            trace["q"].append([[main[i].queue, cross[i].queue] for i in range(n)])
            trace["hold"].append("".join("1" if h else "0" for h in holding))
        t += 1

    if amb_arrive is None:
        amb_arrive = float(t)
    for e in events:
        e["t"] = e["t"] - t_entry
    return Result(
        strategy=p.strategy,
        demand=p.demand.name,
        seed=p.seed,
        amb_time_s=amb_arrive - t_entry,
        free_time_s=free_time,
        stops=stops,
        queued_s=stopped,
        other_delay_veh_h=other_delay / 3600,
        cross_delay_veh_h=cross_delay / 3600,
        max_cross_queue=max_cq,
        preempt_s=preempt_s,
        requests=requests,
        rejected=rejected,
        attack_accepted=attack_accepted,
        trace=trace,
        events=events,
    )
