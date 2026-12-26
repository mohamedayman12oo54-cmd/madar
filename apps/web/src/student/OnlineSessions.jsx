import { useCallback, useEffect, useState } from "react";
import { Video } from "lucide-react";
import { Banner } from "../auth/ui.jsx";
import { studentApi } from "../lib/studentApi.js";
import { ApiError } from "../lib/api.js";
import { safeMeetingUrl } from "../lib/meeting.js";
import { fmtDateTime } from "../dashboard/common.jsx";

/** The student's online lessons. Hidden entirely when there are none. */
export default function OnlineSessions() {
  const [rows, setRows] = useState([]);
  const [links, setLinks] = useState({}); // session id -> link handed out by "join"
  const [error, setError] = useState(null);

  const load = useCallback(() => {
    studentApi
      .onlineSessions()
      .then((d) => setRows(d.results || []))
      .catch(() => {}); // the rest of the home page must not suffer
  }, []);
  useEffect(() => {
    load();
    const timer = setInterval(load, 30000); // the teacher opening the lesson shows up by itself
    return () => clearInterval(timer);
  }, [load]);

  const join = async (id) => {
    setError(null);
    try {
      const url = safeMeetingUrl((await studentApi.joinSession(id)).url);
      if (!url) throw new Error("unsafe link");
      setLinks((l) => ({ ...l, [id]: url }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "تعذّر دخول الحصة.");
      load();
    }
  };

  if (!rows.length) return null;
  return (
    <section style={{ marginBlockEnd: 18 }}>
      <div className="dash-section-head">
        <h2>حصص أونلاين</h2>
      </div>
      {error && <Banner tone="err">{error}</Banner>}
      <div className="list-rows">
        {rows.map((s) => (
          <div key={s.id} className="list-row">
            <span>
              <Video size={14} /> {s.group} — {fmtDateTime(s.scheduled_at)}
            </span>
            {s.status !== "open" ? (
              <span className="stat-sub">لم تبدأ بعد</span>
            ) : links[s.id] ? (
              // A real link, tapped by the student: no popup blocker can swallow it.
              <a className="mini-btn is-primary" href={links[s.id]} target="_blank" rel="noopener noreferrer">
                افتح الحصة
              </a>
            ) : (
              <button className="mini-btn is-primary" onClick={() => join(s.id)}>
                دخول
              </button>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
