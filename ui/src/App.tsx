import { Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation, useSearchParams } from "react-router-dom";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Telemetry } from "./components/Telemetry";
import { TopBar } from "./components/TopBar";
import { SuspendedNotice } from "./components/SuspendedNotice";
import { Notebook } from "./pages/Notebook";
import { SourcesPage } from "./pages/SourcesPage";
import { ActivityPage } from "./pages/ActivityPage";
import { ExtensionsProvider, bundledUiExtensions, useExtensionsSettled, useUiExtensions } from "./extensions";
import { SessionProvider } from "./state/session";
import { PermissionProvider, PermissionPage } from "./state/permissions";
import { ActivityProvider } from "./activity/ActivityProvider";
import { AppNav } from "./shell/AppNav";
import { CommandBar } from "./shell/CommandBar";
import { RegionNotice } from "./shell/RegionNotice";
import { WriteReceipts } from "./components/WriteReceipts";
import { ToastHost } from "./components/Toast";
import { PageSkeleton } from "./components/Skeleton";
import {
  AdminPage,
  ArtifactsPage,
  BuilderPage,
  EvaluationPage,
  GapsPage,
  GraphPage,
  TuningPage,
  ScheduledPage,
  WatchesPage,
  WorkspacePage,
} from "./shell/pages";
import "./shell/shell.css";

function RouteBoundary({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  return (
    <ErrorBoundary key={pathname} label="this page">
      {children}
    </ErrorBoundary>
  );
}

function AgentMoved() {
  const [params] = useSearchParams();
  const said = params.get("say");
  const to = params.get("view") === "settings" ? "/schedules?view=agent" : said ? `/?say=${encodeURIComponent(said)}` : "/";
  return <Navigate to={to} replace />;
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
                  <Suspense fallback={<PageSkeleton />}>
                    <Routes>
                      <Route path="/" element={<Notebook />} />
                      <Route path="/agent" element={<AgentMoved />} />
                      <Route path="/graph" element={<GraphPage />} />
                      <Route path="/boards" element={<Navigate to="/builder" replace />} />
                      <Route path="/builder" element={<BuilderPage />} />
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
                      <Route path="/schedules" element={<ScheduledPage />} />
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
                      <Route path="/syncs" element={<Navigate to="/activity?view=history" replace />} />
                      <Route path="/config" element={<Navigate to="/admin?tab=config" replace />} />
                      <Route path="/workspace" element={<WorkspacePage />} />
                      <Route path="/admin" element={<AdminPage />} />
                    </Routes>
                  </Suspense>
                  </RouteBoundary>
                </main>
              </div>
              <CommandBar />
              <ToastHost />
              <SuspendedNotice />
            </div>
          </ActivityProvider>
        </ExtensionsProvider>
      </PermissionProvider>
    </SessionProvider>
  );
}

function ExtensionPage({ id, children }: { id: string; children: ReactNode }) {
  const active = useUiExtensions().some((extension) => extension.id === id);
  const settled = useExtensionsSettled();
  if (active) return <>{children}</>;
  if (!settled) return <PageSkeleton />;
  return (
    <div className="page">
      <h1>This page is not available</h1>
      <p className="muted">This region does not have it installed, or your sign-in may not open it.</p>
    </div>
  );
}
