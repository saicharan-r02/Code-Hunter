import { useEffect, useRef, useState } from "react";
import { tokenize, languageOf } from "./highlight.js";
import { ease } from "./project3d.js";
import { prefersReducedMotion } from "./hooks.js";

const PY = languageOf("x.py");
// [code, what the lens shows on this line]
const LINES = [
  ["import json", { kind: "unused-import", note: "imported, never used" }],
  ["from shop.data import prices"],
  [""],
  ["def cart_total(cart):"],
  ["    total = 0"],
  ["    rate = 0.18", { kind: "unused-variable", note: "set, never read" }],
  ["    for name, count in cart:"],
  ["        price = prices.get(name, 0)", { kind: "duplicate", note: "these 2 lines are also in order_total" }],
  ["        total += price * count", { kind: "duplicate" }],
  ["    return total"],
  [""],
  ["def old_total(cart):", { kind: "dead-function", note: "nothing calls this" }],
  ["    return sum(count for _, count in cart)", { kind: "dead-function" }],
  [""],
  ["def order_total(order):"],
  ["    total = 0"],
  ["    for name, count in order.items:"],
  ["        price = prices.get(name, 0)", { kind: "duplicate" }],
  ["        total += price * count", { kind: "duplicate" }],
  ["    return total + order.shipping"],
];
const STOPS = [0, 5, 11, 7, 17];                         // where the lens goes when nobody is moving it

function Code({ xray }) {
  return (
    <ol className="lens-code">
      {LINES.map(([text, mark], i) => (
        <li key={i} className={xray && mark ? `mark-line is-${mark.kind}` : undefined}>
          <span className="no">{i + 1}</span>
          <span className="tx">{xray || !text ? text || " " : tokenize(text, PY).map(([cls, piece], k) => (cls ? <span key={k} className={`t-${cls}`}>{piece}</span> : piece))}</span>
          {xray && mark && mark.note && <span className="tag">{mark.note}</span>}
        </li>
      ))}
    </ol>
  );
}

export default function Lens() {
  const frame = useRef(null);
  const [all, setAll] = useState(false);

  useEffect(() => {
    const el = frame.current;
    const still = prefersReducedMotion();
    const at = { x: 0, y: 0, r: 0 };
    const goal = { x: 0, y: 0 };
    let raf = 0, last = performance.now(), touched = -1e9, stop = 0, since = -1e9, visible = true;

    const spot = (line) => {                              // the middle of a line of the code, inside the frame
      const row = el.querySelectorAll(".lens-under li")[line];
      if (!row) return { x: 200, y: 100 };
      return { x: Math.min(el.clientWidth * 0.34, 260), y: row.offsetTop + row.offsetHeight / 2 };
    };
    const radius = () => Math.max(86, Math.min(150, el.clientWidth * 0.17));
    const put = () => { el.style.setProperty("--x", `${at.x}px`); el.style.setProperty("--y", `${at.y}px`); el.style.setProperty("--r", `${at.r}px`); };
    const tick = (now) => {
      raf = 0;
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      if (!still && now - touched > 3500 && now - since > 2300) { Object.assign(goal, spot(STOPS[stop % STOPS.length])); stop += 1; since = now; }
      const speed = now - touched < 3500 ? 16 : 3.2;
      at.x = still ? goal.x : ease(at.x, goal.x, dt, speed);
      at.y = still ? goal.y : ease(at.y, goal.y, dt, speed);
      at.r = still ? radius() : ease(at.r, radius(), dt, 3);
      put();
      if (visible && !still) raf = requestAnimationFrame(tick);
    };
    const wake = () => { if (!raf) { last = performance.now(); raf = requestAnimationFrame(tick); } };
    const follow = (e) => {
      const b = el.getBoundingClientRect();
      goal.x = e.clientX - b.left;
      goal.y = e.clientY - b.top;
      touched = performance.now();
      wake();
    };
    Object.assign(goal, spot(0));
    at.x = goal.x; at.y = goal.y;
    el.addEventListener("pointermove", follow);
    el.addEventListener("pointerdown", follow);
    const seen = new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; if (visible) wake(); });
    seen.observe(el);
    wake();
    return () => { cancelAnimationFrame(raf); raf = 0; seen.disconnect(); el.removeEventListener("pointermove", follow); el.removeEventListener("pointerdown", follow); };
  }, []);

  return (
    <figure className={all ? "lens is-all" : "lens"}>
      <div className="lens-frame" ref={frame}>
        <div className="lens-under"><Code /></div>
        <div className="lens-over" aria-hidden={all ? undefined : "true"}><Code xray /></div>
        <span className="lens-ring" aria-hidden="true"><i /></span>
      </div>
      <figcaption>
        <span>An example file. Move the lens over it.</span>
        <button type="button" className="btn btn-quiet" aria-pressed={all} onClick={() => setAll(!all)}>{all ? "Use the lens" : "Show everything"}</button>
      </figcaption>
    </figure>
  );
}
