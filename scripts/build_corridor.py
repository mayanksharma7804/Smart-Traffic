"""Build data/corridor_gt_road.json from the raw OpenStreetMap / OSRM exports.

Steps:
1. Take the OSRM driving route (Lal Kuan -> District MMG Hospital).
2. Keep every OSM traffic-signal node that lies within MATCH_M metres of the route.
3. Merge signal nodes closer than CLUSTER_M metres along the route into one junction
   (OSM maps each carriageway of a dual road as a separate signal node).

Run:  python scripts/build_corridor.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "corridor_gt_road.json"

MATCH_M = 20.0
CLUSTER_M = 70.0


def haversine(a: tuple[float, float], b: tuple[float, float]) -> float:
    r = 6_371_000.0
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def project(point: tuple[float, float], line: list[tuple[float, float]], cum: list[float]) -> tuple[float, float]:
    """Return (distance along line, perpendicular distance) using a local flat projection."""
    lat0 = math.radians(point[0])
    kx, ky = 111_320.0 * math.cos(lat0), 110_540.0
    px, py = point[1] * kx, point[0] * ky
    best = (math.inf, 0.0)
    for i in range(len(line) - 1):
        ax, ay = line[i][1] * kx, line[i][0] * ky
        bx, by = line[i + 1][1] * kx, line[i + 1][0] * ky
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
        qx, qy = ax + t * dx, ay + t * dy
        d = math.hypot(px - qx, py - qy)
        if d < best[0]:
            best = (d, cum[i] + t * (cum[i + 1] - cum[i]))
    return best[1], best[0]


def main() -> None:
    route = json.loads((RAW / "osrm_route_lalkuan_to_mmg.json").read_text())
    osm = json.loads((RAW / "osm_signals_ghaziabad.json").read_text())

    line = [tuple(p) for p in route["geometry"]]
    cum = [0.0]
    for a, b in zip(line, line[1:], strict=False):
        cum.append(cum[-1] + haversine(a, b))

    matched = []
    for node_id, lat, lon in osm["signals"]:
        s, d = project((lat, lon), line, cum)
        if d <= MATCH_M:
            matched.append({"osm_id": node_id, "lat": lat, "lon": lon, "s": s})
    matched.sort(key=lambda m: m["s"])

    clusters: list[list[dict]] = []
    for m in matched:
        if clusters and m["s"] - clusters[-1][-1]["s"] < CLUSTER_M:
            clusters[-1].append(m)
        else:
            clusters.append([m])

    names = osm["cross_streets"]
    junctions = []
    for i, cl in enumerate(clusters, start=1):
        cross = next((names[str(m["osm_id"])] for m in cl if str(m["osm_id"]) in names), "local road")
        junctions.append(
            {
                "id": f"J{i}",
                "name": f"GT Road x {cross}",
                "cross_street": cross,
                "lat": round(sum(m["lat"] for m in cl) / len(cl), 6),
                "lon": round(sum(m["lon"] for m in cl) / len(cl), 6),
                "s": round(sum(m["s"] for m in cl) / len(cl), 1),
                "osm_nodes": [m["osm_id"] for m in cl],
                "main_lanes": osm["main_road"]["lanes_per_direction"],
                "cross_lanes": 2,
            }
        )

    corridor = {
        "name": "GT Road, Ghaziabad: Lal Kuan to District MMG Hospital",
        "attribution": "Road geometry and signals (c) OpenStreetMap contributors (ODbL); route by OSRM",
        "origin": route["from"],
        "destination": route["to"],
        "length_m": round(cum[-1], 1),
        "speed_limit_kmh": osm["main_road"]["maxspeed_kmh"],
        "polyline": [[p[0], p[1], round(c, 1)] for p, c in zip(line, cum, strict=True)],
        "junctions": junctions,
    }
    OUT.write_text(json.dumps(corridor, indent=1))
    print(f"route {cum[-1]:.0f} m, {len(matched)} signal nodes on route -> {len(junctions)} junctions")
    for j in junctions:
        print(f"  {j['id']}  s={j['s']:7.1f} m  {j['name']}  nodes={j['osm_nodes']}")


if __name__ == "__main__":
    main()
