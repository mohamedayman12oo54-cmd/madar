import test from "node:test";
import assert from "node:assert/strict";
import {
  accessSummary,
  attemptIdFromSearch,
  attemptNarrative,
  bannerFor,
  checkoutErrorMessage,
  cycleInfo,
  daysLeft,
  splitRemaining,
  formatCap,
  formatMoney,
  isAttemptDone,
  isEntitlementError,
  safeCheckoutUrl,
  sortPlans,
  PLAN_FEATURES,
  FEATURES,
} from "./billing.js";

const DAY = 86_400_000;
const NOW = Date.UTC(2026, 9, 20, 12, 0, 0);
const iso = (offsetDays) => new Date(NOW + offsetDays * DAY).toISOString();
const sub = (basis, extra = {}, ent = {}) => ({
  plan_key: "term",
  period_days: 180,
  trial_end: null,
  current_period_end: null,
  cancel_at_period_end: false,
  pending_checkout: null,
  entitlement: {
    access_granted: true,
    basis,
    reason_code: basis,
    capabilities: [],
    student_cap: null,
    ...ent,
  },
  ...extra,
});

test("money is rendered from minor units with Arabic digits", () => {
  assert.equal(formatMoney(100000), "١٬٠٠٠ ج.م");
  assert.equal(formatMoney(150050), "١٬٥٠٠٫٥ ج.م");
  assert.equal(formatCap(null), "بدون حد");
  assert.equal(formatCap(400), "٤٠٠");
});

test("daysLeft rounds UP and never goes negative", () => {
  assert.equal(daysLeft(iso(5), NOW), 5);
  assert.equal(daysLeft(iso(0.2), NOW), 1); // 5 hours left is still "1 day", never 0 while access is on
  assert.equal(daysLeft(iso(-1), NOW), 0);
  assert.equal(daysLeft(null, NOW), 0);
});

test("cycleInfo: the trial is 16 ticks, a paid period is the PLAN's length, anything else nothing", () => {
  const trial = cycleInfo(sub("trial", { trial_end: iso(6) }), NOW);
  assert.deepEqual([trial.kind, trial.total, trial.left, trial.elapsed], ["trial", 16, 6, 10]);
  const paid = cycleInfo(sub("paid_active", { current_period_end: iso(12) }), NOW);
  assert.deepEqual([paid.kind, paid.total, paid.left, paid.elapsed], ["paid", 180, 12, 168]); // a term
  const monthly = cycleInfo(sub("paid_active", { plan_key: "monthly", period_days: 30, current_period_end: iso(12) }), NOW);
  assert.deepEqual([monthly.total, monthly.left, monthly.elapsed], [30, 12, 18]);
  const old = cycleInfo(sub("paid_active", { period_days: undefined, current_period_end: iso(12) }), NOW);
  assert.equal(old.total, 30); // a status without period_days falls back to 30
  assert.equal(cycleInfo(sub("none", {}, { access_granted: false }), NOW), null);
  assert.equal(cycleInfo(null, NOW), null);
  assert.equal(cycleInfo(sub("trial", { trial_end: iso(40) }), NOW).elapsed, 0); // clamped
});

test("accessSummary speaks for every server basis and never invents a state", () => {
  assert.equal(
    accessSummary(sub("trial", { trial_end: iso(10) }, { student_cap: 250 }), NOW).tone,
    "good"
  );
  assert.equal(
    accessSummary(sub("trial", { trial_end: iso(2) }, { student_cap: 250 }), NOW).tone,
    "warn"
  );
  assert.match(
    accessSummary(sub("paid_active", { current_period_end: iso(9) }), NOW).title,
    /باقة الترم/
  );
  assert.equal(
    accessSummary(sub("cancelled_but_paid_through", { current_period_end: iso(9) }), NOW).tone,
    "warn"
  );
  assert.equal(
    accessSummary(sub("payment_failed_pending_policy", { current_period_end: iso(-1) }), NOW).tone,
    "bad"
  );
  assert.match(
    accessSummary(sub("none", {}, { access_granted: false, reason_code: "trial_expired" }), NOW)
      .title,
    /انتهت الفترة التجريبية/
  );
  assert.match(
    accessSummary(sub("none", {}, { access_granted: false, reason_code: "period_ended" }), NOW)
      .title,
    /انتهت مدة اشتراكك/
  );
  assert.equal(accessSummary(null, NOW).tone, "neutral");
});

test("a data-preserving promise is made whenever access is off", () => {
  for (const rc of ["trial_expired", "period_ended"]) {
    assert.match(
      accessSummary(sub("none", {}, { access_granted: false, reason_code: rc }), NOW).text,
      /بياناتك محفوظة/
    );
  }
});

test("safeCheckoutUrl only lets the browser go to https on a trusted host", () => {
  assert.equal(
    safeCheckoutUrl("https://payments.kashier.io/session/abc"),
    "https://payments.kashier.io/session/abc"
  );
  assert.equal(safeCheckoutUrl("https://kashier.io/x"), "https://kashier.io/x");
  for (const bad of [
    "http://payments.kashier.io/x",
    "https://evil.com/kashier.io",
    "https://kashier.io.evil.com/x",
    "https://notkashier.io/x",
    "javascript:alert(1)",
    "data:text/html,x",
    "//evil.com",
    "",
    null,
    undefined,
    "https://evil.com@kashier.io.attacker.com/",
  ]) {
    assert.equal(safeCheckoutUrl(bad), null, String(bad));
  }
  assert.equal(safeCheckoutUrl("https://fake-kashier.test/pay/1"), null);
  assert.equal(
    safeCheckoutUrl("https://fake-kashier.test/pay/1", ["fake-kashier.test"]),
    "https://fake-kashier.test/pay/1"
  );
});

test("the redirect back never claims success on its own: only the server's status does", () => {
  assert.equal(attemptIdFromSearch("?attempt_id=12&status=success&paid=true"), 12);
  assert.equal(attemptIdFromSearch("?attempt_id=abc"), null);
  assert.equal(attemptIdFromSearch("?attempt_id=1;DROP"), null);
  assert.equal(attemptIdFromSearch("?attempt_id=-3"), null);
  assert.equal(attemptIdFromSearch(""), null);
  for (const s of ["pending", "initiated", "unknown"])
    assert.equal(attemptNarrative(s).tone, "info");
  assert.equal(attemptNarrative("pending").title.includes("تم الدفع"), false);
  assert.equal(attemptNarrative("succeeded").tone, "good");
  assert.equal(attemptNarrative("failed").tone, "bad");
  assert.equal(isAttemptDone({ status: "pending" }), false);
  assert.equal(isAttemptDone({ status: "succeeded" }), true);
  assert.equal(isAttemptDone({ status: "failed" }), true);
  assert.equal(isAttemptDone(null), false);
});

test("error codes become actionable Arabic messages", () => {
  assert.match(checkoutErrorMessage({ code: "paid_period_active" }), /ما زال ساريًا/);
  assert.match(checkoutErrorMessage({ code: "checkout_in_progress" }), /قيد الإتمام/);
  assert.match(checkoutErrorMessage({ code: "provider_unavailable" }), /لم يُسحب/);
  assert.match(checkoutErrorMessage(new Error("boom")), /تعذّر بدء/);
  assert.equal(isEntitlementError({ code: "student_cap_reached" }), true);
  assert.equal(isEntitlementError({ code: "capability_not_in_plan" }), true);
  assert.equal(isEntitlementError({ code: "other" }), false);
  assert.equal(isEntitlementError(null), false);
});

test("plans are shown in a fixed order and plan 3 includes everything", () => {
  const plans = sortPlans([{ key: "yearly" }, { key: "monthly" }, { key: "term" }]);
  assert.deepEqual(
    plans.map((p) => p.key),
    ["monthly", "term", "yearly"]
  );
  for (const key of ["monthly", "term", "yearly"]) assert.equal(PLAN_FEATURES[key].length, FEATURES.length, key); // one feature set for every plan
});

test("bannerFor appears only when the teacher needs to act", () => {
  assert.equal(bannerFor(sub("trial", { trial_end: iso(10) }), NOW), null);
  assert.equal(bannerFor(sub("trial", { trial_end: iso(2) }), NOW).tone, "warn");
  assert.equal(bannerFor(sub("paid_active", { current_period_end: iso(20) }), NOW), null);
  assert.equal(
    bannerFor(sub("payment_failed_pending_policy", { current_period_end: iso(-1) }), NOW).tone,
    "bad"
  );
  assert.equal(
    bannerFor(sub("cancelled_but_paid_through", { current_period_end: iso(3) }), NOW).tone,
    "warn"
  );
  assert.equal(
    bannerFor(sub("cancelled_but_paid_through", { current_period_end: iso(25) }), NOW),
    null
  );
  assert.match(
    bannerFor(sub("none", {}, { access_granted: false, reason_code: "trial_expired" }), NOW).text,
    /بياناتك محفوظة/
  );
  assert.equal(bannerFor(null, NOW), null);
});

test("cycleInfo exposes an hour-precise fraction and splitRemaining breaks it into d/h/m", () => {
  const half = cycleInfo(sub("trial", { trial_end: iso(8) }), NOW);
  assert.equal(half.fraction, 0.5);
  assert.equal(half.remainingMs, 8 * 86_400_000);
  // one hour later the ring must be strictly smaller
  const later = cycleInfo(sub("trial", { trial_end: iso(8) }), NOW + 3_600_000);
  assert.ok(later.fraction < half.fraction);
  assert.deepEqual(splitRemaining(2 * 86_400_000 + 5 * 3_600_000 + 7 * 60_000), {
    days: 2,
    hours: 5,
    minutes: 7,
  });
  assert.deepEqual(splitRemaining(-5), { days: 0, hours: 0, minutes: 0 });
});

test("a free gift (complimentary) is its own state: good news, never 'no active subscription'", () => {
  const gift = sub("complimentary", { complimentary_until: iso(20) }, { reason_code: "complimentary_active" });
  const c = cycleInfo(gift, NOW);
  assert.equal(c.kind, "gift");
  assert.equal(c.left, 20);
  const s = accessSummary(gift, NOW);
  assert.equal(s.tone, "good");
  assert.match(s.title, /هدية/);
  assert.equal(bannerFor(gift, NOW), null);
  const ending = sub("complimentary", { complimentary_until: iso(2) });
  assert.equal(accessSummary(ending, NOW).tone, "warn");
  assert.match(bannerFor(ending, NOW).text, /أيامك المجانية/);
});

test("a gift waiting behind the trial is announced and the trial-ending nag is held back", () => {
  const waiting = sub("trial", { trial_end: iso(2), complimentary_until: iso(32) }, { student_cap: 250 });
  assert.match(accessSummary(waiting, NOW).text, /هدية/);
  assert.equal(bannerFor(waiting, NOW), null);
  const noGift = sub("trial", { trial_end: iso(2), complimentary_until: null }, { student_cap: 250 });
  assert.ok(bannerFor(noGift, NOW));
  assert.doesNotMatch(accessSummary(noGift, NOW).text, /هدية/);
});

// ------------------------------------------------------------------ the payment page held inside Madar
import { readFileSync as readPublic } from "node:fs";
import vm from "node:vm";

function runCheckoutPage(stored) {
  const went = [];
  const listeners = {};
  const elements = {};
  const frame = { contentWindow: {}, addEventListener() {}, src: "" };
  const element = (id) => (id === "frame" ? frame : (elements[id] ||= { textContent: "", href: "", hidden: false }));
  const window = {
    sessionStorage: { getItem: () => stored },
    location: { origin: "https://app.madar.test", replace: (u) => went.push(u), assign: (u) => went.push(u) },
    document: { getElementById: element },
    addEventListener: (type, fn) => (listeners[type] = fn),
    setTimeout: (fn) => fn(),
  };
  vm.runInNewContext(readPublic(new URL("../../public/checkout.js", import.meta.url), "utf8"), { window, URL });
  const say = (message, params, origin = "https://payments.kashier.io", source = frame.contentWindow) =>
    listeners.message?.({ origin, source, data: { message, params } });
  return { went, frame, elements, say };
}

test("checkout page: only a Kashier address is ever framed", () => {
  for (const url of ["https://evil.test/pay", "http://payments.kashier.io/x", "https://kashier.io.evil.test/", "javascript:alert(1)"]) {
    const page = runCheckoutPage(JSON.stringify({ url, attempt_id: 5 }));
    assert.equal(page.frame.src, "", url);
    assert.deepEqual(page.went, ["/app/billing"], url);
  }
  assert.deepEqual(runCheckoutPage(null).went, ["/app/billing"]);
});

test("checkout page: shows the plan and listens only to Kashier in its own frame", () => {
  const page = runCheckoutPage(JSON.stringify({ url: "https://payments.kashier.io/session/abc", attempt_id: 5, plan: "ترم", amount: "٩٬٥٠٠ ج.م" }));
  assert.equal(page.frame.src, "https://payments.kashier.io/session/abc");
  assert.equal(page.elements.amount.textContent, "٩٬٥٠٠ ج.م");
  page.say("paymentSuccess", {}, "https://evil.test");
  page.say("paymentSuccess", {}, "https://payments.kashier.io", {});
  assert.deepEqual(page.went, []);
  page.say("urlRedirection", { redirectUrl: "https://other-domain.test/app/billing?attempt_id=5&paymentStatus=SUCCESS" });
  assert.deepEqual(page.went, ["/app/billing?attempt_id=5"]);
});
