import { Fragment, useCallback, useEffect, useState } from "react";
import { Plus, Pencil, Trash2, Send, BarChart3, X, Check, RotateCcw, Copy, ClipboardPaste, ImagePlus, BellRing, Download } from "lucide-react";
import { Field, TextInput, Btn, Banner, Modal } from "../auth/ui.jsx";
import { examsApi } from "../lib/examsApi.js";
import { MAX_QUESTIONS, parseQuestions } from "../lib/examPaste.js";
import { shrinkImage } from "../lib/examImage.js";
import ExamImage from "../components/ExamImage.jsx";
import { ApiError } from "../lib/api.js";
import { useGrades } from "./useGrades.js";
import { useGroups } from "./useGroups.js";
import { Confirm, Empty, MultiSelect, toggleId } from "./common.jsx";
import "./exams.css";

const listOf = (d) => (Array.isArray(d) ? d : d?.results || []);
const blankChoice = (ok = false) => ({ text: "", is_correct: ok });
// `uid` is only the editor's handle on a row (an upload that finishes later must find ITS question).
let lastUid = 0;
const withUid = (q) => ({ ...q, uid: ++lastUid });
const blankQuestion = () => withUid({ text: "", points: 1, image_id: null, choices: [blankChoice(true), blankChoice(), blankChoice(), blankChoice()] });
const trueFalse = () => withUid({ text: "", points: 1, image_id: null, choices: [{ text: "صح", is_correct: true }, { text: "خطأ", is_correct: false }] });
const isUntouched = (q) => !q.text.trim() && !q.image_id && !q.uploading && q.choices.every((c) => !c.text.trim());
const toLocalInput = (iso) => (iso ? new Date(new Date(iso).getTime() - new Date(iso).getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "");
const fromLocalInput = (v) => (v ? new Date(v).toISOString() : null);
const fmt = (iso) => (iso ? new Date(iso).toLocaleString("ar-EG", { dateStyle: "medium", timeStyle: "short" }) : "—");

const REASON = { submitted: "سلّم بنفسه", time: "انتهى الوقت", violations: "أُغلق بسبب مخالفات" };
const VIOLATION = { blur: "ترك الصفحة", hidden: "تبديل التبويب", fullscreen_exit: "خرج من الشاشة الكاملة", copy: "محاولة نسخ", paste: "محاولة لصق", contextmenu: "قائمة النقر الأيمن", print: "طباعة / لقطة شاشة", shortcut: "اختصار ممنوع" };

function QuestionEditor({ q, index, onChange, onRemove, onPickImage, error }) {
  const set = (patch) => onChange({ ...q, ...patch });
  const setChoice = (i, patch) => set({ choices: q.choices.map((c, j) => (j === i ? { ...c, ...patch } : c)) });
  const markCorrect = (i) => set({ choices: q.choices.map((c, j) => ({ ...c, is_correct: j === i })) });
  const removeChoice = (i) => {
    const rest = q.choices.filter((_, j) => j !== i);
    if (!rest.some((c) => c.is_correct) && rest.length) rest[0] = { ...rest[0], is_correct: true };
    set({ choices: rest });
  };
  return (
    <div className="xq">
      <div className="xq-head">
        <b>سؤال {index + 1}</b>
        <label className="xq-points">
          الدرجة
          <input className="inp" type="number" min="1" max="100" value={q.points} onChange={(e) => set({ points: Number(e.target.value) || 1 })} />
        </label>
        <button type="button" className="dash-linkish" onClick={onRemove}>حذف السؤال</button>
      </div>
      <textarea className="inp" rows={2} placeholder="نص السؤال" value={q.text} onChange={(e) => set({ text: e.target.value })} maxLength={1500} />
      {q.image_id ? (
        <div className="xq-img">
          <ExamImage cacheKey={q.image_id} load={() => examsApi.image(q.image_id)} />
          <button type="button" className="dash-linkish" onClick={() => set({ image_id: null })}>حذف الصورة</button>
        </div>
      ) : (
        <label className="xq-upload">
          <ImagePlus size={15} /> {q.uploading ? "جارٍ رفع الصورة…" : "إضافة صورة للسؤال"}
          <input type="file" accept="image/png,image/jpeg,image/webp" disabled={q.uploading}
            onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; if (file) onPickImage(file); }} />
        </label>
      )}
      <div className="xq-choices" role="radiogroup" aria-label="الاختيارات — حدّد الإجابة الصحيحة">
        {q.choices.map((c, i) => (
          <div key={i} className={"xq-choice" + (c.is_correct ? " is-correct" : "")}>
            <button type="button" role="radio" aria-checked={c.is_correct} className="xq-radio" onClick={() => markCorrect(i)} title="الإجابة الصحيحة">
              {c.is_correct && <Check size={13} />}
            </button>
            <input className="inp" placeholder={`الاختيار ${i + 1}`} value={c.text} onChange={(e) => setChoice(i, { text: e.target.value })} maxLength={400} />
            {q.choices.length > 2 && (
              <button type="button" className="xq-x" aria-label="حذف الاختيار" onClick={() => removeChoice(i)}><X size={14} /></button>
            )}
          </div>
        ))}
      </div>
      {q.choices.length < 6 && (
        <button type="button" className="dash-linkish" onClick={() => set({ choices: [...q.choices, blankChoice()] })}>+ اختيار</button>
      )}
      {error && <p className="field-err">{error}</p>}
    </div>
  );
}

const PASTE_EXAMPLE = `1- ما عاصمة مصر؟
أ) الإسكندرية
*ب) القاهرة
ج) أسوان

2- الشمس تشرق من الشرق (صح)`;

function PastePanel({ room, onAdd, onClose }) {
  const [text, setText] = useState("");
  const { questions, errors, ignored } = parseQuestions(text);
  const tooMany = questions.length > room;
  return (
    <div className="xp">
      <b>الصق الأسئلة من Word أو أي مكان</b>
      <p className="xp-help">
        رقّم كل سؤال، واكتب كل اختيار في سطر (أ، ب، ج أو a، b، c). ضع * قبل الإجابة الصحيحة أو اكتب تحتها «الإجابة: ب».
        لسؤال صح/خطأ اكتب (صح) أو (خطأ) بعده. للدرجة: «(درجتان)» أو «الدرجة: 2».
      </p>
      <textarea className="inp" rows={8} dir="auto" placeholder={PASTE_EXAMPLE} value={text} onChange={(e) => setText(e.target.value)} aria-label="الأسئلة الملصوقة" />
      {text.trim() && (
        <div className="xp-result" aria-live="polite">
          <p className="xp-count">جاهز: {questions.length} سؤال{errors.length ? ` • يحتاج تصحيح: ${errors.length}` : ""}</p>
          {errors.slice(0, 8).map((e) => (
            <p key={e.number} className="field-err">سؤال {e.number} «{e.preview}»: {e.message}</p>
          ))}
          {ignored.length > 0 && <p className="xp-help">تم تجاهل عناوين: {ignored.slice(0, 3).join("، ")}</p>}
          {tooMany && <p className="field-err">الحد {MAX_QUESTIONS} سؤال في الامتحان — المتاح الآن {room}.</p>}
        </div>
      )}
      <div className="xp-actions">
        <Btn onClick={() => onAdd(questions)} disabled={!questions.length || errors.length > 0 || tooMany}>
          إضافة {questions.length || ""} للامتحان
        </Btn>
        <Btn variant="ghost" onClick={onClose}>إغلاق</Btn>
      </div>
    </div>
  );
}

function ExamFormModal({ exam, grades, groups, onClose, onSaved }) {
  const [v, setV] = useState({
    title: exam?.title || "", description: exam?.description || "", duration_minutes: exam?.duration_minutes || 30,
    shuffle_questions: exam?.shuffle_questions ?? true, shuffle_choices: exam?.shuffle_choices ?? true,
    allow_back: exam?.allow_back ?? false, reveal_answers: exam?.reveal_answers ?? false,
    max_violations: exam?.max_violations || 3, opens_at: toLocalInput(exam?.opens_at), closes_at: toLocalInput(exam?.closes_at),
  });
  const [gradeIds, setGradeIds] = useState(exam?.grade_ids || []);
  const [groupIds, setGroupIds] = useState(exam?.group_ids || []);
  const [qs, setQs] = useState(() => (exam?.questions?.length ? exam.questions.map((q) => withUid({ text: q.text, points: q.points, image_id: q.image_id ?? null, choices: q.choices.map((c) => ({ text: c.text, is_correct: c.is_correct })) })) : [blankQuestion()]));
  const [pasting, setPasting] = useState(false);
  const uploading = qs.some((q) => q.uploading);
  const patch = (uid, change) => setQs((l) => l.map((x) => (x.uid === uid ? { ...x, ...change } : x)));
  const [err, setErr] = useState(null);
  const [saving, setSaving] = useState(false);
  const gradeName = Object.fromEntries(grades.map((g) => [g.id, g.name]));
  const set = (k) => (e) => setV((s) => ({ ...s, [k]: e?.target ? (e.target.type === "checkbox" ? e.target.checked : e.target.value) : e }));

  const pickImage = async (uid, file) => {
    setErr(null);
    patch(uid, { uploading: true });
    try {
      const { id } = await examsApi.uploadImage(await shrinkImage(file));
      patch(uid, { image_id: id, uploading: false });
    } catch (e) {
      patch(uid, { uploading: false });
      setErr(e instanceof ApiError ? [e.fields?.file].flat().filter(Boolean).join(" ") || e.message : "تعذّر رفع الصورة.");
    }
  };

  const addPasted = (found) => {
    // The empty starter question is replaced, not left behind.
    setQs((l) => [...l.filter((q) => !isUntouched(q)), ...found.map((q) => withUid({ ...q, image_id: null }))]);
    setPasting(false);
  };

  const save = async () => {
    setErr(null);
    for (const [i, q] of qs.entries()) {
      if (!q.text.trim()) return setErr(`اكتب نص السؤال ${i + 1}.`);
      if (q.choices.some((c) => !c.text.trim())) return setErr(`املأ كل اختيارات السؤال ${i + 1}.`);
    }
    if (!v.title.trim()) return setErr("اكتب عنوان الامتحان.");
    setSaving(true);
    try {
      const body = {
        ...v, title: v.title.trim(), duration_minutes: Number(v.duration_minutes), max_violations: Number(v.max_violations),
        opens_at: fromLocalInput(v.opens_at), closes_at: fromLocalInput(v.closes_at),
        grade_ids: gradeIds, group_ids: groupIds, enrollment_ids: exam?.enrollment_ids || [],
        questions: qs.map((q) => ({ text: q.text, points: q.points, image_id: q.image_id, choices: q.choices })),
      };
      const saved = exam ? await examsApi.update(exam.id, body) : await examsApi.create(body);
      onSaved(saved);
    } catch (e) {
      const f = e instanceof ApiError ? e.fields : null;
      setErr(f ? Object.values(f).flat().join(" ") : e instanceof ApiError ? e.message : "تعذّر الحفظ.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal size="lg" title={exam ? "تعديل الامتحان" : "امتحان جديد"} onClose={onClose}
      footer={<><Btn variant="ghost" onClick={onClose}>إلغاء</Btn><Btn onClick={save} loading={saving} disabled={uploading}>حفظ</Btn></>}>
      {err && <Banner tone="err">{err}</Banner>}
      {exam?.isCopy && <Banner tone="ok">هذه نسخة جديدة كمسودة. اختر الصف أو المجموعة والمواعيد، احفظ، ثم اضغط «نشر».</Banner>}
      <div className="xf-grid">
        <Field label="عنوان الامتحان" className="form-wide"><TextInput value={v.title} onChange={set("title")} /></Field>
        <Field label="المدة (بالدقائق)"><input className="inp" type="number" min="1" max="300" value={v.duration_minutes} onChange={set("duration_minutes")} /></Field>
        <Field label="عدد التحذيرات قبل إغلاق الامتحان"><input className="inp" type="number" min="1" max="10" value={v.max_violations} onChange={set("max_violations")} /></Field>
        <Field label="يفتح في (اختياري)"><input className="inp" type="datetime-local" value={v.opens_at} onChange={set("opens_at")} /></Field>
        <Field label="يُغلق في (اختياري)"><input className="inp" type="datetime-local" value={v.closes_at} onChange={set("closes_at")} /></Field>
      </div>

      <div className="audience-row">
        <Field label="الصفوف المستهدفة">
          <MultiSelect label="الصفوف" items={grades.map((g) => ({ id: g.id, name: g.name }))} selected={gradeIds}
            onToggle={(id) => setGradeIds((l) => toggleId(l, id))} onClear={() => setGradeIds([])} placeholder="اختر الصف…" searchPlaceholder="ابحث عن صف…" />
        </Field>
        <Field label="المجموعات المستهدفة">
          <MultiSelect label="المجموعات" items={groups.map((g) => ({ id: g.id, name: g.name, hint: gradeName[g.grade_id] }))} selected={groupIds}
            onToggle={(id) => setGroupIds((l) => toggleId(l, id))} onClear={() => setGroupIds([])} placeholder="اختر المجموعة…" searchPlaceholder="ابحث عن مجموعة…" />
        </Field>
      </div>

      <fieldset className="xf-opts">
        <legend>إعدادات منع الغش</legend>
        <label><input type="checkbox" checked={v.shuffle_questions} onChange={set("shuffle_questions")} /> ترتيب الأسئلة مختلف لكل طالب</label>
        <label><input type="checkbox" checked={v.shuffle_choices} onChange={set("shuffle_choices")} /> ترتيب الاختيارات مختلف لكل طالب</label>
        <label><input type="checkbox" checked={!v.allow_back} onChange={(e) => setV((s) => ({ ...s, allow_back: !e.target.checked }))} /> لا يمكن الرجوع لسؤال سابق</label>
        <label><input type="checkbox" checked={v.reveal_answers} onChange={set("reveal_answers")} /> يرى الطالب الإجابات الصحيحة بعد التسليم</label>
      </fieldset>

      <div className="xq-list">
        {qs.map((q, i) => (
          <QuestionEditor key={q.uid} q={q} index={i} onChange={(nq) => patch(q.uid, nq)} onPickImage={(file) => pickImage(q.uid, file)}
            onRemove={() => setQs((l) => (l.length > 1 ? l.filter((x) => x.uid !== q.uid) : l))} />
        ))}
      </div>
      <div className="xq-add">
        <Btn variant="ghost" onClick={() => setQs((l) => [...l, blankQuestion()])}><Plus size={15} /> سؤال اختيار من متعدد</Btn>
        <Btn variant="ghost" onClick={() => setQs((l) => [...l, trueFalse()])}><Plus size={15} /> سؤال صح / خطأ</Btn>
        <Btn variant="ghost" onClick={() => setPasting(true)}><ClipboardPaste size={15} /> لصق أسئلة جاهزة</Btn>
      </div>
      {pasting && <PastePanel room={MAX_QUESTIONS - qs.filter((q) => !isUntouched(q)).length} onAdd={addPasted} onClose={() => setPasting(false)} />}
    </Modal>
  );
}

const pct = (n) => Number(n ?? 0).toLocaleString("ar-EG", { maximumFractionDigits: 1 });

function AttemptLine({ a }) {
  return (
    <div className="xr-attempt">
      <b>المحاولة {pct(a.number)}</b>
      <span>
        {a.status === "finished" ? `${pct(a.score)}/${pct(a.max_score)} (${pct(a.percent)}٪) • ${REASON[a.end_reason] || ""}` : "جارية الآن"}
      </span>
      <span>{a.violations ? `${pct(a.violations)} مخالفة` : "بلا مخالفات"}</span>
      {a.violations > 0 && (
        <span className="xr-log">
          {(a.violation_log || []).map((x, i) => <span key={i} className="chip-s">{VIOLATION[x.type] || x.type} • {fmt(x.at)}</span>)}
        </span>
      )}
    </div>
  );
}

function Analysis({ examId }) {
  const [data, setData] = useState(null);
  const [byDifficulty, setByDifficulty] = useState(true);
  useEffect(() => { examsApi.analysis(examId).then(setData).catch(() => setData({ error: true })); }, [examId]);
  if (!data) return <p>جارٍ التحميل…</p>;
  if (data.error) return <Banner tone="err">تعذّر تحميل التحليل.</Banner>;
  if (!data.students) return <p className="xr-sum">لا توجد إجابات مُسلَّمة بعد.</p>;
  const rows = byDifficulty ? [...data.questions].sort((a, b) => a.correct_percent - b.correct_percent) : data.questions;
  const share = (n) => Math.round((100 * n) / data.students);
  return (
    <>
      <div className="xa-head">
        <p className="xr-sum">من محاولة {pct(data.students)} طالب (أعلى محاولة لكل طالب)</p>
        <label className="xa-sort"><input type="checkbox" checked={byDifficulty} onChange={(e) => setByDifficulty(e.target.checked)} /> الأكثر خطأً أولًا</label>
      </div>
      <div className="xq-list">
        {rows.map((q) => (
          <div className="xq" key={q.id}>
            <div className="xq-head">
              <b>سؤال {pct(q.number)}</b>
              <span className={"chip-s " + (q.correct_percent < 50 ? "bad" : q.correct_percent < 75 ? "warn" : "is-ok")}>{pct(q.correct_percent)}٪ أجابوا صح</span>
            </div>
            <p className="xa-text">{q.text}</p>
            {q.image_id && <ExamImage cacheKey={q.image_id} load={() => examsApi.image(q.image_id)} />}
            {q.choices.map((c, i) => (
              <div key={i} className={"xa-choice" + (c.is_correct ? " is-right" : "")}>
                <i style={{ inlineSize: `${share(c.count)}%` }} />
                <span>{c.is_correct && <Check size={13} aria-label="الإجابة الصحيحة" />} {c.text}</span>
                <b>{pct(c.count)} ({pct(share(c.count))}٪)</b>
              </div>
            ))}
            {q.skipped > 0 && <p className="xa-skip">لم يُجب: {pct(q.skipped)}</p>}
          </div>
        ))}
      </div>
    </>
  );
}

const REMIND_EVERY_MS = 6 * 60 * 60 * 1000;

function ResultsModal({ exam, onClose }) {
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);
  const [ask, setAsk] = useState(null);
  const [notice, setNotice] = useState(null);
  const [tab, setTab] = useState("students");
  const [busy, setBusy] = useState(null);
  const load = useCallback(() => examsApi.results(exam.id).then(setData).catch(() => setData({ results: [], error: true })), [exam.id]);
  useEffect(() => { load(); }, [load]);

  const reopen = async (r) => {
    setAsk(null);
    try {
      const res = await examsApi.reopen(exam.id, r.enrollment_id);
      setNotice({ tone: "ok", text: res.already ? `الامتحان مفتوح لـ ${r.name} بالفعل.` : `أُعيد فتح الامتحان لـ ${r.name} وتم إشعاره. تُحتسب له أعلى درجة بين محاولاته.` });
      load();
    } catch (e) {
      setNotice({ tone: "err", text: e instanceof ApiError ? e.message : "تعذّرت إعادة الفتح." });
    }
  };

  const remind = async () => {
    setAsk(null);
    setBusy("remind");
    try {
      const res = await examsApi.remind(exam.id);
      setNotice({ tone: "ok", text: `تم تذكير ${res.notified} طالب (ويصل ولي الأمر إشعار أيضًا إن كان مفعّلًا).` });
      load();
    } catch (e) {
      setNotice({ tone: "err", text: e instanceof ApiError ? e.message : "تعذّر إرسال التذكير." });
    } finally { setBusy(null); }
  };

  const download = async () => {
    setBusy("export");
    try {
      const url = URL.createObjectURL(await examsApi.exportResults(exam.id));
      const a = document.createElement("a");
      a.href = url;
      a.download = `نتائج ${exam.title.replace(/[\\/:*?"<>|]/g, " ")}.xlsx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (e) {
      setNotice({ tone: "err", text: e instanceof ApiError ? e.message : "تعذّر تصدير الملف." });
    } finally { setBusy(null); }
  };

  const remindedLately = data?.reminded_at && Date.now() - new Date(data.reminded_at).getTime() < REMIND_EVERY_MS;

  return (
    <Modal size="lg" title={`نتائج: ${exam.title}`} onClose={onClose}>
      {!data && <p>جارٍ التحميل…</p>}
      {data?.error && <Banner tone="err">تعذّر تحميل النتائج.</Banner>}
      {notice && <Banner tone={notice.tone}>{notice.text}</Banner>}
      {data && !data.error && (
        <div className="xr-tools">
          <div className="ch-tabs" role="tablist">
            <button type="button" role="tab" aria-selected={tab === "students"} className={"ch-tab" + (tab === "students" ? " is-on" : "")} onClick={() => setTab("students")}>الطلاب</button>
            <button type="button" role="tab" aria-selected={tab === "questions"} className={"ch-tab" + (tab === "questions" ? " is-on" : "")} onClick={() => setTab("questions")}>تحليل الأسئلة</button>
          </div>
          <div className="xt-actions">
            {data.is_open && data.not_started > 0 && (
              <Btn variant="ghost" loading={busy === "remind"} disabled={remindedLately} onClick={() => setAsk({ remind: true })}>
                <BellRing size={14} /> {remindedLately ? `تم التذكير ${fmt(data.reminded_at)}` : `ذكّر من لم يبدأ (${pct(data.not_started)})`}
              </Btn>
            )}
            <Btn variant="ghost" loading={busy === "export"} onClick={download}><Download size={14} /> تصدير Excel</Btn>
          </div>
        </div>
      )}
      {data && !data.error && tab === "questions" && <Analysis examId={exam.id} />}
      {data && !data.error && tab === "students" && (
        <>
          <p className="xr-sum">أنهى {pct(data.finished)} من {pct(data.total)}{data.average_percent != null && <> • المتوسط {pct(data.average_percent)}٪</>} • الدرجة المحسوبة لكل طالب هي أعلى محاولة</p>
          <div className="xr-wrap">
            <table className="xr-table">
              <thead><tr><th>الطالب</th><th>الحالة</th><th>أعلى درجة</th><th>المحاولات</th><th>المخالفات</th><th>إجراء</th></tr></thead>
              <tbody>
                {data.results.map((r) => {
                  const last = r.attempts[r.attempts.length - 1];
                  return (
                    <Fragment key={r.enrollment_id}>
                      <tr>
                        <td>{r.name}</td>
                        <td>
                          {r.status === "not_started" ? "لم يبدأ" : r.status === "in_progress" ? "جارٍ الآن" : (
                            <span className={"chip-s " + (last.end_reason === "violations" ? "bad" : "")}>{REASON[last.end_reason]}</span>
                          )}
                        </td>
                        <td>{r.percent != null ? `${pct(r.score)}/${pct(r.max_score)} (${pct(r.percent)}٪)` : "—"}</td>
                        <td>{r.attempt_count ? <button className="dash-linkish" onClick={() => setOpen(open === r.enrollment_id ? null : r.enrollment_id)}>{pct(r.attempt_count)}</button> : "٠"}</td>
                        <td>{r.violations ? pct(r.violations) : "٠"}</td>
                        <td>
                          {r.reopened ? <span className="chip-s warn">مفتوح له</span>
                            : r.can_reopen ? <button className="mini-btn" onClick={() => setAsk(r)}><RotateCcw size={13} /> إعادة فتح</button> : null}
                        </td>
                      </tr>
                      {open === r.enrollment_id && (
                        <tr><td colSpan={6} className="xr-attempts">{r.attempts.map((a) => <AttemptLine key={a.number} a={a} />)}</td></tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
      {ask?.remind && (
        <Confirm title="تذكير الطلاب" confirmLabel="إرسال التذكير"
          text={`سيصل إشعار إلى ${data.not_started} طالب لم يبدأوا الامتحان بعد، وإلى أولياء أمورهم.`}
          onClose={() => setAsk(null)} onConfirm={remind} />
      )}
      {ask && !ask.remind && (
        <Confirm title="إعادة فتح الامتحان" confirmLabel="إعادة الفتح"
          text={`سيحصل «${ask.name}» على محاولة جديدة ويصله إشعار. تبقى محاولته السابقة محفوظة، وتُحتسب له أعلى درجة بين محاولاته.`}
          onClose={() => setAsk(null)} onConfirm={() => reopen(ask)} />
      )}
    </Modal>
  );
}

export default function ExamsTab() {
  const { grades } = useGrades();
  const { groups } = useGroups();
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState(null);
  const [form, setForm] = useState(null);
  const [results, setResults] = useState(null);
  const [del, setDel] = useState(null);
  const [notice, setNotice] = useState(null);

  const load = () => examsApi.list().then((d) => setRows(listOf(d))).catch(() => setErr("تعذّر تحميل الامتحانات."));
  useEffect(() => { load(); }, []);

  const edit = async (row) => {
    try { setForm(await examsApi.get(row.id)); } catch { setNotice({ tone: "err", text: "تعذّر فتح الامتحان." }); }
  };
  const copy = async (row) => {
    try {
      const made = await examsApi.duplicate(row.id);
      await load();
      setNotice({ tone: "ok", text: `تم إنشاء «${made.title}» كمسودة.` });
      setForm({ ...made, isCopy: true });
    } catch (e) { setNotice({ tone: "err", text: e instanceof ApiError ? e.message : "تعذّر نسخ الامتحان." }); }
  };
  const publish = async (row) => {
    try {
      const r = await examsApi.publish(row.id);
      setNotice({ tone: "ok", text: `تم نشر الامتحان وإشعار ${r.notified} طالب.` });
      load();
    } catch (e) { setNotice({ tone: "err", text: e instanceof ApiError ? e.message : "تعذّر النشر." }); }
  };

  return (
    <>
      <div className="xt-head">
        <p className="xt-sub">أنشئ امتحانًا بأسئلة اختيار من متعدد أو صح/خطأ، وحدّد الصف أو المجموعة. التصحيح تلقائي والوقت يحسبه الخادم.</p>
        <Btn onClick={() => setForm("add")}><Plus size={16} /> امتحان جديد</Btn>
      </div>
      {notice && <Banner tone={notice.tone}>{notice.text}</Banner>}
      {err && <Banner tone="err">{err}</Banner>}
      {rows && rows.length === 0 && <Empty title="لا توجد امتحانات بعد" text="اضغط «امتحان جديد» لإنشاء أول امتحان." />}
      <div className="xt-list">
        {(rows || []).map((r) => (
          <div className="xt-card" key={r.id}>
            <div className="xt-main">
              <b>{r.title}</b>
              <span>{r.question_count} سؤال • {r.duration_minutes} دقيقة • {r.attempt_count} محاولة</span>
              <span className={"chip-s " + (r.published_at ? "is-ok" : "")}>{r.published_at ? "منشور" : "مسودة"}</span>
            </div>
            <div className="xt-actions">
              {!r.published_at && <Btn variant="ghost" onClick={() => publish(r)}><Send size={14} /> نشر</Btn>}
              {r.attempt_count === 0 && <Btn variant="ghost" onClick={() => edit(r)}><Pencil size={14} /> تعديل</Btn>}
              {r.published_at && <Btn variant="ghost" onClick={() => setResults(r)}><BarChart3 size={14} /> النتائج</Btn>}
              <Btn variant="ghost" onClick={() => copy(r)}><Copy size={14} /> نسخ</Btn>
              <Btn variant="ghost" onClick={() => setDel(r)} aria-label="حذف الامتحان"><Trash2 size={14} /></Btn>
            </div>
          </div>
        ))}
      </div>
      {form && <ExamFormModal exam={form === "add" ? null : form} grades={grades} groups={groups} onClose={() => setForm(null)}
        onSaved={() => { setForm(null); load(); }} />}
      {results && <ResultsModal exam={results} onClose={() => setResults(null)} />}
      {del && <Confirm title="حذف الامتحان" text={`سيتم حذف «${del.title}» ونتائج الطلاب نهائيًا.`} confirmLabel="حذف" danger
        onClose={() => setDel(null)} onConfirm={async () => { await examsApi.remove(del.id).catch(() => {}); setDel(null); load(); }} />}
    </>
  );
}
