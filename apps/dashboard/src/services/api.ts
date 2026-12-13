/** Typed fetch wrappers for the coordinator API (Sprint 16). */

import type { JobStatus, MarketplaceSummary, NetworkCapacity, NetworkSummary, Worker, WorkerAccounting, WorkerCredits, WorkerEarnings, WorkerReputation, WorkerStats, WorkUnit } from "../types";

export const OPERATOR_TOKEN_KEY = "cc_operator_token";

function authHeaders(): Record<string, string> {
  const token = localStorage.getItem(OPERATOR_TOKEN_KEY);
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function get<T>(path: string): Promise<T> {
  const resp = await fetch(path, { headers: authHeaders() });
  if (!resp.ok) {
    throw new Error(`${resp.status} ${path}`);
  }
  return (await resp.json()) as T;
}

async function post<T>(path: string): Promise<T> {
  const resp = await fetch(path, { method: "POST", headers: authHeaders() });
  if (!resp.ok) {
    throw new Error(`${resp.status} ${path}`);
  }
  return (await resp.json()) as T;
}

export const api = {
  health: () => get<{ status: string }>("/health"),
  workers: () => get<Worker[]>("/workers"),
  worker: (id: string) => get<Worker>(`/workers/${id}`),
  workerWork: (id: string) => get<WorkUnit[]>(`/workers/${id}/work`),
  workerStats: (id: string) => get<WorkerStats>(`/workers/${id}/stats`),
  workerCredits: (id: string) => get<WorkerCredits>(`/workers/${id}/credits`),
  workerReputation: (id: string) =>
    get<WorkerReputation>(`/workers/${id}/reputation`),
  workerAccounting: (id: string) =>
    get<WorkerAccounting>(`/workers/${id}/accounting`),
  workerEarnings: (id: string) =>
    get<WorkerEarnings>(`/workers/${id}/earnings`),
  pauseWorker: (id: string) => post<Worker>(`/workers/${id}/pause`),
  resumeWorker: (id: string) => post<Worker>(`/workers/${id}/resume`),
  jobs: () => get<{ id: string }[]>("/jobs"),
  job: (id: string) => get<JobStatus>(`/jobs/${id}`),
  networkSummary: () => get<NetworkSummary>("/network/summary"),
  networkCapacity: () => get<NetworkCapacity>("/network/capacity"),
  marketplaceSummary: () => get<MarketplaceSummary>("/marketplace/summary"),
};
