import { memo, useCallback, useMemo, useRef, useState } from "react";
import { layoutMap } from "./treemap.js";

const SHOWN_KINDS = ["unused-import", "unused-variable", "dead-function"];
const KIND_WORDS = { "unused-import": "unused import", "unused-variable": "unused variable", "dead-function": "dead function" };
const MAX_SIMILAR_ARCS = 30;

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// Every file is a tile. Files with findings carry flagging tape (a pink tile and a small flag); repeated code is joined by arcs.
function buildArcs(report, index, show) {
  const arcs = [];
  const seen = new Set();
  const add = (kind, id, a, b, weight, extra) => {
    if (a === b || !index.has(a) || !index.has(b)) return;
    const key = `${kind}|${[a, b].sort().join("|")}`;
    if (seen.has(key)) return;
    seen.add(key);
    arcs.push({ kind, id, a, b, weight, ...extra });
  };
  if (show.duplicate) {
    for (const d of report.duplicates) {
      const where = [...new Set(d.occurrences.map((o) => o.path))];
      for (let i = 0; i < where.length; i += 1) {
        for (let j = i + 1; j < where.length; j += 1) add("duplicate", d.id, where[i], where[j], d.lines, { lines: d.lines });
      }
    }
  }
  if (show.similar) {
    const top = [...report.similar].sort((x, y) => y.similarity - x.similarity);
    let used = 0;
    for (const s of top) {
      if (used >= MAX_SIMILAR_ARCS) break;
      const before = arcs.length;
      add("similar", `${s.path}-${s.chunk.start}-${s.other.path}-${s.other.start}`, s.path, s.other.path, s.similarity, { similarity: s.similarity });
      if (arcs.length > before) used += 1;
    }
  }
  return arcs;
}

const Tile = memo(function Tile({ t, count, heat, reused, error, flagged, state, onEnter, onLeave, onPick }) {
  const style = {
    "--d": `${Math.round(((t.x + t.w / 2) / t.mapWidth) * 900)}ms`,
    "--tile-fill": count ? `color-mix(in oklab, var(--flag) ${Math.round(30 + heat * 70)}%, var(--tile-clean))` : undefined,
  };
  const cls = ["tile", count ? "tile-hit" : "", reused && !count ? "tile-reused" : "", error ? "tile-error" : "", state].filter(Boolean).join(" ");
  const interactive = flagged;
  return (
    <g
      className={cls}
      style={style}
      onPointerEnter={() => onEnter(t.path)}
      onPointerLeave={onLeave}
      onClick={interactive ? () => onPick(t.path) : undefined}
      onKeyDown={interactive ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onPick(t.path); } } : undefined}
      tabIndex={interactive ? 0 : undefined}
      role={interactive ? "button" : undefined}
      aria-label={interactive ? `${t.path}: ${plural(count, "finding")}. Show them.` : undefined}
      onFocus={interactive ? () => onEnter(t.path) : undefined}
      onBlur={interactive ? onLeave : undefined}
    >
      <rect className="tile-body" x={t.x} y={t.y} width={t.w} height={t.h} rx="4" />
      {count > 0 && <path className="tape" d={`M${t.x + t.w - 13} ${t.y} h13 v13 Z`} />}
    </g>
  );
});

// While a review runs the files are not all known yet: a grid with one cell per file lights up as the files are done.
export function ScanGrid({ total, done }) {
  const cols = Math.max(6, Math.min(34, Math.ceil(Math.sqrt(Math.max(1, total) * 2.4))));
  const rows = Math.ceil(Math.max(1, total) / cols);
  const w = 28, h = 20, gap = 5;
  const width = cols * (w + gap) + gap, height = rows * (h + gap) + gap;
  return (
    <figure className="terrain">
      <div className="terrain-stage scanning" style={{ maxWidth: Math.min(1450, Math.round(width * 1.7)) }}>
        <svg className="terrain-svg" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Reviewing: ${done} of ${total} files done`}>
          {Array.from({ length: total }, (_, i) => (
            <rect key={i} className={i < done ? "scan-tile is-done" : "scan-tile"} rx="4" width={w} height={h}
              x={gap + (i % cols) * (w + gap)} y={gap + Math.floor(i / cols) * (h + gap)} />
          ))}
        </svg>
        <span className="scan" aria-hidden="true" />
      </div>
    </figure>
  );
}

export default function Terrain({ report, kinds, show, running, onFile, onDuplicate, onSimilar }) {
  const wrap = useRef(null);
  const [hoverPath, setHoverPath] = useState("");
  const [hoverArc, setHoverArc] = useState(null);
  const [pointer, setPointer] = useState({ x: 0, y: 0 });

  const paths = useMemo(() => report.files.map((f) => f.path), [report.files]);
  const map = useMemo(() => layoutMap(paths), [paths]);
  const index = useMemo(() => new Map(map.tiles.map((t) => [t.path, t])), [map]);

  const info = useMemo(() => {
    const byPath = new Map();
    for (const f of report.files) {
      const per = {};
      let count = 0;
      for (const x of f.findings) if (kinds.has(x.kind) && SHOWN_KINDS.includes(x.kind)) { per[x.kind] = (per[x.kind] || 0) + 1; count += 1; }
      byPath.set(f.path, { count, per, reused: f.reused, error: f.error, dups: 0, similar: 0 });
    }
    for (const d of report.duplicates) for (const p of new Set(d.occurrences.map((o) => o.path))) if (byPath.has(p)) byPath.get(p).dups += 1;
    for (const s of report.similar) for (const p of new Set([s.path, s.other.path])) if (byPath.has(p)) byPath.get(p).similar += 1;
    const max = Math.max(1, ...[...byPath.values()].map((v) => v.count));
    return { byPath, max };
  }, [report, kinds]);

  const arcs = useMemo(() => buildArcs(report, index, show), [report, index, show]);

  const enter = useCallback((p) => setHoverPath(p), []);
  const leave = useCallback(() => setHoverPath(""), []);
  const move = (e) => {
    const box = wrap.current && wrap.current.getBoundingClientRect();
    if (box) setPointer({ x: e.clientX - box.left, y: e.clientY - box.top, w: box.width });
  };

  const cx = map.width / 2, cy = map.height / 2;
  const arcPath = (a, b) => {
    const p = index.get(a), q = index.get(b);
    const x1 = p.x + p.w / 2, y1 = p.y + p.h / 2, x2 = q.x + q.w / 2, y2 = q.y + q.h / 2;
    const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
    const pull = 0.55;                                      // bend towards the middle of the map, like a chord diagram
    return `M${x1.toFixed(1)} ${y1.toFixed(1)} Q${(mx + (cx - mx) * pull).toFixed(1)} ${(my + (cy - my) * pull).toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}`;
  };

  const focus = hoverArc ? new Set([hoverArc.a, hoverArc.b]) : hoverPath ? new Set([hoverPath]) : null;
  const flaggedFiles = [...info.byPath.values()].filter((v) => v.count).length;
  const tip = hoverPath && info.byPath.get(hoverPath);
  const tipArc = hoverArc;

  const label = `Map of ${plural(paths.length, "file")}: ${plural(flaggedFiles, "file")} with findings, ${plural(arcs.length, "line")} joining repeated or similar code. The same information is listed in the tabs below.`;

  return (
    <figure className="terrain" ref={wrap} onPointerMove={move}>
      <div className={running ? "terrain-stage scanning" : "terrain-stage"} style={{ maxWidth: Math.round(map.width * 1.45) }}>
        <svg className="terrain-svg" viewBox={`0 0 ${map.width} ${map.height}`} role="img" aria-label={label} preserveAspectRatio="xMidYMid meet">
          <g>
            {map.folders.map((f) => (
              <g key={f.name} className="folder">
                <rect x={f.x} y={f.y} width={f.w} height={f.h} rx="8" />
                {f.label && <text x={f.x + 9} y={f.y + 14}>{f.name.length > Math.max(8, f.w / 7.2) ? `${f.name.slice(0, Math.max(6, Math.floor(f.w / 7.2) - 1))}…` : f.name}</text>}
              </g>
            ))}
          </g>
          <g>
            {map.tiles.map((t) => {
              const v = info.byPath.get(t.path) || { count: 0 };
              const state = focus ? (focus.has(t.path) ? "is-focus" : "is-dim") : "";
              return (
                <Tile
                  key={t.path}
                  t={{ ...t, mapWidth: map.width }}
                  count={v.count}
                  heat={v.count / info.max}
                  reused={v.reused}
                  error={v.error}
                  flagged={v.count > 0}
                  state={state}
                  onEnter={enter}
                  onLeave={leave}
                  onPick={onFile}
                />
              );
            })}
          </g>
          <g className="arcs">
            {arcs.map((a, i) => {
              const hot = hoverArc ? hoverArc === a : focus ? focus.has(a.a) || focus.has(a.b) : false;
              const dim = (hoverArc || hoverPath) && !hot;
              const width = a.kind === "duplicate" ? 1.4 + Math.min(2.6, a.lines / 12) : 1 + (a.similarity - 0.8) * 6;
              const d = arcPath(a.a, a.b);
              return (
                <g key={`${a.kind}${a.id}${a.a}${a.b}`} className={`arc arc-${a.kind}${hot ? " is-hot" : ""}${dim ? " is-dim" : ""}`}
                  style={{ "--i": i }}
                  onPointerEnter={() => setHoverArc(a)} onPointerLeave={() => setHoverArc(null)}
                  onClick={() => (a.kind === "duplicate" ? onDuplicate(a.id) : onSimilar(a.id))}>
                  <path className="arc-hit" d={d} />
                  <path className="arc-line" d={d} pathLength="1" style={{ strokeWidth: width }} />
                </g>
              );
            })}
          </g>
        </svg>
        <span className="scan" aria-hidden="true" />
      </div>

      {(tip || tipArc) && (
        <figcaption className="tip" role="status" style={{ left: Math.min(pointer.x + 14, (pointer.w || 600) - 250), top: Math.max(0, pointer.y - 8) }}>
          {tipArc ? (
            <>
              <strong>{tipArc.kind === "duplicate" ? `${tipArc.lines} lines repeated` : `${Math.round(tipArc.similarity * 100)}% alike`}</strong>
              <span className="tip-path">{tipArc.a}</span>
              <span className="tip-path">{tipArc.b}</span>
              <span className="tip-hint">Click to read both</span>
            </>
          ) : (
            <>
              <span className="tip-path">{hoverPath}</span>
              <strong>{tip.error ? "Could not be reviewed" : tip.count ? plural(tip.count, "finding") : "Nothing to clean up"}</strong>
              {Object.entries(tip.per).map(([k, n]) => <span key={k} className="tip-line">{plural(n, KIND_WORDS[k])}</span>)}
              {tip.dups > 0 && <span className="tip-line">in {plural(tip.dups, "repeated block")}</span>}
              {tip.similar > 0 && <span className="tip-line">{plural(tip.similar, "similar piece")}</span>}
              {tip.reused && <span className="tip-line">Unchanged, reused from the last review</span>}
              {tip.count > 0 && <span className="tip-hint">Click to show them</span>}
            </>
          )}
        </figcaption>
      )}

      <div className="terrain-key" aria-hidden="true">
        <span className="key"><i className="key-swatch key-clean" />clean</span>
        <span className="key"><i className="key-swatch key-some" />some findings</span>
        <span className="key"><i className="key-swatch key-many" />many findings</span>
        <span className="key"><i className="key-swatch key-reused" />unchanged, reused</span>
        {show.duplicate && <span className="key"><i className="key-line key-duplicate" />repeated code</span>}
        {show.similar && <span className="key"><i className="key-line key-similar" />similar code</span>}
      </div>
    </figure>
  );
}
