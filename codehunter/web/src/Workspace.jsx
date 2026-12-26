import { useCallback, useEffect, useMemo, useState } from "react";
import { get } from "./api.js";
import City from "./City.jsx";
import Timeline from "./Timeline.jsx";
import { CommitView, FileView, HistoryView, TreeView, api, hrefFor, Waiting } from "./RepoBrowser.jsx";
import { CopyButton, KINDS, Mark } from "./views.jsx";
import { plural } from "./format.js";

const windows = /Windows/i.test(navigator.userAgent);
const MAX_BEADS = 120;

// Refresh history when branch tips change.
function useHistory(repo, branch, stamp) {
  const [state, setState] = useState({ key: "", commits: null, more: false });
  const key = `${repo.full_name} ${branch}`;
  useEffect(() => {
    let live = true;
    (async () => {
      let commits = [], skip = 0;
      try {
        do {
          const page = await get(api(repo, "commits", { ref: branch, skip }));
          commits = commits.concat(page.commits);
          skip = page.next;
        } while (skip !== null && commits.length < MAX_BEADS);
        if (live) setState({ key, commits, more: skip !== null });
      } catch (e) { if (live) setState({ key, commits: [], more: false, error: e.message }); }
    })();
    return () => { live = false; };
  }, [key, stamp]);
  return state.key === key ? state : { commits: null };
}

// Keep old content visible while the selected commit loads.
function useKept(url) {
  const [state, setState] = useState({});
  useEffect(() => {
    if (!url) return undefined;
    let live = true;
    get(url).then((data) => { if (live) setState({ data }); }).catch((e) => { if (live) setState({ error: e.message }); });
    return () => { live = false; };
  }, [url]);
  return state;
}

const findingsIn = (file) => Object.values(file.findings).reduce((a, b) => a + b, 0);

function MapPanel({ repo, data, onOpen }) {
  const flagged = data.files.filter((f) => findingsIn(f)).sort((a, b) => findingsIn(b) - findingsIn(a));
  const changed = data.files.filter((f) => f.changed);
  const total = flagged.reduce((a, f) => a + findingsIn(f), 0);
  const lines = data.files.reduce((a, f) => a + f.lines, 0);
  return (
    <div className="mapview">
      <div className="mapview-stage">
        <City files={data.files} onOpen={onOpen}
          label={`3D map of ${plural(data.files.length, "file")} in ${repo.name}. ${plural(flagged.length, "file")} with findings. The lists beside the map say the same.`} />
      </div>
      <aside className="mapview-side">
        <dl className="figures">
          <div><dt>files</dt><dd>{data.total}</dd></div>
          <div><dt>lines</dt><dd>{lines}</dd></div>
          <div className={total ? "is-hot" : "is-clean"}><dt>findings</dt><dd>{data.checked ? total : "-"}</dd></div>
        </dl>
        <h3 className="side-h">Needs a look</h3>
        {!data.checked && <p className="why">This project is too big for the checks here. Run <code>hunt scan</code> in its folder.</p>}
        {data.checked && !flagged.length && <p className="clean">Nothing. This commit is tidy.</p>}
        <ul className="side-list">
          {flagged.slice(0, 12).map((f) => (
            <li key={f.path}><button type="button" onClick={() => onOpen(f.path)}>
              <span className="side-path">{f.path}</span>
              <span className="side-marks">{Object.entries(f.findings).map(([k, n]) => (
                <span key={k} title={`${n} ${n === 1 ? (KINDS[k]?.one || "syntax error") : (KINDS[k]?.many || "syntax errors")}`}><Mark kind={k} />{n}</span>
              ))}</span>
            </button></li>
          ))}
        </ul>
        <h3 className="side-h">Changed in this commit</h3>
        <ul className="side-list">
          {changed.slice(0, 12).map((f) => (
            <li key={f.path}><button type="button" onClick={() => onOpen(f.path)}>
              <span className="side-path">{f.path}</span><span className={`side-tag is-${f.changed}`}>{f.changed === "added" ? "new" : "edited"}</span>
            </button></li>
          ))}
          {data.removed.slice(0, 6).map((p) => <li key={p}><span className="side-gone"><span className="side-path">{p}</span><span className="side-tag">deleted</span></span></li>)}
        </ul>
        {changed.length > 12 && <p className="why">and {changed.length - 12} more</p>}
      </aside>
    </div>
  );
}

function nest(files) {
  const root = { folders: new Map(), files: [] };
  for (const f of files) {
    const parts = f.path.split("/");
    let node = root;
    for (const part of parts.slice(0, -1)) {
      if (!node.folders.has(part)) node.folders.set(part, { folders: new Map(), files: [], found: 0 });
      node = node.folders.get(part);
      node.found += findingsIn(f);
    }
    node.files.push(f);
  }
  return root;
}

function Branchlet({ node, prefix, open, toggle, current, hrefOf }) {
  return (
    <ul className="tree-list">
      {[...node.folders].sort(([a], [b]) => a.localeCompare(b)).map(([name, child]) => {
        const full = prefix ? `${prefix}/${name}` : name;
        const isOpen = open.has(full);
        return (
          <li key={full}>
            <div className="tree-item is-folder">
              <button type="button" className="twist-btn" aria-expanded={isOpen} aria-label={`${isOpen ? "Close" : "Open"} folder ${name}`} onClick={() => toggle(full)}>
                <span className="twist" aria-hidden="true" />
              </button>
              <a className="tree-name" href={hrefOf("tree", full)}>{name}</a>
              {child.found > 0 && <span className="tree-found">{child.found}</span>}
            </div>
            {isOpen && <Branchlet node={child} prefix={full} open={open} toggle={toggle} current={current} hrefOf={hrefOf} />}
          </li>
        );
      })}
      {node.files.map((f) => {
        const found = findingsIn(f);
        return (
          <li key={f.path}>
            <a className="tree-item" href={hrefOf("blob", f.path)} aria-current={current === f.path ? "true" : undefined}>
              <span className={f.changed ? "dot is-changed" : "dot"} aria-hidden="true" title={f.changed ? "changed in this commit" : ""} />
              <span className="tree-name">{f.path.split("/").pop()}</span>
              {found > 0 && <span className="tree-found" title={plural(found, "finding")}>{found}</span>}
            </a>
          </li>
        );
      })}
    </ul>
  );
}

function FilesPanel({ repo, data, gitRef, path, isFile, stamp }) {
  const tree = useMemo(() => nest(data.files), [data.files]);
  const parents = (p) => p.split("/").slice(0, -1).map((_, i, a) => a.slice(0, i + 1).join("/"));
  const [open, setOpen] = useState(() => new Set([...parents(path), ...(isFile ? [] : [path]), ...(tree.folders.size <= 3 ? tree.folders.keys() : [])]));
  useEffect(() => { if (path) setOpen((cur) => new Set([...cur, ...parents(path), ...(isFile ? [] : [path])])); }, [path, isFile]);
  const toggle = useCallback((p) => setOpen((cur) => { const n = new Set(cur); if (n.has(p)) n.delete(p); else n.add(p); return n; }), []);
  const hrefOf = (view, p) => hrefFor(repo, view, gitRef, p);
  return (
    <div className="filesview">
      <nav className="tree" aria-label="Files">
        <a className="tree-root" href={hrefOf("tree", "")}>{repo.name}</a>
        <Branchlet node={tree} prefix="" open={open} toggle={toggle} current={isFile ? path : ""} hrefOf={hrefOf} />
      </nav>
      <div className="viewer">
        {isFile
          ? <FileView key={path} repo={repo} gitRef={gitRef} path={path} stamp={stamp} />
          : <TreeView repo={repo} gitRef={gitRef} path={path} stamp={stamp} />}
      </div>
    </div>
  );
}

function Command({ title, lines }) {
  return (
    <div className="command">
      <div className="command-head"><h4>{title}</h4><CopyButton text={lines.join("\n")} /></div>
      <pre>{lines.join("\n")}</pre>
    </div>
  );
}

function UseIt({ address, folder, tokenRequired, mine, pushes }) {
  if (mine === false) {
    return (
      <div className="useit">
        <Command title="Get a copy" lines={[`hunt clone ${address} ${windows ? "C:\\copy" : "~/copy"}`]} />
      </div>
    );
  }
  return (
    <div className="useit">
      <Command title="Every day, after you change files" lines={[`cd ${folder}`, "hunt add .", 'hunt commit -m "say what you changed"', "hunt push"]} />
      <Command title="Get a copy in a new folder" lines={[`hunt clone ${address} ${windows ? "C:\\copy" : "~/copy"}`]} />
      <Command title="Connect another project folder" lines={[`cd ${folder}`, `hunt remote add origin ${address}`, "hunt push -u origin main"]} />
      <p className="why">If a push is rejected, someone pushed first: run <code>hunt pull</code>, then push again. This server never rewrites history.{tokenRequired && " This server has a password: before pushing with hunt, put it in $env:CODEHUNTER_TOKEN."}</p>
      {pushes}
    </div>
  );
}

export default function Workspace({ repo, route, folder, tokenRequired, mine, pushes, remove }) {
  const address = `${window.location.origin}/${repo.full_name}`;
  const view = route.view || "map";
  const tab = view === "blob" || view === "tree" ? "files" : view === "commit" || view === "commits" ? "changes" : "map";
  const names = repo.branches.map((b) => b.name);
  const [chosen, setChosen] = useState("");
  const branch = names.includes(route.ref) ? route.ref : names.includes(chosen) ? chosen : repo.default_branch || names[0];
  const tip = (repo.branches.find((b) => b.name === branch) || {}).sha;
  const stamp = repo.branches.map((b) => b.sha).join(" ");
  const sha = !route.ref || names.includes(route.ref) ? tip : route.ref;
  const history = useHistory(repo, branch, stamp);
  const map = useKept(sha ? api(repo, "map", { ref: sha }) : "");
  const [help, setHelp] = useState(false);
  const isFile = view === "blob";

  // Keep the branch name in the URL so it follows new pushes.
  const refOf = useCallback((s) => (s === tip ? branch : s), [tip, branch]);
  const go = useCallback((nextView, s, path) => { window.location.hash = hrefFor(repo, nextView, refOf(s), path); }, [repo, refOf]);
  const pick = useCallback((s) => {
    const next = tab === "changes" ? "commit" : tab === "files" ? (isFile ? "blob" : "tree") : "map";
    window.history.replaceState(null, "", hrefFor(repo, next, next === "commit" ? s : refOf(s), tab === "files" ? route.path : ""));
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  }, [repo, tab, isFile, route.path, refOf]);
  const open = useCallback((path) => go("blob", sha, path), [go, sha]);

  return (
    <main className="space">
      <header className="space-head">
        <div>
          <a className="crumb" href="#server">All repositories</a>
          <h1 className="space-title"><span>{repo.owner}</span> / <a href={hrefFor(repo)}>{repo.name}</a></h1>
        </div>
        <div className="space-tools">
        <nav className="modes" aria-label="Show this commit as">
          <a href={hrefFor(repo, "map", refOf(sha))} aria-current={tab === "map" ? "page" : undefined}>3D map</a>
          <a href={hrefFor(repo, "tree", refOf(sha))} aria-current={tab === "files" ? "page" : undefined}>Files</a>
          <a href={hrefFor(repo, "commit", sha)} aria-current={tab === "changes" ? "page" : undefined}>Changes</a>
        </nav>
          <label className="pick">Branch
            <select value={branch} onChange={(e) => { setChosen(e.target.value); window.location.hash = hrefFor(repo, tab === "changes" ? "commits" : "map", e.target.value); }}>
              {names.map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </label>
          <button type="button" className="btn btn-primary" aria-expanded={help} onClick={() => setHelp(!help)}>{help ? "Close" : mine === false ? "Clone" : "Push and clone"}</button>
        </div>
      </header>

      {help && <UseIt address={address} folder={folder} tokenRequired={tokenRequired} mine={mine} pushes={pushes} />}

      {history.commits
        ? <Timeline commits={history.commits} more={history.more} sha={sha} onPick={pick} />
        : <div className="timeline timeline-wait">Reading the history...</div>}

      {tab === "map" && (map.data ? <MapPanel repo={repo} data={map.data} onOpen={open} /> : <Waiting state={map} />)}
      {tab === "files" && (map.data ? <FilesPanel repo={repo} data={map.data} gitRef={refOf(sha)} path={route.path} isFile={isFile} stamp={stamp} /> : <Waiting state={map} />)}
      {tab === "changes" && (
        <div className="changesview">
          {view === "commits"
            ? <HistoryView repo={repo} gitRef={branch} stamp={stamp} />
            : (
              <>
                <CommitView key={sha} repo={repo} sha={sha} />
                <p><a className="btn btn-link" href={hrefFor(repo, "commits", branch)}>All commits of {branch}</a></p>
              </>
            )}
        </div>
      )}
      {remove}
    </main>
  );
}
