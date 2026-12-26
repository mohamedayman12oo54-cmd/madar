import test from "node:test";
import assert from "node:assert/strict";
import { safeMeetingUrl } from "./meeting.js";

test("only known https meeting links are rendered", () => {
  assert.ok(safeMeetingUrl("https://us02web.zoom.us/j/1?pwd=a"));
  assert.ok(safeMeetingUrl("https://meet.google.com/abc-defg-hij"));
  for (const bad of ["", "javascript:alert(1)", "http://zoom.us/j/1", "https://zoom.us.evil.com/", "https://zoom.us@evil.com/"])
    assert.equal(safeMeetingUrl(bad), null, bad);
});
