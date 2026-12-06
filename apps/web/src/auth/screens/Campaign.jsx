import { useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import { motion } from "framer-motion";
import { CalendarClock, CircleAlert, Gift, Sparkles, Users } from "lucide-react";
import logo from "../../assets/madar-logo.png";
import { phoneError } from "../../lib/phone.js";
import { campaignApi } from "../../lib/campaignApi.js";
import { applicationBody, FIELD_DEFS, validateApplication } from "../../lib/campaigns.js";
import { fmtDate } from "../../lib/dates.js";
import { ApiError } from "../../lib/api.js";
import { Banner, Btn, Field, OrbitBig, PhoneInput, StateView, SuccessRing, TextInput } from "../ui.jsx";
import "../campaign.css";

const n = (v) => Number(v).toLocaleString("ar-EG");
const NETWORK = "تعذّر الاتصال بالخادم، حاول مرة أخرى.";

/** A launch campaign's public page (opened from the link the Madar team shares in its ads). The teacher sees the
 *  offer and fills a short form. Everything that matters is decided by the server: capacity, the reward and the
 *  message shown at the end (the team writes it). This page can show the offer and add ONE application, nothing else. */
export function CampaignPage() {
  const { token } = useParams();
  const [info, setInfo] = useState(null);
  const [bad, setBad] = useState(null);
  const [blocked, setBlocked] = useState(null); // {title, text} when the server says the offer can't take applications
  const [f, setF] = useState({ name: "", phone: "", email: "", subject: "", stage: "", students_count: "", city: "", notes: "", website: "" });
  const [fe, setFe] = useState({});
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState(null);

  useEffect(() => {
    let live = true;
    campaignApi
      .info(token)
      .then((d) => live && setInfo(d))
      .catch((e) => live && setBad(e instanceof ApiError ? e.message : NETWORK));
    return () => {
      live = false;
    };
  }, [token]);

  const set = (k) => (e) => setF((s) => ({ ...s, [k]: e.target.value }));
  const fields = info?.fields || {};
  const asked = useMemo(() => FIELD_DEFS.filter((d) => fields[d.key]), [fields]);

  const submit = async (e) => {
    e?.preventDefault();
    const x = validateApplication(f, fields, phoneError);
    setFe(x);
    setErr(null);
    if (Object.keys(x).length) return;
    setLoading(true);
    try {
      setDone(await campaignApi.submit(token, applicationBody(f, fields)));
    } catch (e2) {
      if (e2 instanceof ApiError && e2.status === 404) setBad(e2.message);
      else if (e2 instanceof ApiError && e2.status === 409 && e2.data?.state)
        setBlocked({ title: e2.data.title || "العرض غير متاح", text: e2.message });
      else if (e2 instanceof ApiError && e2.fields) {
        const m = e2.fields;
        const next = {};
        for (const k of Object.keys(f)) if (m[k]?.[0]) next[k] = m[k][0];
        setFe(next);
        setErr(e2.message);
      } else setErr(e2 instanceof ApiError ? e2.message : NETWORK);
    } finally {
      setLoading(false);
    }
  };

  const shell = (children) => (
    <div className="auth cmp-auth">
      <div className="cmp-shell">
        <div className="auth-logo">
          <img src={logo} alt="مدار Madar" />
        </div>
        {children}
      </div>
    </div>
  );

  if (bad)
    return shell(
      <div className="auth-card">
        <StateView tone="info" icon={<CircleAlert size={30} />} title="تعذّر فتح العرض" text={bad} />
      </div>
    );

  if (!info)
    return shell(
      <div className="dash-boot" role="status" aria-label="جارٍ التحميل">
        <OrbitBig />
      </div>
    );

  if (done)
    return shell(
      <motion.div className="auth-card cmp-done" initial={{ opacity: 0, y: 18 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
        <StateView tone="ok" icon={<SuccessRing />} title={done.title} text={null} />
        <p className="cmp-msg">{done.message}</p>
        {done.reward_days > 0 && (
          <div className="cmp-won" role="status">
            <Gift size={18} aria-hidden="true" />
            <span>
              هديتك: <b>{n(done.reward_days)} يومًا مجانيًا</b> بكل المزايا
            </span>
          </div>
        )}
      </motion.div>
    );

  const unavailable = blocked || (info.state !== "open" ? { title: info.unavailable_title || "العرض غير متاح", text: info.unavailable_message } : null);
  const low = info.remaining != null && info.capacity ? info.remaining / info.capacity <= 0.2 : false;
  const pct = info.remaining != null && info.capacity ? Math.max(0, Math.min(100, ((info.capacity - info.remaining) / info.capacity) * 100)) : 0;

  return shell(
    <>
      <motion.section className="cmp-hero" initial={{ opacity: 0, y: 18 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
        <span className="cmp-eyebrow">
          <Sparkles size={14} aria-hidden="true" /> عرض إطلاق لفترة محدودة
        </span>
        <h1 className="cmp-title">{info.title}</h1>
        {info.description && <p className="cmp-desc">{info.description}</p>}
        <div className="cmp-reward" aria-label={`${info.reward_days} يومًا مجانيًا`}>
          <b>{n(info.reward_days)}</b>
          <span>
            يومًا مجانيًا
            <small>بكل مزايا المنصة</small>
          </span>
        </div>
        {info.tiers?.length > 0 && (
          <ul className="cmp-tiers" aria-label="مكافآت إضافية حسب عدد الطلاب">
            {info.tiers.map((t) => (
              <li key={t.min_students}>
                <Users size={14} aria-hidden="true" /> {n(t.min_students)} طالب فأكثر <i>←</i> <b>{n(t.days)} يومًا</b>
              </li>
            ))}
          </ul>
        )}
        {info.remaining != null && info.state === "open" && (
          <div className={"cmp-seats" + (low ? " low" : "")}>
            <div className="cmp-seats-top">
              <span>
                {low ? "المقاعد توشك على النفاد" : "المقاعد المتاحة"}
              </span>
              <b>
                {n(info.remaining)} من {n(info.capacity)}
              </b>
            </div>
            <div className="cmp-bar" role="progressbar" aria-valuemin={0} aria-valuemax={info.capacity} aria-valuenow={info.capacity - info.remaining} aria-label="المقاعد المحجوزة">
              <i style={{ width: `${pct}%` }} />
            </div>
          </div>
        )}
        {info.closes_at && info.state === "open" && (
          <p className="cmp-until">
            <CalendarClock size={15} aria-hidden="true" /> ينتهي العرض {fmtDate(info.closes_at)}
          </p>
        )}
      </motion.section>

      <motion.div className="auth-card cmp-form-card" initial={{ opacity: 0, y: 18 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5, delay: 0.08, ease: [0.16, 1, 0.3, 1] }}>
        {unavailable ? (
          <StateView tone="info" icon={<CircleAlert size={30} />} title={unavailable.title} text={unavailable.text} />
        ) : (
          <>
            <div className="auth-head">
              <h2 className="auth-h">سجّل بياناتك لحجز مقعدك</h2>
              <p className="auth-sub">تستغرق أقل من دقيقة. العرض يُفعَّل على حسابك تلقائيًا.</p>
            </div>
            <form className="auth-body" onSubmit={submit} noValidate>
              {err && <Banner tone="err">{err}</Banner>}
              <Field label="الاسم" required error={fe.name}>
                <TextInput value={f.name} onChange={set("name")} error={fe.name} autoComplete="name" maxLength={150} />
              </Field>
              <Field label="رقم الهاتف" required error={fe.phone} hint="الرقم الذي ستسجّل به حسابك في مدار.">
                <PhoneInput value={f.phone} onChange={(e) => setF((s) => ({ ...s, phone: e.target.value }))} error={fe.phone} />
              </Field>
              <Field label="البريد الإلكتروني" required error={fe.email}>
                <TextInput ltr type="email" value={f.email} onChange={set("email")} error={fe.email} autoComplete="email" maxLength={254} />
              </Field>
              {asked.map((d) => (
                <Field key={d.key} label={d.label} required={fields[d.key] === "required"} error={fe[d.key]}>
                  {d.type === "textarea" ? (
                    <textarea className={"inp" + (fe[d.key] ? " err" : "")} rows={3} maxLength={d.max} value={f[d.key]} onChange={set(d.key)} />
                  ) : d.type === "number" ? (
                    <TextInput ltr inputMode="numeric" value={f[d.key]} onChange={set(d.key)} error={fe[d.key]} maxLength={6} />
                  ) : (
                    <TextInput value={f[d.key]} onChange={set(d.key)} error={fe[d.key]} maxLength={d.max} placeholder={d.placeholder} />
                  )}
                </Field>
              ))}
              {/* Honeypot: invisible to people and to screen readers, irresistible to form-filling bots. */}
              <div className="cmp-hp" aria-hidden="true">
                <label>
                  لا تملأ هذا الحقل
                  <input type="text" name="website" tabIndex={-1} autoComplete="off" value={f.website} onChange={set("website")} />
                </label>
              </div>
              <Btn type="submit" loading={loading} loadingText="جاري الحجز…">
                احجز مقعدي
              </Btn>
            </form>
            <div className="auth-foot" style={{ textAlign: "center" }}>
              بياناتك تُستخدم لتفعيل العرض والتواصل معك بخصوصه فقط.
            </div>
          </>
        )}
      </motion.div>
    </>
  );
}
