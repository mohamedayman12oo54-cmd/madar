import { test } from "node:test";
import assert from "node:assert/strict";
import { agentAvailability, proposalActions, quizStage, RUN_TERMINAL } from "./agentApi.js";

test("a 404 means the agent is disabled, not an error", () => {
  assert.equal(agentAvailability(null), null);
  assert.equal(agentAvailability({ status: 404 }), "disabled");
  assert.equal(agentAvailability({ status: 403 }), "forbidden");
  assert.equal(agentAvailability({ status: 500 }), "error");
});

test("advisory proposals never offer execute; only approved executable ones do", () => {
  assert.deepEqual(proposalActions({ status: "proposed", executable: false }), { approve: false, reject: false, cancel: true, execute: false });
  assert.equal(proposalActions({ status: "pending_approval", executable: true }).execute, false);
  assert.equal(proposalActions({ status: "approved", executable: true }).execute, true);
  assert.equal(proposalActions({ status: "approved", executable: false }).execute, false);
  for (const s of ["rejected", "cancelled", "expired", "executing", "completed", "failed"]) {
    const a = proposalActions({ status: s, executable: true });
    assert.equal(a.approve || a.execute || a.cancel || a.reject, false, s);
  }
});

test("a requested quiz is not reported as generated", () => {
  assert.equal(quizStage({ quiz: null }), "none");
  assert.equal(quizStage({ quiz: { operation_status: "pending", generated: false } }), "requested");
  assert.equal(quizStage({ quiz: { operation_status: "completed", generated: true } }), "generated");
  assert.equal(quizStage({ quiz: { operation_status: "failed", generated: false } }), "failed");
});

test("run terminal states match the backend statuses", () => {
  assert.deepEqual([...RUN_TERMINAL].sort(), ["completed", "failed", "partial", "rejected"]);
});
