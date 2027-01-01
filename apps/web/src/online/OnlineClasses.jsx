import { useState } from "react";
import { ExternalLink, Video } from "lucide-react";
import { Banner } from "../auth/ui.jsx";
import { groupLabel, isMeetingLink } from "../lib/meetingLink.js";
import { groupByDay, fmtTime, sessionDayLabel } from "../lib/dates.js";
import Countdown from "./Countdown.jsx";
import "./online.css";

const key = (r) => r.group + r.scheduled_at;
const range = (r) => (r.ends_at ? `${fmtTime(r.scheduled_at)} – ${fmtTime(r.ends_at)}` : fmtTime(r.scheduled_at));

/** The next online lessons of one student, for the student and for the guardian: the nearest one large, with its
 *  countdown; the rest as a short timetable by day. `join(id)` asks for the link. */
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

  const action = (r, cls) => {
    if (!r.can_join || r.id == null) return null;
    return ready[r.id] ? (
      <a className={cls} href={ready[r.id]} target="_blank" rel="noopener noreferrer">
        <ExternalLink size={16} /> افتح الاجتماع
      </a>
    ) : (
      <button type="button" className={cls} disabled={busy === r.id} onClick={() => enter(r)}>
        <Video size={16} /> {busy === r.id ? "جارٍ التحضير…" : "دخول الحصة"}
      </button>
    );
  };

  if (!rows.length) return <p className="on-empty">لا توجد حصص أونلاين خلال الأيام القادمة.</p>;
  const next = rows.find((r) => r.can_join) || rows[0];
  const later = rows.filter((r) => r !== next);
  return (
    <>
      {err && <Banner tone="err">{err}</Banner>}
      <section className={"on-hero" + (next.can_join ? " is-now" : "")} aria-label="الحصة القادمة">
        <span className="on-pill">
          {next.can_join ? <><i className="on-dot" aria-hidden="true" /> {next.status === "open" ? "الحصة شغّالة الآن" : "تقدر تدخل الآن"}</> : "حصتك القادمة"}
        </span>
        <h2>{groupLabel(next.group)}</h2>
        <p>{sessionDayLabel(next.scheduled_at)} • {range(next)}</p>
        {next.status !== "open" && <Countdown to={next.scheduled_at} started="حان موعد الحصة" />}
        {action(next, "on-big")}
        {!next.can_join && <p className="on-hint">يظهر زر الدخول قبل الموعد بساعة، وهيوصلك تذكير.</p>}
      </section>

      {later.length > 0 && (
        <div className="on-days">
          {groupByDay(later).map((day) => (
            <section key={day.key}>
              <h3>{day.label}</h3>
              <ul className="on-list">
                {day.sessions.map((r) => (
                  <li key={key(r)} className={"on-row" + (r.can_join ? " is-now" : "")}>
                    <span className="on-time">{fmtTime(r.scheduled_at)}</span>
                    <div className="on-main">
                      <strong>{groupLabel(r.group)}</strong>
                      <span>{range(r)}</span>
                    </div>
                    {action(r, "mini-btn is-primary")}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </>
  );
}
