import { useEffect, useState } from "react";
import { BellRing } from "lucide-react";
import { Btn, Banner } from "../auth/ui.jsx";
import { useSession } from "../state/session.jsx";
import { disablePush, enablePush, isPushOn, needsInstallOnIos, pushSupported, testPush } from "../lib/push.js";
import { PUSH_ERRORS, testMessage } from "../online/EnableNotifications.jsx";

/** "Notifications on this device" card, used in both teacher and student settings. */
export default function PushToggle() {
  const { user } = useSession();
  const [on, setOn] = useState(null); // null = checking
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [note, setNote] = useState(null);
  const supported = pushSupported();
  // An iPhone outside the installed app has no push support at all: say how to get it, not "unsupported".
  const iosNeedsInstall = typeof navigator !== "undefined" && needsInstallOnIos();

  useEffect(() => {
    if (!supported) return;
    isPushOn(user.id).then(setOn).catch(() => setOn(false));
  }, [supported, user.id]);

  const test = async () => {
    setBusy(true);
    setErr(null);
    setNote(null);
    try {
      setNote(testMessage(await testPush()));
    } catch (e) {
      setErr(e?.message || "تعذّر إرسال الإشعار التجريبي.");
    } finally {
      setBusy(false);
    }
  };

  const toggle = async () => {
    setBusy(true);
    setErr(null);
    setNote(null);
    try {
      if (on) {
        await disablePush(user.id);
        setOn(false);
      } else {
        await enablePush(user.id);
        setOn(true);
      }
    } catch (e) {
      setErr(PUSH_ERRORS[e?.code] || e?.message || "تعذّر تغيير الإعداد.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="dash-card" style={{ marginBlockEnd: 18 }}>
      <h3 style={{ marginBlockEnd: 8, display: "flex", gap: 8, alignItems: "center" }}><BellRing size={18} /> إشعارات الجهاز</h3>
      <p className="stat-sub" style={{ marginBlockEnd: 12 }}>
        استقبل إشعارات مدار على هذا الجهاز حتى لو كان التطبيق مغلقًا.
      </p>
      {err && <Banner tone="err">{err}</Banner>}
      {note && <Banner tone="info">{note}</Banner>}
      {!supported && !iosNeedsInstall && <Banner tone="info">متصفحك لا يدعم إشعارات الويب. جرّب Chrome أو Safari الحديث.</Banner>}
      {iosNeedsInstall && (
        <Banner tone="info">على الآيفون: افتح الموقع في Safari ← زر المشاركة ← «إضافة إلى الشاشة الرئيسية»، ثم افتح التطبيق من الأيقونة وفعّل الإشعارات.</Banner>
      )}
      {supported && !iosNeedsInstall && (
        <div className="row-actions">
          {on && (
            <Btn onClick={test} loading={busy}>
              إرسال إشعار تجريبي
            </Btn>
          )}
          <Btn variant={on ? "ghost" : undefined} onClick={toggle} loading={busy} disabled={on === null}>
            {on ? "إيقاف الإشعارات على هذا الجهاز" : "تفعيل الإشعارات على هذا الجهاز"}
          </Btn>
        </div>
      )}
    </section>
  );
}
