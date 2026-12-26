import { useState } from "react";
import { ExternalLink, Video } from "lucide-react";
import { Banner } from "../auth/ui.jsx";
import { groupLabel, isMeetingLink } from "../lib/meetingLink.js";
import { fmtDateTime } from "../lib/dates.js";
import "./online.css";

/** The next online lessons of one student, for the student and for the guardian. `join(id)` asks for the link. */
export default function OnlineClasses({ rows, join }) {
  const [busy, setBusy] = useState(null);
  const [err, setErr] = useState(null);
  // The link arrives only when asked for, then becomes a real link to tap: nothing navigates by itself, so no
  // pop-up blocker (or installed-app quirk on iPhone) can swallow it.
  const [ready, setReady] = useState({});

  const enter = async (row) => {
    setBusy(row.id);
    setErr(null);
    try {
      const { url } = await join(row.id);
      if (!isMeetingLink(url)) throw new Error("رابط الحصة غير صالح. تواصل مع المعلّم.");
      setReady((r) => ({ ...r, [row.id]: url }));
    } catch (e) {
      setErr(e?.message || "تعذّر فتح رابط الحصة.");
    } finally {
      setBusy(null);
    }
  };

  if (!rows.length) return <p className="on-empty">لا توجد حصص أونلاين خلال الأيام القادمة.</p>;
  return (
    <>
      {err && <Banner tone="err">{err}</Banner>}
      <ul className="on-list">
        {rows.map((r) => (
          <li key={r.group + r.scheduled_at} className={"on-row" + (r.can_join ? " is-now" : "")}>
            <span className="on-ic" aria-hidden="true">
              <Video size={18} />
            </span>
            <div className="on-main">
              <strong>{fmtDateTime(r.scheduled_at)}</strong>
              <span>
                {groupLabel(r.group)}
                {!r.can_join && " • يظهر زر الدخول قبل الموعد بساعة"}
              </span>
            </div>
            {r.can_join && r.id != null && ready[r.id] && (
              <a className="mini-btn is-primary" href={ready[r.id]} target="_blank" rel="noopener noreferrer">
                <ExternalLink size={14} /> افتح الاجتماع
              </a>
            )}
            {r.can_join && r.id != null && !ready[r.id] && (
              <button type="button" className="mini-btn is-primary" disabled={busy === r.id} onClick={() => enter(r)}>
                <ExternalLink size={14} /> {busy === r.id ? "جارٍ التحضير…" : "دخول الحصة"}
              </button>
            )}
          </li>
        ))}
      </ul>
    </>
  );
}
