import { useEffect, useState } from "react";
import { Banner } from "../auth/ui.jsx";
import { studentApi } from "../lib/studentApi.js";
import { ApiError } from "../lib/api.js";
import { PageHeader } from "../dashboard/common.jsx";
import OnlineClasses from "./OnlineClasses.jsx";

/** /learn/online - where the lesson reminder lands. */
export default function StudentOnlinePage() {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      studentApi
        .onlineSessions()
        .then((x) => alive && (setD(x), setErr(null)))
        .catch((e) => alive && setErr(e instanceof ApiError ? e.message : "تعذّر تحميل الحصص."));
    load();
    const t = setInterval(load, 60000); // the join button appears on time without a reload
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  return (
    <>
      <PageHeader infoKey="student_online" title="الحصص الأونلاين" />
      {err && <Banner tone="err">{err}</Banner>}
      {!d && !err && <p className="field-msg">جاري التحميل...</p>}
      {d && <OnlineClasses rows={d.results} join={studentApi.joinSession} />}
    </>
  );
}
