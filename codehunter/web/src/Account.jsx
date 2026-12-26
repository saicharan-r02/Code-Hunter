import { useEffect, useState } from "react";
import { get, post } from "./api.js";
import { ago } from "./format.js";
import { CopyButton } from "./views.jsx";

export function Monogram({ name, size = 28 }) {
  return (
    <svg viewBox="0 0 32 32" width={size} height={size} aria-hidden="true" className="mono-mark">
      <circle className="logo-ring" cx="16" cy="16" r="13.5" />
      <circle className="logo-find" cx="25.5" cy="7" r="4" />
      <text x="16" y="21.5" textAnchor="middle">{(name || "?").slice(0, 1).toUpperCase()}</text>
    </svg>
  );
}

export function AccountMenu({ user, onSignOut }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return undefined;
    const close = (e) => { if (e.type === "keydown" ? e.key === "Escape" : !e.target.closest(".who")) setOpen(false); };
    const away = () => setOpen(false);
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", close);
    window.addEventListener("hashchange", away);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", close);
      window.removeEventListener("hashchange", away);
    };
  }, [open]);
  return (
    <div className="who">
      <button type="button" className="who-button" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Monogram name={user.name} />
        <span className="who-name">{user.name}</span>
      </button>
      {open && (
        <ul className="who-menu">
          <li><a href="#server">Your repositories</a></li>
          <li><a href="#settings">Settings</a></li>
          <li><button type="button" onClick={onSignOut}>Sign out</button></li>
        </ul>
      )}
    </div>
  );
}

function useForm(send) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setProblem("");
    try { await send(); }
    catch (err) { setProblem(err.message.charAt(0).toUpperCase() + err.message.slice(1) + "."); }
    finally { setBusy(false); }
  };
  return { busy, problem, submit };
}

const Field = ({ label, hint, ...input }) => (
  <label className="field">{label}
    <input autoComplete="off" spellCheck="false" autoCapitalize="none" required {...input} />
    {hint && <span className="field-hint">{hint}</span>}
  </label>
);

export function SignUp({ inviteNeeded, onSignedIn }) {
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const form = useForm(async () => {
    await post("/api/signup", { username: name.trim(), password, code });
    await onSignedIn();
  });
  return (
    <main className="door">
      <section className="door-words">
        <h1 className="display door-title">Pick a name. It becomes your address.</h1>
        <p className="why">Every repository you make lives under it, like this:</p>
        <p className="door-address" aria-live="polite">
          {window.location.host}/<b>{name.trim() || "your-name"}</b>/<span>project</span>
        </p>
        <p className="why">Your repositories start out private. Only you can see them until you make one public.</p>
      </section>
      <form className="door-form" onSubmit={form.submit}>
        <h2>Create your account</h2>
        <Field label="User name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="username" autoFocus maxLength={39}
          pattern="[A-Za-z0-9][A-Za-z0-9._\-]*" title="Letters, digits, dot, underscore and hyphen; start with a letter or digit" />
        <Field label="Password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" minLength={8} hint="At least 8 characters" />
        {inviteNeeded && <Field label="Invite code" value={code} onChange={(e) => setCode(e.target.value)} hint="Ask the person who runs this server" />}
        {form.problem && <p className="host-problem" role="alert">{form.problem}</p>}
        <button type="submit" className="btn btn-primary btn-big" disabled={form.busy}>{form.busy ? "Creating..." : "Create account"}</button>
        <p className="why">Already have one? <a href="#login">Sign in</a></p>
      </form>
    </main>
  );
}

export function SignIn({ onSignedIn }) {
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const form = useForm(async () => {
    await post("/api/login", { username: name.trim(), password });
    await onSignedIn();
  });
  return (
    <main className="door door-small">
      <form className="door-form" onSubmit={form.submit}>
        <h1 className="display door-title">Sign in</h1>
        <Field label="User name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="username" autoFocus />
        <Field label="Password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
        {form.problem && <p className="host-problem" role="alert">{form.problem}</p>}
        <button type="submit" className="btn btn-primary btn-big" disabled={form.busy}>{form.busy ? "Signing in..." : "Sign in"}</button>
        <p className="why">New here? <a href="#signup">Create an account</a></p>
      </form>
    </main>
  );
}

export function Profile({ user, repos }) {
  const open = repos.filter((r) => r.visibility === "public").length;
  return (
    <header className="profile">
      <Monogram name={user.name} size={76} />
      <div>
        <h1 className="profile-name">{user.name}</h1>
        <p className="why">{repos.length === 1 ? "1 repository" : `${repos.length} repositories`}{repos.length > 0 && `, ${open} public`}</p>
      </div>
    </header>
  );
}

export function Settings({ user, onError }) {
  const [tokens, setTokens] = useState(null);
  const [old, setOld] = useState("");
  const [next, setNext] = useState("");
  const [changed, setChanged] = useState(false);
  const load = () => get("/api/tokens").then(setTokens).catch(onError);
  useEffect(() => { load(); }, []);                                    // eslint-disable-line react-hooks/exhaustive-deps

  const change = useForm(async () => {
    await post("/api/password", { old, new: next });
    setOld(""); setNext(""); setChanged(true);
  });
  const drop = async (id) => {
    try { await post(`/api/tokens/${id}/delete`, {}); await load(); } catch (e) { onError(e); }
  };

  return (
    <main className="host">
      <header className="profile">
        <Monogram name={user.name} size={60} />
        <div>
          <h1 className="profile-name">{user.name}</h1>
          <p className="why">Settings</p>
        </div>
      </header>

      <section className="host-section" aria-labelledby="tok-h">
        <h2 id="tok-h" className="host-h">Computers signed in with hunt</h2>
        <p className="why">These can push and pull as you without your password. If you lose one, or do not know it, sign it out here.</p>
        {tokens && tokens.length === 0 && <p className="why">None yet. <code>hunt login</code> adds a computer.</p>}
        {tokens && tokens.length > 0 && (
          <ul className="tokens">
            {tokens.map((t) => (
              <li key={t.id}>
                <span className="token-label">{t.label}</span>
                <span className="token-when">signed in {ago(t.created)}, {t.used ? `last used ${ago(t.used)}` : "never used"}</span>
                <button type="button" className="btn btn-quiet btn-danger-quiet" onClick={() => drop(t.id)}>Sign out</button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="host-section" aria-labelledby="pass-h">
        <h2 id="pass-h" className="host-h">Change password</h2>
        <form className="host-new" onSubmit={change.submit}>
          <Field label="Current password" type="password" value={old} onChange={(e) => { setOld(e.target.value); setChanged(false); }} autoComplete="current-password" />
          <Field label="New password" type="password" value={next} onChange={(e) => { setNext(e.target.value); setChanged(false); }} autoComplete="new-password" minLength={8} />
          <button type="submit" className="btn" disabled={change.busy}>Change password</button>
          {change.problem && <p className="host-problem" role="alert">{change.problem}</p>}
          {changed && <p className="token-new" role="status">Password changed. Other browsers were signed out.</p>}
        </form>
      </section>
    </main>
  );
}
