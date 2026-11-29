# GreenWave design notes

## 1. Corridor

Lal Kuan to District MMG Hospital, Ghaziabad. The route geometry is the OSRM driving route (4,207 m, mostly the Grand Trunk Road: a trunk dual carriageway with 2 lanes per direction and a 40 km/h limit in OSM).

Every OSM `highway=traffic_signals` node within 20 m of the route is kept. Nodes closer than 70 m along the route are merged, because OSM draws one node per carriageway. That leaves five junctions, between 1.9 and 3.25 km from the start. `scripts/build_corridor.py` reproduces `data/corridor_gt_road.json` from the raw exports in `data/raw/`.

## 2. Traffic model

A mesoscopic point-queue model with 1-second steps.

| Item | Value | Note |
|---|---|---|
| Approaches per junction | GT Road (ambulance direction), GT Road (opposite), side street | the opposite direction shares the GT Road phase |
| Demand (PCU/h) | off-peak 1100/450, peak 1700/650, heavy 2100/800 | GT Road per direction / side street; assumption |
| Saturation flow | 1800 PCU/h/lane | assumption; Indian mixed traffic expressed in PCU |
| Start-up lost time | 2 s | |
| Intergreen | 3 s amber + 2 s all-red | |
| Minimum green | 7 s | never violated, including during pre-emption (tested) |
| Signal plan | Webster C₀ = (1.5L + 5)/(1 − Y), 60–150 s, greens split by flow ratio | random offset per junction (uncoordinated, like most real corridors) |
| Platoons | 85% of GT Road vehicles released by a junction continue to the next one after the free-flow travel time | |
| Ambulance | 45 km/h cruising, never runs a red | joins any queue it meets; `yield_frac` (default 0.5) is the share of the queue it can get past as traffic squeezes aside |

Within a run, every strategy sees exactly the same arrivals, because arrival random numbers are drawn in a fixed order. Results are therefore paired comparisons.

## 3. Strategies

* **none:** fixed-time plan only.
* **geofence (R):** hold GT Road green while the ambulance is within R metres of the junction (deployed systems use about 250 m).
* **greenwave:** at each step, for each junction ahead:
  * If GT Road is **not** green: switch when `ETA ≤ time_to_green + startup + q̂/s + margin`. Here q̂ is the queue estimate (with ±20% error) plus arrivals expected during the switch, and s is the saturation flow. The lead time is capped at 60 s.
  * If GT Road **is** green: extend (hold) only if the planned green would end before the ambulance and the queue in front of it get through, and only if `ETA ≤ 60 s`.
* **manual:** police-style. Every junction is held from dispatch until the ambulance passes.

After the ambulance passes, every strategy gives the side street a full planned green ("recovery") before resuming the plan.

## 4. Request protocol

```
PreemptRequest = {vehicle_id, dispatch_id, junction_id, lat, lon, speed_mps, heading_deg, ts_ms, nonce(96-bit), seq}
SignedRequest  = request + Ed25519(signature over canonical JSON)
```

Verifier checks, in order:

1. well-formed, known junction
2. vehicle key registered
3. not revoked
4. signature valid
5. nonce unseen (60 s cache)
6. timestamp within ±3 s
7. motion plausible versus the last *accepted* fix (≤ 33 m/s + 25 m GPS jitter)
8. an open 108/112 dispatch assigned to this vehicle
9. junction on that dispatch's route
10. within 1.6 km
11. on the protected approach and heading towards the junction
12. ≤ 3 requests/s per vehicle per junction

Every decision is appended to a SHA-256 hash-chained audit log. Tampering with any past entry breaks `verify_chain()` (tested).

Design choices that came out of the attack evaluation:

* **No monotonic sequence counter check.** A cloned unit could push the counter ahead and lock the real ambulance out. The timestamp window plus the nonce cache already make every request single-use.
* **Motion is compared with the last accepted fix only.** A clone sending positions from elsewhere is rejected without poisoning the real ambulance's track.
* **The rate limit is applied last,** so junk from a clone cannot use up the real unit's budget.

## 5. Threat model

| Attacker | Capability | Outcome |
|---|---|---|
| Home-made emitter / app | no valid key | rejected (A1, A2) |
| Eavesdropper | records radio traffic | replays rejected (A3, A4), edits break the signature (A5) |
| Stolen or lost unit | valid key | revoke the key (A6). Until revoked, it still needs an open dispatch (A7) on the requested route (A8). |
| Cloned unit used elsewhere | valid key, real dispatch active | rejected by motion, range and heading checks (A9, A10) |
| Misbehaving genuine unit | floods requests | rate-limited (A11) |
| Cloned unit right next to the ambulance | valid key, same place and time | **accepted (R1, residual)**. Harmless in effect, because the green goes to the place the real ambulance is. Mitigate with keys in a secure element, per-shift key rotation, and alerts when two streams with the same identity appear. |

Out of scope: compromise of the dispatch system or the junction controller itself, and GPS spoofing by an insider holding a valid key *and* an open dispatch. Those need hardware attestation and multi-source positioning (e.g. cross-checking with CCTV or roadside units).

## 6. Reproducibility

`greenwave all --seeds 300` regenerates every number in `results/` and `web/data/`. Takes about 2.5 min on 2 cores. The green-extension window (60 s) was chosen on seeds 1000–1079, and the reported results use seeds 0–299.
