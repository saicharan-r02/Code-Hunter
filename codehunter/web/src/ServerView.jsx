import { useCallback, useEffect, useState } from "react";
import { ApiError, get, post } from "./api.js";
import { ago, plural } from "./format.js";
import { CopyButton } from "./views.jsx";
import { parseRoute } from "./RepoBrowser.jsx";
import Workspace from "./Workspace.jsx";
import { DeleteRepo, ForgetProject } from "./Remove.jsx";
import { Profile } from "./Account.jsx";

const NOTHING = "0".repeat(40);
const windows = /Windows/i.test(navigator.userAgent);

function useRoute() {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash));
  useEffect(() => {
    let open = window.location.hash.split("/").slice(0, 3).join("/");
    const on = () => {
      const next = window.location.hash.split("/").slice(0, 3).join("/");
      if (next !== open) window.scrollTo(0, 0);
      open = next;
      setRoute(parseRoute(window.location.hash));
    };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}
const goTo = (owner, name) => { window.location.hash = `#server/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`; };
const rememberOwner = (owner) => { try { localStorage.setItem("hunt.owner", owner); } catch { /* Owner selection is optional. */ } };
const knownOwner = () => { try { return localStorage.getItem("hunt.owner") || ""; } catch { return ""; } };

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

function QuickSetup({ repo, address, folder, tokenRequired, accounts }) {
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
          Change the path to your own folder.{!accounts && <> Keep the window where <code>hunt serve</code> is running open.</>}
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
        {accounts && (
          <Step title="Sign in, once on this computer" lines={[`hunt login ${window.location.origin}`]}>
            It asks for your user name and password. Skip this step if you did it before.
          </Step>
        )}
        <Step title="Connect the folder to this repository" lines={[`hunt remote add origin ${address}`]}>
          <code>origin</code> is the name of this address.
        </Step>
        <Step title="Push" lines={["hunt push -u origin main"]}>
          This sends your commit here. <code>-u</code> remembers the link, so later you only type <code>hunt push</code>.
          {tokenRequired && " This server has a password. Before this step run $env:CODEHUNTER_TOKEN = 'the password' in the same window."}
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

function Visibility({ repo, onChanged, onError }) {
  const [busy, setBusy] = useState(false);
  const open = repo.visibility === "public";
  const flip = async () => {
    setBusy(true);
    try {
      await post(`/api/hosted/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.name)}/visibility`, { visibility: open ? "private" : "public" });
      await onChanged();
    } catch (e) { onError(e); } finally { setBusy(false); }
  };
  return (
    <p className="visibility">
      <span>{open ? "Public: anyone with the address can read and clone it." : "Private: only you can see it."}</span>
      <button type="button" className="btn" onClick={flip} disabled={busy}>{open ? "Make private" : "Make public"}</button>
    </p>
  );
}

function RepoPage({ repo, data, projects, route, accounts, onDeleted, onChanged, onError }) {
  const mineToChange = !accounts || repo.mine;
  const address = `${window.location.origin}/${repo.full_name}`;
  const folder = folderFor(repo.name, projects);
  const mine = data.pushes.filter((p) => p.repo === repo.full_name);
  const pushes = (
    <section className="host-section" aria-labelledby="push-h">
      <h2 id="push-h" className="host-h">Pushes to {repo.name}</h2>
      {mine.length === 0
        ? <p className="why">Nothing has been pushed to this repository since the server started.</p>
        : <PushList pushes={mine} />}
    </section>
  );
  const remove = mineToChange && (
    <div className="remove-row">
      {accounts && <Visibility repo={repo} onChanged={onChanged} onError={onError} />}
      <DeleteRepo key={repo.full_name} repo={repo} onDeleted={onDeleted} onError={onError} />
    </div>
  );
  if (!repo.empty) return <Workspace key={repo.full_name} repo={repo} route={route} folder={folder} tokenRequired={data.token_required} mine={mineToChange} pushes={pushes} remove={remove} />;
  return (
    <main className="host">
      <a className="crumb" href="#server">All repositories</a>
      <h1 className="host-title">{repo.full_name}</h1>
      <Plates address={address} />
      {mineToChange
        ? <QuickSetup repo={repo} address={address} folder={folder} tokenRequired={data.token_required} accounts={accounts} />
        : <p className="why">This repository is empty.</p>}
      {pushes}
      {remove}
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

function RepoRow({ repo, mine, onDeleted, onError }) {
  const top = repo.branches.find((b) => b.name === repo.default_branch) || repo.branches[0];
  return (
    <li className="plot">
      <div className="plot-head">
        <h3 className="plot-name"><a href={`#server/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.name)}`}>{repo.full_name}</a></h3>
        {repo.visibility && <span className={`plot-seen is-${repo.visibility}`}>{repo.visibility === "public" ? "Public" : "Private"}</span>}
        {repo.default_branch && <span className="plot-branch">{repo.default_branch}</span>}
        <span className="plot-meta">
          {repo.empty ? "Empty" : `${plural(repo.branches.length, "branch")}${repo.tags ? `, ${plural(repo.tags, "tag")}` : ""}`}
        </span>
      </div>
      {top && top.subject
        ? <p className="plot-last"><span className="plot-sha">{top.sha.slice(0, 7)}</span> {top.subject}<span className="plot-who"> by {top.author || "unknown"}, {top.time ? ago(top.time) : "some time ago"}</span></p>
        : <p className="plot-last plot-last-empty">Nothing pushed yet. <a href={`#server/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.name)}`}>Show the setup steps</a></p>}
      {mine && <div className="plot-tools"><DeleteRepo repo={repo} onDeleted={onDeleted} onError={onError} /></div>}
    </li>
  );
}

function NewRepo({ owner, fixed, onCreated, onError }) {
  const [visibility, setVisibility] = useState("private");
  const [who, setWho] = useState(owner || "");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => { setWho((cur) => cur || owner || ""); }, [owner]);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setProblem("");
    try {
      const made = await post("/api/hosted", { owner: who.trim(), name: name.trim(), visibility });
      rememberOwner(who.trim());
      setName("");
      await onCreated();
      goTo(made.owner || who.trim(), made.name || name.trim());       // Open setup after creating the repository.
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onError(err);
      else setProblem(err.message);
    } finally { setBusy(false); }
  };

  return (
    <form className="host-new" onSubmit={submit}>
      {!fixed && <label className="field">Owner<input value={who} onChange={(e) => setWho(e.target.value)} placeholder="Isai" autoComplete="off" spellCheck="false" required /></label>}
      <label className="field">Repository name<input value={name} onChange={(e) => setName(e.target.value)} placeholder="shop" autoComplete="off" spellCheck="false" required /></label>
      {fixed && (
        <fieldset className="seen">
          <legend>Who can see it</legend>
          {[["private", "Only me"], ["public", "Anyone"]].map(([value, label]) => (
            <label key={value}><input type="radio" name="visibility" value={value} checked={visibility === value} onChange={() => setVisibility(value)} />{label}</label>
          ))}
        </fieldset>
      )}
      <button type="submit" className="btn btn-primary" disabled={busy || !who.trim() || !name.trim()}>{busy ? "Creating..." : "Create repository"}</button>
      {problem && <p className="host-problem" role="alert">{problem}</p>}
    </form>
  );
}

function NotYet({ projects, owner, onMake, onChanged, onError }) {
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
            <div className="plot-tools">
              <button type="button" className="btn" onClick={() => onMake(p.name)}>Put {owner}/{p.name} on the server</button>
              <ForgetProject project={p} onDone={onChanged} onError={onError} />
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function ServerView({ config, onError }) {
  const accounts = Boolean(config.accounts);
  const user = accounts ? config.user : null;
  const [data, setData] = useState(null);
  const [projects, setProjects] = useState([]);
  const [problem, setProblem] = useState("");
  const route = useRoute();

  const load = useCallback(async () => {
    try {
      const [hosted, reviewed] = await Promise.all([get("/api/hosted"), get("/api/repos")]);
      setData(hosted);
      // Only local project folders can be pushed from here.
      setProjects(reviewed.filter((r) => r.path && !r.name.includes("/")).map((r) => ({ id: r.id, name: r.name, path: r.path })));
    } catch (e) { onError(e); }
  }, [onError]);

  useEffect(() => {
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, 4000);
    return () => clearInterval(t);
  }, [load]);

  if (!data) return <main className="host"><p className="why">Loading...</p></main>;

  const mine = accounts ? data.repos.filter((r) => r.mine) : data.repos;
  const others = accounts ? data.repos.filter((r) => !r.mine) : [];
  const owner = user ? user.name : (data.repos[0] && data.repos[0].owner) || knownOwner() || "me";
  const pushed = new Set(mine.filter((r) => !r.empty).map((r) => r.name.toLowerCase()));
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
          <p className="why">
            {!accounts ? "This repository does not exist on your server. Create it from the list."
              : user ? "There is no repository here that you can see."
                : <>There is no public repository here. If it is yours, <a href="#login">sign in</a>.</>}
          </p>
        </main>
      );
    }
    const gone = async () => { window.location.hash = "#server"; await load(); };
    return <RepoPage repo={repo} data={data} projects={projects} route={route} accounts={accounts} onDeleted={gone} onChanged={load} onError={onError} />;
  }

  const origin = window.location.origin;
  return (
    <main className="host">
      {user ? <Profile user={user} repos={mine} /> : (
        <>
          <h1 className="host-title">{accounts ? "Public repositories" : "Your server"}</h1>
          <p className="why">
            {accounts ? <>Anyone can read these. <a href="#signup">Create an account</a> or <a href="#login">sign in</a> to have your own.</>
              : "Your repositories, kept on this computer. Create one, push your project to it, then read its files, history and changes here."}
          </p>
        </>
      )}

      {(!accounts || user) && (
        <div className="stake" role="group" aria-label="Server address">
          <span className="stake-label">Address</span>
          <code className="stake-url">{origin}/{user ? user.name : <span className="stake-slot">owner</span>}/<span className="stake-slot">name</span></code>
          <CopyButton text={`${origin}/${user ? `${user.name}/` : ""}`} />
        </div>
      )}
      {data.token_required && <p className="why host-token">This server has a password (the value of <code>CODEHUNTER_API_TOKEN</code>). hunt reads it from <code>$env:CODEHUNTER_TOKEN</code>. git asks for it: any user name works.</p>}
      {problem && <p className="host-problem" role="alert">{problem}</p>}

      {(!accounts || user) && (
        <>
          <section className="host-section" aria-labelledby="new-h">
            <h2 id="new-h" className="host-h">New repository</h2>
            <NewRepo owner={owner === "me" ? "" : owner} fixed={accounts} onCreated={load} onError={onError} />
          </section>

          <section className="host-section" aria-labelledby="repos-h">
            <h2 id="repos-h" className="host-h">{accounts ? "Your repositories" : "Repositories"} <span className="tab-count">{mine.length}</span></h2>
            {mine.length === 0
              ? <p className="why">No repository yet. Create one above (it shows the steps to fill it), or push from a test folder: the first push creates the repository.</p>
              : <ul className="plots">{mine.map((r) => <RepoRow key={r.full_name} repo={r} mine onDeleted={load} onError={onError} />)}</ul>}
          </section>
        </>
      )}

      {accounts && (others.length > 0 || !user) && (
        <section className="host-section" aria-labelledby="pub-h">
          <h2 id="pub-h" className="host-h">{user ? "Public repositories by others" : "Repositories"} <span className="tab-count">{others.length}</span></h2>
          {others.length === 0
            ? <p className="why">Nobody has made a repository public yet.</p>
            : <ul className="plots">{others.map((r) => <RepoRow key={r.full_name} repo={r} onDeleted={load} onError={onError} />)}</ul>}
        </section>
      )}

      {(!accounts || user) && <NotYet projects={notYet} owner={owner} onMake={make} onChanged={load} onError={onError} />}

      <section className="host-section" aria-labelledby="push-h">
        <h2 id="push-h" className="host-h">Latest pushes</h2>
        {data.pushes.length === 0
          ? <p className="why">Nothing has been pushed since this server started.</p>
          : <PushList pushes={data.pushes} />}
      </section>
    </main>
  );
}
