import { createContext, useContext, useMemo, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { PageSkeleton } from "../components/Skeleton";

const Capabilities = createContext<{ permissions: string[]; ready: boolean }>({ permissions: [], ready: false });
export const BUILD = "knowledge.build";
const MANAGED = [BUILD, "sources.manage", "artifacts.manage", "tuning.manage", "evaluation.manage",
  "settings.manage", "security.manage", "jobs.manage"];

export function PermissionProvider({ children }: { children: ReactNode }) {
  const identity = useQuery({ queryKey: ["capabilities"], queryFn: api.me,
    retry: false, staleTime: 10_000, refetchOnWindowFocus: true });
  const held = identity.data?.permissions ?? [];
  const builds = held.includes("sources.manage") || identity.data?.auth_method === "local_session";
  const permissions = builds ? [...held, BUILD] : held;
  const ready = identity.data !== undefined || identity.isError;
  const value = useMemo(() => ({ permissions, ready }), [identity.data, ready]);
  const hidden = MANAGED.filter(permission => !permissions.includes(permission))
    .map(permission => `[data-permission="${permission}"] { display: none !important; }`).join("\n");
  return <Capabilities.Provider value={value}>
    <style>{hidden}</style>
    {children}
  </Capabilities.Provider>;
}

export function usePermissions() {
  const { permissions, ready } = useContext(Capabilities);
  return { ready, can: (permission: string) => permissions.includes(permission) };
}

export function PermissionPage({ permission, children }: { permission: string; children: ReactNode }) {
  const { can, ready } = usePermissions();
  if (!ready) return <PageSkeleton />;
  return can(permission) ? <>{children}</> : <div className="page">
    <p>This page requires {permission}. Search, chat, browsing, and downloads remain available.</p>
  </div>;
}
