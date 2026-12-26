import { useEffect, useRef, useState } from "react";
import { ease, inside, mix, projector } from "./project3d.js";
import { layoutMap } from "./treemap.js";
import { prefersReducedMotion } from "./hooks.js";
import { plural } from "./format.js";

const TALL = 190;                                        // Longest file height in map units.
const COLOURS = ["ground", "plate", "line", "tower", "cool", "ember", "text", "lit", "import", "variable", "dead", "duplicate"];
const MARK = { "unused-import": "import", "unused-variable": "variable", "dead-function": "dead", "duplicate": "duplicate" };

// Sort non-overlapping towers back to front for the camera quadrant.
function paintOrder(towers, sx, sz) {
  const n = towers.length;
  const after = Array.from({ length: n }, () => []);
  const waits = new Array(n).fill(0);
  const behind = (a, b) => {
    let x = 0, z = 0;                                    // +1: a is behind b; -1: b is behind a.
    if (a.to.x + a.to.w <= b.to.x + 0.01) x = sx; else if (b.to.x + b.to.w <= a.to.x + 0.01) x = -sx;
    if (a.to.z + a.to.d <= b.to.z + 0.01) z = sz; else if (b.to.z + b.to.d <= a.to.z + 0.01) z = -sz;
    if (x && z && x !== z) return 0;
    return x || z;
  };
  for (let i = 0; i < n; i += 1) {
    for (let j = i + 1; j < n; j += 1) {
      const r = behind(towers[i], towers[j]);
      if (r > 0) { after[i].push(j); waits[j] += 1; } else if (r < 0) { after[j].push(i); waits[i] += 1; }
    }
  }
  const out = [], ready = [];
  for (let i = 0; i < n; i += 1) if (!waits[i]) ready.push(i);
  while (ready.length) {
    const i = ready.pop();
    out.push(towers[i]);
    for (const j of after[i]) { waits[j] -= 1; if (!waits[j]) ready.push(j); }
  }
  return out.length === n ? out : towers;
}

export default function City({ files, onOpen, label }) {
  const canvas = useRef(null);
  const world = useRef({ towers: new Map(), seen: new Set(), map: null, most: 40, version: 0, order: null, born: 0 });
  const view = useRef({ yaw: -0.62, pitch: 0.66, sway: 0, drag: null, hover: "", shapes: [], colours: null, visible: true, wake: () => {} });
  const [tip, setTip] = useState(null);

  useEffect(() => {
    const w = world.current;
    const before = w.seen.size;
    for (const f of files) w.seen.add(f.path);
    if (w.seen.size !== before || !w.map) { w.map = layoutMap([...w.seen].sort()); w.version += 1; w.order = null; }
    w.most = Math.max(w.most, ...files.map((f) => f.lines));
    const now = new Map(files.map((f) => [f.path, f]));
    const cx = w.map.width / 2, cz = w.map.height / 2;
    if (!w.born) w.born = performance.now();
    for (const t of w.map.tiles) {
      const file = now.get(t.path);
      const gx = t.w * 0.13, gz = t.h * 0.13;
      const to = { x: t.x - cx + gx, z: t.y - cz + gz, w: t.w - 2 * gx, d: t.h - 2 * gz, h: file ? 5 + TALL * Math.sqrt(file.lines / w.most) : 0 };
      let tower = w.towers.get(t.path);
      if (!tower) {
        tower = { path: t.path, at: { ...to, h: 0 }, wait: (Math.hypot(to.x, to.z) / Math.hypot(cx, cz)) * 600 };
        w.towers.set(t.path, tower);
      }
      tower.to = to;
      tower.file = file || null;
    }
    view.current.wake();
  }, [files]);

  useEffect(() => {
    const el = canvas.current;
    const ctx = el.getContext("2d");
    const v = view.current;
    const still = prefersReducedMotion();
    let frame = 0, last = performance.now();

    const readColours = () => {
      const style = getComputedStyle(el);
      v.colours = Object.fromEntries(COLOURS.map((k) => [k, style.getPropertyValue(`--city-${k}`).trim() || "#888888"]));
    };
    const size = () => {
      const ratio = Math.min(2, window.devicePixelRatio || 1);
      el.width = Math.round(el.clientWidth * ratio);
      el.height = Math.round(el.clientHeight * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    };
    const poly = (points, fill, stroke, width = 1) => {
      ctx.beginPath();
      points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
      ctx.closePath();
      if (fill) { ctx.fillStyle = fill; ctx.fill(); }
      if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = width; ctx.stroke(); }
    };

    const draw = (now) => {
      frame = 0;
      const w = world.current;
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      const width = el.clientWidth, height = el.clientHeight;
      if (!w.map || !width) return;
      const c = v.colours;
      let moving = false;
      for (const t of w.towers.values()) {
        const hold = !still && now - w.born < t.wait;
        for (const k of ["x", "z", "w", "d", "h"]) {
          const goal = k === "h" && hold ? 0 : t.to[k];
          if (still) t.at[k] = goal;
          else if (Math.abs(t.at[k] - goal) > 0.15) { t.at[k] = ease(t.at[k], goal, dt); moving = true; } else t.at[k] = goal;
        }
        if (hold) moving = true;
      }
      const swaying = !still && !v.drag && !v.hover;
      if (swaying) v.sway += dt;
      const yaw = v.yaw + Math.sin(v.sway * 0.28) * 0.14;
      // Fit bounds across the camera's sway range.
      let spanX = 0, spanZ = 0;
      for (const turn of [-0.14, 0, 0.14]) {
        const cos = Math.abs(Math.cos(v.yaw + turn)), sin = Math.abs(Math.sin(v.yaw + turn));
        spanX = Math.max(spanX, (w.map.width + 32) * cos + (w.map.height + 32) * sin);
        spanZ = Math.max(spanZ, (w.map.width + 32) * sin + (w.map.height + 32) * cos);
      }
      const scale = Math.min((width - 24) / spanX, (height - 56) / (spanZ * Math.sin(v.pitch) + TALL * Math.cos(v.pitch)));
      const project = projector({ yaw, pitch: v.pitch, scale, cx: width / 2, cy: height / 2 + (TALL * Math.cos(v.pitch) * scale) / 2.6 + 14 });
      const floor = (x, z, ww, d, y = 0) => [project(x, y, z), project(x + ww, y, z), project(x + ww, y, z + d), project(x, y, z + d)];

      ctx.clearRect(0, 0, width, height);
      const hw = w.map.width / 2, hd = w.map.height / 2;
      poly(floor(-hw - 16, -hd - 16, w.map.width + 32, w.map.height + 32), c.ground, c.line);
      for (const f of w.map.folders) poly(floor(f.x - hw, f.y - hd, f.w, f.h), c.plate, c.line);

      const sx = Math.sin(yaw) >= 0 ? 1 : -1, sz = Math.cos(yaw) >= 0 ? 1 : -1;
      const key = `${sx}${sz}${w.version}`;
      if (!w.order || w.order.key !== key) w.order = { key, list: paintOrder([...w.towers.values()], sx, sz) };
      const shapes = [];
      for (const t of w.order.list) {
        const { x, z, w: tw, d, h } = t.at;
        if (h < 0.6) continue;
        const file = t.file;
        const found = file ? Object.values(file.findings).reduce((a, b) => a + b, 0) : 0;
        const changed = Boolean(file && file.changed);
        const body = changed ? mix(c.tower, c.cool, 0.45) : c.tower;
        const hot = v.hover === t.path;
        const base = floor(x, z, tw, d), top = floor(x, z, tw, d, h);
        const faces = [];
        const walls = [];
        for (let i = 0; i < 4; i += 1) {
          const nx = [0, 1, 0, -1][i], nz = [-1, 0, 1, 0][i];
          const facing = nx * Math.sin(yaw) + nz * Math.cos(yaw) > 0.001;
          walls.push({ i, j: (i + 1) % 4, facing, side: nx * Math.cos(yaw) - nz * Math.sin(yaw) });
        }
        const marks = file ? file.marks : [];
        // Line 1 maps to the top of the tower.
        const slabs = marks.map(([line, kind]) => {
          const thick = Math.max(4.5, h / Math.max(1, file.lines));
          const at = Math.max(0, Math.min(h - thick, h - (h * Math.max(line, 1)) / Math.max(1, file.lines)));
          return { at, thick, colour: c[MARK[kind]] || c.ember };
        });
        poly(base, mix(body, "#000000", 0.5));
        for (const wall of walls) {                       // Draw far walls first so findings appear inside.
          if (wall.facing) continue;
          poly([base[wall.i], base[wall.j], top[wall.j], top[wall.i]], null, mix(body, c.ground, 0.45), 0.6);
        }
        for (const slab of slabs) {
          ctx.shadowColor = slab.colour; ctx.shadowBlur = 12;
          poly(floor(x, z, tw, d, slab.at + slab.thick), slab.colour);
          ctx.shadowBlur = 0;
          for (const wall of walls) {
            if (!wall.facing) continue;
            const low = floor(x, z, tw, d, slab.at), high = floor(x, z, tw, d, slab.at + slab.thick);
            poly([low[wall.i], low[wall.j], high[wall.j], high[wall.i]], mix(slab.colour, "#000000", wall.side > 0 ? 0.25 : 0.08));
          }
        }
        for (const wall of walls) {
          if (!wall.facing) continue;
          const face = [base[wall.i], base[wall.j], top[wall.j], top[wall.i]];
          ctx.globalAlpha = hot ? 0.72 : slabs.length ? 0.34 : 0.62;
          poly(face, mix(body, "#000000", wall.side > 0 ? 0.42 : 0.18));
          ctx.globalAlpha = 1;
          poly(face, null, mix(body, c.lit, 0.22), 0.8);
          for (let y = 24; y < h - 6; y += 24) {
            const level = floor(x, z, tw, d, y);
            ctx.beginPath(); ctx.moveTo(...level[wall.i]); ctx.lineTo(...level[wall.j]);
            ctx.strokeStyle = mix(body, c.lit, 0.1); ctx.lineWidth = 0.5; ctx.stroke();
          }
          faces.push(face);
        }
        ctx.globalAlpha = hot ? 0.95 : 0.7;
        poly(top, mix(body, c.lit, hot ? 0.55 : 0.18));
        ctx.globalAlpha = 1;
        if (found) { ctx.shadowColor = c.ember; ctx.shadowBlur = 14; }
        poly(top, null, changed ? c.cool : found ? c.ember : mix(body, c.lit, 0.4), changed || found || hot ? 1.8 : 0.8);
        ctx.shadowBlur = 0;
        faces.push(top);
        shapes.push({ tower: t, faces });
      }
      v.shapes = shapes;

      ctx.font = '600 11.5px "Recursive Variable", monospace';
      ctx.textBaseline = "middle";
      const signs = w.map.folders.filter((f) => f.w >= 90).map((f) => {
        const tallest = Math.max(0, ...[...w.towers.values()].filter((t) => {
          const mx = t.to.x + t.to.w / 2 + hw, mz = t.to.z + t.to.d / 2 + hd;
          return mx >= f.x && mx <= f.x + f.w && mz >= f.y && mz <= f.y + f.h;
        }).map((t) => t.at.h));
        const text = f.name.length > 26 ? `...${f.name.slice(-23)}` : f.name;
        const [px, py] = project(f.x + f.w / 2 - hw, tallest, f.y + f.h / 2 - hd);
        return { text, px, py, tallest, width: ctx.measureText(text).width + 14 };
      }).filter((sign) => sign.tallest > 0.6).sort((p, q) => p.py - q.py);
      const taken = [];
      for (const sign of signs) {
        const left = Math.min(Math.max(sign.px - sign.width / 2, 4), width - sign.width - 4);
        let y = sign.py - 34;
        for (let again = true; again;) {
          again = false;
          for (const o of taken) {
            if (left < o.left + o.width && left + sign.width > o.left && Math.abs(y - o.y) < 22) { y = o.y - 22; again = true; }
          }
        }
        y = Math.max(12, y);
        taken.push({ left, y, width: sign.width });
        ctx.beginPath(); ctx.moveTo(sign.px, sign.py); ctx.lineTo(sign.px, y + 9);
        ctx.strokeStyle = mix(c.text, c.ground, 0.45); ctx.lineWidth = 1; ctx.stroke();
        ctx.fillStyle = c.ground; ctx.fillRect(left, y - 9, sign.width, 18);
        ctx.strokeStyle = c.line; ctx.strokeRect(left + 0.5, y - 8.5, sign.width - 1, 17);
        ctx.fillStyle = c.text; ctx.fillText(sign.text, left + 7, y + 0.5);
      }
      if (v.visible && (moving || swaying || v.drag)) wake();
    };
    function wake() { if (!frame) frame = requestAnimationFrame(draw); }
    v.wake = wake;

    const where = (e) => { const b = el.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
    const under = (point) => {
      for (let i = v.shapes.length - 1; i >= 0; i -= 1) if (v.shapes[i].faces.some((f) => inside(point, f))) return v.shapes[i].tower;
      return null;
    };
    const down = (e) => { v.drag = { x: e.clientX, y: e.clientY, moved: 0 }; el.setPointerCapture(e.pointerId); wake(); };
    const move = (e) => {
      if (v.drag) {
        const dx = e.clientX - v.drag.x, dy = e.clientY - v.drag.y;
        v.drag = { x: e.clientX, y: e.clientY, moved: v.drag.moved + Math.abs(dx) + Math.abs(dy) };
        v.yaw += dx * 0.008;
        if (e.pointerType === "mouse") v.pitch = Math.max(0.36, Math.min(1.3, v.pitch + dy * 0.005));
        wake();
        return;
      }
      const point = where(e);
      const hit = under(point);
      v.hover = hit ? hit.path : "";
      el.style.cursor = hit && hit.file ? "pointer" : "grab";
      setTip(hit && hit.file ? { x: point[0], y: point[1], file: hit.file, width: el.clientWidth } : null);
      wake();
    };
    const up = (e) => {
      const drag = v.drag;
      v.drag = null;
      if (drag && drag.moved < 6) { const hit = under(where(e)); if (hit && hit.file) onOpen(hit.path); }
      wake();
    };
    const leave = () => { v.hover = ""; setTip(null); wake(); };
    const keys = (e) => {
      const turn = { ArrowLeft: -0.18, ArrowRight: 0.18 }[e.key], tilt = { ArrowUp: 0.1, ArrowDown: -0.1 }[e.key];
      if (turn === undefined && tilt === undefined) return;
      e.preventDefault();
      if (turn) v.yaw += turn; else v.pitch = Math.max(0.36, Math.min(1.3, v.pitch + tilt));
      wake();
    };
    el.addEventListener("pointerdown", down);
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up);
    el.addEventListener("pointercancel", () => { v.drag = null; });
    el.addEventListener("pointerleave", leave);
    el.addEventListener("keydown", keys);
    // Redraw synchronously after resize to avoid a blank frame.
    const resized = new ResizeObserver(() => { size(); cancelAnimationFrame(frame); draw(performance.now()); });
    resized.observe(el);
    const seen = new IntersectionObserver(([entry]) => { v.visible = entry.isIntersecting; if (v.visible) { last = performance.now(); wake(); } });
    seen.observe(el);
    const themed = new MutationObserver(() => { readColours(); wake(); });
    themed.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const system = matchMedia("(prefers-color-scheme: dark)");
    const repaint = () => { readColours(); wake(); };
    system.addEventListener("change", repaint);
    readColours();
    size();
    wake();
    return () => {
      cancelAnimationFrame(frame);
      frame = 0;
      resized.disconnect(); seen.disconnect(); themed.disconnect();
      system.removeEventListener("change", repaint);
      el.removeEventListener("pointerdown", down); el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up);
      el.removeEventListener("pointerleave", leave); el.removeEventListener("keydown", keys);
    };
  }, [onOpen]);

  const found = tip ? Object.entries(tip.file.findings) : [];
  return (
    <div className="city">
      <canvas ref={canvas} className="city-canvas" tabIndex={0} role="img" aria-label={label} />
      {tip && (
        <div className="tip" style={{ left: Math.min(tip.x + 16, tip.width - 250), top: Math.max(0, tip.y - 10) }}>
          <span className="tip-path">{tip.file.path}</span>
          <strong>{plural(tip.file.lines, "line")}</strong>
          {found.map(([kind, n]) => <span key={kind} className="tip-line">{n} {kind.replace("-", " ")}</span>)}
          {tip.file.changed && <span className="tip-line">{tip.file.changed === "added" ? "New in this commit" : "Changed in this commit"}</span>}
          <span className="tip-hint">Click to read it</span>
        </div>
      )}
      <ul className="city-key" aria-label="How to read the map">
        <li><i className="key-tall" />taller is a longer file</li>
        <li><i className="key-ember" />glows where the checks found something, line 1 at the top</li>
        <li><i className="key-cool" />changed in this commit</li>
        <li>drag to turn</li>
      </ul>
    </div>
  );
}
