import { useEffect, useMemo, useState } from "react";
import { get } from "./api.js";
import { ago, plural } from "./format.js";
import { languageOf } from "./highlight.js";
import { Colored, CopyButton, KINDS, Mark, Msg } from "./views.jsx";

const enc = encodeURIComponent;

// Route: #server/owner/name[/view/ref/path].
export function hrefFor(repo, view, ref, path) {
  let out = `#server/${enc(repo.owner)}/${enc(repo.name)}`;
  if (!view) return out;
  out += `/${view}`;
  if (ref) out += `/${enc(ref)}`;
  if (ref && path) out += `/${path.split("/").map(enc).join("/")}`;
  return out;
}

export function parseRoute(hash) {
  if (!hash.startsWith("#server/")) return null;
  let parts;
  try { parts = hash.slice("#server/".length).split("/").filter(Boolean).map(decodeURIComponent); } catch { return null; }
  if (parts.length < 2) return null;
  const [owner, name, view = "", ref = "", ...path] = parts;
  return { owner, name, view, ref, path: path.join("/") };
}

// Refresh when branch tips change; keep old data visible until the response arrives.
export function useApi(url, stamp) {
  const [state, setState] = useState({ url: "", loading: true });
  useEffect(() => {
    let live = true;
    get(url)
      .then((data) => { if (live) setState({ url, data }); })
      .catch((e) => { if (live) setState({ url, error: e.message }); });
    return () => { live = false; };
  }, [url, stamp]);
  return state.url === url ? state : { loading: true };
}

export const api = (repo, what, query) =>
  `/api/hosted/${enc(repo.owner)}/${enc(repo.name)}/${what}?${new URLSearchParams(query)}`;

export function Waiting({ state }) {
  if (state.error) return <p className="host-problem" role="alert">{state.error}</p>;
  return <p className="why">Loading...</p>;
}

export function Crumbs({ repo, gitRef, path, isFile }) {
  const parts = path ? path.split("/") : [];
  return (
    <nav className="path" aria-label="Folder">
      <a href={hrefFor(repo, "tree", gitRef)}>{repo.name}</a>
      {parts.map((part, i) => {
        const last = i === parts.length - 1;
        const to = parts.slice(0, i + 1).join("/");
        return (
          <span key={to}>
            <span className="path-sep">/</span>
            {last ? <span className="path-here">{part}</span> : <a href={hrefFor(repo, "tree", gitRef, to)}>{part}</a>}
          </span>
        );
      })}
      {!isFile && parts.length > 0 && <span className="path-sep">/</span>}
    </nav>
  );
}

function CommitLine({ repo, commit }) {
  return (
    <p className="latest">
      <span className="latest-who">{commit.author || "unknown"}</span>
      <a className="latest-subject" href={hrefFor(repo, "commit", commit.sha)}>{commit.subject || "(no message)"}</a>
      <span className="plot-sha">{commit.sha.slice(0, 7)}</span>
      <span className="plot-who">{commit.time ? ago(commit.time) : ""}</span>
    </p>
  );
}

function inline(text) {
  const out = [];
  const re = /`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\(([^)\s]+)\)/g;
  let last = 0, m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] !== undefined) out.push(<code key={m.index}>{m[1]}</code>);
    else if (m[2] !== undefined) out.push(<strong key={m.index}>{m[2]}</strong>);
    else if (/^https?:\/\//i.test(m[4])) out.push(<a key={m.index} href={m[4]} target="_blank" rel="noreferrer">{m[3]}</a>);
    else out.push(m[3]);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function Markdown({ text }) {
  const blocks = [];
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const key = i;
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (line.startsWith("```")) {
      const code = [];
      for (i += 1; i < lines.length && !lines[i].startsWith("```"); i += 1) code.push(lines[i]);
      i += 1;
      blocks.push(<pre key={key} className="md-code">{code.join("\n")}</pre>);
    } else if (heading) {
      const Tag = `h${Math.min(6, heading[1].length + 2)}`;
      blocks.push(<Tag key={key}>{inline(heading[2])}</Tag>);
      i += 1;
    } else if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items = [];
      for (; i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i]); i += 1) items.push(lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""));
      const List = ordered ? "ol" : "ul";
      blocks.push(<List key={key}>{items.map((t, k) => <li key={k}>{inline(t)}</li>)}</List>);
    } else if (!line.trim()) {
      i += 1;
    } else {
      const para = [];
      for (; i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*([-*]|\d+\.)\s)/.test(lines[i]); i += 1) para.push(lines[i]);
      if (!para.length) { para.push(lines[i]); i += 1; }
      blocks.push(<p key={key}>{inline(para.join(" "))}</p>);
    }
  }
  return <div className="md">{blocks}</div>;
}

export function TreeView({ repo, gitRef, path, stamp }) {
  const state = useApi(api(repo, "tree", { ref: gitRef, path }), stamp);
  if (!state.data) return <Waiting state={state} />;
  const { entries, readme, commit } = state.data;
  const up = path.split("/").slice(0, -1).join("/");
  return (
    <>
      {path && <Crumbs repo={repo} gitRef={gitRef} path={path} />}
      <div className="box">
        <div className="box-head"><CommitLine repo={repo} commit={commit} /></div>
        <ul className="files">
          {path && (
            <li className="file-row"><a className="file-name is-folder" href={hrefFor(repo, "tree", gitRef, up)}>..</a></li>
          )}
          {entries.map((e) => {
            const full = path ? `${path}/${e.name}` : e.name;
            return (
              <li className="file-row" key={e.name}>
                {e.type === "link-to-repository"
                  ? <span className="file-name">{e.name}</span>
                  : <a className={`file-name${e.type === "folder" ? " is-folder" : ""}`} href={hrefFor(repo, e.type === "folder" ? "tree" : "blob", gitRef, full)}>{e.name}{e.type === "folder" ? "/" : ""}</a>}
                <span className="file-subject">{e.last && <a href={hrefFor(repo, "commit", e.last.sha)}>{e.last.subject}</a>}</span>
                <span className="file-when">{e.last && e.last.time ? ago(e.last.time) : ""}</span>
              </li>
            );
          })}
        </ul>
      </div>
      {readme && (
        <article className="box readme">
          <div className="box-head">{readme.name}</div>
          <div className="box-body">
            {readme.name.toLowerCase().endsWith(".md") ? <Markdown text={readme.text} /> : <pre className="md-code">{readme.text}</pre>}
          </div>
        </article>
      )}
    </>
  );
}

const kindName = (kind) => (KINDS[kind] ? KINDS[kind].one : "syntax error");

function FindingList({ findings, onLine, linkFor }) {
  return (
    <ul className="checks">
      {findings.map((f, i) => (
        <li key={`${f.path}-${f.line}-${f.name}-${i}`} className="check">
          <Mark kind={f.kind} />
          {linkFor
            ? <a className="check-where" href={linkFor(f)}>{f.path}{f.line ? `:${f.line}` : ""}</a>
            : <button type="button" className="check-where" onClick={() => onLine(f.line)}>{f.line ? `line ${f.line}` : "file"}</button>}
          <span className="check-what"><span className="check-kind">{kindName(f.kind)}.</span> <Msg text={f.message} /></span>
        </li>
      ))}
    </ul>
  );
}

export function FileView({ repo, gitRef, path, stamp }) {
  const state = useApi(api(repo, "file", { ref: gitRef, path }), stamp);
  const lang = useMemo(() => languageOf(path), [path]);
  const [picked, setPicked] = useState(0);
  if (!state.data) return <><Crumbs repo={repo} gitRef={gitRef} path={path} isFile /><Waiting state={state} /></>;
  const { text, binary, truncated, size, findings, checked } = state.data;
  const lines = text.split("\n");
  if (lines.length && lines[lines.length - 1] === "") lines.pop();
  const flagged = new Map();
  for (const f of findings) if (f.line) flagged.set(f.line, f.kind);
  const jump = (n) => {
    setPicked(n);
    const el = document.getElementById(`L${n || 1}`);
    if (el) el.scrollIntoView({ block: "center" });
  };
  return (
    <>
      <Crumbs repo={repo} gitRef={gitRef} path={path} isFile />
      {checked && (findings.length > 0
        ? (
          <section className="box box-warn" aria-label="Code checks">
            <div className="box-head">Code checks found {plural(findings.length, "thing")} in this file</div>
            <FindingList findings={findings} onLine={jump} />
          </section>
        )
        : <p className="clean">Code checks found nothing in this file.</p>)}
      <div className="box">
        <div className="box-head box-head-split">
          <span>{binary ? "Binary file" : plural(lines.length, "line")}, {size < 1024 ? `${size} bytes` : `${(size / 1024).toFixed(1)} KB`}</span>
          {!binary && <CopyButton text={text} label="Copy file" />}
        </div>
        {binary
          ? <p className="box-body why">This file is not text, so it is not shown.</p>
          : (
            <pre className="code code-full" tabIndex={0} aria-label={path}>
              {lines.map((line, i) => {
                const n = i + 1;
                const kind = flagged.get(n);
                return (
                  <span key={n} id={`L${n}`} className={`row${kind ? ` on on-${kind}` : ""}${picked === n ? " picked" : ""}`}>
                    <span className="no">{n}</span>
                    <span className="tx">{line ? <Colored text={line} lang={lang} /> : " "}</span>
                  </span>
                );
              })}
            </pre>
          )}
        {truncated && <p className="box-body why">This file is big. Only the first part is shown.</p>}
      </div>
    </>
  );
}

const day = (seconds) => new Date(seconds * 1000).toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" });

export function HistoryView({ repo, gitRef, stamp }) {
  const [skip, setSkip] = useState(0);
  useEffect(() => { setSkip(0); }, [gitRef]);
  const state = useApi(api(repo, "commits", { ref: gitRef, skip }), stamp);
  if (!state.data) return <Waiting state={state} />;
  const groups = [];
  for (const c of state.data.commits) {
    const when = day(c.time);
    if (!groups.length || groups[groups.length - 1].when !== when) groups.push({ when, commits: [] });
    groups[groups.length - 1].commits.push(c);
  }
  return (
    <>
      {groups.map((g) => (
        <section key={`${g.when}-${g.commits[0].sha}`} className="box">
          <div className="box-head">{g.when}</div>
          <ul>
            {g.commits.map((c) => (
              <li key={c.sha} className="history-row">
                <a className="history-subject" href={hrefFor(repo, "commit", c.sha)}>{c.subject || "(no message)"}</a>
                <span className="plot-who">{c.author || "unknown"}{c.parents.length > 1 ? ", merge" : ""}, {ago(c.time)}</span>
                <a className="plot-sha history-sha" href={hrefFor(repo, "commit", c.sha)}>{c.sha.slice(0, 7)}</a>
              </li>
            ))}
          </ul>
        </section>
      ))}
      <div className="pager">
        {skip > 0 && <button type="button" className="btn" onClick={() => setSkip(0)}>Newest</button>}
        {state.data.next !== null && <button type="button" className="btn" onClick={() => setSkip(state.data.next)}>Older commits</button>}
      </div>
    </>
  );
}

function FileDiff({ repo, sha, file }) {
  const lang = useMemo(() => languageOf(file.path), [file.path]);
  return (
    <section className="box">
      <div className="box-head box-head-split">
        {file.status === "deleted"
          ? <span className="diff-path">{file.path}</span>
          : <a className="diff-path" href={hrefFor(repo, "blob", sha, file.path)}>{file.path}</a>}
        <span className="diff-counts">
          {file.status !== "changed" && <span className="plot-who">{file.status === "added" ? "new file" : "deleted"}</span>}
          <span className="plus">+{file.added}</span><span className="minus">-{file.removed}</span>
        </span>
      </div>
      {file.binary && <p className="box-body why">Not a text file.</p>}
      {file.too_big && !file.binary && <p className="box-body why">This file is too big to show its changes here.</p>}
      {file.hunks.length > 0 && (
        <div className="diff" tabIndex={0} aria-label={`changes in ${file.path}`}>
          {file.hunks.map((h) => (
            <div key={h.header}>
              <div className="diff-hunk">{h.header}</div>
              {h.lines.map((l, i) => (
                <div key={i} className={`diff-row${l.t === "+" ? " diff-add" : l.t === "-" ? " diff-del" : ""}`}>
                  <span className="no">{l.old || ""}</span>
                  <span className="no">{l.new || ""}</span>
                  <span className="sign">{l.t}</span>
                  <span className="tx">{l.text ? <Colored text={l.text} lang={lang} /> : " "}</span>
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export function CommitView({ repo, sha }) {
  const state = useApi(api(repo, "commit", { sha }), "");
  if (!state.data) return <Waiting state={state} />;
  const c = state.data;
  const added = c.files.reduce((n, f) => n + f.added, 0);
  const removed = c.files.reduce((n, f) => n + f.removed, 0);
  const body = c.message.split("\n").slice(1).join("\n").trim();
  const link = (f) => hrefFor(repo, "blob", c.sha, f.path);
  return (
    <>
      <div className="commit-head">
        <h2 className="commit-title">{c.subject || "(no message)"}</h2>
        {body && <pre className="commit-body">{body}</pre>}
        <p className="plot-who">
          {c.author || "unknown"} committed {ago(c.time)}. <span className="plot-sha">{c.sha.slice(0, 7)}</span>
          {c.parents.length > 0 && <> Before it: {c.parents.map((p) => <a key={p} className="plot-sha commit-parent" href={hrefFor(repo, "commit", p)}>{p.slice(0, 7)}</a>)}</>}
        </p>
        <p><a className="btn btn-link" href={hrefFor(repo, "tree", c.sha)}>Browse the files at this commit</a></p>
      </div>

      {!c.checked && <p className="why">This project is too big for the code checks on this page. Run <code>hunt scan</code> in the project folder.</p>}
      {c.checked && c.introduced.length > 0 && (
        <section className="box box-warn" aria-label="Problems this commit added">
          <div className="box-head">This commit added {plural(c.introduced.length, "problem")}</div>
          <FindingList findings={c.introduced} linkFor={link} />
        </section>
      )}
      {c.checked && c.fixed.length > 0 && (
        <section className="box box-good" aria-label="Problems this commit fixed">
          <div className="box-head">This commit fixed {plural(c.fixed.length, "problem")}</div>
          <FindingList findings={c.fixed} linkFor={(f) => (c.parents[0] ? hrefFor(repo, "blob", c.parents[0], f.path) : link(f))} />
        </section>
      )}
      {c.checked && c.introduced.length === 0 && c.fixed.length === 0 && <p className="clean">Code checks: this commit added no new problems.</p>}

      <p className="why">
        {plural(c.files_changed, "file")} changed, <span className="plus">{plural(added, "line")} added</span>, <span className="minus">{plural(removed, "line")} removed</span>.
        {c.files_changed > c.files.length && ` Only the first ${c.files.length} files are shown.`}
      </p>
      {c.files.map((f) => <FileDiff key={f.path} repo={repo} sha={c.sha} file={f} />)}
    </>
  );
}
