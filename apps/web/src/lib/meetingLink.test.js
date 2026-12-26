import test from "node:test";
import assert from "node:assert/strict";
import { isMeetingLink } from "./meetingLink.js";

test("only https links of known meeting providers are accepted", () => {
  for (const ok of [
    "https://teams.microsoft.com/l/meetup-join/19%3ameeting_x%40thread.v2/0?context=%7b%7d",
    "https://teams.live.com/meet/123",
    "https://us02web.zoom.us/j/1?pwd=a",
    "https://meet.google.com/abc-defg-hij",
  ]) assert.equal(isMeetingLink(ok), true, ok);
  for (const bad of [
    "", "http://zoom.us/j/1", "https://zoom.us.evil.com/j", "https://evil.com/zoom.us", "https://zoom.us@evil.com/",
    "https://evil.com\\@zoom.us/j", "javascript:alert(1)", "https://zoom.us:8443/j", "https://zoom.us/j 1",
  ]) assert.equal(isMeetingLink(bad), false, bad);
});
