/* Zoombares Zeitreihen-Diagramm (SVG): Panels mit gemeinsamer Zeitachse, Fadenkreuz mit Tooltip,
   Mausrad-Zoom, Ziehen zum Verschieben, Zwei-Finger-Zoom, Doppelklick zum Zurücksetzen, Tastatur. */
"use strict";

const TimeChart = (() => {
  const MIN = 60, HOUR = 3600, DAY = 86400;
  const X_STEPS = [5 * MIN, 15 * MIN, 30 * MIN, HOUR, 2 * HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, DAY, 2 * DAY];
  const WD = ["So", "Mo", "Di", "Mi", "Do", "Fr", "Sa"];
  const pad = (n) => String(n).padStart(2, "0");
  const hm = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const dayLabel = (d) => `${WD[d.getDay()]} ${pad(d.getDate())}.${pad(d.getMonth() + 1)}.`;
  const isNum = (v) => typeof v === "number" && Number.isFinite(v);

  function niceStep(span, maxTicks) {
    const raw = span / Math.max(1, maxTicks);
    const mag = 10 ** Math.floor(Math.log10(raw));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * mag >= raw) return m * mag;
    return 10 * mag;
  }

  function bisect(pts, t) {   // erster Index mit pts[i].t >= t
    let lo = 0, hi = pts.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (pts[mid].t < t) lo = mid + 1; else hi = mid; }
    return lo;
  }

  function create(el, opts) {
    const o = { height: 300, padL: 46, padR: 14, padT: 8, padB: 24, gap: 16, minSpan: 15 * MIN, gapSec: 600, ...opts };
    let data = [];
    let view = null;           // [t0, t1]
    let defaultSpan = o.defaultSpan || DAY;
    let hoverT = null;
    let width = el.clientWidth || 800;
    const tip = document.createElement("div");
    tip.className = "chart-tip";
    tip.setAttribute("aria-hidden", "true");

    el.tabIndex = 0;
    el.setAttribute("role", "img");

    const bounds = () => (o.bounds ? o.bounds(data) : [data.length ? data[0].t : 0, data.length ? data[data.length - 1].t : 1]);
    const plotW = () => Math.max(50, width - o.padL - o.padR);
    const xOf = (t) => o.padL + ((t - view[0]) / (view[1] - view[0])) * plotW();
    const tOf = (x) => view[0] + ((x - o.padL) / plotW()) * (view[1] - view[0]);

    function clampView(t0, t1) {
      const [b0, b1] = bounds();
      const maxSpan = Math.max(o.minSpan, b1 - b0);
      let span = Math.min(Math.max(t1 - t0, o.minSpan), maxSpan);
      let a = t0, b = t0 + span;
      if (b > b1) { b = b1; a = b1 - span; }
      if (a < b0) { a = b0; b = Math.min(b1, b0 + span); }
      return [a, b];
    }

    function setView(t0, t1, silent) {
      view = clampView(t0, t1);
      if (!silent && o.onView) o.onView(view, isDefault());
      render();
    }
    function isDefault() {
      const [, b1] = bounds();
      return Math.abs(view[1] - b1) < 90 && Math.abs(view[1] - view[0] - Math.min(defaultSpan, b1 - bounds()[0])) < 90;
    }
    function reset(span) {
      if (span) defaultSpan = span;
      const [b0, b1] = bounds();
      const end = o.defaultEnd ? o.defaultEnd(data, b1) : b1;
      const start = o.defaultStart ? o.defaultStart(data, b0) : end - defaultSpan;
      setView(start, end);
    }

    function setData(points) {
      const wasEmpty = !data.length;
      const follow = view && view[1] >= bounds()[1] - 120;
      const span = view ? view[1] - view[0] : null;
      data = points;
      if (!view || wasEmpty) { reset(); return; }
      if (follow) { const b1 = bounds()[1]; view = clampView(b1 - span, b1); } else view = clampView(view[0], view[1]);
      render();
    }

    // --------------------------------------------------------------- Zeichnen
    function visibleSeries(panelIdx) { return o.series.filter((s) => s.panel === panelIdx && s.visible !== false); }

    function downsample(pts, keys) {
      const px = plotW();
      if (pts.length <= px / 1.5) return pts;
      const bucketSec = ((view[1] - view[0]) / px) * 2;
      const out = [];
      let cur = null;
      for (const p of pts) {
        const b = Math.floor((p.t - view[0]) / bucketSec);
        if (!cur || cur.b !== b) {
          if (cur) out.push(finish(cur));
          cur = { b, n: 0, t: 0, s: {}, c: {} };
        }
        cur.n++; cur.t += p.t;
        for (const k of keys) if (isNum(p[k])) { cur.s[k] = (cur.s[k] || 0) + p[k]; cur.c[k] = (cur.c[k] || 0) + 1; }
      }
      if (cur) out.push(finish(cur));
      return out;
      function finish(c) {
        const r = { t: c.t / c.n };
        for (const k of keys) r[k] = c.c[k] ? c.s[k] / c.c[k] : null;
        return r;
      }
    }

    function linePath(pts, key, y, step) {
      let d = "", pen = false, last = null;
      for (const p of pts) {
        const v = p[key];
        if (!isNum(v)) { pen = false; last = p; continue; }
        if (last && !step && p.t - last.t > Math.max(o.gapSec, (view[1] - view[0]) / plotW() * 4)) pen = false;
        const x = xOf(p.t), yy = y(v);
        if (step) {
          const x1 = xOf(p.t1);
          d += pen && last && Math.abs(last.t1 - p.t) < 1 ? `L${x.toFixed(1)},${yy.toFixed(1)}` : `M${x.toFixed(1)},${yy.toFixed(1)}`;
          d += `L${x1.toFixed(1)},${yy.toFixed(1)}`;
        } else {
          d += `${pen ? "L" : "M"}${x.toFixed(1)},${yy.toFixed(1)}`;
        }
        pen = true;
        last = p;
      }
      return d;
    }

    function render() {
      if (!view) return;
      width = el.clientWidth || width;
      const H = o.height;
      if (!data.length) {
        el.innerHTML = `<div class="empty">${o.emptyText || "Keine Daten"}</div>`;
        return;
      }
      const i0 = Math.max(0, bisect(data, view[0]) - 1);
      const i1 = Math.min(data.length, bisect(data, view[1]) + 1);
      const raw = data.slice(i0, i1);
      const keys = o.series.map((s) => s.key);
      const stepMode = o.series.some((s) => s.step);
      const pts = stepMode ? raw : downsample(raw, keys);

      // Panels aufteilen
      const totalW = o.panels.reduce((a, p) => a + p.weight, 0);
      const avail = H - o.padT - o.padB - o.gap * (o.panels.length - 1);
      let top = o.padT;
      const panels = o.panels.map((p) => {
        const h = (avail * p.weight) / totalW;
        const r = { ...p, top, h };
        top += h + o.gap;
        return r;
      });

      let svg = "";
      // Zeitachse
      const span = view[1] - view[0];
      const step = X_STEPS.find((s) => (s / span) * plotW() >= 78) || 7 * DAY;
      const first = new Date(view[0] * 1000);
      if (step >= DAY) first.setHours(0, 0, 0, 0);
      else if (step >= HOUR) first.setMinutes(0, 0, 0), first.setHours(first.getHours() - (first.getHours() % (step / HOUR)));
      else first.setMinutes(first.getMinutes() - (first.getMinutes() % (step / MIN)), 0, 0);
      let ticks = "";
      for (let t = first.getTime() / 1000; t <= view[1]; t += step) {
        if (t < view[0]) continue;
        const d = new Date(t * 1000);
        const x = xOf(t);
        const midnight = d.getHours() === 0 && d.getMinutes() === 0;
        ticks += `<line class="gridline" x1="${x}" x2="${x}" y1="${o.padT}" y2="${H - o.padB}"${midnight ? "" : ' stroke-dasharray="2 4"'}/>`;
        ticks += `<text x="${x}" y="${H - 7}" text-anchor="middle"${midnight ? ' font-weight="600"' : ""}>${step >= DAY || midnight ? dayLabel(d) : hm(d)}</text>`;
      }
      svg += ticks;

      // Bänder (z. B. geplante Ladezeiten)
      if (o.bands) {
        for (const b of o.bands()) {
          const x0 = Math.max(o.padL, xOf(b.t0)), x1 = Math.min(o.padL + plotW(), xOf(b.t1));
          if (x1 <= x0) continue;
          for (const p of panels) svg += `<rect class="${b.cls}" x="${x0}" y="${p.top}" width="${x1 - x0}" height="${p.h}" rx="3"/>`;
        }
      }

      const scales = [];
      panels.forEach((p, pi) => {
        const ss = visibleSeries(pi);
        let lo, hi;
        if (isNum(p.min) && isNum(p.max)) { lo = p.min; hi = p.max; }
        else {
          lo = Infinity; hi = -Infinity;
          for (const q of pts) for (const s of ss) { const v = q[s.key]; if (isNum(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }
          if (!Number.isFinite(lo)) { lo = 0; hi = 1; }
          if (p.zero !== false) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
          if (p.minRange && hi - lo < p.minRange) hi = lo + p.minRange;
          const st = niceStep(hi - lo, p.ticks || 4);
          lo = Math.floor(lo / st) * st; hi = Math.ceil(hi / st) * st;
          if (hi === lo) hi = lo + st;
        }
        const y = (v) => p.top + p.h - ((v - lo) / (hi - lo)) * p.h;
        scales.push(y);
        const st = isNum(p.tickStep) ? p.tickStep : niceStep(hi - lo, p.ticks || 4);
        for (let v = lo; v <= hi + st * 1e-6; v += st) {
          const yy = y(v);
          svg += `<line class="${Math.abs(v) < st * 1e-6 && lo < 0 ? "zero" : "gridline"}" x1="${o.padL}" x2="${o.padL + plotW()}" y1="${yy}" y2="${yy}"/>`;
          svg += `<text x="${o.padL - 6}" y="${yy + 4}" text-anchor="end">${p.fmt ? p.fmt(v) : v}</text>`;
        }
        if (p.label) svg += `<text class="panel-label" x="${o.padL + 4}" y="${p.top + 12}">${p.label}</text>`;
        for (const s of ss) {
          const d = linePath(pts, s.key, y, s.step);
          if (!d) continue;
          if (s.area) {
            const base = y(Math.max(lo, 0));
            const segs = d.split("M").filter(Boolean).map((seg) => {
              const coords = seg.split("L");
              const fx = coords[0].split(",")[0], lx = coords[coords.length - 1].split(",")[0];
              return `M${seg}L${lx},${base}L${fx},${base}Z`;
            }).join("");
            svg += `<path d="${segs}" style="fill:var(${s.color});opacity:.16"/>`;
          }
          svg += `<path d="${d}" fill="none" style="stroke:var(${s.color})" stroke-width="${s.width || 2}"
                    stroke-linejoin="round" stroke-linecap="round"${s.dash ? ` stroke-dasharray="${s.dash}"` : ""}/>`;
        }
      });

      // Jetzt-Linie
      if (o.now) {
        const tn = o.now();
        if (tn >= view[0] && tn <= view[1]) svg += `<line class="now-line" x1="${xOf(tn)}" x2="${xOf(tn)}" y1="${o.padT}" y2="${H - o.padB}"/>`;
      }

      // Fadenkreuz
      let crossHtml = "";
      if (hoverT !== null) {
        const idx = nearest(hoverT);
        const p = idx >= 0 ? data[idx] : null;
        if (p) {
          const tx = stepMode ? Math.min(Math.max(hoverT, view[0]), view[1]) : p.t;
          const x = xOf(tx);
          svg += `<line class="cross" x1="${x}" x2="${x}" y1="${o.padT}" y2="${H - o.padB}"/>`;
          panels.forEach((pn, pi) => {
            for (const s of visibleSeries(pi)) {
              const v = p[s.key];
              if (isNum(v)) svg += `<circle cx="${x}" cy="${scales[pi](v)}" r="4.5" style="fill:var(${s.color});stroke:var(--glass-strong)" stroke-width="2"/>`;
            }
          });
          crossHtml = o.tooltip ? o.tooltip(p, tx) : "";
          const tipLeft = x + 16 + 200 > width ? x - 16 - 200 : x + 16;
          tip.style.transform = `translate(${Math.max(0, tipLeft)}px, ${o.padT + 4}px)`;
        }
      }

      el.innerHTML = `<svg viewBox="0 0 ${width} ${H}" height="${H}" aria-hidden="true">${svg}</svg>`;
      el.setAttribute("aria-label", o.ariaLabel ? o.ariaLabel(view) : "Diagramm");
      tip.innerHTML = crossHtml;
      tip.classList.toggle("show", !!crossHtml);
      el.append(tip);
      if (typeof hint !== "undefined" && hint.classList.contains("show")) el.append(hint);
    }

    function nearest(t) {
      if (!data.length) return -1;
      if (o.series.some((s) => s.step)) {
        const i = bisect(data, t + 1e-6) - 1;
        return i >= 0 && t < data[i].t1 ? i : -1;
      }
      const i = bisect(data, t);
      const cands = [i - 1, i].filter((k) => k >= 0 && k < data.length);
      let best = -1, bd = Infinity;
      for (const k of cands) { const d = Math.abs(data[k].t - t); if (d < bd) { bd = d; best = k; } }
      return bd <= Math.max(o.gapSec, (view[1] - view[0]) / plotW() * 6) ? best : -1;
    }

    // --------------------------------------------------------------- Bedienung
    let frame = 0;
    const schedule = () => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; render(); }); };
    const localX = (e) => e.clientX - el.getBoundingClientRect().left;

    function zoomAt(x, factor) {
      const tc = tOf(Math.min(Math.max(x, o.padL), o.padL + plotW()));
      const t0 = tc - (tc - view[0]) * factor, t1 = tc + (view[1] - tc) * factor;
      setView(t0, t1);
    }
    function panBy(dt) { setView(view[0] + dt, view[1] + dt); }

    // Mausrad zoomt nur nach einem Klick ins Diagramm oder mit Strg/⌘ – sonst scrollt die Seite normal weiter.
    let active = false, hintTimer = 0;
    const hint = document.createElement("div");
    hint.className = "chart-wheel-hint";
    hint.textContent = "Zum Zoomen ins Diagramm klicken oder Strg + Mausrad";
    const deactivate = () => { active = false; el.classList.remove("active"); };
    el.addEventListener("wheel", (e) => {
      if (!view || !data.length) return;
      if (!active && !e.ctrlKey && !e.metaKey) {
        if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
          if (!hint.isConnected) el.append(hint);
          hint.classList.add("show");
          clearTimeout(hintTimer);
          hintTimer = setTimeout(() => hint.classList.remove("show"), 1400);
        }
        return;
      }
      e.preventDefault();
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) { panBy((e.deltaX / plotW()) * (view[1] - view[0])); return; }
      zoomAt(localX(e), Math.exp(Math.sign(e.deltaY) * Math.min(Math.abs(e.deltaY), 120) * 0.0022));
    }, { passive: false });

    const pointers = new Map();
    let drag = null, pinch = null, moved = false;
    el.addEventListener("pointerdown", (e) => {
      if (!view || !data.length || (e.pointerType === "mouse" && e.button !== 0)) return;
      active = true; el.classList.add("active"); hint.classList.remove("show");
      pointers.set(e.pointerId, localX(e));
      el.setPointerCapture(e.pointerId);
      moved = false;
      if (pointers.size === 1) drag = { x: localX(e), view: [...view] };
      if (pointers.size === 2) {
        const xs = [...pointers.values()];
        pinch = { d: Math.abs(xs[0] - xs[1]) || 1, c: (xs[0] + xs[1]) / 2, view: [...view] };
        drag = null;
      }
    });
    el.addEventListener("pointermove", (e) => {
      if (!view) return;
      const x = localX(e);
      if (pointers.has(e.pointerId)) {
        pointers.set(e.pointerId, x);
        if (pinch && pointers.size === 2) {
          const xs = [...pointers.values()];
          const d = Math.abs(xs[0] - xs[1]) || 1;
          const f = pinch.d / d;
          const span = (pinch.view[1] - pinch.view[0]) * f;
          const tc = pinch.view[0] + ((pinch.c - o.padL) / plotW()) * (pinch.view[1] - pinch.view[0]);
          view = clampView(tc - ((pinch.c - o.padL) / plotW()) * span, tc - ((pinch.c - o.padL) / plotW()) * span + span);
          moved = true; hoverT = null; schedule();
          return;
        }
        if (drag && Math.abs(x - drag.x) > 3) {
          moved = true;
          el.classList.add("dragging");
          const dt = ((drag.x - x) / plotW()) * (drag.view[1] - drag.view[0]);
          view = clampView(drag.view[0] + dt, drag.view[1] + dt);
          hoverT = null; schedule();
          return;
        }
      }
      if (e.pointerType === "mouse" || pointers.has(e.pointerId)) { hoverT = tOf(x); schedule(); }
    });
    const end = (e) => {
      if (pointers.has(e.pointerId)) {
        pointers.delete(e.pointerId);
        if (!moved && e.type === "pointerup" && e.pointerType !== "mouse") { hoverT = tOf(localX(e)); schedule(); }
        if (moved && o.onView) o.onView(view, isDefault());
      }
      if (pointers.size < 2) pinch = null;
      if (!pointers.size) { drag = null; el.classList.remove("dragging"); }
    };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
    el.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse" && !pointers.size) { hoverT = null; deactivate(); schedule(); } });
    el.addEventListener("blur", deactivate);
    el.addEventListener("dblclick", () => reset());
    el.addEventListener("keydown", (e) => {
      if (!view) return;
      const span = view[1] - view[0];
      const k = { ArrowLeft: () => panBy(-span * 0.15), ArrowRight: () => panBy(span * 0.15),
                  "+": () => zoomAt(o.padL + plotW() / 2, 0.75), "=": () => zoomAt(o.padL + plotW() / 2, 0.75),
                  "-": () => zoomAt(o.padL + plotW() / 2, 1.33), Home: () => reset(), Escape: () => { hoverT = null; render(); } }[e.key];
      if (k) { e.preventDefault(); k(); }
    });
    new ResizeObserver(() => { if (Math.abs((el.clientWidth || 0) - width) > 2) schedule(); }).observe(el);

    return { setData, setView, reset, render, get view() { return view; }, get data() { return data; } };
  }

  return { create, dayLabel, hm };
})();
