import { useCallback, useEffect, useState } from "react";
import { ApiError, get, post } from "./api.js";
import { ago, plural } from "./format.js";
import { CopyButton } from "./views.jsx";

const NOTHING = "0".repeat(40);
const windows = /Windows/i.test(navigator.userAgent);

// The page address says which repository is open: #server (the list) or #server/owner/name (one repository).
function useRoute() {
  const read = () => {
    const m = /^#server\/([^/]+)\/([^/]+)$/.exec(window.location.hash);
    return m ? { owner: decodeURIComponent(m[1]), name: decodeURIComponent(m[2]) } : null;
  };
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}
const goTo = (owner, name) => { window.location.hash = `#server/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`; };
const rememberOwner = (owner) => { try { localStorage.setItem("hunt.owner", owner); } catch { /* only a convenience */ } };
const knownOwner = () => { try { return localStorage.getItem("hunt.owner") || ""; } catch { return ""; } };

// What one push did to one branch, in plain words.
function pushWords(p) {
  const name = p.ref.replace(/^refs\/(heads|tags)\//, "");
  const kind = p.ref.startsWith("refs/tags/") ? "tag" : "branch";
  if (p.old === NOTHING) return { name, text: `new ${kind}`, sha: p.new.slice(0, 7) };
  if (p.new === NOTHING) return { name, text: `${kind} deleted`, sha: p.old.slice(0, 7) };
  return { name, text: "updated", sha: `${p.old.slice(0, 7)} to ${p.new.slice(0, 7)}` };
}

const folderFor = (name, projects) => {
  const hit = projects.find((p) => p.name.toLowerCase() === name.toLowerCase());
  return hit ? hit.path : windows ? `C:\\${name}` : `~/${name}`;
};

// ------------------------------------------------------------ small pieces
function Block({ lines }) {
  return (
    <div className="block">
      <pre className="block-code">{lines.join("\n")}</pre>
      <CopyButton text={lines.join("\n")} />
    </div>
  );
}

function Step({ title, lines, children }) {
  return (
    <li className="step">
      <div className="step-body">
        <h4 className="step-title">{title}</h4>
        {children && <p className="step-note">{children}</p>}
        <Block lines={lines} />
      </div>
    </li>
  );
}

function Plates({ address }) {
  return (
    <div className="stake" role="group" aria-label="Repository address">
      <span className="stake-label">Address</span>
      <code className="stake-url">{address}</code>
      <CopyButton text={address} />
    </div>
  );
}

// ------------------------------------------------------------ the full setup guide of an empty repository
function QuickSetup({ repo, address, folder, tokenRequired }) {
  const cd = `cd ${folder}`;
  return (
    <section className="setup" aria-labelledby="setup-h">
      <h2 id="setup-h" className="host-h">Set up this repository</h2>
      <p className="why">
        This repository is empty. Run the steps below in PowerShell, one after the other, to put your project in it.
        Each box has a Copy button. This page fills in by itself a few seconds after the push.
      </p>

      <h3 className="setup-h3">Start from a project folder</h3>
      <ol className="steps">
        <Step title="Go to your project folder" lines={[cd]}>
          Change the path to your own folder. Keep the window where <code>hunt serve</code> is running open.
        </Step>
        <Step title="Make it a hunt project" lines={["hunt init"]}>
          This makes a <code>.hunt</code> folder. hunt never uses <code>.git</code>. Skip this step if you already ran it in this folder.
        </Step>
        <Step title="Tell hunt your name, once on this computer" lines={['hunt config --global user.name "Your Name"', 'hunt config --global user.email "you@example.com"']}>
          Your name is saved on every commit you make. Skip this step if you did it before.
        </Step>
        <Step title="Save your files as the first commit" lines={["hunt add .", 'hunt commit -m "first commit"']}>
          <code>hunt add .</code> picks all files (names in <code>.gitignore</code> or <code>.huntignore</code> are left out).
          <code> hunt commit</code> saves them and shows a quick review of the changed files.
        </Step>
        <Step title="Connect the folder to this repository" lines={[`hunt remote add origin ${address}`]}>
          <code>origin</code> is the name of this address.
        </Step>
        <Step title="Push" lines={["hunt push -u origin main"]}>
          This sends your commit here. <code>-u</code> remembers the link, so later you only type <code>hunt push</code>.
          {tokenRequired && " This server asks for a token: when it asks for a password, type the value of CODEHUNTER_API_TOKEN (any user name works)."}
        </Step>
        <Step title="Check" lines={["hunt status"]}>
          You should see <code>Your branch is up to date with 'origin/main'</code>.
        </Step>
      </ol>

      <h3 className="setup-h3">Or push a project that already has commits in hunt</h3>
      <Block lines={[cd, `hunt remote add origin ${address}`, "hunt push -u origin main"]} />
      <p className="why">If your branch has another name (see it with <code>hunt status</code>), use that name instead of <code>main</code>.</p>
    </section>
  );
}

// ------------------------------------------------------------ one repository, like a repository page on GitHub
function RepoPage({ repo, data, projects }) {
  const origin = window.location.origin;
  const address = `${origin}/${repo.full_name}`;
  const folder = folderFor(repo.name, projects);
  const mine = data.pushes.filter((p) => p.repo === repo.full_name);
  const top = repo.branches.find((b) => b.name === repo.default_branch) || repo.branches[0];
  return (
    <main className="host">
      <a className="crumb" href="#server">All repositories</a>
      <h1 className="host-title">{repo.full_name}</h1>
      <Plates address={address} />

      {repo.empty ? (
        <QuickSetup repo={repo} address={address} folder={folder} tokenRequired={data.token_required} />
      ) : (
        <>
          <section className="host-section" aria-labelledby="last-h">
            <h2 id="last-h" className="host-h">Latest commit</h2>
            {top && <p className="plot-last"><span className="plot-sha">{top.sha.slice(0, 7)}</span> {top.subject}<span className="plot-who"> by {top.author || "unknown"}, {top.time ? ago(top.time) : "some time ago"} on {top.name}</span></p>}
          </section>

          <section className="host-section" aria-labelledby="br-h">
            <h2 id="br-h" className="host-h">Branches <span className="tab-count">{repo.branches.length}</span></h2>
            <ul className="branches">
              {repo.branches.map((b) => (
                <li key={b.name} className="branch">
                  <span className="plot-branch">{b.name}{b.name === repo.default_branch ? " (default)" : ""}</span>
                  <span className="plot-sha">{b.sha.slice(0, 7)}</span>
                  <span className="branch-subject">{b.subject}</span>
                  <span className="plot-who">{b.time ? ago(b.time) : ""}</span>
                </li>
              ))}
            </ul>
            {repo.tags > 0 && <p className="why">{plural(repo.tags, "tag")}</p>}
          </section>

          <section className="host-section" aria-labelledby="use-h">
            <h2 id="use-h" className="host-h">Use this repository</h2>
            <h3 className="setup-h3">Get a copy in a new folder</h3>
            <Block lines={[`hunt clone ${address} ${windows ? "C:\\copy" : "~/copy"}`]} />
            <h3 className="setup-h3">Connect a project folder to it</h3>
            <Block lines={[`cd ${folder}`, `hunt remote add origin ${address}`, "hunt push -u origin main"]} />
            <h3 className="setup-h3">Every day</h3>
            <Block lines={["hunt pull      # bring in what someone else pushed", "hunt push      # send your new commits"]} />
            <p className="why">If a push says it was rejected, someone pushed first: run <code>hunt pull</code>, then push again. This server never rewrites history.{data.token_required && " It asks for a token: type the value of CODEHUNTER_API_TOKEN as the password."}</p>
          </section>
        </>
      )}

      <section className="host-section" aria-labelledby="push-h">
        <h2 id="push-h" className="host-h">Pushes to {repo.name}</h2>
        {mine.length === 0
          ? <p className="why">Nothing has been pushed to this repository since the server started.</p>
          : <PushList pushes={mine} />}
      </section>
    </main>
  );
}

function PushList({ pushes }) {
  return (
    <ol className="pushes">
      {pushes.slice(0, 12).map((p, i) => {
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
  );
}

// ------------------------------------------------------------ the list
function RepoRow({ repo }) {
  const top = repo.branches.find((b) => b.name === repo.default_branch) || repo.branches[0];
  return (
    <li className="plot">
      <div className="plot-head">
        <h3 className="plot-name"><a href={`#server/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.name)}`}>{repo.full_name}</a></h3>
        {repo.default_branch && <span className="plot-branch">{repo.default_branch}</span>}
        <span className="plot-meta">
          {repo.empty ? "Empty" : `${plural(repo.branches.length, "branch")}${repo.tags ? `, ${plural(repo.tags, "tag")}` : ""}`}
        </span>
      </div>
      {top && top.subject
        ? <p className="plot-last"><span className="plot-sha">{top.sha.slice(0, 7)}</span> {top.subject}<span className="plot-who"> by {top.author || "unknown"}, {top.time ? ago(top.time) : "some time ago"}</span></p>
        : <p className="plot-last plot-last-empty">Nothing pushed yet. <a href={`#server/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.name)}`}>Show the setup steps</a></p>}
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
      const made = await post("/api/hosted", { owner: who.trim(), name: name.trim() });
      rememberOwner(who.trim());
      setName("");
      await onCreated();
      goTo(made.owner || who.trim(), made.name || name.trim());       // like GitHub: straight to the setup steps
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onError(err);
      else setProblem(err.message);
    } finally { setBusy(false); }
  };

  return (
    <form className="host-new" onSubmit={submit}>
      <label className="field">Owner<input value={who} onChange={(e) => setWho(e.target.value)} placeholder="Isai" autoComplete="off" spellCheck="false" required /></label>
      <label className="field">Repository name<input value={name} onChange={(e) => setName(e.target.value)} placeholder="shop" autoComplete="off" spellCheck="false" required /></label>
      <button type="submit" className="btn btn-primary" disabled={busy || !who.trim() || !name.trim()}>{busy ? "Creating..." : "Create repository"}</button>
      {problem && <p className="host-problem" role="alert">{problem}</p>}
    </form>
  );
}

// Projects the Reviews page knows, but that have nothing on the server yet.
function NotYet({ projects, owner, onMake }) {
  if (projects.length === 0) return null;
  return (
    <section className="host-section" aria-labelledby="not-h">
      <h2 id="not-h" className="host-h">Not on your server yet <span className="tab-count">{projects.length}</span></h2>
      <p className="why">These projects are on the Reviews page, but nothing from them has been pushed here. Press the button to create the repository and see the steps.</p>
      <ul className="plots">
        {projects.map((p) => (
          <li key={p.id} className="plot plot-not">
            <div className="plot-head">
              <h3 className="plot-name">{p.name}</h3>
              <span className="plot-meta">{p.path}</span>
            </div>
            <div><button type="button" className="btn" onClick={() => onMake(p.name)}>Put {owner}/{p.name} on the server</button></div>
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function ServerView({ onError }) {
  const [data, setData] = useState(null);
  const [projects, setProjects] = useState([]);
  const [problem, setProblem] = useState("");
  const route = useRoute();

  const load = useCallback(async () => {
    try {
      const [hosted, reviewed] = await Promise.all([get("/api/hosted"), get("/api/repos")]);
      setData(hosted);
      setProjects(reviewed.map((r) => ({ id: r.id, name: r.name, path: r.path })));
    } catch (e) { onError(e); }
  }, [onError]);

  useEffect(() => {
    load();
    // pushes show up while this page is open
    const t = setInterval(() => { if (!document.hidden) load(); }, 4000);
    return () => clearInterval(t);
  }, [load]);

  if (!data) return <main className="host"><p className="why">Loading...</p></main>;

  const owner = (data.repos[0] && data.repos[0].owner) || knownOwner() || "me";
  const pushed = new Set(data.repos.filter((r) => !r.empty).map((r) => r.name.toLowerCase()));
  const notYet = projects.filter((p) => !pushed.has(p.name.toLowerCase()));

  const make = async (name) => {
    setProblem("");
    try {
      const have = data.repos.find((r) => r.owner === owner && r.name.toLowerCase() === name.toLowerCase());
      if (!have) { await post("/api/hosted", { owner, name }); rememberOwner(owner); await load(); }
      goTo(have ? have.owner : owner, have ? have.name : name);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onError(err); else setProblem(err.message);
    }
  };

  if (route) {
    const repo = data.repos.find((r) => r.owner === route.owner && r.name === route.name);
    if (!repo) {
      return (
        <main className="host">
          <a className="crumb" href="#server">All repositories</a>
          <h1 className="host-title">{route.owner}/{route.name}</h1>
          <p className="why">This repository does not exist on your server. Create it from the list.</p>
        </main>
      );
    }
    return <RepoPage repo={repo} data={data} projects={projects} />;
  }

  const origin = window.location.origin;
  return (
    <main className="host">
      <h1 className="host-title">Your server</h1>
      <p className="why">Projects you push here stay on this computer. Use it for test folders, so nothing goes to GitHub. Keep <code>hunt serve</code> running while you push.</p>

      <div className="stake" role="group" aria-label="Server address">
        <span className="stake-label">Address</span>
        <code className="stake-url">{origin}/<span className="stake-slot">owner</span>/<span className="stake-slot">name</span></code>
        <CopyButton text={`${origin}/`} />
      </div>
      {data.token_required && <p className="why host-token">This server asks for a token. When git or hunt asks for a password, type the token from <code>CODEHUNTER_API_TOKEN</code>. Any user name works.</p>}
      {problem && <p className="host-problem" role="alert">{problem}</p>}

      <section className="host-section" aria-labelledby="repos-h">
        <h2 id="repos-h" className="host-h">Repositories <span className="tab-count">{data.repos.length}</span></h2>
        {data.repos.length === 0
          ? <p className="why">No repository yet. Create one below (it shows the steps to fill it), or push from a test folder: the first push creates the repository.</p>
          : <ul className="plots">{data.repos.map((r) => <RepoRow key={r.full_name} repo={r} />)}</ul>}
      </section>

      <NotYet projects={notYet} owner={owner} onMake={make} />

      <section className="host-section" aria-labelledby="new-h">
        <h2 id="new-h" className="host-h">New repository</h2>
        <NewRepo owner={owner === "me" ? "" : owner} onCreated={load} onError={onError} />
      </section>

      <section className="host-section" aria-labelledby="push-h">
        <h2 id="push-h" className="host-h">Latest pushes</h2>
        {data.pushes.length === 0
          ? <p className="why">Nothing has been pushed since this server started.</p>
          : <PushList pushes={data.pushes} />}
      </section>
    </main>
  );
}
