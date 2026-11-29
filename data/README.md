# Data

| File | Source | How it was made |
|---|---|---|
| `raw/osrm_route_lalkuan_to_mmg.json` | OSRM demo server (`router.project-osrm.org`), driving profile | route from Lal Kuan (28.6395, 77.4560) to District MMG Hospital (28.66236, 77.42348), full-resolution GeoJSON geometry |
| `raw/osm_signals_ghaziabad.json` | Overpass API | `node["highway"="traffic_signals"](28.60,77.33,28.72,77.50)`, plus the names and tags of the ways through the 9 nodes on the route |
| `corridor_gt_road.json` | derived | `python scripts/build_corridor.py`: signals within 20 m of the route, merged within 70 m along it → 5 junctions |

Retrieved 29 Nov 2026. Map data © OpenStreetMap contributors, ODbL 1.0.

OpenStreetMap coverage of signals in Ghaziabad is incomplete, so the real route may have more signalised junctions than the five mapped here.
