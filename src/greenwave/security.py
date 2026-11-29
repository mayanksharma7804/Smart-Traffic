"""Authenticated signal pre-emption requests.

Optical pre-emption emitters have been spoofed with cheap hardware because the signal
pole cannot tell a real ambulance from a copy of its blink pattern. Here every request
is a signed, short-lived, single-use message that is checked against:

* a key registry (issued and revocable by the EMS authority),
* the live dispatch board (an ambulance only gets greens for the junctions on the
  route it was dispatched on, while that dispatch is open),
* physics (the vehicle must be near the junction, heading towards it, and cannot
  teleport between two requests).

Every decision is written to a hash-chained audit log so tampering is detectable.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from enum import Enum

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


class Reason(str, Enum):
    ACCEPTED = "accepted"
    MALFORMED = "malformed"
    UNKNOWN_VEHICLE = "unknown_vehicle"
    REVOKED = "revoked_key"
    BAD_SIGNATURE = "bad_signature"
    STALE = "stale_or_future_timestamp"
    REPLAY = "replayed_nonce"
    NO_DISPATCH = "no_active_dispatch"
    OFF_ROUTE = "junction_not_on_dispatch_route"
    OUT_OF_RANGE = "outside_junction_range"
    WRONG_HEADING = "not_heading_to_junction"
    IMPOSSIBLE_MOTION = "impossible_motion"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class PreemptRequest:
    vehicle_id: str
    dispatch_id: str
    junction_id: str
    lat: float
    lon: float
    speed_mps: float
    heading_deg: float
    ts_ms: int
    nonce: str
    seq: int

    def canonical(self) -> bytes:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()


@dataclass(frozen=True)
class SignedRequest:
    request: PreemptRequest
    signature: str  # base64 Ed25519 signature over request.canonical()


@dataclass
class VehicleCredential:
    """What lives inside the ambulance's on-board unit."""

    vehicle_id: str
    private_key: Ed25519PrivateKey
    seq: int = 0

    @classmethod
    def generate(cls, vehicle_id: str) -> VehicleCredential:
        return cls(vehicle_id, Ed25519PrivateKey.generate())

    def public_key(self) -> Ed25519PublicKey:
        return self.private_key.public_key()

    def sign(
        self,
        *,
        dispatch_id: str,
        junction_id: str,
        lat: float,
        lon: float,
        speed_mps: float,
        heading_deg: float,
        ts_ms: int,
        nonce: str | None = None,
    ) -> SignedRequest:
        self.seq += 1
        req = PreemptRequest(
            vehicle_id=self.vehicle_id,
            dispatch_id=dispatch_id,
            junction_id=junction_id,
            lat=round(lat, 7),
            lon=round(lon, 7),
            speed_mps=round(speed_mps, 2),
            heading_deg=round(heading_deg % 360, 1),
            ts_ms=ts_ms,
            nonce=nonce or os.urandom(12).hex(),
            seq=self.seq,
        )
        sig = self.private_key.sign(req.canonical())
        return SignedRequest(req, base64.b64encode(sig).decode())


@dataclass
class Dispatch:
    dispatch_id: str
    vehicle_id: str
    junction_ids: tuple[str, ...]
    opened_ms: int
    expires_ms: int


@dataclass
class JunctionGeo:
    junction_id: str
    lat: float
    lon: float
    approach_bearing_deg: float  # direction of travel on the protected approach


@dataclass
class VerifierConfig:
    max_skew_ms: int = 3_000
    nonce_ttl_ms: int = 60_000
    max_range_m: float = 1_600.0
    heading_tolerance_deg: float = 60.0
    min_speed_for_heading_mps: float = 2.0
    max_plausible_speed_mps: float = 33.0  # 120 km/h; GPS jitter allowance added below
    gps_jitter_m: float = 25.0
    max_rate_per_s: float = 3.0  # requests per second, per vehicle and junction


@dataclass
class Decision:
    accepted: bool
    reason: Reason
    vehicle_id: str
    junction_id: str
    ts_ms: int


def _distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, h)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def _angle_diff(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


class AuditLog:
    """Append-only, hash-chained decision log."""

    GENESIS = "0" * 64

    def __init__(self) -> None:
        self.entries: list[dict] = []

    def append(self, record: dict) -> dict:
        prev = self.entries[-1]["hash"] if self.entries else self.GENESIS
        body = json.dumps(record, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256((prev + body).encode()).hexdigest()
        entry = {**record, "prev": prev, "hash": digest}
        self.entries.append(entry)
        return entry

    def verify_chain(self) -> bool:
        prev = self.GENESIS
        for e in self.entries:
            record = {k: v for k, v in e.items() if k not in ("prev", "hash")}
            body = json.dumps(record, sort_keys=True, separators=(",", ":"))
            if e["prev"] != prev or hashlib.sha256((prev + body).encode()).hexdigest() != e["hash"]:
                return False
            prev = e["hash"]
        return True


@dataclass
class _VehicleState:
    last_ts_ms: int | None = None
    last_lat: float | None = None
    last_lon: float | None = None
    windows: dict[str, list[int]] = field(default_factory=dict)


class Verifier:
    """Runs at the junction controller (or the city command centre)."""

    def __init__(self, junctions: dict[str, JunctionGeo], config: VerifierConfig | None = None) -> None:
        self.junctions = junctions
        self.cfg = config or VerifierConfig()
        self.keys: dict[str, Ed25519PublicKey] = {}
        self.revoked: set[str] = set()
        self.dispatches: dict[str, Dispatch] = {}
        self._nonces: OrderedDict[str, int] = OrderedDict()
        self._state: dict[str, _VehicleState] = {}
        self.audit = AuditLog()

    # --- authority side -------------------------------------------------
    def register(self, vehicle_id: str, public_key: Ed25519PublicKey) -> None:
        self.keys[vehicle_id] = public_key
        self.revoked.discard(vehicle_id)

    def revoke(self, vehicle_id: str) -> None:
        self.revoked.add(vehicle_id)

    def open_dispatch(self, dispatch: Dispatch) -> None:
        self.dispatches[dispatch.dispatch_id] = dispatch

    def close_dispatch(self, dispatch_id: str) -> None:
        self.dispatches.pop(dispatch_id, None)

    # --- verification ---------------------------------------------------
    def verify(self, signed: SignedRequest, now_ms: int) -> Decision:
        reason = self._check(signed, now_ms)
        req = signed.request
        decision = Decision(reason is Reason.ACCEPTED, reason, req.vehicle_id, req.junction_id, now_ms)
        self.audit.append(
            {
                "t": now_ms,
                "vehicle": req.vehicle_id,
                "junction": req.junction_id,
                "dispatch": req.dispatch_id,
                "nonce": req.nonce,
                "decision": reason.value,
            }
        )
        return decision

    def _check(self, signed: SignedRequest, now_ms: int) -> Reason:
        cfg = self.cfg
        req = signed.request
        try:
            sig = base64.b64decode(signed.signature, validate=True)
        except (ValueError, TypeError):
            return Reason.MALFORMED
        if len(sig) != 64 or req.junction_id not in self.junctions or len(req.nonce) < 16:
            return Reason.MALFORMED

        key = self.keys.get(req.vehicle_id)
        if key is None:
            return Reason.UNKNOWN_VEHICLE
        if req.vehicle_id in self.revoked:
            return Reason.REVOKED
        try:
            key.verify(sig, req.canonical())
        except InvalidSignature:
            return Reason.BAD_SIGNATURE

        # Everything below is authenticated data.
        self._expire_nonces(now_ms)
        if req.nonce in self._nonces:
            return Reason.REPLAY
        if abs(now_ms - req.ts_ms) > cfg.max_skew_ms:
            return Reason.STALE
        st = self._state.setdefault(req.vehicle_id, _VehicleState())

        # Remember the nonce as soon as the signature is valid, so a captured request
        # cannot be replayed even if the original was rejected for another reason.
        # (No monotonic counter: a cloned unit could push it ahead and lock out the real
        # ambulance. Timestamp window + nonce cache already make every request single-use.)
        self._nonces[req.nonce] = now_ms

        # Motion is checked against the last *accepted* fix only, so a clone elsewhere in
        # the city is rejected without poisoning the real ambulance's track.
        if st.last_ts_ms is not None and st.last_lat is not None and st.last_lon is not None:
            dt = abs(req.ts_ms - st.last_ts_ms) / 1000
            if dt < 30:
                moved = _distance_m(st.last_lat, st.last_lon, req.lat, req.lon)
                if moved > cfg.max_plausible_speed_mps * dt + cfg.gps_jitter_m:
                    return Reason.IMPOSSIBLE_MOTION

        d = self.dispatches.get(req.dispatch_id)
        if d is None or d.vehicle_id != req.vehicle_id or not (d.opened_ms <= now_ms <= d.expires_ms):
            return Reason.NO_DISPATCH
        if req.junction_id not in d.junction_ids:
            return Reason.OFF_ROUTE

        j = self.junctions[req.junction_id]
        dist = _distance_m(req.lat, req.lon, j.lat, j.lon)
        if dist > cfg.max_range_m:
            return Reason.OUT_OF_RANGE
        if dist > 40:
            to_junction = bearing_deg(req.lat, req.lon, j.lat, j.lon)
            if _angle_diff(to_junction, j.approach_bearing_deg) > cfg.heading_tolerance_deg:
                return Reason.WRONG_HEADING  # on the far side, or on the cross street
            if req.speed_mps >= cfg.min_speed_for_heading_mps and (
                _angle_diff(req.heading_deg, j.approach_bearing_deg) > cfg.heading_tolerance_deg
            ):
                return Reason.WRONG_HEADING
        # Rate limit last, so implausible junk from a clone cannot eat the real unit's budget.
        win = [t for t in st.windows.get(req.junction_id, []) if now_ms - t < 1_000]
        if len(win) >= cfg.max_rate_per_s:
            st.windows[req.junction_id] = win
            return Reason.RATE_LIMITED
        st.windows[req.junction_id] = [*win, now_ms]
        if st.last_ts_ms is None or req.ts_ms >= st.last_ts_ms:
            st.last_ts_ms, st.last_lat, st.last_lon = req.ts_ms, req.lat, req.lon
        return Reason.ACCEPTED

    def _expire_nonces(self, now_ms: int) -> None:
        while self._nonces:
            nonce, t = next(iter(self._nonces.items()))
            if now_ms - t <= self.cfg.nonce_ttl_ms:
                break
            self._nonces.popitem(last=False)
