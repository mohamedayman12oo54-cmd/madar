import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { ExternalLink, Video } from "lucide-react";
import logo from "../assets/madar-logo.png";
import { parentApi } from "../lib/parentApi.js";
import { groupLabel, isMeetingLink } from "../lib/meetingLink.js";
import { fmtDateTime } from "../lib/dates.js";
import "../dashboard/dashboard.css";
import "../student/student.css";
import "./online.css";

/** /join-class#<pass> - opened by the guardian's lesson reminder. The pass stays in the fragment (never sent in a
 *  URL) and the server decides, at this moment, whether it still opens anything. */
export default function JoinClassPage() {
  const pass = useLocation().hash.slice(1);
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);

  useEffect(() => {
    let alive = true;
    setD(null);
    setErr(null);
    if (!pass) {
      setErr("الرابط غير مكتمل. ادخل من صفحة متابعة ولي الأمر.");
      return undefined;
    }
    parentApi
      .classPass(pass)
      .then((x) => alive && setD(x))
      .catch((e) => alive && setErr(e?.message || "تعذّر فتح الحصة."));
    return () => {
      alive = false;
    };
  }, [pass]);

  const url = d && isMeetingLink(d.url) ? d.url : null;
  return (
    <div className="stu">
      <header className="stu-top">
        <div className="brand">
          <img src={logo} alt="مدار Madar" />
        </div>
        <div className="stu-env">
          <span className="name">الحصة الأونلاين</span>
        </div>
      </header>
      <main className="stu-body">
        {!d && !err && <p className="field-msg">جاري التحقق...</p>}
        {err && <p className="on-empty" role="alert">{err}</p>}
        {d && (
          <section className="on-push is-on">
            <span className="on-ic" aria-hidden="true">
              <Video size={20} />
            </span>
            <div className="on-main">
              <strong>
                حصة {d.student_name} — {groupLabel(d.group)}
              </strong>
              <span>
                {d.teacher_environment} • {fmtDateTime(d.scheduled_at)}
              </span>
              {d.state === "early" && <span>يظهر الرابط قبل الموعد بساعة.</span>}
              {d.state === "ended" && <span>انتهت هذه الحصة.</span>}
              {url && <span>الرابط خاص بأعضاء المجموعة، نرجو عدم مشاركته.</span>}
            </div>
            {url && (
              <a className="mini-btn is-primary" href={url} target="_blank" rel="noopener noreferrer">
                <ExternalLink size={14} /> دخول الحصة
              </a>
            )}
          </section>
        )}
        <p>
          <Link className="dash-linkish" to="/auth/parent">
            الذهاب إلى متابعة ولي الأمر
          </Link>
        </p>
      </main>
    </div>
  );
}
