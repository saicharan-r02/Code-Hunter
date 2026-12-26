import { useEffect, useRef, useState } from "react";
import { ease, projector } from "./project3d.js";
import { prefersReducedMotion } from "./hooks.js";

const STEPS = [
  { command: "hunt add .", title: "Your files become blobs", text: "A blob is the bytes of a file, named by their own fingerprint. The same content always gets the same name, so it is stored only once." },
  { command: 'hunt commit -m "first"', title: "A tree and a commit hold them", text: "The tree lists which name has which blob. The commit points at the tree, at the commit before it, and says who and why." },
  { command: "hunt push", title: "Only what is missing travels", text: "Your server already has the older commit. hunt packs the new objects and sends those, nothing else." },
  { command: "hunt review", title: "Then the hunt starts", text: "Each changed file is checked, by rules first and then by a local model. Your code never leaves your computer." },
];

// Positions are [x, y, z] at each step.
const PIECES = [
  { id: "app", kind: "blob", name: "app.py", sha: "a0964ca", at: [[-190, 70, 30], [-200, -60, 70], [150, -60, 70], [-200, 30, 30]] },
  { id: "cart", kind: "blob", name: "cart.py", sha: "aa11c87", at: [[0, 70, 0], [0, -60, 40], [300, -60, 40], [0, 30, 30]] },
  { id: "util", kind: "blob", name: "util.py", sha: "e9d60e1", found: "unused import", at: [[190, 70, -30], [200, -60, 10], [450, -60, 10], [200, 30, 30]] },
  { id: "tree", kind: "tree", name: "tree", sha: "lists 3 names", at: [[0, -20, 0], [0, 45, 0], [300, 45, 0], [0, 150, -40]] },
  { id: "commit", kind: "commit", name: "commit", sha: "first", at: [[0, -20, 0], [0, 150, -30], [300, 150, -30], [0, 150, -40]] },
  { id: "parent", kind: "parent", name: "commit", sha: "before", at: [[-260, 150, -60], [-230, 150, -60], [70, 150, -60], [-260, 150, -60]] },
];
const HIDDEN = { tree: [true, false, false, true], commit: [true, false, false, true], parent: [true, false, false, true] };
const LINKS = [["commit", "tree"], ["commit", "parent"], ["tree", "app"], ["tree", "cart"], ["tree", "util"]];
// Camera targets by step: [center x, turn].
const CAMERA = [[0, -0.34], [-20, 0.3], [190, -0.22], [0, 0.0]];

export default function Story() {
  const section = useRef(null);
  const stage = useRef(null);
  const [step, setStep] = useState(0);
  const stepRef = useRef(0);

  useEffect(() => {
    const el = stage.current;
    const still = prefersReducedMotion();
    const nodes = Object.fromEntries(PIECES.map((p) => [p.id, el.querySelector(`[data-piece="${p.id}"]`)]));
    const lines = [...el.querySelectorAll("line")];
    const plate = el.querySelector(".plate");
    const now = Object.fromEntries(PIECES.map((p) => [p.id, { x: p.at[0][0], y: p.at[0][1], z: p.at[0][2], o: HIDDEN[p.id]?.[0] ? 0 : 1 }]));
    const cam = { x: CAMERA[0][0], yaw: CAMERA[0][1] };
    let raf = 0, last = performance.now();

    const tick = (time) => {
      raf = 0;
      const dt = Math.min(0.05, (time - last) / 1000);
      last = time;
      const s = stepRef.current;
      let moving = false;
      const move = (obj, key, goal, speed = 5) => {
        if (still || Math.abs(obj[key] - goal) < 0.004) obj[key] = goal;
        else { obj[key] = ease(obj[key], goal, dt, speed); moving = true; }
      };
      move(cam, "x", s === 2 && el.clientWidth < 560 ? 250 : CAMERA[s][0], 3);       // a narrow screen aims further right
      move(cam, "yaw", CAMERA[s][1], 3);
      const width = el.clientWidth, height = el.clientHeight;
      const scale = Math.min(width / (width < 560 ? 530 : 640), height / 440, 1.25);
      const project = projector({ yaw: cam.yaw, pitch: 0.3, scale, cx: width / 2, cy: height * 0.56 });
      const where = {};
      for (const p of PIECES) {
        const n = now[p.id], [x, y, z] = p.at[s];
        move(n, "x", x); move(n, "y", y); move(n, "z", z);
        move(n, "o", HIDDEN[p.id]?.[s] ? 0 : 1, 6);
        const [sx, sy, depth] = project(n.x - cam.x, n.y - 30, n.z);
        where[p.id] = [sx, sy, n.o];
        const near = 1 + depth / 1400;
        nodes[p.id].style.transform = `translate(${sx}px, ${sy}px) translate(-50%, -50%) scale(${scale * near})`;
        nodes[p.id].style.opacity = n.o;
        nodes[p.id].style.zIndex = Math.round(depth + 1000);
      }
      LINKS.forEach(([a, b], i) => {
        const line = lines[i];
        line.setAttribute("x1", where[a][0]); line.setAttribute("y1", where[a][1]);
        line.setAttribute("x2", where[b][0]); line.setAttribute("y2", where[b][1]);
        line.style.opacity = Math.min(where[a][2], where[b][2]);
      });
      const corners = [[10, -130, -90], [460, -130, -90], [460, -130, 120], [10, -130, 120]].map(([x, y, z]) => project(x - cam.x, y, z));
      plate.setAttribute("points", corners.map((c) => `${c[0]},${c[1]}`).join(" "));
      plate.style.opacity = s === 2 ? 1 : 0;
      const label = el.querySelector(".plate-label");
      const [lx, ly] = project(300 - cam.x, -130, 150);
      label.style.transform = `translate(${lx}px, ${ly}px) translate(-50%, 0)`;
      label.style.opacity = s === 2 ? 1 : 0;
      if (moving) raf = requestAnimationFrame(tick);
    };
    const wake = () => { if (!raf) { last = performance.now(); raf = requestAnimationFrame(tick); } };

    const scroll = () => {
      if (!section.current) return;
      const box = section.current.getBoundingClientRect();
      const room = box.height - window.innerHeight;
      const p = room > 0 ? Math.max(0, Math.min(0.999, -box.top / room)) : 0;
      const s = Math.floor(p * STEPS.length);
      if (s !== stepRef.current) { stepRef.current = s; setStep(s); }
      wake();
    };
    const resized = new ResizeObserver(wake);
    resized.observe(el);
    window.addEventListener("scroll", scroll, { passive: true });
    scroll();
    return () => { cancelAnimationFrame(raf); raf = 0; resized.disconnect(); window.removeEventListener("scroll", scroll); };
  }, []);

  const show = (i) => {
    const el = section.current;
    const room = el.offsetHeight - window.innerHeight;
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY + (room * (i + 0.5)) / STEPS.length, behavior: prefersReducedMotion() ? "auto" : "smooth" });
  };

  return (
    <section className="story" ref={section} aria-labelledby="story-h">
      <div className="story-pin">
        <div className="story-words">
          <h2 id="story-h" className="display">What really happens inside</h2>
          <ol>
            {STEPS.map((s, i) => (
              <li key={s.command} className={i === step ? "is-now" : undefined}>
                <button type="button" onClick={() => show(i)} aria-current={i === step ? "step" : undefined}><code>{s.command}</code></button>
                <div className="story-more"><div><h3>{s.title}</h3><p>{s.text}</p></div></div>
              </li>
            ))}
          </ol>
        </div>
        <div className={`story-stage step-${step}`} ref={stage} aria-hidden="true">
          <svg className="story-lines"><polygon className="plate" />{LINKS.map(([a, b]) => <line key={a + b} />)}</svg>
          {PIECES.map((p) => (
            <div key={p.id} data-piece={p.id} className={`obj obj-${p.kind}${p.found ? " has-found" : ""}`}>
              <span className="obj-name">{p.name}</span>
              <span className="obj-sha">{p.kind === "blob" ? `blob ${p.sha}` : p.sha}</span>
              {p.kind === "blob" && <span className="obj-verdict">{p.found || "clean"}</span>}
            </div>
          ))}
          <span className="plate-label">your server</span>
        </div>
      </div>
    </section>
  );
}
