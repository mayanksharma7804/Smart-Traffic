/* GreenWave dashboard: replays simulation traces produced by `greenwave export`. */
(() => {
  "use strict";

  const ORDER = ["none", "geofence", "greenwave", "manual", "attack"];
  const TAB_LABEL = {
    none: "Today (no pre-emption)",
    geofence: "250 m geofence",
    greenwave: "GreenWave",
    manual: "Police-run corridor",
    attack: "GreenWave under attack",
  };
  const COLOR = { none: "#ef4444", geofence: "#f5b300", greenwave: "#22c55e", manual: "#a78bfa", attack: "#60a5fa" };
  const LAMP = { G: "#22c55e", Y: "#f5b300", R: "#ef4444" };

  const state = { data: null, corridor: null, bench: null, attacks: null, key: "greenwave", t: -10, playing: false, demand: "heavy" };
  const $ = (id) => document.getElementById(id);
  const fmtTime = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;

  let map, routeLine, ambMarker, jMarkers = [], jRings = [], tdChart, paretoChart, lastFrame = 0;

  async function load() {
    const get = (f) => fetch(`data/${f}`).then((r) => (r.ok ? r.json() : null));
    const [corridor, scen, bench, attacks] = await Promise.all([
      get("corridor.json"), get("scenarios.json"), get("benchmark.json"), get("attacks.json"),
    ]);
    state.corridor = corridor;
    state.data = scen;
    state.bench = bench;
    state.attacks = attacks;
    buildTabs();
    buildMap();
    buildJunctions();
    buildTdChart();
    selectScenario("greenwave");
    buildBench();
    buildSecurity();
    wirePlayer();
  }

  // ---------- geometry ----------
  function pointAt(s) {
    const pl = state.corridor.polyline;
    s = Math.max(0, Math.min(pl[pl.length - 1][2], s));
    let lo = 0, hi = pl.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (pl[mid][2] < s) lo = mid; else hi = mid;
    }
    const a = pl[lo], b = pl[hi];
    const f = b[2] > a[2] ? (s - a[2]) / (b[2] - a[2]) : 0;
    return [a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])];
  }

  // ---------- tabs & player ----------
  function buildTabs() {
    const el = $("tabs");
    ORDER.forEach((k) => {
      if (!state.data.scenarios[k]) return;
      const b = document.createElement("button");
      b.className = "tab" + (k === "attack" ? " attack" : "");
      b.textContent = TAB_LABEL[k];
      b.dataset.key = k;
      b.setAttribute("role", "tab");
      b.onclick = () => selectScenario(k);
      el.appendChild(b);
    });
  }

  function selectScenario(key) {
    state.key = key;
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("on", b.dataset.key === key));
    const tr = state.data.scenarios[key].trace;
    const scrub = $("scrub");
    scrub.min = tr.t[0];
    scrub.max = tr.t[tr.t.length - 1];
    if (state.t > +scrub.max) state.t = tr.t[0];
    renderKpis();
    highlightTd();
    renderFrame(true);
  }

  function wirePlayer() {
    const btn = $("play");
    btn.onclick = () => {
      state.playing = !state.playing;
      btn.textContent = state.playing ? "❚❚" : "▶";
      const tr = state.data.scenarios[state.key].trace;
      if (state.playing && state.t >= tr.t[tr.t.length - 1]) state.t = tr.t[0];
      lastFrame = performance.now();
      if (state.playing) requestAnimationFrame(tick);
    };
    $("scrub").oninput = (e) => {
      state.t = +e.target.value;
      renderFrame(true);
    };
  }

  function tick(now) {
    if (!state.playing) return;
    const dt = (now - lastFrame) / 1000;
    lastFrame = now;
    const tr = state.data.scenarios[state.key].trace;
    state.t += dt * +$("speed").value;
    if (state.t >= tr.t[tr.t.length - 1]) {
      state.t = tr.t[tr.t.length - 1];
      state.playing = false;
      $("play").textContent = "▶";
    }
    renderFrame(false);
    if (state.playing) requestAnimationFrame(tick);
  }

  // ---------- map ----------
  function buildMap() {
    const c = state.corridor;
    map = L.map("map", { zoomControl: true, attributionControl: true, scrollWheelZoom: false });
    L.tileLayer("https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>',
      subdomains: "abcd",
      maxZoom: 19,
    }).addTo(map);
    const latlngs = c.polyline.map((p) => [p[0], p[1]]);
    L.polyline(latlngs, { color: "#0b1220", weight: 10, opacity: 0.9 }).addTo(map);
    routeLine = L.polyline(latlngs, { color: "#60a5fa", weight: 4, opacity: 0.8 }).addTo(map);
    map.fitBounds(routeLine.getBounds(), { padding: [30, 30] });
    setTimeout(() => { map.invalidateSize(); map.fitBounds(routeLine.getBounds(), { padding: [30, 30] }); }, 150);
    window.addEventListener("resize", () => map.invalidateSize());
    window.greenwave = { map, focusJunctions: () => map.fitBounds(L.latLngBounds(c.junctions.map((j) => [j.lat, j.lon])).pad(0.6)) };

    const o = c.origin, d = c.destination;
    L.marker([o.lat, o.lon], { icon: L.divIcon({ className: "amb-icon", html: "📍", iconSize: [22, 22], iconAnchor: [11, 20] }) })
      .addTo(map).bindTooltip("Start: " + o.name);
    L.marker([d.lat, d.lon], { icon: L.divIcon({ className: "amb-icon", html: "🏥", iconSize: [24, 24], iconAnchor: [12, 12] }) })
      .addTo(map).bindTooltip(d.name, { permanent: false });

    c.junctions.forEach((j) => {
      const ring = L.circleMarker([j.lat, j.lon], { radius: 15, color: "#60a5fa", weight: 3, fill: false, opacity: 0 }).addTo(map);
      const m = L.circleMarker([j.lat, j.lon], { radius: 8, color: "#0b1220", weight: 2, fillColor: "#ef4444", fillOpacity: 1 })
        .addTo(map)
        .bindTooltip(`${j.id} · ${j.name}`, { direction: "top" });
      L.tooltip({ permanent: true, direction: "right", className: "jlabel", offset: [10, 0] })
        .setLatLng([j.lat, j.lon]).setContent(j.id).addTo(map);
      jMarkers.push(m);
      jRings.push(ring);
    });
    ambMarker = L.marker(latlngs[0], {
      icon: L.divIcon({ className: "amb-icon", html: "🚑", iconSize: [26, 26], iconAnchor: [13, 13] }),
      zIndexOffset: 1000,
    }).addTo(map);
  }

  function buildJunctions() {
    const el = $("junctions");
    state.corridor.junctions.forEach((j, i) => {
      const d = document.createElement("div");
      d.className = "jn";
      d.id = `jn${i}`;
      d.innerHTML = `<div class="id">${j.id}</div><div class="name">${j.cross_street}</div>
        <div class="lights"><span class="lamp" title="GT Road"></span><span class="lamp" title="Side street"></span></div>
        <div class="q">– / –</div>`;
      el.appendChild(d);
    });
  }

  // ---------- frame rendering ----------
  function renderFrame(force) {
    const sc = state.data.scenarios[state.key];
    const tr = sc.trace;
    const idx = Math.max(0, Math.min(tr.t.length - 1, Math.round(state.t - tr.t[0])));
    const t = tr.t[idx];
    $("scrub").value = state.t;
    $("clock").textContent = t < 0 ? `t = ${t} s` : `t = ${fmtTime(t)}`;

    const s = tr.amb_s[idx];
    ambMarker.setOpacity(s === null ? 0.35 : 1);
    ambMarker.setLatLng(pointAt(s === null ? 0 : s));

    const sig = tr.sig[idx], q = tr.q[idx], hold = tr.hold[idx];
    state.corridor.junctions.forEach((j, i) => {
      const main = sig[2 * i], cross = sig[2 * i + 1];
      jMarkers[i].setStyle({ fillColor: LAMP[main] });
      jRings[i].setStyle({ opacity: hold[i] === "1" ? 1 : 0 });
      const card = $(`jn${i}`);
      card.classList.toggle("held", hold[i] === "1");
      const lamps = card.querySelectorAll(".lamp");
      lamps[0].className = "lamp " + main;
      lamps[1].className = "lamp " + cross;
      card.querySelector(".q").textContent = `${q[i][0]} / ${q[i][1]}`;
    });

    renderLog(sc.events, t);
    if (tdChart) {
      tdChart.$cursor = t;
      tdChart.draw();
    }
  }

  let lastLogKey = "";
  function renderLog(events, t) {
    const shown = events.filter((e) => e.t <= t);
    const key = state.key + ":" + shown.length;
    if (key === lastLogKey) return;
    lastLogKey = key;
    const el = $("log");
    el.innerHTML = "";
    shown.slice(-60).reverse().forEach((e) => {
      const li = document.createElement("li");
      li.className = e.type;
      const j = e.j ? `${e.j} ` : "";
      li.innerHTML = `<span class="t">${e.t < 0 ? e.t + " s" : fmtTime(e.t)}</span>${j}${escapeHtml(e.msg)}`;
      el.appendChild(li);
    });
    if (!shown.length) el.innerHTML = '<li class="release">Waiting for dispatch…</li>';
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  // ---------- KPIs ----------
  function renderKpis() {
    const sc = state.data.scenarios;
    const k = sc[state.key].kpi, base = sc.none.kpi;
    const extra = k.other_delay_veh_h - base.other_delay_veh_h;
    const cards = [
      ["Ambulance trip", fmtTime(k.amb_time_s), state.key === "none" ? "baseline" : `${delta(k.amb_time_s - base.amb_time_s, "s")} vs today`, k.amb_time_s <= base.amb_time_s],
      ["Delay at signals", `${k.signal_delay_s.toFixed(0)} s`, `empty-road trip ${fmtTime(k.amb_time_s - k.signal_delay_s)}`, null],
      ["Stops / queues met", `${k.stops}`, state.key === "none" ? "baseline" : `${delta(k.stops - base.stops, "")} vs today`, k.stops <= base.stops],
      ["Delay added to others", state.key === "none" ? "—" : `${extra >= 0 ? "+" : ""}${extra.toFixed(1)} veh·h`, state.key === "none" ? "baseline" : "all other vehicles, trip + 5 min", extra <= 0.5],
    ];
    if (state.key === "attack") {
      cards[3] = ["Forged / replayed greens", `${sc.attack.attack_accepted ?? 0}`, "attack requests accepted (same run as GreenWave)", true];
    }
    $("kpis").innerHTML = cards
      .map(([l, v, d, good]) => `<div class="kpi"><div class="label">${l}</div><div class="value">${v}</div><div class="delta ${good === null ? "" : good ? "good" : "bad"}">${d}</div></div>`)
      .join("");
  }
  const delta = (x, unit) => `${x > 0 ? "+" : x < 0 ? "−" : "±"}${Math.abs(x).toFixed(0)}${unit ? " " + unit : ""}`;

  // ---------- time–distance chart ----------
  function buildTdChart() {
    const sc = state.data.scenarios;
    const js = state.corridor.junctions;
    const datasets = ["none", "geofence", "greenwave", "manual"].map((k) => {
      const tr = sc[k].trace;
      const pts = [];
      for (let i = 0; i < tr.t.length; i++) {
        if (tr.t[i] < 0 || tr.amb_s[i] === null) continue;
        pts.push({ x: tr.t[i], y: tr.amb_s[i] / 1000 });
        if (tr.amb_s[i] >= state.corridor.length_m - 1) break;
      }
      return { label: TAB_LABEL[k], key: k, data: pts, borderColor: COLOR[k], backgroundColor: COLOR[k], borderWidth: 2, pointRadius: 0, showLine: true, tension: 0 };
    });
    const overlay = {
      id: "overlay",
      afterDatasetsDraw(chart) {
        const { ctx, chartArea: a, scales } = chart;
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "rgba(138,151,178,0.45)";
        ctx.fillStyle = "#8a97b2";
        ctx.font = "11px Inter, system-ui";
        js.forEach((j) => {
          const y = scales.y.getPixelForValue(j.s / 1000);
          ctx.beginPath();
          ctx.moveTo(a.left, y);
          ctx.lineTo(a.right, y);
          ctx.stroke();
          ctx.fillText(j.id, a.right - 20, y - 4);
        });
        if (chart.$cursor !== undefined && chart.$cursor >= 0) {
          const x = scales.x.getPixelForValue(chart.$cursor);
          ctx.setLineDash([]);
          ctx.strokeStyle = "rgba(230,235,245,0.6)";
          ctx.beginPath();
          ctx.moveTo(x, a.top);
          ctx.lineTo(x, a.bottom);
          ctx.stroke();
        }
        ctx.restore();
      },
    };
    tdChart = new Chart($("tdChart"), {
      type: "scatter",
      data: { datasets },
      options: {
        animation: false,
        maintainAspectRatio: false,
        scales: {
          x: { title: { display: true, text: "time since dispatch (s)", color: "#8a97b2" }, min: 0, grid: { color: "#1f2b44" }, ticks: { color: "#8a97b2" } },
          y: { title: { display: true, text: "distance along route (km)", color: "#8a97b2" }, min: 1.6, max: state.corridor.length_m / 1000, grid: { color: "#1f2b44" }, ticks: { color: "#8a97b2" } },
        },
        plugins: {
          legend: { labels: { color: "#e6ebf5", usePointStyle: true, pointStyle: "line" } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${c.parsed.y.toFixed(2)} km at ${c.parsed.x} s` } },
        },
      },
      plugins: [overlay],
    });
  }

  function highlightTd() {
    if (!tdChart) return;
    const focus = state.key === "attack" ? "greenwave" : state.key;
    tdChart.data.datasets.forEach((d) => {
      d.borderWidth = d.key === focus ? 4 : 1.5;
      d.borderColor = d.key === focus ? COLOR[d.key] : COLOR[d.key] + "88";
    });
    tdChart.update("none");
  }

  // ---------- benchmark ----------
  function buildBench() {
    if (!state.bench) return;
    document.querySelectorAll("#demandSeg button").forEach((b) => {
      b.onclick = () => {
        state.demand = b.dataset.d;
        document.querySelectorAll("#demandSeg button").forEach((x) => x.classList.toggle("on", x === b));
        renderBench();
      };
    });
    renderBench();
  }

  function renderBench() {
    const d = state.demand, B = state.bench, S = B.summary[d];
    $("benchNote").textContent = `${B.seeds} paired runs per strategy: every strategy faces exactly the same random traffic in each run. "Delay at signals" = trip time minus the empty-road time. "Delay added to others" = queueing delay of every other vehicle on the corridor during the trip and the 5 minutes after, compared with the same traffic and no pre-emption.`;

    const rows = ["none", "geofence", "greenwave", "manual"].map((k) => {
      const m = S[k];
      const ex = k === "none" ? "baseline" : `${m.extra_delay_others_veh_h >= 0 ? "+" : ""}${m.extra_delay_others_veh_h.toFixed(2)} <small>[${m.extra_delay_others_ci95.map((x) => x.toFixed(2)).join(", ")}]</small>`;
      return `<tr class="${k === "greenwave" ? "hl" : ""}"><td>${TAB_LABEL[k]}</td><td class="num">${m.amb_time_mean_s.toFixed(0)} s</td><td class="num">${m.amb_time_p90_s.toFixed(0)} s</td>
        <td class="num">${m.signal_delay_mean_s.toFixed(1)} s <small>[${m.signal_delay_ci95.join(", ")}]</small></td><td class="num">${m.stops_mean.toFixed(2)}</td><td class="num">${ex}</td></tr>`;
    });
    $("benchTable").innerHTML = `<thead><tr><th>Strategy</th><th class="num">Trip</th><th class="num">Trip p90</th><th class="num">Delay at signals [95% CI]</th><th class="num">Stops</th><th class="num">Delay added to others (veh·h) [95% CI]</th></tr></thead><tbody>${rows.join("")}</tbody>`;

    // pareto
    const pts = (k) => [{ x: S[k].signal_delay_mean_s, y: k === "none" ? 0 : S[k].extra_delay_others_veh_h }];
    const geo = [{ r: 250, x: S.geofence.signal_delay_mean_s, y: S.geofence.extra_delay_others_veh_h }];
    Object.entries(B.sensitivity).forEach(([label, v]) => {
      const m = label.match(/^(\w+), geofence radius (\d+) m$/);
      if (m && m[1] === d) geo.push({ r: +m[2], x: v.geofence.signal_delay_mean_s, y: v.geofence.extra_delay_others_veh_h });
    });
    geo.sort((a, b) => a.r - b.r);
    const ds = [
      { label: "Fixed-radius geofence", data: geo, borderColor: COLOR.geofence, backgroundColor: COLOR.geofence, showLine: true, pointRadius: 5, borderDash: [5, 4] },
      { label: TAB_LABEL.greenwave, data: pts("greenwave"), backgroundColor: COLOR.greenwave, borderColor: COLOR.greenwave, pointRadius: 9, pointStyle: "star", borderWidth: 2 },
      { label: TAB_LABEL.none, data: pts("none"), backgroundColor: COLOR.none, pointRadius: 6 },
      { label: TAB_LABEL.manual, data: pts("manual"), backgroundColor: COLOR.manual, pointRadius: 6 },
    ];
    if (paretoChart) paretoChart.destroy();
    paretoChart = new Chart($("paretoChart"), {
      type: "scatter",
      data: { datasets: ds },
      options: {
        animation: false,
        maintainAspectRatio: false,
        scales: {
          x: { title: { display: true, text: "ambulance delay at signals (s) ← better", color: "#8a97b2" }, min: 0, grid: { color: "#1f2b44" }, ticks: { color: "#8a97b2" } },
          y: { title: { display: true, text: "delay added to others (veh·h) ← better", color: "#8a97b2" }, grid: { color: "#1f2b44" }, ticks: { color: "#8a97b2" } },
        },
        plugins: {
          legend: { labels: { color: "#e6ebf5", usePointStyle: true } },
          tooltip: { callbacks: { label: (c) => `${c.dataset.label}${c.raw.r ? " " + c.raw.r + " m" : ""}: ${c.parsed.x.toFixed(1)} s, ${c.parsed.y >= 0 ? "+" : ""}${c.parsed.y.toFixed(2)} veh·h` } },
        },
      },
      plugins: [{
        id: "labels",
        afterDatasetsDraw(chart) {
          const { ctx } = chart;
          const meta = chart.getDatasetMeta(0);
          ctx.save();
          ctx.fillStyle = "#f5b300";
          ctx.font = "11px Inter, system-ui";
          meta.data.forEach((p, i) => ctx.fillText(`${geo[i].r} m`, p.x + 7, p.y - 7));
          ctx.restore();
        },
      }],
    });
    renderFindings();
  }

  function renderFindings() {
    const B = state.bench.summary;
    const h = B.heavy, p = B.peak;
    const pct = (a, b) => Math.round((1 - b / a) * 100);
    const items = [
      `Today, signals add <b>${h.none.signal_delay_mean_s.toFixed(0)} s</b> to this 4.2 km trip in heavy traffic (p90 trip ${h.none.amb_time_p90_s.toFixed(0)} s). With GreenWave the delay drops to <b>${h.greenwave.signal_delay_mean_s.toFixed(0)} s</b> (−${pct(h.none.signal_delay_mean_s, h.greenwave.signal_delay_mean_s)}%), and at peak from ${p.none.signal_delay_mean_s.toFixed(0)} s to ${p.greenwave.signal_delay_mean_s.toFixed(0)} s (−${pct(p.none.signal_delay_mean_s, p.greenwave.signal_delay_mean_s)}%).`,
      `A police-run corridor (every signal held from dispatch) is fastest, but costs everyone else about <b>${h.manual.extra_delay_others_veh_h.toFixed(0)} vehicle-hours</b> per trip. GreenWave adds ${h.greenwave.extra_delay_others_veh_h >= 0 ? "+" : ""}${h.greenwave.extra_delay_others_veh_h.toFixed(1)} in heavy traffic and saves time for others at peak (${p.greenwave.extra_delay_others_veh_h.toFixed(1)}), because GT Road traffic travelling with the ambulance gets the green too.`,
      `The ~250 m radius used by deployed systems is too short when queues are long: in heavy traffic the ambulance still loses ${h.geofence.signal_delay_mean_s.toFixed(0)} s, and the late, abrupt switches add <b>${h.geofence.extra_delay_others_veh_h.toFixed(1)} veh·h</b> for others, ${(h.geofence.extra_delay_others_veh_h / Math.max(0.1, h.greenwave.extra_delay_others_veh_h)).toFixed(1)}× GreenWave's.`,
      `Honest caveat: a much larger fixed radius (600–800 m) performs about as well as GreenWave in this model. The lesson is "switch early enough to clear the queue". GreenWave gets there without tuning a radius per junction and time of day; its real difference is that every request is authenticated (below).`,
    ];
    $("findings").innerHTML = items.map((x) => `<li>${x}</li>`).join("");
  }

  // ---------- security ----------
  function buildSecurity() {
    const A = state.attacks;
    if (!A) return;
    $("secNote").innerHTML = `A real ambulance drove the corridor in ${A.seeds} runs (5 m GPS noise, up to 0.9 s network delay) while attackers tried each technique. Legitimate requests accepted: <b class="ok">${A.legit.accepted}/${A.legit.requests} (${(100 * A.legit.acceptance_rate).toFixed(2)}%)</b>. Verification: median ${A.verify_latency_us.median.toFixed(0)} µs per request in pure Python.`;
    const rows = Object.entries(A.attacks).map(([name, a]) => {
      const reasons = Object.entries(a.reasons).sort((x, y) => y[1] - x[1]).map(([r, n]) => `${r.replaceAll("_", " ")} (${n})`).join(", ");
      const residual = a.expected.startsWith("accept");
      const flood = name.startsWith("A11");
      const cls = residual ? "warn" : flood ? "ok" : a.accepted === 0 ? "ok" : "bad";
      return `<tr><td>${name}</td><td class="wrap">${a.description}</td><td class="num ${cls}">${a.accepted}/${a.attempts}</td><td class="wrap">${reasons}</td><td class="wrap">${a.expected}</td></tr>`;
    });
    $("secTable").innerHTML = `<thead><tr><th>Attack</th><th>What the attacker does</th><th class="num">Accepted</th><th>Rejected because</th><th>Expected</th></tr></thead><tbody>${rows.join("")}</tbody>`;
  }

  load().catch((e) => {
    document.body.insertAdjacentHTML("afterbegin", `<p style="padding:20px;color:#fca5a5">Could not load data files: ${escapeHtml(e.message)}. Run <code>greenwave export</code> and serve the <code>web/</code> folder.</p>`);
    console.error(e);
  });
})();
