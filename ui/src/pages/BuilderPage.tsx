import { lazy, Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { Button } from "../components/form";
import { SHELL_EVENTS, askShell } from "../shell/events";
import { PageSkeleton } from "../components/Skeleton";
import { useBuilderAvailable } from "../extensions";
import { BUILD, usePermissions } from "../state/permissions";

const Builder = lazy(() => import("../builder/Builder").then((m) => ({ default: m.Builder })));

export function BuilderPage() {
  const available = useBuilderAvailable();
  const { can, ready } = usePermissions();
  const me = useQuery({ queryKey: ["capabilities"], queryFn: api.me, retry: false, staleTime: 10_000 });
  if (available === false) {
    return (
      <div className="page">
        <h1>Knowledge Builder</h1>
        <div className="empty-state">
          <h2>Knowledge Builder is turned off</h2>
          <p>
            This region runs with PHEASANT_FLUID_PILOT=0. An operator turns it back on by removing that setting and
            restarting the API. What people built is kept and returns with it.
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
          <p>What you build is saved to you, so this region needs to know who you are.</p>
          <Button variant="primary" onClick={() => askShell(SHELL_EVENTS.openApiAuth)}>Sign in</Button>
        </div>
      </div>
    );
  }
  if (!ready) return <PageSkeleton />;
  if (!can(BUILD)) {
    return (
      <div className="page">
        <h1>Knowledge Builder</h1>
        <div className="empty-state">
          <h2>Building needs the Contributor role</h2>
          <p>An Admin can give it to you. You can still open, search and ask the knowledge bases you have.</p>
        </div>
      </div>
    );
  }
  return (
    <Suspense fallback={<PageSkeleton />}>
      <Builder />
    </Suspense>
  );
}
