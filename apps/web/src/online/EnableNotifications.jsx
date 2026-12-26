import { useEffect, useState } from "react";
import { BellRing, CircleCheck } from "lucide-react";
import { needsInstallOnIos, pushSupported } from "../lib/push.js";
import "./online.css";

export const PUSH_ERRORS = {
  unsupported: "متصفحك لا يدعم الإشعارات.",
  server_off: "الإشعارات غير مفعّلة على الخادم حاليًا.",
  denied: "تم رفض إذن الإشعارات. اسمح بها من إعدادات المتصفح لهذا الموقع ثم أعد المحاولة.",
};
export const TEST_RESULTS = {
  server_off: "الإشعارات غير مفعّلة على الخادم حاليًا.",
  not_subscribed: "هذا الجهاز غير مسجّل بعد. أوقف الإشعارات ثم فعّلها من جديد.",
  expired: "انتهى تسجيل هذا الجهاز. فعّل الإشعارات من جديد.",
  unreachable: "تعذّر الوصول إلى خدمة الإشعارات الآن. حاول بعد قليل.",
};
export const testMessage = (r) =>
  r.sent ? "أرسلنا إشعارًا تجريبيًا. يفترض أن يظهر على جهازك خلال ثوانٍ." : TEST_RESULTS[r.reason] || TEST_RESULTS.unreachable;

// "Later" hides the invitation until the next time the app is opened - deliberately not remembered for longer.
let dismissed = false;

/**
 * The invitation to turn notifications on, shown on every visit until they are on. A browser only allows asking
 * from a tap, so this is as close to "always on" as the web permits. `api` = {serverEnabled, isOn, enable, test}.
 */
export default function EnableNotifications({ api, reason }) {
  const [state, setState] = useState("checking"); // checking | hidden | off | on
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const supported = pushSupported();
  const needsInstall = typeof navigator !== "undefined" && needsInstallOnIos();

  useEffect(() => {
    let alive = true;
    // An iPhone outside the installed app has no PushManager at all, yet installing fixes it: still invite.
    if ((!supported && !needsInstall) || dismissed) {
      setState("hidden");
      return undefined;
    }
    (async () => {
      try {
        if (!(await api.serverEnabled())) return alive && setState("hidden");
        const on = supported && (await api.isOn());
        if (alive) setState(on ? "hidden" : "off");
      } catch {
        if (alive) setState("hidden");
      }
    })();
    return () => {
      alive = false;
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (state === "checking" || state === "hidden") return null;

  const enable = async () => {
    setBusy(true);
    setNote(null);
    try {
      await api.enable();
      setState("on");
    } catch (e) {
      setNote(PUSH_ERRORS[e?.code] || e?.message || "تعذّر تفعيل الإشعارات.");
    } finally {
      setBusy(false);
    }
  };
  const test = async () => {
    setBusy(true);
    try {
      setNote(testMessage(await api.test()));
    } catch (e) {
      setNote(e?.message || TEST_RESULTS.unreachable);
    } finally {
      setBusy(false);
    }
  };
  const later = () => {
    dismissed = true;
    setState("hidden");
  };

  return (
    <section className={"on-push no-print" + (state === "on" ? " is-on" : "")} aria-label="تفعيل الإشعارات">
      <span className="on-ic" aria-hidden="true">
        {state === "on" ? <CircleCheck size={20} /> : <BellRing size={20} />}
      </span>
      <div className="on-main">
        <strong>{state === "on" ? "الإشعارات مفعّلة على هذا الجهاز" : "فعّل الإشعارات على هذا الجهاز"}</strong>
        <span>
          {needsInstall
            ? "على الآيفون: افتح الموقع في Safari ثم زر المشاركة ثم «إضافة إلى الشاشة الرئيسية»، وافتح مدار من الأيقونة وفعّل الإشعارات."
            : reason}
        </span>
        {note && (
          <span className="on-note" role="status">
            {note}
          </span>
        )}
      </div>
      <div className="on-actions">
        {state === "off" && !needsInstall && (
          <button type="button" className="mini-btn is-primary" disabled={busy} onClick={enable}>
            {busy ? "جارٍ التفعيل…" : "تفعيل الإشعارات"}
          </button>
        )}
        {state === "on" && (
          <button type="button" className="mini-btn" disabled={busy} onClick={test}>
            إرسال إشعار تجريبي
          </button>
        )}
        {state === "off" && (
          <button type="button" className="dash-linkish" onClick={later}>
            لاحقًا
          </button>
        )}
      </div>
    </section>
  );
}
