import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { get, post } from "./api.js";
import { prefersReducedMotion, useCountUp } from "./hooks.js";
import Terrain, { ScanGrid } from "./Terrain.jsx";
import { ago, plural } from "./format.js";
import { DuplicatesView, FilesView, FindingsView, KINDS, Mark, SimilarView } from "./views.jsx";

const findingsOf = (run) => Object.values((run.summary && run.summary.by_kind) || {}).reduce((a, b) => a + b, 0);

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

export default function Reviews({ config, onError }) {
  const [repos, setRepos] = useState([]);
  const [repoId, setRepoId] = useState("");
  const [runs, setRuns] = useState([]);
  const [runId, setRunId] = useState("");
  const [report, setReport] = useState(null);
  const [tab, setTab] = useState("cleanup");
  const [kinds, setKinds] = useState(new Set(["unused-import", "unused-variable", "dead-function"]));
  const [show, setShow] = useState({ duplicate: true, similar: false });
  const [query, setQuery] = useState("");
  const [dismissed, setDismissed] = useState(false);
  const [notice, setNotice] = useState(null);
  const [starting, setStarting] = useState(false);
  const [booted, setBooted] = useState(false);
  const [pulse, setPulse] = useState("");
  const wanted = useRef("");
  const panel = useRef(null);

  useEffect(() => {
    let live = true;
    get("/api/repos")
      .then((r) => { if (live) { setRepos(r); setRepoId(r[0] ? r[0].id : ""); setBooted(true); } })
      .catch((e) => { if (live) { setBooted(true); onError(e); } });
    return () => { live = false; };
  }, [onError]);

  const loadRuns = useCallback(async (id) => {
    if (!id) return;
    try {
      const list = await get(`/api/repos/${encodeURIComponent(id)}/runs`);
      setRuns(list);
      setRunId((cur) => (wanted.current && list.some((r) => r.id === wanted.current)) ? (wanted.current) : (list.some((r) => r.id === cur) ? cur : (list[0] ? list[0].id : "")));
    } catch (e) { onError(e); }
  }, [onError]);

  useEffect(() => { loadRuns(repoId); }, [repoId, loadRuns]);

  // Each push gets a separate review.
  useEffect(() => {
    const t = setInterval(async () => {
      if (document.hidden) return;
      try {
        const list = await get("/api/repos");
        setRepos(list);
        setRepoId((cur) => (list.some((r) => r.id === cur) ? cur : (list[0] ? list[0].id : "")));
        if (repoId) await loadRuns(repoId);
      } catch (e) { onError(e); }
    }, 4000);
    return () => clearInterval(t);
  }, [repoId, loadRuns, onError]);

  const current = runs.find((r) => r.id === runId);
  const running = current && current.status === "running";

  const loadReport = useCallback(async () => {
    if (!runId) { setReport(null); return; }
    try { setReport(await get(`/api/runs/${runId}${dismissed ? "?all=1" : ""}`)); } catch (e) { onError(e); }
  }, [runId, dismissed, onError]);

  useEffect(() => { loadReport(); }, [loadReport]);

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
      setNotice(info.unchanged ? { commit: info.commit, at: info.reviewed_at } : null);
    } catch (e) { onError(e); } finally { setStarting(false); }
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

  const repo = repos.find((r) => r.id === repoId);
  const most = Math.max(1, ...runs.map(findingsOf));

  return (
    <>
      {repos.length > 0 && (
        <div className="bar">
          <label className="pick">Repository
            <select value={repoId} onChange={(e) => { wanted.current = ""; setRunId(""); setReport(null); setNotice(null); setQuery(""); setRepoId(e.target.value); }}>
              {repos.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
          </label>
          {repo && repo.can_write !== false && (
            <button type="button" className="btn btn-primary" onClick={() => reviewNow()} disabled={!repoId || starting || running}>
              {running ? "Reviewing..." : "Review now"}
            </button>
          )}
        </div>
      )}

      {notice && !running && (
        <div className="notice" role="status">
          <span>Already reviewed: nothing has changed since commit <code>{notice.commit.slice(0, 7)}</code> was reviewed {ago(notice.at)}, so no new review was started. Commit your changes first, or review the same commit again.</span>
          <button type="button" className="btn btn-quiet" onClick={() => reviewNow(true)} disabled={starting}>Review again anyway</button>
        </div>
      )}
      {running && current && (
        <div className="progress" role="progressbar" aria-valuemin="0" aria-valuemax={current.total} aria-valuenow={current.done}>
          <div className="progress-bar" style={{ width: `${current.total ? (100 * current.done) / current.total : 0}%` }} />
          <span className="progress-text">Reviewing file {Math.min(current.done + 1, current.total)} of {current.total}</span>
        </div>
      )}

      {booted && !repos.length && (
        <main className="welcome">
          <EmptyMap />
          <h1 className="welcome-title">No repository has been reviewed yet</h1>
          {config.accounts && !config.user ? (
            <p className="why">Reviews of private repositories are shown to their owner. <a href="#login">Sign in</a> to see yours.</p>
          ) : config.auto_review ? (
            <p className="why">Push a project to one of <a href="#server">your repositories</a>. Its review appears here by itself a few seconds later.</p>
          ) : (
            <>
              <p className="why">In a terminal, inside a repository, run:</p>
              <pre className="code helper">hunt watch .{"\n"}hunt review</pre>
              <p className="why">Reload this page afterwards. To review automatically after every commit, run <code>hunt auto on</code>.</p>
            </>
          )}
        </main>
      )}

      {repos.length > 0 && (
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
                  <label className="dismissed-too"><input type="checkbox" checked={dismissed} onChange={(e) => setDismissed(e.target.checked)} />Include what the model dismissed</label>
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
    </>
  );
}
