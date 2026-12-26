import { useEffect, useState } from "react";
import { get } from "./api.js";
import Lens from "./Lens.jsx";
import Story from "./Story.jsx";
import { ago, plural } from "./format.js";

export default function Home({ config, onError }) {
  const signedOut = config.accounts && !config.user;
  const [repos, setRepos] = useState(null);
  useEffect(() => {
    let live = true;
    get("/api/hosted").then((d) => { if (live) setRepos(d.repos); }).catch(onError);
    return () => { live = false; };
  }, [onError]);
  const recent = [...(repos || [])].filter((r) => !config.accounts || r.mine).sort((a, b) => timeOf(b) - timeOf(a)).slice(0, 4);

  return (
    <main className="home">
      <section className="intro">
        <div className="intro-words">
          <h1 className="display intro-title"><span>Your code looks fine.</span> <span className="intro-turn">Look closer.</span></h1>
          <p>CodeHunter is version control written from scratch, with a reviewer built in. Keep your repositories on your own server and see what hides in every commit.</p>
          <div className="intro-go">
            {signedOut ? (
              <>
                <a className="btn btn-primary btn-big" href="#signup">Create your account</a>
                <a className="btn btn-big" href="#login">Sign in</a>
              </>
            ) : (
              <>
                <a className="btn btn-primary btn-big" href="#server">Open your repositories</a>
                <a className="btn btn-big" href="#reviews">Read the reviews</a>
              </>
            )}
          </div>
        </div>
        <Lens />
      </section>

      <Story />

      <section className="yours" aria-labelledby="yours-h">
        <h2 id="yours-h" className="display">{recent.length ? "Where you left off" : "Your first repository"}</h2>
        {recent.length > 0 ? (
          <ul className="yours-list">
            {recent.map((r) => {
              const top = r.branches.find((b) => b.name === r.default_branch) || r.branches[0];
              return (
                <li key={r.full_name}>
                  <a href={`#server/${encodeURIComponent(r.owner)}/${encodeURIComponent(r.name)}`}>
                    <span className="yours-name">{r.name}</span>
                    <span className="yours-last">{top && top.subject ? top.subject : "Empty: open it to see the setup steps"}</span>
                    <span className="yours-when">{top && top.time ? ago(top.time) : plural(r.branches.length, "branch")}</span>
                  </a>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="why">
            {signedOut ? <><a href="#signup">Create an account</a>, make a repository, then push a project to it.</>
              : repos ? <>You have none yet. <a href="#server">Create one</a>, then push a project to it.</> : "Loading..."}
          </p>
        )}
      </section>

    </main>
  );
}

const timeOf = (repo) => Math.max(0, ...repo.branches.map((b) => b.time || 0));
