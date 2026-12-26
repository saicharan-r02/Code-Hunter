import { useCallback, useEffect, useState } from "react";
import { flushSync } from "react-dom";
import { ApiError, get, getToken, post, setToken } from "./api.js";
import { prefersReducedMotion } from "./hooks.js";
import { applyTheme, getTheme } from "./theme.js";
import Home from "./Home.jsx";
import Reviews from "./Reviews.jsx";
import ServerView from "./ServerView.jsx";
import { AccountMenu, Settings, SignIn, SignUp } from "./Account.jsx";

const PAGES = ["server", "reviews", "settings", "login", "signup"];
const pageOf = () => PAGES.find((p) => window.location.hash.startsWith(`#${p}`)) || "home";

function Logo({ size = 30 }) {
  return (
    <svg viewBox="0 0 32 32" width={size} height={size} aria-hidden="true" className="logo">
      <circle className="logo-ring" cx="16" cy="16" r="12.5" />
      <circle className="logo-find" cx="20.5" cy="12.5" r="4" />
    </svg>
  );
}

function ThemeButton({ theme, onChange }) {
  const next = { auto: "light", light: "dark", dark: "auto" }[theme];
  const words = { auto: "Theme follows your computer", light: "Light theme", dark: "Dark theme" };
  return (
    <button type="button" className="btn btn-icon" onClick={() => onChange(next)} title={`${words[theme]}. Click to change.`} aria-label={`${words[theme]}. Change theme.`}>
      <svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
        {theme === "light" && <><circle cx="10" cy="10" r="3.4" /><path d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M4.7 15.3l1.4-1.4M13.9 6.1l1.4-1.4" /></>}
        {theme === "dark" && <path d="M16.2 11.6A6.6 6.6 0 0 1 8.4 3.8a6.6 6.6 0 1 0 7.8 7.8Z" />}
        {theme === "auto" && <><circle cx="10" cy="10" r="6.6" /><path d="M10 3.4v13.2" /><path d="M10 3.4a6.6 6.6 0 0 1 0 13.2Z" fill="currentColor" stroke="none" /></>}
      </svg>
    </button>
  );
}

function TokenPrompt({ onDone }) {
  const [value, setValue] = useState("");
  return (
    <form className="gate" onSubmit={(e) => { e.preventDefault(); setToken(value.trim()); onDone(); }}>
      <Logo size={40} />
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
  const [view, setView] = useState(pageOf);
  const [config, setConfig] = useState(null);
  const [error, setError] = useState("");
  const [needToken, setNeedToken] = useState(false);
  const [round, setRound] = useState(0);
  const [theme, setThemeState] = useState(getTheme);
  const setTheme = (t) => { applyTheme(t); setThemeState(t); };

  useEffect(() => {
    let current = pageOf();
    const on = () => {
      const next = pageOf();
      if (next === current) return;
      current = next;
      const swap = () => { setView(next); window.scrollTo(0, 0); };
      if (document.startViewTransition && !prefersReducedMotion()) document.startViewTransition(() => flushSync(swap));
      else swap();
    };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);

  const fail = useCallback((e) => {
    if (!(e instanceof ApiError && e.status === 401)) setError(e.message);
    else if (getToken()) { setToken(""); setRound((r) => r + 1); }     // a token from before: try without it
    else setNeedToken(true);
  }, []);

  useEffect(() => { get("/api/config").then((c) => { setConfig(c); setError(""); }).catch(fail); }, [fail, round]);

  if (needToken) return <TokenPrompt onDone={() => { setNeedToken(false); setRound((r) => r + 1); }} />;

  const accounts = Boolean(config && config.accounts);
  const user = accounts ? config.user : null;
  const reload = async (page) => {
    try { setConfig(await get("/api/config")); setError(""); } catch (e) { fail(e); }
    window.location.hash = `#${page}`;
    setRound((r) => r + 1);
  };
  const signOut = async () => { try { await post("/api/logout", {}); } catch (e) { fail(e); } await reload("home"); };
  const wantsUser = view === "settings" && accounts && !user;
  const shown = wantsUser ? "login" : view;

  return (
    <div className="app">
      <header className="top">
        <a className="brand" href="#home"><Logo /><span className="brand-name">CodeHunter</span></a>
        <nav className="views" aria-label="Pages">
          {[["home", "Home"], ["server", accounts ? "Repositories" : "Your server"], ["reviews", "Reviews"]].map(([id, label]) => (
            <a key={id} className="view" href={`#${id}`} aria-current={shown === id ? "page" : undefined}>{label}</a>
          ))}
        </nav>
        {accounts && !user && (
          <div className="sign">
            <a className="btn btn-quiet" href="#login">Sign in</a>
            <a className="btn btn-primary" href="#signup">Sign up</a>
          </div>
        )}
        {user && <AccountMenu user={user} onSignOut={signOut} />}
        <ThemeButton theme={theme} onChange={setTheme} />
      </header>
      {error && <div className="banner" role="alert">{error}<button type="button" className="btn btn-quiet" onClick={() => { setError(""); setRound((r) => r + 1); }}>Try again</button></div>}
      {shown === "home" && config && <Home key={round} config={config} onError={fail} />}
      {shown === "server" && config && <ServerView key={round} config={config} onError={fail} />}
      {shown === "reviews" && config && <Reviews key={round} config={config} onError={fail} />}
      {shown === "settings" && user && <Settings key={round} user={user} onError={fail} />}
      {shown === "login" && config && <SignIn key={round} onSignedIn={() => reload(view === "settings" ? "settings" : "server")} />}
      {shown === "signup" && config && <SignUp key={round} inviteNeeded={config.invite_needed} onSignedIn={() => reload("server")} />}
    </div>
  );
}
