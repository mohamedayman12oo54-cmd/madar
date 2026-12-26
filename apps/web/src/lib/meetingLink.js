// Mirrors backend/scheduling/meeting.py. The server is the authority; this gives the teacher an answer while
// typing and stops the app ever opening anything that is not an https link.
const HOSTS = ["zoom.us", "meet.google.com", "teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft"];
export const MEETING_LINK_HINT = "ضع رابط Microsoft Teams أو Zoom أو Google Meet يبدأ بـ https://";

export function isMeetingLink(value) {
  if (typeof value !== "string" || /[\s\\]/.test(value)) return false;
  try {
    const u = new URL(value);
    if (u.protocol !== "https:" || u.username || u.password || u.port) return false;
    return HOSTS.some((h) => u.hostname === h || u.hostname.endsWith("." + h));
  } catch {
    return false;
  }
}

/** Teachers often name a group "مجموعة السبت": do not say "مجموعة" twice. */
export const groupLabel = (name) => (String(name).startsWith("مجموعة") ? String(name) : `مجموعة ${name}`);
