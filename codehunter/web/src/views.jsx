import { useEffect, useMemo, useState } from "react";
import { get } from "./api.js";
import { languageOf, tokenize } from "./highlight.js";

export const KINDS = {
  "unused-import": { one: "unused import", many: "unused imports", shape: "square" },
  "unused-variable": { one: "unused variable", many: "unused variables", shape: "circle" },
  "dead-function": { one: "dead function", many: "dead functions", shape: "diamond" },
  duplicate: { one: "repeated block", many: "repeated blocks", shape: "pair" },
  similar: { one: "similar pair", many: "similar pairs", shape: "triangle" },
};

// Each kind has its own shape as well as its own colour, so the list reads without relying on colour alone.
export function Mark({ kind }) {
  const shape = (KINDS[kind] || {}).shape || "circle";
  return (
    <svg className={`mark mark-${kind}`} viewBox="0 0 14 14" width="14" height="14" aria-hidden="true">
      {shape === "square" && <rect x="2.5" y="2.5" width="9" height="9" rx="1.5" />}
      {shape === "circle" && <circle cx="7" cy="7" r="4.6" />}
      {shape === "diamond" && <path d="M7 1.8 12.2 7 7 12.2 1.8 7Z" />}
      {shape === "triangle" && <path d="M7 2 12.4 11.6H1.6Z" />}
      {shape === "pair" && (<><rect x="1.8" y="1.8" width="7" height="7" rx="1.2" /><rect x="5.2" y="5.2" width="7" height="7" rx="1.2" /></>)}
    </svg>
  );
}

// ---------------------------------------------------------------- source code, fetched once per file and run
const cache = new Map();

export function useSource(run, path) {
  const key = `${run}\n${path}`;
  const [state, setState] = useState(() => cache.get(key) || { loading: true });
  useEffect(() => {
    let live = true;
    if (cache.has(key)) { setState(cache.get(key)); return undefined; }
    setState({ loading: true });
    get(`/api/runs/${run}/source?path=${encodeURIComponent(path)}`)
      .then((d) => { const v = { lines: d.text.split("\n") }; cache.set(key, v); if (live) setState(v); })
      .catch((e) => { if (live) setState({ error: e.message }); });
    return () => { live = false; };
  }, [key, run, path]);
  return state;
}

function Colored({ text, lang }) {
  const parts = useMemo(() => tokenize(text, lang), [text, lang]);
  return parts.map(([cls, piece], i) => (cls ? <span key={i} className={`t-${cls}`}>{piece}</span> : piece));
}

export function CodeBlock({ run, path, from, to, mark, context = 0, kind }) {
  const src = useSource(run, path);
  const lang = useMemo(() => languageOf(path), [path]);
  if (src.loading) return <pre className="code code-note">Loading {path}</pre>;
  if (src.error) return <pre className="code code-note">{src.error}</pre>;
  const first = Math.max(1, from - context);
  const last = Math.min(src.lines.length, to + context);
  const marked = mark || [from, to];
  return (
    <pre className="code" tabIndex={0} aria-label={`${path} lines ${first} to ${last}`}>
      {src.lines.slice(first - 1, last).map((text, i) => {
        const n = first + i;
        const on = n >= marked[0] && n <= marked[1];
        return (
          <span key={n} className={on ? `row on on-${kind || "duplicate"}` : "row"}>
            <span className="no">{n}</span>
            <span className="tx">{text ? <Colored text={text} lang={lang} /> : " "}</span>
          </span>
        );
      })}
    </pre>
  );
}

export function CopyButton({ text, label = "Copy" }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); }
    catch { window.prompt("Copy this text:", text); }
  };
  return <button type="button" className="btn btn-quiet" onClick={copy}>{done ? "Copied" : label}</button>;
}

// messages from the analyser put names in `backticks`: show them as code
export function Msg({ text }) {
  return text.split("`").map((part, i) => (i % 2 ? <code key={i}>{part}</code> : <span key={i}>{part}</span>));
}

const verdictText = {
  confirmed: "Confirmed",
  unverified: "Not double-checked",
  dismissed: "Dismissed by the model",
};

export function Verdict({ value, reason }) {
  return <span className={`verdict verdict-${value}`} title={reason || verdictText[value]}>{verdictText[value] || value}</span>;
}

// ---------------------------------------------------------------- findings
function FindingRow({ run, path, finding }) {
  const [open, setOpen] = useState(false);
  const f = finding;
  return (
    <li className={open ? "finding open" : "finding"}>
      <button type="button" className="finding-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Mark kind={f.kind} />
        <span className="line-no">{f.line}</span>
        <span className="finding-text"><Msg text={f.message} /></span>
        <Verdict value={f.verdict} reason={f.reason} />
      </button>
      {open && (
        <div className="finding-body">
          {f.reason && <p className="why">{f.reason}</p>}
          <CodeBlock run={run} path={path} from={f.line} to={f.end_line || f.line} context={4} kind={f.kind} />
        </div>
      )}
    </li>
  );
}

export function FindingsView({ run, files, kinds, query }) {
  const q = query.trim().toLowerCase();
  const groups = files
    .map((file) => ({
      ...file,
      shown: file.findings
        .filter((f) => kinds.has(f.kind) && (!q || (f.message + file.path).toLowerCase().includes(q)))
        .sort((a, b) => a.line - b.line),
    }))
    .filter((file) => file.shown.length || file.error);
  if (!groups.length) {
    return <p className="empty">Nothing matches. Clear the filters, or this commit is already tidy.</p>;
  }
  return (
    <div className="groups">
      {groups.map((file) => (
        <section key={file.path} className="file-group">
          <h3 className="file-name">{file.path}<span className="file-count">{file.shown.length}</span></h3>
          {file.error && <p className="problem">This file could not be reviewed: {file.error}</p>}
          <ul className="findings">
            {file.shown.map((f) => <FindingRow key={`${f.kind}${f.line}${f.name}`} run={run} path={file.path} finding={f} />)}
          </ul>
        </section>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- duplicates and their helper function
function Suggestion({ s }) {
  const [calls, setCalls] = useState(false);
  const modelMade = s.source && s.source.includes("model") && !s.verified;
  return (
    <div className="suggestion">
      <div className="suggestion-head">
        <h4 className="suggestion-title">Reusable helper: <code>{s.signature}</code></h4>
        <span className={s.verified ? "chip chip-good" : "chip chip-warn"}>
          {s.verified ? "Compiles with the copies replaced" : "Draft from the model: read it before using it"}
        </span>
      </div>
      <p className="why">{s.explanation} {s.placement === "shared module" ? "Put it in a module that both files import." : ""}</p>
      <pre className="code helper" tabIndex={0}><Colored text={s.code.trimEnd()} lang={languageOf("helper.py")} /></pre>
      <div className="actions">
        <CopyButton text={s.code} label="Copy helper" />
        {s.calls.length > 0 && (
          <button type="button" className="btn btn-quiet" aria-expanded={calls} onClick={() => setCalls(!calls)}>
            {calls ? "Hide the replacements" : `Show the ${s.calls.length} replacements`}
          </button>
        )}
        <span className="small">Written by {modelMade ? "the local model" : s.source.replace("rules+", "rules, named by ")}</span>
      </div>
      {calls && (
        <ul className="replacements">
          {s.calls.map((c) => (
            <li key={`${c.path}${c.start}`}>
              <span className="where">{c.path} lines {c.start} to {c.end} become</span>
              <pre className="code helper" tabIndex={0}><Colored text={c.replacement} lang={languageOf("helper.py")} /></pre>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// The copies run down into one helper: a line from each copy meets at the helper below.
function Merge({ n }) {
  const xs = Array.from({ length: n }, (_, i) => ((i + 0.5) / n) * 100);
  return (
    <svg className="merge" viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden="true">
      {xs.map((x, i) => <path key={i} className="merge-line" style={{ "--i": i }} d={`M${x} 0 C${x} 16 50 12 50 30`} vectorEffect="non-scaling-stroke" />)}
    </svg>
  );
}

function DuplicateCard({ run, dup, pulse }) {
  return (
    <article className={pulse ? "dup pulse" : "dup"} id={`dup-${dup.id}`}>
      <header className="dup-head">
        <Mark kind="duplicate" />
        <h3 className="dup-title">{dup.lines} lines repeated in {dup.occurrences.length} places</h3>
        <Verdict value={dup.verdict} reason={dup.reason} />
      </header>
      <div className="panes" style={{ "--n": dup.occurrences.length }}>
        {dup.occurrences.map((o) => (
          <figure key={`${o.path}${o.start}`} className="pane">
            <figcaption className="pane-name">{o.path}<span className="pane-range"> lines {o.start} to {o.end}</span></figcaption>
            <CodeBlock run={run} path={o.path} from={o.start} to={o.end} kind="duplicate" />
          </figure>
        ))}
      </div>
      {dup.suggestion ? (
        <>
          <Merge n={dup.occurrences.length} />
          <Suggestion s={dup.suggestion} />
        </>
      ) : (
        <p className="why">{dup.verdict === "dismissed" ? dup.reason : "No helper could be written automatically for this one. Python copies that differ only in values get one; other languages need the local model."}</p>
      )}
    </article>
  );
}

export function DuplicatesView({ run, duplicates, pulse }) {
  if (!duplicates.length) return <p className="empty">No repeated blocks of code were found.</p>;
  return <div className="dups">{duplicates.map((d) => <DuplicateCard key={d.id} run={run} dup={d} pulse={pulse === d.id} />)}</div>;
}

export function SimilarView({ run, similar, pulse }) {
  if (!similar.length) return <p className="empty">No code that only looks alike turned up. Exact repeats are listed under Duplicates.</p>;
  return (
    <div className="dups">
      {similar.map((s) => {
        const id = `${s.path}-${s.chunk.start}-${s.other.path}-${s.other.start}`;
        return (
          <article className={pulse === id ? "dup pulse" : "dup"} key={id} id={`sim-${id}`}>
            <header className="dup-head">
              <Mark kind="similar" />
              <h3 className="dup-title">{Math.round(s.similarity * 100)}% alike</h3>
              <Verdict value={s.verdict} reason={s.reason} />
            </header>
            <div className="panes" style={{ "--n": 2 }}>
              <figure className="pane"><figcaption className="pane-name">{s.path}<span className="pane-range"> lines {s.chunk.start} to {s.chunk.end}</span></figcaption>
                <CodeBlock run={run} path={s.path} from={s.chunk.start} to={s.chunk.end} kind="similar" /></figure>
              <figure className="pane"><figcaption className="pane-name">{s.other.path}<span className="pane-range"> lines {s.other.start} to {s.other.end}</span></figcaption>
                <CodeBlock run={run} path={s.other.path} from={s.other.start} to={s.other.end} kind="similar" /></figure>
            </div>
            <p className="why">Found by comparing what the code means, not its exact text. {s.reason}</p>
          </article>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------- files
export function FilesView({ files }) {
  const [by, setBy] = useState("findings");
  const rows = useMemo(() => {
    const list = [...files];
    if (by === "path") list.sort((a, b) => a.path.localeCompare(b.path));
    else if (by === "seconds") list.sort((a, b) => b.seconds - a.seconds || a.path.localeCompare(b.path));
    else list.sort((a, b) => b.findings.length - a.findings.length || a.path.localeCompare(b.path));
    return list;
  }, [files, by]);
  const most = Math.max(1, ...files.map((f) => f.findings.length));
  const head = (id, label, cls) => (
    <th className={cls} aria-sort={by === id ? "descending" : "none"}>
      <button type="button" className="th-btn" onClick={() => setBy(id)}>{label}{by === id ? <span aria-hidden="true"> ↓</span> : null}</button>
    </th>
  );
  return (
    <div className="table-wrap">
      <table className="files">
        <thead><tr>{head("path", "File")}<th>This run</th><th>Reviewed by</th>{head("seconds", "Seconds", "num")}{head("findings", "Findings", "num")}</tr></thead>
        <tbody>
          {rows.map((f) => (
            <tr key={f.path}>
              <td className="path">{f.path}</td>
              <td>{f.status === "error" ? <span className="chip chip-warn">Failed</span> : f.reused ? "Unchanged, reused" : "Reviewed"}</td>
              <td>{f.reused ? "" : f.mode}</td>
              <td className="num">{f.reused ? "" : f.seconds}</td>
              <td className="num"><span className="bar-cell"><span className="bar-fill" style={{ width: `${(100 * f.findings.length) / most}%` }} />{f.findings.length}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
