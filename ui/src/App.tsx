import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Telemetry } from "./components/Telemetry";
import { TopBar } from "./components/TopBar";
import { SuspendedNotice } from "./components/SuspendedNotice";
import { Notebook } from "./pages/Notebook";
import { SourcesPage } from "./pages/SourcesPage";
import { ActivityPage } from "./pages/ActivityPage";
import { ExtensionsProvider, bundledUiExtensions, useUiExtensions } from "./extensions";
import { SessionProvider } from "./state/session";
import { PermissionProvider, PermissionPage } from "./state/permissions";
import { ActivityProvider } from "./activity/ActivityProvider";
import { AppNav } from "./shell/AppNav";
import { CommandBar } from "./shell/CommandBar";
import { RegionNotice } from "./shell/RegionNotice";
import { WriteReceipts } from "./components/WriteReceipts";
import "./shell/shell.css";

// Ask, Sources and Activity are where a session starts and what it comes back
// to, so they are in the first download. Every other page loads the first
// time it is opened: the graph canvas alone is most of what used to be one
// 1.4 MB script.
const GraphPage = lazy(() => import("./pages/GraphPage").then((m) => ({ default: m.GraphPage })));
const BoardsRoute = lazy(() => import("./shell/BoardsRoute").then((m) => ({ default: m.BoardsRoute })));
const KnowledgeBuilder = lazy(() => import("./pages/KnowledgeBuilder").then((m) => ({ default: m.KnowledgeBuilder })));
const WatchesPage = lazy(() => import("./pages/WatchesPage").then((m) => ({ default: m.WatchesPage })));
const ArtifactsPage = lazy(() => import("./pages/ArtifactsPage").then((m) => ({ default: m.ArtifactsPage })));
const EvaluationPage = lazy(() => import("./pages/EvaluationPage").then((m) => ({ default: m.EvaluationPage })));
const GapsPage = lazy(() => import("./pages/GapsPage").then((m) => ({ default: m.GapsPage })));
const TuningPage = lazy(() => import("./pages/TuningPage").then((m) => ({ default: m.TuningPage })));
const WorkspacePage = lazy(() => import("./pages/WorkspacePage").then((m) => ({ default: m.WorkspacePage })));
const AdminPage = lazy(() => import("./pages/AdminPage").then((m) => ({ default: m.AdminPage })));

/**
 * The session store sits ABOVE the router on purpose: routes unmount as you
 * navigate, so any workspace state held inside a page would be destroyed by
 * the act of visiting Sources or Settings. Up here, only an action changes it.
 *
 * Activity is up here for the same reason: background work outlives the page
 * you started it from. One stream serves the navigation's badge, the Activity
 * page, each Sources row and the command bar.
 *
 * The shell is one grid (`shell/shell.css`): the navigation is a bottom bar
 * on a phone, a rail on a tablet and a rail with labels on a desktop, the
 * same element and the same places in the same order at every width.
 */
/** The route outlet's boundary: a page that throws shows its error, and moving to another route resets it. */
function RouteBoundary({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  return (
    <ErrorBoundary key={pathname} label="this page">
      {children}
    </ErrorBoundary>
  );
}

export function App() {
  return (
    <SessionProvider>
      <PermissionProvider>
        <ExtensionsProvider>
          <ActivityProvider>
            <Telemetry />
            <div className="app shell">
              <TopBar />
              <AppNav />
              <div className="shell__content">
                <RegionNotice />
                <WriteReceipts />
                <main className="app__main" id="main">
                  <RouteBoundary>
                  <Suspense fallback={<PageLoading />}>
                    <Routes>
                      <Route path="/" element={<Notebook />} />
                      <Route path="/graph" element={<GraphPage />} />
                      <Route path="/boards" element={<BoardsRoute />} />
                      <Route path="/builder" element={<KnowledgeBuilder />} />
                      {bundledUiExtensions.flatMap((extension) =>
                        extension.routes.map(({ path, Page }) => (
                          <Route
                            key={path}
                            path={path}
                            element={
                              <ExtensionPage id={extension.id}>
                                <Page />
                              </ExtensionPage>
                            }
                          />
                        )),
                      )}
                      <Route path="/artifacts" element={<ArtifactsPage />} />
                      <Route path="/watches" element={<WatchesPage />} />
                      <Route path="/evaluation" element={<EvaluationPage />} />
                      <Route path="/gaps" element={<GapsPage />} />
                      <Route
                        path="/tuning"
                        element={
                          <PermissionPage permission="tuning.manage">
                            <TuningPage />
                          </PermissionPage>
                        }
                      />
                      <Route path="/sources" element={<SourcesPage />} />
                      <Route path="/activity" element={<ActivityPage />} />
                      {/* Syncs is Activity's history view now; old links still land. */}
                      <Route path="/syncs" element={<Navigate to="/activity?view=history" replace />} />
                      {/* Settings moved into Admin, beside the rest of what an Admin changes. */}
                      <Route path="/config" element={<Navigate to="/admin?tab=config" replace />} />
                      <Route path="/workspace" element={<WorkspacePage />} />
                      <Route path="/admin" element={<AdminPage />} />
                    </Routes>
                  </Suspense>
                  </RouteBoundary>
                </main>
              </div>
              <CommandBar />
              <SuspendedNotice />
            </div>
          </ActivityProvider>
        </ExtensionsProvider>
      </PermissionProvider>
    </SessionProvider>
  );
}

function PageLoading() {
  return (
    <div className="page page--loading" role="status" aria-live="polite">
      <span className="spinner" /> <span className="muted">Loading…</span>
    </div>
  );
}

function ExtensionPage({ id, children }: { id: string; children: ReactNode }) {
  return useUiExtensions().some((extension) => extension.id === id) ? <>{children}</> : null;
}
