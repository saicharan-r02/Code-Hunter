import { useEffect, useState } from "react";
import { ago, plural } from "./format.js";

export default function Timeline({ commits, sha, onPick, more }) {
  const list = [...commits].reverse();
  const at = list.findIndex((c) => c.sha === sha);
  const current = at >= 0 ? list[at] : null;
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    if (!playing) return undefined;
    if (at >= list.length - 1) { setPlaying(false); return undefined; }
    const t = setTimeout(() => onPick(list[at + 1].sha), at < 0 ? 0 : 1100);
    return () => clearTimeout(t);
  }, [playing, at, list, onPick]);

  const play = () => {
    if (playing) { setPlaying(false); return; }
    if (at >= list.length - 1) onPick(list[0].sha);
    setPlaying(true);
  };
  const percent = (i) => (list.length > 1 ? (100 * i) / (list.length - 1) : 50);

  return (
    <section className="timeline" aria-label="History">
      <button type="button" className="play" onClick={play} disabled={list.length < 2} aria-label={playing ? "Pause" : "Play the history"}>
        <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
          {playing ? <path d="M4 3h3v10H4zM9 3h3v10H9z" /> : <path d="M4 2.5 13 8l-9 5.5z" />}
        </svg>
      </button>
      <div className="track">
        <div className="track-line" aria-hidden="true"><span style={{ width: `${at >= 0 ? percent(at) : 0}%` }} /></div>
        {list.map((c, i) => (
          <i key={c.sha} aria-hidden="true" style={{ left: `${percent(i)}%` }}
            className={`bead${i === at ? " is-now" : ""}${i < at ? " is-past" : ""}${c.parents.length > 1 ? " is-merge" : ""}`} />
        ))}
        {list.length > 1 && (
          <input type="range" min="0" max={list.length - 1} value={at < 0 ? list.length - 1 : at}
            onChange={(e) => { setPlaying(false); onPick(list[Number(e.target.value)].sha); }}
            aria-label="Choose a commit" aria-valuetext={current ? `${current.subject}, by ${current.author}` : ""} />
        )}
      </div>
      <p className="timeline-now" aria-live="polite">
        {current ? (
          <>
            <strong>{current.subject || "(no message)"}</strong>
            <span>{current.author || "unknown"}, {ago(current.time)}</span>
            <code>{current.sha.slice(0, 7)}</code>
            <span className="timeline-count">commit {at + 1} of {list.length}{more ? "+" : ""}</span>
          </>
        ) : <span>This commit is not on this branch. It holds {plural(list.length, "commit")}.</span>}
      </p>
    </section>
  );
}
