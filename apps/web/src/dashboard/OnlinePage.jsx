import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Check, CheckCheck, Copy, ExternalLink, Link2, MessageCircle, Square, Users, Video, Zap } from "lucide-react";
import { Banner, Btn, Field, Modal, TextInput } from "../auth/ui.jsx";
import { schedulingApi } from "../lib/dashboardApi.js";
import { groupsApi } from "../lib/academicsApi.js";
import { ApiError } from "../lib/api.js";
import { groupLabel, isMeetingLink, MEETING_LINK_HINT } from "../lib/meetingLink.js";
import { DAY_NAMES, dayKey, fmtClock, fmtTime, pyToJsDay, sessionDayLabel } from "../lib/dates.js";
import Countdown from "../online/Countdown.jsx";
import { Confirm, Empty, PageHeader } from "./common.jsx";
import "../online/online.css";
import "./online-hub.css";

const REFRESH_MS = 20000;
const num = (n) => new Intl.NumberFormat("ar-EG").format(n);
const range = (l) => (l.ends_at ? `${fmtTime(l.scheduled_at)} – ${fmtTime(l.ends_at)}` : fmtTime(l.scheduled_at));
const provider = (url) => (/zoom\.us/.test(url) ? "Zoom" : /meet\.google/.test(url) ? "Google Meet" : "Microsoft Teams");
const STATE = { live: "مباشر الآن", soon: "جاهزة للبدء", upcoming: "قادمة", done: "انتهت", passed: "فات موعدها" };
const TONE = { live: "good", soon: "warn", upcoming: "", done: "", passed: "bad" };
const canStart = (l) => l.id != null && (l.state === "live" || l.state === "soon" || l.state === "upcoming") && isMeetingLink(l.url);
const lessonKey = (l) => `${l.group_id}-${l.scheduled_at}`;

/** The invitation to paste in a WhatsApp group. It never carries the meeting link: students enter from Madar,
 *  which checks they are still members of the group. */
const invite = (l) =>
  `حصة أونلاين ${groupLabel(l.group)}\n${sessionDayLabel(l.scheduled_at)} الساعة ${fmtTime(l.scheduled_at)}\n` +
  `ادخلوا من مدار: ${window.location.origin}/learn/online`;

function CopyButton({ text, label, className = "mini-btn", icon: Icon = Copy }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setDone(true);
      setTimeout(() => setDone(false), 2000);
    } catch {
      window.prompt(label, text);
    }
  };
  return (
    <button type="button" className={className} onClick={copy}>
      {done ? <Check size={14} /> : <Icon size={14} />} {done ? "تم النسخ" : label}
    </button>
  );
}

/** A real link, so no pop-up blocker can swallow it; the lesson is marked as started on the same tap. */
function StartLink({ lesson, onStart, className }) {
  const live = lesson.state === "live";
  return (
    <a className={className} href={lesson.url} target="_blank" rel="noopener noreferrer" onClick={() => !live && onStart(lesson)}>
      <ExternalLink size={16} /> {live ? "ادخل الحصة" : "ابدأ الحصة"}
    </a>
  );
}

function Hero({ lesson, offset, busy, onStart, onMarkJoined, onEnd }) {
  const live = lesson.state === "live";
  const joined = lesson.joined.length;
  const share = lesson.members ? Math.min(100, Math.round((100 * joined) / lesson.members)) : 0;
  return (
    <section className={"oh-hero" + (live ? " is-live" : "")} aria-label={live ? "الحصة الجارية" : "الحصة القادمة"}>
      <div className="oh-hero-main">
        <span className="on-pill">
          {live && <i className="on-dot" aria-hidden="true" />} {live ? "مباشر الآن" : "الحصة القادمة"}
        </span>
        <h2>{groupLabel(lesson.group)}</h2>
        <p>{lesson.grade} • {sessionDayLabel(lesson.scheduled_at)} • {range(lesson)} • {provider(lesson.url)}</p>
        <div className="oh-hero-actions">
          {canStart(lesson) && <StartLink lesson={lesson} onStart={onStart} className="on-big" />}
          <CopyButton text={lesson.url} label="نسخ الرابط" className="oh-ghost" icon={Link2} />
          <a className="oh-ghost" href={`https://wa.me/?text=${encodeURIComponent(invite(lesson))}`} target="_blank" rel="noopener noreferrer">
            <MessageCircle size={14} /> دعوة واتساب
          </a>
        </div>
        {lesson.id == null && <p className="oh-note">يظهر زر «ابدأ الحصة» قبل الموعد بساعة، ويصل التذكير للطلاب وقتها تلقائيًا.</p>}
      </div>
      <div className="oh-hero-side">
        {live ? (
          <>
            <div className="oh-count">
              <b>{num(joined)}</b>
              <span>من {num(lesson.members)} طالب ضغطوا «دخول»</span>
            </div>
            <div className="oh-bar" aria-hidden="true"><i style={{ inlineSize: `${share}%` }} /></div>
            {joined > 0 && (
              <ul className="oh-names" aria-label="من دخل الحصة">
                {lesson.joined.map((n, i) => <li key={i}>{n}</li>)}
              </ul>
            )}
            <div className="oh-hero-actions">
              {joined > 0 && (
                <button type="button" className="oh-ghost" disabled={busy} onClick={() => onMarkJoined(lesson)}>
                  <CheckCheck size={14} /> سجّلهم حضور
                </button>
              )}
              <Link className="oh-ghost" to={`/app/attendance?session=${lesson.id}`}><Users size={14} /> الحضور والتسميع</Link>
              <button type="button" className="oh-ghost" disabled={busy} onClick={() => onEnd(lesson)}>
                <Square size={13} /> إنهاء الحصة
              </button>
            </div>
          </>
        ) : (
          <Countdown to={lesson.scheduled_at} offset={offset} started="حان موعد الحصة" />
        )}
      </div>
    </section>
  );
}

function Week({ lessons, now, onStart }) {
  const [picked, setPicked] = useState(null);
  const days = Array.from({ length: 7 }, (_, i) => {
    const d = new Date(now);
    d.setDate(d.getDate() + i);
    const key = dayKey(d);
    return { key, date: d, lessons: lessons.filter((l) => dayKey(l.scheduled_at) === key) };
  });
  const shown = days.filter((d) => (picked ? d.key === picked : d.lessons.length));
  return (
    <section className="oh-block" aria-label="جدول الأسبوع">
      <h2>جدول الأسبوع</h2>
      <div className="oh-week" role="group" aria-label="اختر يومًا">
        {days.map((d, i) => (
          <button key={d.key} type="button" className={"oh-day" + (picked === d.key ? " is-on" : "")} aria-pressed={picked === d.key}
            onClick={() => setPicked((p) => (p === d.key ? null : d.key))}>
            <span>{i === 0 ? "اليوم" : DAY_NAMES[d.date.getDay()]}</span>
            <b>{num(d.date.getDate())}</b>
            <i className={d.lessons.length ? "has" : ""}>{d.lessons.length ? `${num(d.lessons.length)} حصة` : "—"}</i>
          </button>
        ))}
      </div>
      {shown.length === 0 && <p className="field-msg">{picked ? "لا توجد حصص أونلاين في هذا اليوم." : "لا توجد حصص أونلاين هذا الأسبوع."}</p>}
      {shown.map((d) => (
        <div key={d.key} className="oh-group">
          <h3>{sessionDayLabel(d.date)}</h3>
          {d.lessons.length === 0 && <p className="field-msg">لا توجد حصص أونلاين في هذا اليوم.</p>}
          <ul className="oh-line">
            {d.lessons.map((l) => (
              <li key={lessonKey(l)} className={"s-" + l.state}>
                <span className="oh-time">{fmtTime(l.scheduled_at)}</span>
                <div className="oh-item">
                  <div className="on-main">
                    <strong>{groupLabel(l.group)}</strong>
                    <span>{l.grade} • {num(l.members)} طالب</span>
                  </div>
                  <span className={"chip-s " + TONE[l.state]}>{STATE[l.state]}</span>
                  <div className="oh-item-actions">
                    {(l.state === "live" || l.state === "soon") && canStart(l) && <StartLink lesson={l} onStart={onStart} className="mini-btn is-primary" />}
                    {(l.state === "upcoming" || l.state === "soon") && (
                      <CopyButton text={invite(l)} label="نسخ الدعوة" icon={MessageCircle} />
                    )}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

const slotText = (s) => `${DAY_NAMES[pyToJsDay(s.weekday)]} ${fmtClock(s.start_time)}`;

function Rooms({ rooms, onEdit }) {
  const online = rooms.filter((r) => r.meeting_url || r.slots.some((s) => s.has_own_link));
  const offline = rooms.filter((r) => !online.includes(r));
  return (
    <section className="oh-block" aria-label="روابط المجموعات">
      <h2>روابط المجموعات</h2>
      <p className="oh-sub">رابط واحد ثابت لكل مجموعة: تضيفه مرة، وكل حصصها تستخدمه.</p>
      <div className="oh-rooms">
        {online.map((r) => (
          <article key={r.group_id} className="oh-room">
            <header>
              <span className="on-ic" aria-hidden="true"><Video size={18} /></span>
              <div className="on-main">
                <strong>{groupLabel(r.name)}</strong>
                <span>{r.grade} • {num(r.members)} طالب</span>
              </div>
              {!r.slots.length ? <span className="chip-s warn">بدون مواعيد</span> : <span className="chip-s good">جاهزة</span>}
            </header>
            <div className="oh-slots">
              {r.slots.map((s) => <span key={`${s.weekday}-${s.start_time}`} className="chip-s">{slotText(s)}</span>)}
              <Link className="dash-linkish" to="/app/groups">{r.slots.length ? "تعديل المواعيد" : "أضف المواعيد"}</Link>
            </div>
            <div className="oh-room-actions">
              {r.meeting_url && isMeetingLink(r.meeting_url) && (
                <>
                  <CopyButton text={r.meeting_url} label="نسخ الرابط" />
                  <a className="mini-btn" href={r.meeting_url} target="_blank" rel="noopener noreferrer">
                    <ExternalLink size={14} /> جرّب {provider(r.meeting_url)}
                  </a>
                </>
              )}
              <button type="button" className="mini-btn" onClick={() => onEdit(r)}><Link2 size={14} /> {r.meeting_url ? "تغيير الرابط" : "أضف رابطًا ثابتًا"}</button>
            </div>
          </article>
        ))}
      </div>
      {offline.length > 0 && (
        <details className="oh-offline" open={!online.length}>
          <summary>مجموعات حضورية ({num(offline.length)})</summary>
          <ul className="on-list">
            {offline.map((r) => (
              <li key={r.group_id} className="on-row">
                <div className="on-main">
                  <strong>{groupLabel(r.name)}</strong>
                  <span>{r.grade} • {num(r.members)} طالب</span>
                </div>
                <button type="button" className="mini-btn" onClick={() => onEdit(r)}><Link2 size={14} /> حوّلها أونلاين</button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

function RoomLinkModal({ room, onClose, onSaved }) {
  const [link, setLink] = useState(room.meeting_url || "");
  const [err, setErr] = useState(null);
  const [saving, setSaving] = useState(false);
  const value = link.trim();
  const bad = value !== "" && !isMeetingLink(value);
  const removing = room.meeting_url && value === "";

  const submit = async (e) => {
    e.preventDefault();
    if (bad) return;
    setSaving(true);
    setErr(null);
    try {
      await groupsApi.update(room.group_id, { meeting_url: value });
      onSaved();
    } catch (e2) {
      setErr(e2 instanceof ApiError ? (e2.fields ? Object.values(e2.fields).flat().join(" ") : e2.message) : "تعذّر حفظ الرابط.");
      setSaving(false);
    }
  };
  return (
    <Modal size="md" title={`رابط ${groupLabel(room.name)}`} onClose={onClose}>
      <form onSubmit={submit} className="dash-form on-form" noValidate>
        {err && <Banner tone="err">{err}</Banner>}
        <Field label="رابط الاجتماع الثابت" error={bad ? MEETING_LINK_HINT : null}
          hint="أنشئ اجتماعًا متكررًا في Teams أو Zoom أو Meet والصق رابطه هنا. فعّل «غرفة الانتظار» لأمان أعلى.">
          <TextInput ltr type="url" inputMode="url" autoComplete="off" value={link} onChange={(e) => setLink(e.target.value)} placeholder="https://" />
        </Field>
        {removing && <Banner tone="info">حفظ الحقل فارغًا يجعل المجموعة حضورية، وتتوقف تذكيرات حصصها الأونلاين.</Banner>}
        <Btn type="submit" loading={saving} disabled={bad}>حفظ</Btn>
      </form>
    </Modal>
  );
}

const LENGTHS = [45, 60, 90, 120];

function InstantModal({ rooms, lessons, onClose, onReady }) {
  const usable = rooms.filter((r) => isMeetingLink(r.meeting_url));
  const [groupId, setGroupId] = useState(usable[0]?.group_id || "");
  const [minutes, setMinutes] = useState(60);
  const [err, setErr] = useState(null);
  const [saving, setSaving] = useState(false);
  // A lesson of this group that is already running or about to start is the one to use, not a second copy.
  const existing = lessons.find((l) => String(l.group_id) === String(groupId) && (l.state === "live" || l.state === "soon"));

  const submit = async (e) => {
    e.preventDefault();
    setErr(null);
    setSaving(true);
    try {
      const now = new Date();
      const made = await schedulingApi.sessions.create({
        group_id: Number(groupId),
        scheduled_at: now.toISOString(),
        ends_at: new Date(now.getTime() + minutes * 60000).toISOString(),
      });
      await schedulingApi.sessions.open(made.id);
      onReady(made.id);
    } catch (e2) {
      setErr(e2 instanceof ApiError ? e2.message : "تعذّر بدء الحصة.");
      setSaving(false);
    }
  };

  return (
    <Modal size="md" title="حصة فورية" text="تبدأ الآن، ويصل الطلاب إشعار خلال دقيقة." onClose={onClose}>
      {!usable.length ? (
        <p className="field-msg">أضف رابطًا ثابتًا لمجموعة أولًا من «روابط المجموعات».</p>
      ) : (
        <form onSubmit={submit} className="dash-form on-form">
          {err && <Banner tone="err">{err}</Banner>}
          <Field label="المجموعة">
            <select className="inp" value={groupId} onChange={(e) => setGroupId(e.target.value)}>
              {usable.map((r) => <option key={r.group_id} value={r.group_id}>{r.name} — {r.grade}</option>)}
            </select>
          </Field>
          <Field label="المدة">
            <select className="inp" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              {LENGTHS.map((m) => <option key={m} value={m}>{num(m)} دقيقة</option>)}
            </select>
          </Field>
          {existing && <Banner tone="info">لهذه المجموعة حصة {existing.state === "live" ? "شغّالة" : "جاهزة"} الساعة {fmtTime(existing.scheduled_at)}. استخدمها من الصفحة بدل إنشاء ثانية.</Banner>}
          <Btn type="submit" loading={saving} loadingText="جارٍ التجهيز…" disabled={Boolean(existing)}>جهّز الحصة</Btn>
        </form>
      )}
    </Modal>
  );
}

export default function OnlinePage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [modal, setModal] = useState(null);
  const [busy, setBusy] = useState(false);
  const offset = useRef(0);

  const load = useCallback(
    () =>
      schedulingApi
        .onlineHub()
        .then((d) => {
          offset.current = d.now ? new Date(d.now).getTime() - Date.now() : 0;
          setData(d);
          setError(null);
        })
        .catch((e) => setError(e instanceof ApiError ? e.message : "تعذّر تحميل الحصص الأونلاين.")),
    []
  );
  useEffect(() => {
    load();
    // Who joined appears by itself; a hidden tab does not keep asking.
    const t = setInterval(() => document.visibilityState !== "hidden" && load(), REFRESH_MS);
    return () => clearInterval(t);
  }, [load]);

  const fail = (e, text) => setNotice({ tone: "err", text: e instanceof ApiError ? e.message : text });
  const run = async (fn, okText) => {
    setBusy(true);
    setNotice(null);
    try {
      const result = await fn();
      if (okText) setNotice({ tone: "info", text: typeof okText === "function" ? okText(result) : okText });
      await load();
    } catch (e) {
      fail(e, "تعذّر تنفيذ الإجراء.");
    } finally {
      setBusy(false);
    }
  };
  const start = (lesson) => run(() => schedulingApi.sessions.open(lesson.id));

  const lessons = data?.lessons || [];
  const rooms = data?.rooms || [];
  const now = Date.now() + offset.current;
  const running = lessons.filter((l) => l.state === "live");
  const next = lessons.find((l) => l.state === "soon") || lessons.find((l) => l.state === "upcoming");
  const focus = running.length ? running : next ? [next] : [];

  return (
    <>
      <PageHeader infoKey="online" title="الحصص الأونلاين">
        <Btn onClick={() => setModal({ instant: true })} disabled={!data}><Zap size={16} /> حصة فورية</Btn>
      </PageHeader>
      {notice && <Banner tone={notice.tone}>{notice.text}</Banner>}
      {error && <Banner tone="err">{error}</Banner>}
      {!data && !error && <p className="field-msg">جاري التحميل...</p>}
      {data && rooms.length === 0 && <Empty title="لا توجد مجموعات بعد" text="أنشئ مجموعة من «المجموعات والمواعيد»، ثم أضف لها رابط الحصة." />}
      {data && rooms.length > 0 && (
        <>
          {focus.map((l) => (
            <Hero key={lessonKey(l)} lesson={l} offset={offset.current} busy={busy} onStart={start} onEnd={(x) => setModal({ end: x })}
              onMarkJoined={(x) => run(() => schedulingApi.sessions.markJoined(x.id), (r) => `تم تسجيل حضور ${num(r.marked)} طالب.`)} />
          ))}
          {!focus.length && (
            <section className="oh-hero is-empty">
              <div className="oh-hero-main">
                <h2>لا توجد حصص أونلاين قادمة</h2>
                <p>أضف رابطًا ومواعيد أسبوعية لمجموعة، أو ابدأ «حصة فورية».</p>
              </div>
            </section>
          )}
          <Week lessons={lessons} now={now} onStart={start} />
          <Rooms rooms={rooms} onEdit={(room) => setModal({ room })} />
        </>
      )}
      {modal?.room && (
        <RoomLinkModal room={modal.room} onClose={() => setModal(null)}
          onSaved={() => { setModal(null); setNotice({ tone: "info", text: "تم حفظ الرابط." }); load(); }} />
      )}
      {modal?.instant && (
        <InstantModal rooms={rooms} lessons={lessons} onClose={() => setModal(null)}
          onReady={() => { setModal(null); setNotice({ tone: "info", text: "الحصة جاهزة. اضغط «ادخل الحصة» لفتح الاجتماع." }); load(); }} />
      )}
      {modal?.end && (
        <Confirm title="إنهاء الحصة؟" confirmLabel="إنهاء الحصة"
          text="تُغلق الجلسة ويُسجَّل غائبًا كل طالب لم تسجّل حضوره. سجّل حضور من دخل أولًا."
          onClose={() => setModal(null)}
          onConfirm={() => { const id = modal.end.id; setModal(null); run(() => schedulingApi.sessions.close(id), "تم إنهاء الحصة."); }} />
      )}
    </>
  );
}
