import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, get, getToken, post, setToken } from "./api.js";
import { DuplicatesView, FilesView, FindingsView, KINDS, Mark, SimilarView } from "./views.jsx";

const ago = (seconds) => {
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  if (s < 45) return "just now";
  const units = [["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [name, size] of units) if (s >= size) { const n = Math.round(s / size); return `${n} ${name}${n > 1 ? "s" : ""} ago`; }
  return "just now";
};

function TokenPrompt({ onDone }) {
  const [value, setValue] = useState("");
  return (
    <form className="gate" onSubmit={(e) => { e.preventDefault(); setToken(value.trim()); onDone(); }}>
      <h1 className="gate-title">This server needs its access token</h1>
      <p className="why">It was set with CODEHUNTER_API_TOKEN when the server started. The token stays in this browser tab only.</p>
      <label className="field">Access token
        <input type="password" autoFocus value={value} onChange={(e) => setValue(e.target.value)} />
      </label>
      <button className="btn btn-primary" type="submit" disabled={!value.trim()}>Open dashboard</button>
    </form>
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
  const [query, setQuery] = useState("");
  const [dismissed, setDismissed] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState(null);
  const [needToken, setNeedToken] = useState(false);
  const [starting, setStarting] = useState(false);
  const [booted, setBooted] = useState(false);
  const wanted = useRef("");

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

  if (needToken) return <TokenPrompt onDone={() => { setNeedToken(false); loadAll(); }} />;
  const repo = repos.find((r) => r.id === repoId);
  const summary = current ? current.summary : {};

  return (
    <div className="app">
      <header className="top">
        <div className="brand"><svg viewBox="0 0 32 32" width="26" height="26" aria-hidden="true"><rect width="32" height="32" rx="7" /><path d="M9 9h6v14H9zM17 9h6v14h-6z" /></svg><span className="brand-name">CodeHunter</span></div>
        {repos.length > 0 && (
          <label className="pick">Repository
            <select value={repoId} onChange={(e) => { wanted.current = ""; setRunId(""); setReport(null); setNotice(null); setRepoId(e.target.value); }}>
              {repos.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
          </label>
        )}
        <div className="top-info">
          {config && (
            <>
              <span>Reviewer: {config.reviewer === "offline" ? "built-in rules (no local model found)" : config.reviewer.replace("model:", "local model ")}</span>
              <span>{config.workers.length ? `${config.workers.length} Celery worker${config.workers.length > 1 ? "s" : ""} online` : "Reviews run inside this server"}</span>
            </>
          )}
        </div>
        <button type="button" className="btn btn-primary" onClick={() => reviewNow()} disabled={!repoId || starting || running}>
          {running ? "Reviewing..." : "Review now"}
        </button>
      </header>

      {notice && !running && (
        <div className="notice" role="status">
          <span>Already reviewed: nothing has changed since commit <code>{notice.commit.slice(0, 7)}</code> was reviewed {ago(notice.at)}, so no new review was started. Commit your changes first, or review the same commit again.</span>
          <button type="button" className="btn btn-quiet" onClick={() => reviewNow(true)} disabled={starting}>Review again anyway</button>
        </div>
      )}
      {error && <div className="banner" role="alert">{error}<button type="button" className="btn btn-quiet" onClick={() => { setError(""); loadAll(); }}>Try again</button></div>}
      {running && current && (
        <div className="progress" role="progressbar" aria-valuemin="0" aria-valuemax={current.total} aria-valuenow={current.done}>
          <div className="progress-bar" style={{ width: `${current.total ? (100 * current.done) / current.total : 0}%` }} />
          <span className="progress-text">Reviewing file {Math.min(current.done + 1, current.total)} of {current.total}</span>
        </div>
      )}

      {booted && !repos.length && !error && (
        <main className="welcome">
          <h1 className="welcome-title">No repository has been reviewed yet</h1>
          <p className="why">In a terminal, inside a codehunter repository, run:</p>
          <pre className="code helper">hunt watch .{"\n"}hunt review</pre>
          <p className="why">Reload this page afterwards. To review automatically after every commit, run <code>hunt auto on</code>.</p>
        </main>
      )}

      {repos.length > 0 && (
        <div className="layout">
          <nav className="rail" aria-label="Reviews of this repository">
            <h2 className="rail-title">Reviews</h2>
            {!runs.length && <p className="why">No review yet. Select Review now.</p>}
            <ol className="trail">
              {runs.map((r) => (
                <li key={r.id} className={r.id === runId ? "stop current" : "stop"}>
                  <button type="button" onClick={() => { wanted.current = r.id; setRunId(r.id); }} aria-current={r.id === runId}>
                    <span className="stop-commit">{r.commit_sha.slice(0, 7)}</span>
                    <span className="stop-when">{ago(r.started)}</span>
                    <span className="stop-what">
                      {r.status === "running" ? `${r.done} of ${r.total} files` : `${(r.summary.queued ?? r.total)} of ${r.total} files looked at`}
                      {r.status === "done-with-errors" ? ", some failed" : ""}
                    </span>
                  </button>
                </li>
              ))}
            </ol>
          </nav>

          <main className="main">
            {!current && <p className="empty">Select Review now to check the latest commit of {repo ? repo.name : "this repository"}.</p>}
            {current && report && (
              <>
                <section className="summary">
                  <h1 className="headline">
                    {total ? `${total} thing${total > 1 ? "s" : ""} to clean up in ${filesWithFindings} file${filesWithFindings > 1 ? "s" : ""}` : "Nothing to clean up"}
                    {report.duplicates.length ? `, and ${report.duplicates.length} repeated block${report.duplicates.length > 1 ? "s" : ""}` : ""}
                  </h1>
                  <p className="sub">
                    Commit <code>{current.commit_sha.slice(0, 7)}</code> reviewed {ago(current.started)}.
                    {summary.queued !== undefined && ` ${summary.queued} of ${current.total} files were looked at; ${summary.reused || 0} were unchanged and reused from the last review.`}
                  </p>
                  <div className="kinds" role="group" aria-label="Show these kinds">
                    {Object.keys(counts).map((k) => (
                      <button key={k} type="button" className="kind" aria-pressed={kinds.has(k)} onClick={() => toggle(k)}>
                        <Mark kind={k} />{counts[k]} {counts[k] === 1 ? KINDS[k].one : KINDS[k].many}
                      </button>
                    ))}
                  </div>
                </section>

                <div className="tabs" role="tablist">
                  {[["cleanup", "To clean up", total], ["dups", "Duplicates", report.duplicates.length], ["similar", "Similar code", report.similar.length], ["files", "Files", report.files.length]].map(([id, label, n]) => (
                    <button key={id} role="tab" type="button" aria-selected={tab === id} className="tab" onClick={() => setTab(id)}>{label}<span className="tab-count">{n}</span></button>
                  ))}
                  <span className="grow" />
                  {tab === "cleanup" && <input className="search" type="search" placeholder="Filter by file or name" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Filter findings" />}
                  <label className="check"><input type="checkbox" checked={dismissed} onChange={(e) => setDismissed(e.target.checked)} />Include what the model dismissed</label>
                </div>

                <div className="panel" role="tabpanel">
                  {tab === "cleanup" && <FindingsView run={runId} files={report.files} kinds={kinds} query={query} />}
                  {tab === "dups" && <DuplicatesView run={runId} duplicates={report.duplicates} />}
                  {tab === "similar" && <SimilarView run={runId} similar={report.similar} />}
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
