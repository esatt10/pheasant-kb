import { useSyncExternalStore } from "react";
import { api, getActiveKnowledgeBase, uploadPath } from "../api/client";
import { trackWrite } from "./receipts";

export type Transfer = {
  id: string;
  source: string;
  knowledgeBase: string;
  names: string[];
  signature: string;
  loaded: number;
  total: number;
  status: "uploading" | "accepted" | "failed";
  jobId?: string;
  error?: string;
};

type Snapshot = { transfers: Transfer[] };

let transfers: Transfer[] = [];
let snapshot: Snapshot = { transfers };
const listeners = new Set<() => void>();
const wanted = new Map<string, "pending" | "taken">();
const exportJobs = new Map<string, string>();

function emit(): void {
  snapshot = { transfers };
  listeners.forEach((listener) => listener());
}

function update(id: string, change: Partial<Transfer>): void {
  transfers = transfers.map((t) => (t.id === id ? { ...t, ...change } : t));
  emit();
}

function signatureOf(files: File[], source: string, knowledgeBase: string): string {
  const parts = files.map((f) => `${uploadPath(f)}:${f.size}:${f.lastModified}`).sort();
  return `${knowledgeBase}|${source}|${parts.join("|")}`;
}

export function startUpload(files: File[], source: string, knowledgeBase = getActiveKnowledgeBase()): boolean {
  const signature = signatureOf(files, source, knowledgeBase);
  if (transfers.some((t) => t.signature === signature && t.status === "uploading")) return false;
  const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  const total = files.reduce((sum, f) => sum + f.size, 0);
  transfers = [
    ...transfers,
    { id, source, knowledgeBase, names: files.map(uploadPath), signature, loaded: 0, total, status: "uploading" },
  ];
  emit();
  api
    .uploadInBackground(files, source, (loaded, sent) => update(id, { loaded, total: sent }), knowledgeBase)
    .then((accepted) => {
      update(id, { status: "accepted", loaded: total, jobId: accepted.job_id });
      trackWrite({ label: describeFiles(files), source: accepted.source_name, jobId: accepted.job_id, knowledgeBase });
      setTimeout(() => {
        transfers = transfers.filter((t) => t.id !== id);
        emit();
      }, 4000);
    })
    .catch((error: Error) => update(id, { status: "failed", error: error.message }));
  return true;
}

function describeFiles(files: File[]): string {
  return files.length === 1 ? uploadPath(files[0]) : `${files.length} files`;
}

export function dismissTransfer(id: string): void {
  transfers = transfers.filter((t) => t.id !== id);
  emit();
}

export function wantExport(key: string, jobId: string): void {
  exportJobs.set(key, jobId);
  if (!wanted.has(jobId)) wanted.set(jobId, "pending");
}

export function exportJobFor(key: string): string | undefined {
  return exportJobs.get(key);
}

export function takeExport(jobId: string): boolean {
  if (wanted.get(jobId) !== "pending") return false;
  wanted.set(jobId, "taken");
  return true;
}

export function useBackground(): Snapshot {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => snapshot,
    () => snapshot,
  );
}
