import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, get, post, setToken } from "./api.js";
import { prefersReducedMotion, useCountUp } from "./hooks.js";
import { applyTheme, getTheme } from "./theme.js";
import Terrain, { ScanGrid } from "./Terrain.jsx";
import { ago, plural } from "./format.js";
import ServerView from "./ServerView.jsx";
import { DuplicatesView, FilesView, FindingsView, KINDS, Mark, SimilarView } from "./views.jsx";

const findingsOf = (run) => Object.values((run.summary && run.summary.by_kind) || {}).reduce((a, b) => a + b, 0);

// Contour lines, like the ones on a survey map. Drawn once from a few seeds: the page's one quiet background.
function ring(cx, cy, r, seed) {
  const n = 40;
  const pts = Array.from({ length: n }, (_, i) => {
    const a = (i / n) * Math.PI * 2;
    const k = 1 + 0.12 * Math.sin(2 * a + seed) + 0.07 * Math.sin(3 * a + seed * 1.7) + 0.04 * Math.sin(5 * a + seed * 2.3);
    return [cx + Math.cos(a) * r * k * 1.55, cy + Math.sin(a) * r * k];
  });
  let d = `M${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < n; i += 1) {
    const p0 = pts[(i - 1 + n) % n], p1 = pts[i], p2 = pts[(i + 1) % n], p3 = pts[(i + 2) % n];
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6];
    const c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6];
    d += `C${c1[0].toFixed(1)} ${c1[1].toFixed(1)} ${c2[0].toFixed(1)} ${c2[1].toFixed(1)} ${p2[0].toFixed(1)} ${p2[1].toFixed(1)}`;
  }
  return `${d}Z`;
}
const CONTOURS = [[1010, 70, 0.7], [150, 330, 2.1], [560, 40, 4.0]].flatMap(([cx, cy, seed], c) =>
  Array.from({ length: 10 }, (_, i) => ({ d: ring(cx, cy, 24 + i * 27, seed + i * 0.11), index: i % 4 === 3, key: `${c}-${i}` })));

function Contours() {
  return (
    <svg className="contours" viewBox="0 0 1200 420" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      {CONTOURS.map((c) => <path key={c.key} d={c.d} className={c.index ? "contour contour-index" : "contour"} />)}
    </svg>
  );
}

function Logo({ size = 28 }) {
  return (
    <svg viewBox="0 0 32 32" width={size} height={size} aria-hidden="true" className="logo">
      <rect width="32" height="32" rx="8" />
      <path d="M9 9h6v14H9zM17 9h6v14h-6z" />
    </svg>
  );
}

function ThemeButton({ theme, onChange }) {
  const next = { auto: "light", light: "dark", dark: "auto" }[theme];
  const words = { auto: "Theme follows your computer", light: "Light theme", dark: "Dark theme" };
  return (
    <button type="button" className="btn btn-icon" onClick={() => onChange(next)} title={`${words[theme]}. Click to change.`} aria-label={`${words[theme]}. Change theme.`}>
      <svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
        {theme === "light" && <><circle cx="10" cy="10" r="3.4" /><path d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M4.7 15.3l1.4-1.4M13.9 6.1l1.4-1.4" /></>}
        {theme === "dark" && <path d="M16.2 11.6A6.6 6.6 0 0 1 8.4 3.8a6.6 6.6 0 1 0 7.8 7.8Z" />}
        {theme === "auto" && <><circle cx="10" cy="10" r="6.6" /><path d="M10 3.4v13.2" /><path d="M10 3.4a6.6 6.6 0 0 1 0 13.2Z" fill="currentColor" stroke="none" /></>}
      </svg>
    </button>
  );
}

function TokenPrompt({ onDone }) {
  const [value, setValue] = useState("");
  return (
    <form className="gate" onSubmit={(e) => { e.preventDefault(); setToken(value.trim()); onDone(); }}>
      <Logo size={40} />
      <h1 className="gate-title">This server needs its access token</h1>
      <p className="why">It was set with CODEHUNTER_API_TOKEN when the server started. The token stays in this browser tab only.</p>
      <label className="field">Access token
        <input type="password" autoFocus value={value} onChange={(e) => setValue(e.target.value)} />
      </label>
      <button className="btn btn-primary" type="submit" disabled={!value.trim()}>Open dashboard</button>
    </form>
  );
}

// A blank map for a project nobody has reviewed yet.
function EmptyMap() {
  return (
    <svg className="empty-map" viewBox="0 0 360 150" aria-hidden="true">
      {Array.from({ length: 5 * 11 }, (_, i) => (
        <rect key={i} x={6 + (i % 11) * 32} y={8 + Math.floor(i / 11) * 28} width="26" height="22" rx="4" style={{ "--d": `${(i % 11) * 60 + Math.floor(i / 11) * 40}ms` }} />
      ))}
    </svg>
  );
}

function Stat({ value, label }) {
  return <div className="stat"><dt className="stat-label">{label}</dt><dd className="stat-value">{value}</dd></div>;
}

function Hero({ report, run, counts, total, filesWithFindings, kinds, show, onToggleKind, onToggleShow, onFile, onDuplicate, onSimilar, running }) {
  const summary = run.summary || {};
  const dupCount = report.duplicates.length;
  const simCount = report.similar.length;
  const big = useCountUp(total);
  const looked = useCountUp(running ? run.done : (summary.queued !== undefined ? summary.queued : run.total), 700);
  const sentence = total
    ? `${total === 1 ? "thing" : "things"} to clean up in ${plural(filesWithFindings, "file")}`
    : "things to clean up. This commit is tidy";
  const dupText = dupCount ? `, and ${plural(dupCount, "repeated block")}` : "";
  const barParts = [
    ...Object.keys(counts).map((k) => ({ kind: k, n: counts[k] })),
    { kind: "duplicate", n: dupCount },
  ].filter((p) => p.n > 0);
  const barTotal = barParts.reduce((a, p) => a + p.n, 0);

  return (
    <section className="hero">
      <Contours />
      <div className="hero-top">
        <h1 className="headline" aria-label={`${total} ${sentence}${dupText}`}>
          <span className="big" aria-hidden="true">{big}</span>
          <span className="headline-text" aria-hidden="true">{sentence}{dupText}</span>
        </h1>
        <dl className="stats">
          <Stat value={<>{looked}<span className="stat-of"> of {run.total}</span></>} label="files looked at" />
          <Stat value={summary.reused || 0} label="unchanged, reused" />
          {summary.seconds !== undefined && <Stat value={`${Math.round(summary.seconds * 10) / 10}s`} label="review time" />}
        </dl>
      </div>
      <p className="sub">
        {running ? (
          <>Commit <code>{run.commit_sha.slice(0, 7)}</code> is being reviewed now: {run.done} of {run.total} files are done. The numbers above are what has been found so far.</>
        ) : (
          <>
            Commit <code>{run.commit_sha.slice(0, 7)}</code> reviewed {ago(run.started)}.
            {summary.queued !== undefined && ` ${summary.queued} of ${run.total} files were looked at; ${summary.reused || 0} were unchanged and reused from the last review.`}
          </>
        )}
      </p>

      {barTotal > 0 && (
        <div className="split" role="img" aria-label={barParts.map((p) => `${p.n} ${p.n === 1 ? KINDS[p.kind].one : KINDS[p.kind].many}`).join(", ")}>
          {barParts.map((p, i) => <span key={p.kind} className={`split-part split-${p.kind}`} style={{ flexGrow: p.n, "--i": i }} />)}
        </div>
      )}
      <div className="kinds" role="group" aria-label="Show these kinds">
        {Object.keys(counts).map((k) => (
          <button key={k} type="button" className="kind" aria-pressed={kinds.has(k)} onClick={() => onToggleKind(k)}>
            <Mark kind={k} />{counts[k]} {counts[k] === 1 ? KINDS[k].one : KINDS[k].many}
          </button>
        ))}
        <button type="button" className="kind" aria-pressed={show.duplicate} onClick={() => onToggleShow("duplicate")}>
          <Mark kind="duplicate" />{dupCount} {dupCount === 1 ? KINDS.duplicate.one : KINDS.duplicate.many}
        </button>
        <button type="button" className="kind" aria-pressed={show.similar} onClick={() => onToggleShow("similar")}>
          <Mark kind="similar" />{simCount} {simCount === 1 ? KINDS.similar.one : KINDS.similar.many}
        </button>
      </div>

      {running
        ? <ScanGrid total={run.total} done={run.done} />
        : <Terrain key={run.id} report={report} kinds={kinds} show={show} running={false} onFile={onFile} onDuplicate={onDuplicate} onSimilar={onSimilar} />}
    </section>
  );
}

export default function App() {
  const [config, setConfig] = useState(null);
  const [repos, setRepos] = useState([]);
  const [repoId, setRepoId] = useState("");
  const [runs, setRuns] = useState([]);
  const [runId, setRunId] = useState("");
  const [report, setReport] = useState(null);
  const [tab, setTab] = useState("cleanup");
  const [kinds, setKinds] = useState(new Set(["unused-import", "unused-variable", "dead-function"]));
  const [show, setShow] = useState({ duplicate: true, similar: true });
  const [query, setQuery] = useState("");
  const [dismissed, setDismissed] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState(null);
  const [needToken, setNeedToken] = useState(false);
  const [starting, setStarting] = useState(false);
  const [booted, setBooted] = useState(false);
  const [pulse, setPulse] = useState("");
  const [theme, setThemeState] = useState(getTheme);
  const [view, setViewState] = useState(() => (window.location.hash.startsWith("#server") ? "server" : "reviews"));
  const wanted = useRef("");
  const panel = useRef(null);

  const setTheme = (t) => { applyTheme(t); setThemeState(t); };
  const setView = (v) => {
    setViewState(v);
    if (v === "server") { window.location.hash = "#server"; return; }
    try { window.history.replaceState(null, "", window.location.pathname + window.location.search); } catch { /* the address bar is only a convenience */ }
  };
  useEffect(() => {
    const on = () => setViewState(window.location.hash.startsWith("#server") ? "server" : "reviews");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);

  const fail = useCallback((e) => {
    if (e instanceof ApiError && e.status === 401) setNeedToken(true);
    else setError(e.message);
  }, []);

  const loadAll = useCallback(async () => {
    try {
      const [c, r] = await Promise.all([get("/api/config"), get("/api/repos")]);
      setConfig(c); setRepos(r); setError(""); setNeedToken(false);
      setRepoId((cur) => cur || (r[0] ? r[0].id : ""));
    } catch (e) { fail(e); } finally { setBooted(true); }
  }, [fail]);

  useEffect(() => { loadAll(); }, [loadAll]);

  const loadRuns = useCallback(async (id) => {
    if (!id) return;
    try {
      const list = await get(`/api/repos/${encodeURIComponent(id)}/runs`);
      setRuns(list);
      setRunId((cur) => (wanted.current && list.some((r) => r.id === wanted.current)) ? (wanted.current) : (list.some((r) => r.id === cur) ? cur : (list[0] ? list[0].id : "")));
    } catch (e) { fail(e); }
  }, [fail]);

  useEffect(() => { loadRuns(repoId); }, [repoId, loadRuns]);

  const current = runs.find((r) => r.id === runId);
  const running = current && current.status === "running";

  const loadReport = useCallback(async () => {
    if (!runId) { setReport(null); return; }
    try { setReport(await get(`/api/runs/${runId}${dismissed ? "?all=1" : ""}`)); } catch (e) { fail(e); }
  }, [runId, dismissed, fail]);

  useEffect(() => { loadReport(); }, [loadReport]);

  // while a review is running, keep checking on it
  useEffect(() => {
    if (!running) return undefined;
    const t = setInterval(() => { loadRuns(repoId); loadReport(); }, 1200);
    return () => clearInterval(t);
  }, [running, repoId, loadRuns, loadReport]);

  const reviewNow = async (force = false) => {
    setStarting(true);
    try {
      const info = await post(`/api/repos/${encodeURIComponent(repoId)}/review`, force ? { rev: "HEAD", force: true } : { rev: "HEAD" });
      wanted.current = info.run;
      await loadRuns(repoId);
      setRunId(info.run);
      setError("");
      // The server answers with the review that already exists when the commit has not changed: no duplicate run.
      setNotice(info.unchanged ? { commit: info.commit, at: info.reviewed_at } : null);
    } catch (e) { fail(e); } finally { setStarting(false); }
  };

  const counts = useMemo(() => {
    const c = { "unused-import": 0, "unused-variable": 0, "dead-function": 0 };
    if (report) for (const f of report.files) for (const x of f.findings) if (x.kind in c) c[x.kind] += 1;
    return c;
  }, [report]);
  const total = counts["unused-import"] + counts["unused-variable"] + counts["dead-function"];
  const filesWithFindings = report ? report.files.filter((f) => f.findings.length).length : 0;
  const toggle = (kind) => setKinds((cur) => { const n = new Set(cur); if (n.has(kind)) n.delete(kind); else n.add(kind); return n; });
  const toggleShow = (what) => setShow((cur) => ({ ...cur, [what]: !cur[what] }));

  // The map and the lists are one thing: clicking a tile or an arc opens what it stands for.
  const toPanel = () => requestAnimationFrame(() => {
    if (panel.current) panel.current.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
  });
  const openFile = (path) => { setQuery(path); setKinds(new Set(["unused-import", "unused-variable", "dead-function"])); setTab("cleanup"); toPanel(); };
  const openDuplicate = (id) => {
    setTab("dups"); setPulse(id);
    setTimeout(() => { const el = document.getElementById(`dup-${id}`); if (el) el.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "center" }); }, 60);
  };
  const openSimilar = (id) => {
    setTab("similar"); setPulse(id);
    setTimeout(() => { const el = document.getElementById(`sim-${id}`); if (el) el.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "center" }); }, 60);
  };

  if (needToken) return <TokenPrompt onDone={() => { setNeedToken(false); loadAll(); }} />;
  const repo = repos.find((r) => r.id === repoId);
  const most = Math.max(1, ...runs.map(findingsOf));

  return (
    <div className="app">
      <header className="top">
        <div className="brand"><Logo /><span className="brand-name">CodeHunter</span></div>
        <nav className="views" aria-label="Pages">
          <button type="button" className="view" aria-current={view === "reviews" ? "page" : undefined} onClick={() => setView("reviews")}>Reviews</button>
          <button type="button" className="view" aria-current={view === "server" ? "page" : undefined} onClick={() => setView("server")}>Your server</button>
        </nav>
        {view === "reviews" && repos.length > 0 && (
          <label className="pick">Repository
            <select value={repoId} onChange={(e) => { wanted.current = ""; setRunId(""); setReport(null); setNotice(null); setQuery(""); setRepoId(e.target.value); }}>
              {repos.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
          </label>
        )}
        <div className="top-info">
          {config && (
            <>
              <span className="lamp"><i className={config.reviewer === "offline" ? "lamp-dot" : "lamp-dot on"} aria-hidden="true" />Reviewer: {config.reviewer === "offline" ? "built-in rules (no local model found)" : config.reviewer.replace("model:", "local model ")}</span>
              <span className="lamp"><i className={config.workers.length ? "lamp-dot on" : "lamp-dot"} aria-hidden="true" />{config.workers.length ? `${config.workers.length} Celery worker${config.workers.length > 1 ? "s" : ""} online` : "Reviews run inside this server"}</span>
            </>
          )}
        </div>
        <ThemeButton theme={theme} onChange={setTheme} />
        {view === "reviews" && (
          <button type="button" className="btn btn-primary" onClick={() => reviewNow()} disabled={!repoId || starting || running}>
            {running ? "Reviewing..." : "Review now"}
          </button>
        )}
      </header>

      {view === "reviews" && notice && !running && (
        <div className="notice" role="status">
          <span>Already reviewed: nothing has changed since commit <code>{notice.commit.slice(0, 7)}</code> was reviewed {ago(notice.at)}, so no new review was started. Commit your changes first, or review the same commit again.</span>
          <button type="button" className="btn btn-quiet" onClick={() => reviewNow(true)} disabled={starting}>Review again anyway</button>
        </div>
      )}
      {error && <div className="banner" role="alert">{error}<button type="button" className="btn btn-quiet" onClick={() => { setError(""); loadAll(); }}>Try again</button></div>}
      {view === "reviews" && running && current && (
        <div className="progress" role="progressbar" aria-valuemin="0" aria-valuemax={current.total} aria-valuenow={current.done}>
          <div className="progress-bar" style={{ width: `${current.total ? (100 * current.done) / current.total : 0}%` }} />
          <span className="progress-text">Reviewing file {Math.min(current.done + 1, current.total)} of {current.total}</span>
        </div>
      )}

      {view === "server" && booted && <ServerView onError={fail} />}

      {view === "reviews" && booted && !repos.length && !error && (
        <main className="welcome">
          <EmptyMap />
          <h1 className="welcome-title">No repository has been reviewed yet</h1>
          <p className="why">In a terminal, inside a repository, run:</p>
          <pre className="code helper">hunt watch .{"\n"}hunt review</pre>
          <p className="why">Reload this page afterwards. To review automatically after every commit, run <code>hunt auto on</code>.</p>
        </main>
      )}

      {view === "reviews" && repos.length > 0 && (
        <div className="layout">
          <nav className="rail" aria-label="Reviews of this repository">
            <h2 className="rail-title">Reviews</h2>
            {!runs.length && <p className="why">No review yet. Select Review now.</p>}
            <ol className="trail">
              {runs.map((r) => {
                const n = findingsOf(r);
                return (
                  <li key={r.id} className={r.id === runId ? "stop current" : "stop"}>
                    <button type="button" onClick={() => { wanted.current = r.id; setRunId(r.id); setNotice(null); }} aria-current={r.id === runId}>
                      <span className="stop-commit">{r.commit_sha.slice(0, 7)}</span>
                      <span className="stop-when">{ago(r.started)}</span>
                      <span className="stop-what">
                        {r.status === "running" ? `${r.done} of ${r.total} files` : `${(r.summary.queued ?? r.total)} of ${r.total} files looked at`}
                        {r.status === "done-with-errors" ? ", some failed" : ""}
                      </span>
                      {r.status !== "running" && (
                        <span className="stop-meter" title={`${plural(n, "finding")}`}>
                          <span className="stop-meter-bar"><span style={{ width: `${(100 * n) / most}%` }} /></span>
                          <span className="stop-meter-n">{n}</span>
                        </span>
                      )}
                    </button>
                  </li>
                );
              })}
            </ol>
          </nav>

          <main className="main">
            {!current && <p className="empty">Select Review now to check the latest commit of {repo ? repo.name : "this repository"}.</p>}
            {current && report && (
              <>
                <Hero
                  report={report} run={current} counts={counts} total={total} filesWithFindings={filesWithFindings}
                  kinds={kinds} show={show} running={running}
                  onToggleKind={toggle} onToggleShow={toggleShow}
                  onFile={openFile} onDuplicate={openDuplicate} onSimilar={openSimilar}
                />

                <div className="tabs" role="tablist" ref={panel}>
                  {[["cleanup", "To clean up", total], ["dups", "Duplicates", report.duplicates.length], ["similar", "Similar code", report.similar.length], ["files", "Files", report.files.length]].map(([id, label, n]) => (
                    <button key={id} role="tab" type="button" aria-selected={tab === id} className="tab" onClick={() => { setTab(id); setPulse(""); }}>{label}<span className="tab-count">{n}</span></button>
                  ))}
                  <span className="grow" />
                  {tab === "cleanup" && <input className="search" type="search" placeholder="Filter by file or name" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Filter findings" />}
                  <label className="check"><input type="checkbox" checked={dismissed} onChange={(e) => setDismissed(e.target.checked)} />Include what the model dismissed</label>
                </div>

                <div className="panel" role="tabpanel" key={tab}>
                  {tab === "cleanup" && <FindingsView run={report.run.id} files={report.files} kinds={kinds} query={query} />}
                  {tab === "dups" && <DuplicatesView run={report.run.id} duplicates={report.duplicates} pulse={pulse} />}
                  {tab === "similar" && <SimilarView run={report.run.id} similar={report.similar} pulse={pulse} />}
                  {tab === "files" && <FilesView files={report.files} />}
                </div>
              </>
            )}
          </main>
        </div>
      )}
    </div>
  );
}
