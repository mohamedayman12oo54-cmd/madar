import test from "node:test";
import assert from "node:assert/strict";
import {
  campaignUrl, renderMessage, whatsappUrl, previewReward, toLocalInput, fromLocalInput,
  validateCampaign, validateApplication, applicationBody,
} from "./campaigns.js";

const base = () => ({
  title: "عرض الإطلاق", capacity: 50, reward_days: 30, success_title: "تم", success_message: "شكرًا {name}",
  reward_tiers: [], extra_fields: { students_count: "optional" },
});

test("campaignUrl builds the public link and encodes the token", () => {
  assert.equal(campaignUrl("https://madar.app/", "abc_-9"), "https://madar.app/join/abc_-9");
  assert.equal(campaignUrl("https://madar.app", "a/b?c"), "https://madar.app/join/a%2Fb%3Fc");
});

test("renderMessage substitutes plainly: no template engine, hostile braces stay literal", () => {
  assert.equal(renderMessage("أهلًا {name}، {days} يوم في {campaign}", { name: "علي", days: 45, campaign: "X" }), "أهلًا علي، 45 يوم في X");
  assert.equal(renderMessage("{0} {name.__proto__}", { name: "س" }), "{0} {name.__proto__}");
  assert.equal(renderMessage("{name}{name}", { name: "$&" }), "$&$&");
});

test("whatsappUrl encodes the text", () => {
  assert.equal(whatsappUrl("a b&c"), "https://wa.me/?text=a%20b%26c");
});

test("previewReward picks the best tier reached", () => {
  const tiers = [{ min_students: 50, days: 40 }, { min_students: 200, days: 60 }];
  assert.equal(previewReward(30, tiers, NaN), 30);
  assert.equal(previewReward(30, tiers, 49), 30);
  assert.equal(previewReward(30, tiers, 50), 40);
  assert.equal(previewReward(30, tiers, 5000), 60);
});

test("datetime-local round trip", () => {
  assert.equal(toLocalInput(""), "");
  assert.equal(toLocalInput("garbage"), "");
  assert.equal(fromLocalInput(""), null);
  assert.equal(fromLocalInput("nope"), null);
  const iso = "2030-05-06T10:30:00.000Z";
  assert.equal(fromLocalInput(toLocalInput(iso)), iso);
});

test("validateCampaign accepts a sound form and rejects each bad part", () => {
  assert.deepEqual(validateCampaign(base()), {});
  assert.ok(validateCampaign({ ...base(), title: "ab" }).title);
  for (const c of [0, -1, 1.5, 100001, "x"]) assert.ok(validateCampaign({ ...base(), capacity: c }).capacity, String(c));
  for (const d of [0, 366, 2.5]) assert.ok(validateCampaign({ ...base(), reward_days: d }).reward_days, String(d));
  assert.ok(validateCampaign({ ...base(), success_message: "  " }).success_message);
  assert.ok(validateCampaign({ ...base(), opens_at: "2030-01-02T00:00", closes_at: "2030-01-01T00:00" }).closes_at);
});

test("validateCampaign tier rules mirror the server", () => {
  const ok = { ...base(), reward_tiers: [{ min_students: 100, days: 60 }, { min_students: 50, days: 40 }] };
  assert.deepEqual(validateCampaign(ok), {});
  const bad = (tiers) => validateCampaign({ ...base(), reward_tiers: tiers }).reward_tiers;
  assert.ok(bad([{ min_students: 50, days: 30 }]), "not above base");
  assert.ok(bad([{ min_students: 50, days: 40 }, { min_students: 50, days: 50 }]), "duplicate threshold");
  assert.ok(bad([{ min_students: 50, days: 40 }, { min_students: 100, days: 40 }]), "not increasing");
  assert.ok(bad([{ min_students: 0, days: 40 }]));
  assert.ok(validateCampaign({ ...base(), extra_fields: { students_count: "off" }, reward_tiers: [{ min_students: 5, days: 40 }] }).reward_tiers);
});

test("validateApplication checks the fixed fields and the campaign's required ones", () => {
  const f = { name: "أحمد", phone: "201000000001", email: "a@b.co", subject: "رياضيات" };
  const none = () => null;
  assert.deepEqual(validateApplication(f, { subject: "required" }, none), {});
  assert.ok(validateApplication({ ...f, name: "ا" }, {}, none).name);
  assert.ok(validateApplication({ ...f, email: "x" }, {}, none).email);
  assert.ok(validateApplication(f, {}, () => "رقم غير صحيح").phone);
  assert.ok(validateApplication({ ...f, subject: " " }, { subject: "required" }, none).subject);
  assert.deepEqual(validateApplication({ ...f, city: "" }, { city: "optional" }, none), {});
  assert.ok(validateApplication({ ...f, students_count: "-3" }, { students_count: "optional" }, none).students_count);
  assert.ok(validateApplication({ ...f, students_count: "2.5" }, { students_count: "optional" }, none).students_count);
});

test("applicationBody sends only what the campaign asks for, trimmed and typed", () => {
  const f = { name: " أحمد ", phone: "201000000001", email: " A@B.co ", subject: " رياضيات ", students_count: "120", city: "القاهرة", website: "" };
  assert.deepEqual(applicationBody(f, { subject: "required", students_count: "optional" }), {
    name: "أحمد", phone: "201000000001", email: "A@B.co", website: "", subject: "رياضيات", students_count: 120,
  });
});
