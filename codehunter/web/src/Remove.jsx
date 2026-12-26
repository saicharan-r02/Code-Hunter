// Confirm before deleting; neither action can be undone.
import { useState } from "react";
import { ApiError, post } from "./api.js";

function useAction(run, onError) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const go = async () => {
    setBusy(true); setProblem("");
    try { await run(); }
    catch (err) { if (err instanceof ApiError && err.status === 401) onError(err); else setProblem(err.message); setBusy(false); }
  };
  return { busy, problem, go, clear: () => setProblem("") };
}

export function DeleteRepo({ repo, onDeleted, onError }) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const action = useAction(async () => {
    await post(`/api/hosted/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.name)}/delete`, { confirm: typed.trim() });
    await onDeleted();
  }, onError);
  if (!open) return <button type="button" className="btn btn-quiet btn-danger-quiet" onClick={() => setOpen(true)}>Delete repository</button>;
  return (
    <form className="remove" onSubmit={(e) => { e.preventDefault(); action.go(); }}>
      <p>This deletes <strong>{repo.full_name}</strong> and its whole history from this server. The project folder on your computer stays as it is.</p>
      <label className="field">Type {repo.full_name} to delete it
        <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck="false" autoFocus />
      </label>
      <div className="remove-go">
        <button type="submit" className="btn btn-danger" disabled={action.busy || typed.trim() !== repo.full_name}>{action.busy ? "Deleting..." : "Delete for good"}</button>
        <button type="button" className="btn" onClick={() => { setOpen(false); setTyped(""); action.clear(); }}>Keep it</button>
      </div>
      {action.problem && <p className="host-problem" role="alert">{action.problem}</p>}
    </form>
  );
}

// This removes saved reviews, not project files.
export function ForgetProject({ project, onDone, onError }) {
  const [open, setOpen] = useState(false);
  const action = useAction(async () => {
    await post(`/api/repos/${encodeURIComponent(project.id)}/forget`, {});
    await onDone();
  }, onError);
  if (!open) return <button type="button" className="btn btn-quiet btn-danger-quiet" onClick={() => setOpen(true)}>Remove from this list</button>;
  return (
    <div className="remove">
      <p>This removes <strong>{project.name}</strong> and its saved reviews from CodeHunter. Its files are not touched.</p>
      <div className="remove-go">
        <button type="button" className="btn btn-danger" disabled={action.busy} onClick={action.go}>{action.busy ? "Removing..." : "Remove it"}</button>
        <button type="button" className="btn" onClick={() => { setOpen(false); action.clear(); }}>Keep it</button>
      </div>
      {action.problem && <p className="host-problem" role="alert">{action.problem}</p>}
    </div>
  );
}
