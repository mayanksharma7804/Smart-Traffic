from dataclasses import replace

import pytest

from greenwave.corridor import Corridor
from greenwave.security import Dispatch, Reason, SignedRequest, VehicleCredential, Verifier

T0 = 1_700_000_000_000


@pytest.fixture()
def setup():
    corridor = Corridor.load()
    v = Verifier(corridor.junction_geo())
    amb = VehicleCredential.generate("AMB-1")
    v.register(amb.vehicle_id, amb.public_key())
    ids = tuple(j.id for j in corridor.junctions)
    v.open_dispatch(Dispatch("CAD-1", amb.vehicle_id, ids, T0 - 1000, T0 + 600_000))
    return corridor, v, amb


def _req(corridor, cred, junction_index=0, back_m=150, ts=T0, dispatch="CAD-1", **kw):
    j = corridor.junctions[junction_index]
    lat, lon, brg = corridor.point_at(j.s - back_m)
    args = {"lat": lat, "lon": lon, "speed_mps": 12.0, "heading_deg": brg, "ts_ms": ts}
    args.update(kw)
    return cred.sign(dispatch_id=dispatch, junction_id=j.id, **args)


def test_legit_request_accepted(setup):
    corridor, v, amb = setup
    assert v.verify(_req(corridor, amb), T0 + 200).reason is Reason.ACCEPTED


def test_forged_key_rejected(setup):
    corridor, v, _ = setup
    forger = VehicleCredential.generate("AMB-1")
    assert v.verify(_req(corridor, forger), T0).reason is Reason.BAD_SIGNATURE


def test_unknown_and_revoked(setup):
    corridor, v, amb = setup
    assert v.verify(_req(corridor, VehicleCredential.generate("CAR-9")), T0).reason is Reason.UNKNOWN_VEHICLE
    v.revoke(amb.vehicle_id)
    assert v.verify(_req(corridor, amb), T0).reason is Reason.REVOKED


def test_replay_rejected(setup):
    corridor, v, amb = setup
    r = _req(corridor, amb)
    assert v.verify(r, T0).accepted
    assert v.verify(r, T0 + 1500).reason is Reason.REPLAY
    assert v.verify(r, T0 + 600_000).reason is Reason.STALE


def test_tampering_breaks_signature(setup):
    corridor, v, amb = setup
    r = _req(corridor, amb)
    tampered = SignedRequest(replace(r.request, junction_id=corridor.junctions[1].id), r.signature)
    assert v.verify(tampered, T0).reason is Reason.BAD_SIGNATURE


def test_dispatch_and_route_enforced(setup):
    corridor, v, amb = setup
    assert v.verify(_req(corridor, amb, dispatch="CAD-404"), T0).reason is Reason.NO_DISPATCH
    v.open_dispatch(Dispatch("CAD-2", amb.vehicle_id, ("J1",), T0 - 1000, T0 + 600_000))
    assert v.verify(_req(corridor, amb, junction_index=4, dispatch="CAD-2"), T0).reason is Reason.OFF_ROUTE


def test_geometry_checks(setup):
    corridor, v, amb = setup
    assert v.verify(_req(corridor, amb, back_m=1900), T0).reason is Reason.OUT_OF_RANGE
    # standing past the junction (on the far side) is not an approach
    assert v.verify(_req(corridor, amb, back_m=-200, ts=T0 + 1), T0 + 1).reason is Reason.WRONG_HEADING


def test_clone_elsewhere_cannot_poison_real_track(setup):
    corridor, v, amb = setup
    clone = VehicleCredential(amb.vehicle_id, amb.private_key)
    assert v.verify(_req(corridor, amb, back_m=300, ts=T0), T0).accepted
    # clone 2 km down the road one second later: physically impossible
    assert v.verify(_req(corridor, clone, junction_index=4, back_m=100, ts=T0 + 1000), T0 + 1000).reason in (
        Reason.IMPOSSIBLE_MOTION,
    )
    # the real ambulance keeps working
    assert v.verify(_req(corridor, amb, back_m=288, ts=T0 + 2000), T0 + 2000).accepted


def test_rate_limit(setup):
    corridor, v, amb = setup
    results = [v.verify(_req(corridor, amb, ts=T0 + k), T0 + k).reason for k in range(10)]
    assert results.count(Reason.ACCEPTED) == 3
    assert results.count(Reason.RATE_LIMITED) == 7


def test_audit_chain_detects_tampering(setup):
    corridor, v, amb = setup
    for k in range(5):
        v.verify(_req(corridor, amb, ts=T0 + k * 1000, back_m=300 - 12 * k), T0 + k * 1000)
    assert v.audit.verify_chain()
    v.audit.entries[2]["decision"] = "accepted" if v.audit.entries[2]["decision"] != "accepted" else "replayed_nonce"
    assert not v.audit.verify_chain()
