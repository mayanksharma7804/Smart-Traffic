import pytest

from greenwave.corridor import Corridor
from greenwave.signals import CROSS, MAIN, Plan, SignalController, Timing, webster_plan
from greenwave.sim import DEMANDS, Params, run


@pytest.fixture(scope="module")
def corridor():
    return Corridor.load()


def test_corridor_is_real_osm_data(corridor):
    assert 4100 < corridor.length < 4300
    assert [j.id for j in corridor.junctions] == ["J1", "J2", "J3", "J4", "J5"]
    assert all(0 < j.s < corridor.length for j in corridor.junctions)
    lat, lon, _ = corridor.point_at(0)
    assert abs(lat - 28.6394) < 1e-3 and abs(lon - 77.4561) < 1e-3


def test_webster_plan_is_sane():
    p = webster_plan(0.47, 0.18, Timing())
    assert 60 <= p.cycle <= 150
    assert p.green_main > p.green_cross
    assert p.cycle == p.green_main + p.green_cross + 2 * Timing().intergreen


def test_controller_never_skips_intergreen_or_min_green():
    c = SignalController(Plan(90, 50, 30), offset=0)
    c.sync(0)
    history = []
    for t in range(600):
        if t == 100:
            c.preempt(t)
        if t == 160:
            c.release()
        c.step(t)
        history.append((c.phase, c.state))
    # every switch of phase goes G -> A -> R -> G(other)
    for (p0, s0), (p1, s1) in zip(history, history[1:], strict=False):
        if p0 != p1:
            assert s0 == "R" and s1 == "G"
    greens = []
    run_len = 0
    for (_, s0), (_, s1) in zip(history, history[1:], strict=False):
        run_len += 1
        if s0 == "G" and s1 != "G":
            greens.append(run_len)
        if s0 != s1:
            run_len = 0
    assert min(greens) >= Timing().min_green


def test_preempt_reaches_main_green_within_bound():
    c = SignalController(Plan(90, 50, 30), offset=0)
    c.sync(60)  # CROSS green
    assert c.phase == CROSS
    bound = c.time_to_main_green()
    c.preempt(60)
    for k in range(int(bound) + 2):
        c.step(60 + k)
    assert c.is_green(MAIN)


def test_paired_traffic_and_strategy_ordering(corridor):
    # same seed -> same traffic; pre-emption must help the ambulance
    times = {
        s: run(corridor, Params(demand=DEMANDS["heavy"], strategy=s, seed=3, secure=False)).amb_time_s
        for s in ("none", "greenwave", "manual")
    }
    assert times["manual"] <= times["greenwave"] <= times["none"]


def test_secure_channel_does_not_change_outcome_for_legit_ambulance(corridor):
    a = run(corridor, Params(demand=DEMANDS["peak"], strategy="greenwave", seed=5, secure=True))
    b = run(corridor, Params(demand=DEMANDS["peak"], strategy="greenwave", seed=5, secure=False))
    assert a.rejected == 0
    assert abs(a.amb_time_s - b.amb_time_s) <= 3


def test_attacker_gets_no_green(corridor):
    r = run(corridor, Params(demand=DEMANDS["peak"], strategy="greenwave", seed=2, attacker=True))
    assert r.attack_accepted == 0
    assert any(e["type"] == "attack" for e in r.events)
