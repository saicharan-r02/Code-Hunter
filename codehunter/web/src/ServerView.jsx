import { useCallback, useEffect, useState } from "react";
import { ApiError, get, post } from "./api.js";
import { ago, plural } from "./format.js";
import { CopyButton } from "./views.jsx";

const NOTHING = "0".repeat(40);

// What one push did to one branch, in plain words.
function pushWords(p) {
  const name = p.ref.replace(/^refs\/(heads|tags)\//, "");
  const kind = p.ref.startsWith("refs/tags/") ? "tag" : "branch";
  if (p.old === NOTHING) return { name, text: `new ${kind}`, sha: p.new.slice(0, 7) };
  if (p.new === NOTHING) return { name, text: `${kind} deleted`, sha: p.old.slice(0, 7) };
  return { name, text: "updated", sha: `${p.old.slice(0, 7)} to ${p.new.slice(0, 7)}` };
}

function RepoRow({ repo, origin }) {
  const address = `${origin}/${repo.full_name}`;
  const top = repo.branches.find((b) => b.name === repo.default_branch) || repo.branches[0];
  return (
    <li className="plot">
      <div className="plot-head">
        <h3 className="plot-name">{repo.full_name}</h3>
        {repo.default_branch && <span className="plot-branch">{repo.default_branch}</span>}
        <span className="plot-meta">
          {repo.empty ? "Nothing pushed yet" : `${plural(repo.branches.length, "branch")}${repo.tags ? `, ${plural(repo.tags, "tag")}` : ""}`}
        </span>
      </div>
      {top && top.subject
        ? <p className="plot-last"><span className="plot-sha">{top.sha.slice(0, 7)}</span> {top.subject}<span className="plot-who"> by {top.author || "unknown"}, {top.time ? ago(top.time) : "some time ago"}</span></p>
        : <p className="plot-last plot-last-empty">Nothing here yet. In your project folder, run these two commands.</p>}
      <div className="plot-cmds">
        <div className="cmd"><code>hunt remote add origin {address}</code><CopyButton text={`hunt remote add origin ${address}`} /></div>
        {repo.empty
          ? <div className="cmd"><code>hunt push -u origin main</code><CopyButton text="hunt push -u origin main" /></div>
          : <div className="cmd"><code>hunt clone {address}</code><CopyButton text={`hunt clone ${address}`} /></div>}
      </div>
    </li>
  );
}

function NewRepo({ owner, onCreated, onError }) {
  const [who, setWho] = useState(owner || "");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => { setWho((cur) => cur || owner || ""); }, [owner]);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setProblem("");
    try {
      await post("/api/hosted", { owner: who.trim(), name: name.trim() });
      setName("");
      onCreated();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onError(err);
      else setProblem(err.message);
    } finally { setBusy(false); }
  };

  return (
    <form className="host-new" onSubmit={submit}>
      <label className="field">Owner<input value={who} onChange={(e) => setWho(e.target.value)} placeholder="Isai" autoComplete="off" spellCheck="false" required /></label>
      <label className="field">Repository name<input value={name} onChange={(e) => setName(e.target.value)} placeholder="demo" autoComplete="off" spellCheck="false" required /></label>
      <button type="submit" className="btn" disabled={busy || !who.trim() || !name.trim()}>{busy ? "Creating..." : "Create repository"}</button>
      {problem && <p className="host-problem" role="alert">{problem}</p>}
    </form>
  );
}

export default function ServerView({ onError }) {
  const [data, setData] = useState(null);
  const origin = window.location.origin;

  const load = useCallback(async () => {
    try { setData(await get("/api/hosted")); }
    catch (e) { onError(e); }
  }, [onError]);

  useEffect(() => {
    load();
    // pushes show up while this page is open
    const t = setInterval(() => { if (!document.hidden) load(); }, 4000);
    return () => clearInterval(t);
  }, [load]);

  if (!data) return <main className="host"><p className="why">Loading...</p></main>;
  const first = data.repos[0];

  return (
    <main className="host">
      <h1 className="host-title">Your server</h1>
      <p className="why">Projects you push here stay on this computer. Use it for test folders, so nothing goes to GitHub. Keep <code>hunt serve</code> running while you push.</p>

      <div className="stake" role="group" aria-label="Server address">
        <span className="stake-label">Address</span>
        <code className="stake-url">{origin}/<span className="stake-slot">owner</span>/<span className="stake-slot">name</span></code>
        <CopyButton text={`${origin}/`} label="Copy" />
      </div>
      {data.token_required && <p className="why host-token">This server asks for a token. When git or hunt asks for a password, type the token from <code>CODEHUNTER_API_TOKEN</code>. Any user name works.</p>}

      <section className="host-section" aria-labelledby="repos-h">
        <h2 id="repos-h" className="host-h">Repositories <span className="tab-count">{data.repos.length}</span></h2>
        {data.repos.length === 0 ? (
          <div className="host-empty">
            <p className="why">No repository yet. The first push creates one. In a test folder, run:</p>
            <pre className="code helper">{`hunt remote add origin ${origin}/Isai/demo\nhunt push -u origin main`}</pre>
          </div>
        ) : (
          <ul className="plots">{data.repos.map((r) => <RepoRow key={r.full_name} repo={r} origin={origin} />)}</ul>
        )}
      </section>

      <section className="host-section" aria-labelledby="new-h">
        <h2 id="new-h" className="host-h">New repository</h2>
        <NewRepo owner={first ? first.owner : ""} onCreated={load} onError={onError} />
      </section>

      <section className="host-section" aria-labelledby="push-h">
        <h2 id="push-h" className="host-h">Latest pushes</h2>
        {data.pushes.length === 0
          ? <p className="why">Nothing has been pushed since this server started.</p>
          : (
            <ol className="pushes">
              {data.pushes.slice(0, 12).map((p, i) => {
                const w = pushWords(p);
                return (
                  <li key={`${p.at}-${i}`} className="push">
                    <span className="push-repo">{p.repo}</span>
                    <span className="push-ref">{w.name}</span>
                    <span className="push-what">{w.text} <span className="plot-sha">{w.sha}</span></span>
                    <span className="push-when">{ago(p.at)}</span>
                  </li>
                );
              })}
            </ol>
          )}
      </section>
    </main>
  );
}
