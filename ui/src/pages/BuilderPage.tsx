import { lazy, Suspense } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { Button } from "../components/form";
import { SHELL_EVENTS, askShell } from "../shell/events";
import { PageSkeleton } from "../components/Skeleton";
import { useBuilderAvailable } from "../extensions";
import { BoardsRoute } from "../shell/BoardsRoute";
import "./builderPage.css";

const KnowledgeBuilder = lazy(() => import("./KnowledgeBuilder").then((m) => ({ default: m.KnowledgeBuilder })));

export function BuilderPage() {
  const boards = useLocation().pathname.replace(/\/+$/, "") === "/boards";
  const available = useBuilderAvailable();
  const me = useQuery({ queryKey: ["capabilities"], queryFn: api.me, retry: false, staleTime: 10_000 });
  if (available === false) {
    return (
      <div className="page">
        <h1>Knowledge Builder</h1>
        <div className="empty-state">
          <h2>Knowledge Builder is turned off</h2>
          <p>
            This region runs with PHEASANT_FLUID_PILOT=0. An operator turns it back on by removing that setting and
            restarting the API. Saved compositions and boards are kept and return with it.
          </p>
        </div>
      </div>
    );
  }
  if (me.data && !me.data.principal) {
    return (
      <div className="page">
        <h1>Knowledge Builder</h1>
        <div className="empty-state">
          <h2>Sign in to use Knowledge Builder</h2>
          <p>Compositions and boards are saved to the person who makes them, so this region needs to know who you are.</p>
          <Button variant="primary" onClick={() => askShell(SHELL_EVENTS.openApiAuth)}>Sign in</Button>
        </div>
      </div>
    );
  }
  return (
    <div className="builder-page">
      <nav className="builder-page__tabs" aria-label="Knowledge Builder">
        <NavLink to="/builder" className="builder-page__tab">Compose</NavLink>
        <NavLink to="/boards" className="builder-page__tab">Boards</NavLink>
      </nav>
      <div className={`builder-page__body${boards ? " builder-page__body--boards" : ""}`}>
        <Suspense fallback={<PageSkeleton />}>{boards ? <BoardsRoute /> : <KnowledgeBuilder />}</Suspense>
      </div>
    </div>
  );
}
