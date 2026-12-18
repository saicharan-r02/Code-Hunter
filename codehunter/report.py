"""Turning stored reviews into something to read: the same structure feeds the command line and the web dashboard."""

from __future__ import annotations

from .agent import summarize


def run_report(store, run_id: str, include_dismissed: bool = False) -> dict | None:
    row = store.get_run(run_id)
    if row is None:
        return None
    reviews = store.reviews(run_id)
    shown = ("confirmed", "unverified") + (("dismissed",) if include_dismissed else ())
    files, duplicates, similar = [], {}, {}
    for r in reviews:
        data = r["data"]
        findings = [f for f in data.get("findings", []) if f["verdict"] in shown]
        for d in data.get("duplicates", []):
            if d["verdict"] in shown:
                duplicates.setdefault(d["id"], d)
        for s in data.get("similar", []):
            if s["verdict"] in shown:
                key = tuple(sorted([(r["path"], s["chunk"]["start"]), (s["other"]["path"], s["other"]["start"])]))
                similar.setdefault(key, {**s, "path": r["path"]})
        files.append({"path": r["path"], "status": r["status"], "mode": data.get("mode", ""), "seconds": round(r["seconds"], 2),
                      "reused": bool(data.get("reused")), "error": data.get("error", ""), "notes": data.get("notes", []),
                      "findings": findings, "counts": data.get("counts", {})})
    ok = [r["data"] for r in reviews if r["status"] == "ok"]
    return {"run": row, "files": files, "duplicates": sorted(duplicates.values(), key=lambda d: (-d["lines"], d["id"])),
            "similar": sorted(similar.values(), key=lambda s: -s["similarity"]), "totals": summarize(ok)}


def render_text(report: dict, show_code: bool = False, saved: bool = False) -> str:
    """Plain ASCII, so it reads the same in PowerShell, cmd and a terminal.

    ``saved`` is a review that was made earlier and is only shown again: its old "3 reviewed, 0 reused" counts would
    contradict "0 of 3 files need a review" printed just above it, so they are left out."""
    run, out = report["run"], []
    summary = run["summary"]
    reviewed = summary.get("queued", run["total"])
    if saved:
        out.append(f"Saved review {run['id']}  commit {run['commit_sha'][:7]}  {run['total']} files  status: {run['status']}")
    else:
        out.append(f"Run {run['id']}  commit {run['commit_sha'][:7]}  {run['total']} files "
                   f"({reviewed} reviewed, {summary.get('reused', 0)} reused)  status: {run['status']}")
    modes = sorted({f["mode"] for f in report["files"] if f["mode"] and not f["reused"]})
    if modes:
        out.append(f"reviewer: {', '.join(modes)}   executor: {summary.get('executor', '?')}")
    shown = False
    for f in report["files"]:
        if f["error"]:
            out.append(f"\n{f['path']}\n  ERROR  {f['error']}")
            shown = True
        if not f["findings"]:
            continue
        shown = True
        out.append(f"\n{f['path']}")
        for x in f["findings"]:
            out.append(f"  {x['line']:>5}  {x['kind']:<16} {x['message']}  [{x['verdict']}]" + (f"  ({x['reason']})" if x.get("reason") and x["verdict"] == "dismissed" else ""))
    if report["duplicates"]:
        shown = True
        out.append("\nDuplicated code")
        for d in report["duplicates"]:
            places = ", ".join(f"{o['path']}:{o['start']}-{o['end']}" for o in d["occurrences"])
            out.append(f"  {d['lines']} lines x{len(d['occurrences'])}  {places}  [{d['verdict']}]")
            s = d.get("suggestion")
            if s:
                out.append(f"      suggested helper: {s['signature']}   ({s['source']}{', verified to compile' if s.get('verified') else ', not verified'})")
                if show_code:
                    out.extend("        " + line for line in s["code"].rstrip().split("\n"))
                    for c in s["calls"]:
                        out.append(f"      replace {c['path']}:{c['start']}-{c['end']} with:")
                        out.extend("        " + line for line in c["replacement"].split("\n"))
    if report["similar"]:
        shown = True
        out.append("\nSimilar code (found by embedding similarity)")
        for s in report["similar"][:20]:
            out.append(f"  {s['path']}:{s['chunk']['start']}-{s['chunk']['end']}  ~  {s['other']['path']}:{s['other']['start']}-{s['other']['end']}"
                       f"  {s['similarity']:.0%}  [{s['verdict']}]")
    if not shown:
        out.append("\nNothing to report.")
    t = report["totals"]
    kinds = ", ".join(f"{n} {k}" for k, n in sorted(t["by_kind"].items())) or "none"
    out.append(f"\nTotals: {kinds}.  confirmed {t['confirmed']}, unverified {t['unverified']}, dismissed {t['dismissed']}"
               + (f", errors {summary['errors']}" if summary.get("errors") else ""))
    return "\n".join(out)
