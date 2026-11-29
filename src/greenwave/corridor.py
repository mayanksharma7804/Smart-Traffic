"""Real corridor geometry (OpenStreetMap) and helpers to move along it."""

from __future__ import annotations

import bisect
import json
from dataclasses import dataclass
from pathlib import Path

from .security import JunctionGeo, bearing_deg

DEFAULT_CORRIDOR = Path(__file__).resolve().parents[2] / "data" / "corridor_gt_road.json"


@dataclass(frozen=True)
class Junction:
    id: str
    name: str
    lat: float
    lon: float
    s: float  # distance from the route start, metres
    main_lanes: int
    cross_lanes: int


class Corridor:
    def __init__(self, data: dict) -> None:
        self.name: str = data["name"]
        self.attribution: str = data["attribution"]
        self.destination: dict = data["destination"]
        self.origin: dict = data["origin"]
        self.polyline: list[tuple[float, float, float]] = [tuple(p) for p in data["polyline"]]
        self._s = [p[2] for p in self.polyline]
        self.length: float = self._s[-1]
        self.junctions: list[Junction] = [
            Junction(j["id"], j["name"], j["lat"], j["lon"], j["s"], j["main_lanes"], j["cross_lanes"])
            for j in data["junctions"]
        ]

    @classmethod
    def load(cls, path: str | Path | None = None) -> Corridor:
        return cls(json.loads(Path(path or DEFAULT_CORRIDOR).read_text()))

    def point_at(self, s: float) -> tuple[float, float, float]:
        """(lat, lon, bearing of travel) at distance s along the route."""
        s = max(0.0, min(self.length, s))
        i = max(1, min(len(self._s) - 1, bisect.bisect_left(self._s, s)))
        a, b = self.polyline[i - 1], self.polyline[i]
        seg = b[2] - a[2]
        t = 0.0 if seg <= 0 else (s - a[2]) / seg
        lat = a[0] + t * (b[0] - a[0])
        lon = a[1] + t * (b[1] - a[1])
        return lat, lon, bearing_deg(a[0], a[1], b[0], b[1])

    def junction_geo(self) -> dict[str, JunctionGeo]:
        """Junction positions plus the direction of travel on the protected approach."""
        out = {}
        for j in self.junctions:
            lat0, lon0, _ = self.point_at(j.s - 60)
            out[j.id] = JunctionGeo(j.id, j.lat, j.lon, bearing_deg(lat0, lon0, j.lat, j.lon))
        return out
