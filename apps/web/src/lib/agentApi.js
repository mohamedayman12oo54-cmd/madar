// Tenant-scoped wrappers around the Intelligent Student Monitoring Agent endpoints (backend: ai/agent_views.py).
// Teacher/owner only. The agent is DISABLED by default: while the backend flag is off every route except `status`
// answers 404, which `agentAvailability` turns into an honest "unavailable" state instead of an error screen.
// Nothing here fabricates data: callers get exactly what the backend returned (no confidence figure exists).
import { api } from "./api.js";

const t = { tenant: true };

export const agentApi = {
  status: () => api.get("/ai/agent/status/", t),
  settings: () => api.get("/ai/agent/settings/", t),
  saveSettings: (body) => api.put("/ai/agent/settings/", body, t),
  analyze: (enrollmentId, idempotencyKey) =>
    api.post("/ai/agent/analyses/", { enrollment_id: enrollmentId, idempotency_key: idempotencyKey }, t),
  run: (id) => api.get(`/ai/agent/runs/${id}/`, t),
  overview: (enrollmentId) => api.get(`/ai/agent/enrollments/${enrollmentId}/`, t),
  proposals: (statuses) => api.get(`/ai/agent/proposals/${statuses ? `?status=${encodeURIComponent(statuses)}` : ""}`, t),
  decide: (proposalId, action) => api.post(`/ai/agent/proposals/${encodeURIComponent(proposalId)}/${action}/`, {}, t),
  activity: (enrollmentId) => api.get(`/ai/agent/activity/${enrollmentId ? `?enrollment_id=${enrollmentId}` : ""}`, t),
};

export const RUN_TERMINAL = new Set(["completed", "partial", "failed", "rejected"]);

/** "disabled" (flag off / not found), "forbidden" (not allowed here), "error", or null when the call succeeded. */
export function agentAvailability(error) {
  if (!error) return null;
  if (error.status === 404) return "disabled";
  if (error.status === 403) return "forbidden";
  return "error";
}

/** Proposals the UI may offer an action for. `executable` comes from the backend; advisory types never get a button. */
export function proposalActions(proposal) {
  const s = proposal.status;
  return {
    approve: s === "pending_approval",
    reject: s === "pending_approval" || s === "approved",
    cancel: s === "proposed" || s === "pending_approval" || s === "approved",
    execute: s === "approved" && proposal.executable === true,
  };
}

/** Quiz progress for one proposal, from the real operation: requested is not generated. */
export function quizStage(proposal) {
  if (!proposal.quiz) return "none";
  if (proposal.quiz.generated) return "generated";
  if (proposal.quiz.operation_status === "failed") return "failed";
  return "requested";
}
