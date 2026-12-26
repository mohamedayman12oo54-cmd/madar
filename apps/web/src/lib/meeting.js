/** Mirrors the server rule (scheduling/meeting.py): only known providers are ever rendered as a link. */
const HOSTS = ["zoom.us", "meet.google.com", "teams.microsoft.com", "teams.live.com"];

export function safeMeetingUrl(value) {
  try {
    const u = new URL(value);
    const known = HOSTS.some((h) => u.hostname === h || u.hostname.endsWith("." + h));
    return u.protocol === "https:" && known && !u.username && !u.password && !u.port ? u.href : null;
  } catch {
    return null;
  }
}
