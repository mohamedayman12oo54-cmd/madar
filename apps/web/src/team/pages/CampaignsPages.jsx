// Launch campaigns in the Control Center: publish a public link, accept the first N teachers, reward them with
// free days. Every rule (capacity, reward, who is accepted) is enforced by the server; this file only draws what
// the API returns and sends the team's choices.
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Ban, Check, Copy, Download, ExternalLink, Gift, Megaphone, Pause, Pencil, Play, Plus, RefreshCw, Share2, Square, Trash2, X } from "lucide-react";
import { Btn, Field, Modal, TextInput } from "../../auth/ui.jsx";
import QrImage from "../../components/QrImage.jsx";
import { controlApi } from "../../lib/controlApi.js";
import {
  APPLICATION_STATUS, DEFAULT_CLOSED_MESSAGE, DEFAULT_SUCCESS_MESSAGE, DEFAULT_SUCCESS_TITLE, FIELD_DEFS, FIELD_MODES,
  PLACEHOLDERS, PUBLIC_STATE, STATUS, campaignUrl, fromLocalInput, renderMessage, toLocalInput, validateCampaign, whatsappUrl,
} from "../../lib/campaigns.js";
import {
  Async, Card, Confirm, DataTable, EmptyState, KV, PageHead, Pager, SearchBox, Select, StatusBadge, ago, dt, errText,
  fieldErrors, num, opts, useAction, useApi, useCan, useDebounce, useFilters, useToast,
} from "../kit.jsx";
import "./campaigns.css";

const STATUS_OPTS = opts(Object.fromEntries(Object.entries(STATUS).map(([k, v]) => [k, v[0]])));
const APP_STATUS_OPTS = opts(Object.fromEntries(Object.entries(APPLICATION_STATUS).map(([k, v]) => [k, v[0]])));

const EMPTY = {
  title: "", description: "", capacity: 100, reward_days: 30, reward_tiers: [], show_remaining: true,
  extra_fields: { subject: "required", stage: "optional", students_count: "optional", city: "optional", notes: "off" },
  opens_at: "", closes_at: "",
  success_title: DEFAULT_SUCCESS_TITLE, success_message: DEFAULT_SUCCESS_MESSAGE, closed_message: DEFAULT_CLOSED_MESSAGE,
};

function Seats({ c }) {
  const pct = c.capacity ? Math.min(100, (c.taken / c.capacity) * 100) : 0;
  return (
    <div className="cmp-prog" title={`${c.taken} من ${c.capacity}`}>
      <div className="cmp-prog-top">
        <b>{num(c.taken)}</b> / {num(c.capacity)}
      </div>
      <div className="cmp-prog-bar" role="progressbar" aria-valuemin={0} aria-valuemax={c.capacity} aria-valuenow={c.taken} aria-label="المقاعد المحجوزة">
        <i style={{ width: `${pct}%` }} className={pct >= 100 ? "full" : ""} />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ list */
export function CampaignsPage() {
  const can = useCan();
  const nav = useNavigate();
  const [f, set, setPage] = useFilters({ search: "", status: "" });
  const search = useDebounce(f.search);
  const params = { ...f, search };
  const api = useApi(() => controlApi.campaigns(params), [JSON.stringify(params)]);
  const [creating, setCreating] = useState(false);
  return (
    <>
      <PageHead
        title="الحملات"
        desc="أنشئ رابط تسجيل للمعلّمين، حدّد عدد المقاعد والهدية (أيام مجانية)، وتابع من سجّل. الرابط يعمل لأول من يسجّل حتى اكتمال العدد."
        crumbs={[{ label: "العمليات التجارية" }, { label: "الحملات" }]}
      >
        {can("campaigns.manage") && (
          <Btn onClick={() => setCreating(true)}>
            <Plus size={16} /> حملة جديدة
          </Btn>
        )}
      </PageHead>
      <Card pad={false}>
        <div className="cc-tools">
          <SearchBox value={f.search} onChange={(v) => set({ search: v })} placeholder="ابحث بعنوان الحملة…" />
          <Select label="الحالة" value={f.status} onChange={(v) => set({ status: v })} options={STATUS_OPTS} />
        </div>
        <Async api={api}>
          {(d) => (
            <>
              <DataTable
                rows={d.results}
                onRow={(c) => nav(`/team/campaigns/${c.id}`)}
                empty={<EmptyState icon={Megaphone} title="لا توجد حملات بعد" text={can("campaigns.manage") ? "ابدأ بإنشاء حملتك الأولى ثم انشر رابطها في إعلاناتك." : undefined} />}
                columns={[
                  { key: "title", label: "الحملة", render: (c) => (<><div className="strong">{c.title}</div><div className="sub">أُنشئت {ago(c.created_at)}</div></>) },
                  { key: "status", label: "الحالة", render: (c) => (<><StatusBadge map={STATUS} value={c.status} /> {c.status === "active" && c.public_state !== "open" && <StatusBadge map={PUBLIC_STATE} value={c.public_state} />}</>) },
                  { key: "seats", label: "المقاعد", render: (c) => <Seats c={c} /> },
                  { key: "reward", label: "الهدية", render: (c) => `${num(c.reward_days)} يومًا${c.reward_tiers.length ? " + شرائح" : ""}` },
                  { key: "granted", label: "مُفعّل", render: (c) => num(c.granted) },
                  { key: "reserved", label: "بانتظار الحساب", render: (c) => num(c.reserved) },
                ]}
              />
              <Pager page={d.page} pages={d.pages} count={d.count} onPage={setPage} />
            </>
          )}
        </Async>
      </Card>
      {creating && <CampaignForm onClose={() => setCreating(false)} onSaved={(c) => nav(`/team/campaigns/${c.id}`)} />}
    </>
  );
}

/* ------------------------------------------------------------------ create / edit */
function CampaignForm({ campaign, onClose, onSaved }) {
  const [form, setForm] = useState(() =>
    campaign
      ? { ...EMPTY, ...campaign, opens_at: toLocalInput(campaign.opens_at), closes_at: toLocalInput(campaign.closes_at), reward_tiers: campaign.reward_tiers.map((t) => ({ ...t })) }
      : EMPTY
  );
  const [errs, setErrs] = useState({});
  const [run, busy] = useAction();
  const put = (k) => (e) => setForm((s) => ({ ...s, [k]: e.target.value }));
  const mode = (key) => (e) => setForm((s) => ({ ...s, extra_fields: { ...s.extra_fields, [key]: e.target.value } }));
  const tier = (i, k) => (e) => setForm((s) => ({ ...s, reward_tiers: s.reward_tiers.map((t, j) => (j === i ? { ...t, [k]: e.target.value } : t)) }));

  const save = () =>
    run(async () => {
      const tiers = form.reward_tiers.map((t) => ({ min_students: Number(t.min_students), days: Number(t.days) }));
      const body = {
        title: form.title.trim(), description: form.description.trim(), capacity: Number(form.capacity), reward_days: Number(form.reward_days),
        reward_tiers: tiers, extra_fields: form.extra_fields, show_remaining: form.show_remaining,
        opens_at: fromLocalInput(form.opens_at), closes_at: fromLocalInput(form.closes_at),
        success_title: form.success_title.trim(), success_message: form.success_message.trim(), closed_message: form.closed_message.trim(),
      };
      const local = validateCampaign({ ...body, opens_at: form.opens_at, closes_at: form.closes_at });
      setErrs(local);
      if (Object.keys(local).length) return false;
      try {
        const saved = await (campaign ? controlApi.updateCampaign(campaign.id, body) : controlApi.createCampaign(body));
        onClose();
        onSaved(saved);
      } catch (e) {
        setErrs(fieldErrors(e));
        throw e;
      }
    }, "تم حفظ الحملة");

  const sample = renderMessage(form.success_message, { name: "أحمد", days: form.reward_days || 0, campaign: form.title.trim() || "اسم الحملة" });
  return (
    <Modal
      size="lg"
      title={campaign ? "تعديل الحملة" : "حملة جديدة"}
      onClose={onClose}
      footer={<><Btn variant="ghost" onClick={onClose}>إلغاء</Btn><Btn loading={busy} loadingText="جارٍ الحفظ…" onClick={save}>{campaign ? "حفظ التعديلات" : "إنشاء الحملة"}</Btn></>}
    >
      <div className="cmp-form">
        <section>
          <h3>العرض</h3>
          <Field label="عنوان الحملة" required error={errs.title}><TextInput value={form.title} onChange={put("title")} maxLength={140} placeholder="مثال: عرض الإطلاق — أول 100 معلّم" /></Field>
          <Field label="وصف العرض" hint="يظهر في أعلى صفحة التسجيل تحت العنوان." error={errs.description}>
            <textarea className="inp" rows={3} maxLength={1500} value={form.description} onChange={put("description")} />
          </Field>
          <div className="cmp-row">
            <Field label="عدد المعلّمين المقبولين" required error={errs.capacity} hint="بعد اكتماله يُغلق الرابط تلقائيًا."><TextInput ltr inputMode="numeric" value={form.capacity} onChange={put("capacity")} maxLength={6} /></Field>
            <Field label="الهدية: أيام مجانية" required error={errs.reward_days} hint="بكل المزايا وبلا حد للطلاب."><TextInput ltr inputMode="numeric" value={form.reward_days} onChange={put("reward_days")} maxLength={3} /></Field>
          </div>
        </section>

        <section>
          <h3>هدية أكبر حسب عدد الطلاب <small>اختياري</small></h3>
          <p className="cmp-note">يحصل المعلّم الأكبر على أيام أكثر. تحتاج حقل «عدد الطلاب» مفعّلًا أدناه.</p>
          {form.reward_tiers.map((t, i) => (
            <div className="cmp-tier" key={i}>
              <span>من</span>
              <TextInput ltr inputMode="numeric" aria-label={`الحد الأدنى للطلاب في الشريحة ${i + 1}`} value={t.min_students} onChange={tier(i, "min_students")} maxLength={6} />
              <span>طالب → </span>
              <TextInput ltr inputMode="numeric" aria-label={`الأيام في الشريحة ${i + 1}`} value={t.days} onChange={tier(i, "days")} maxLength={3} />
              <span>يومًا</span>
              <Btn variant="ghost" aria-label="حذف الشريحة" onClick={() => setForm((s) => ({ ...s, reward_tiers: s.reward_tiers.filter((_, j) => j !== i) }))}><X size={15} /></Btn>
            </div>
          ))}
          {errs.reward_tiers && <p className="cmp-err" role="alert">{errs.reward_tiers}</p>}
          {form.reward_tiers.length < 5 && (
            <Btn variant="secondary" onClick={() => setForm((s) => ({ ...s, reward_tiers: [...s.reward_tiers, { min_students: "", days: "" }] }))}><Plus size={15} /> إضافة شريحة</Btn>
          )}
        </section>

        <section>
          <h3>بيانات الفورم</h3>
          <p className="cmp-note">الاسم والهاتف والبريد مطلوبة دائمًا (بها يُربط العرض بحساب المعلّم). اختر ما تريد سؤاله بعد ذلك:</p>
          <div className="cmp-modes">
            {FIELD_DEFS.map((d) => (
              <label key={d.key} className="cc-field">
                <span>{d.label}</span>
                <select className="cc-select" value={form.extra_fields[d.key] || "off"} onChange={mode(d.key)}>
                  {Object.entries(FIELD_MODES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </select>
              </label>
            ))}
          </div>
          <label className="cmp-check"><input type="checkbox" checked={form.show_remaining} onChange={(e) => setForm((s) => ({ ...s, show_remaining: e.target.checked }))} /> أعرض عدد المقاعد المتبقية للزائر (يزيد الإلحاح)</label>
        </section>

        <section>
          <h3>الجدولة <small>اختياري</small></h3>
          <div className="cmp-row">
            <Field label="يبدأ في" error={errs.opens_at}><input type="datetime-local" className="inp" value={form.opens_at} onChange={put("opens_at")} /></Field>
            <Field label="ينتهي في" error={errs.closes_at}><input type="datetime-local" className="inp" value={form.closes_at} onChange={put("closes_at")} /></Field>
          </div>
        </section>

        <section>
          <h3>الرسائل التي يقرؤها المعلّم</h3>
          <Field label="عنوان رسالة النجاح" required error={errs.success_title}><TextInput value={form.success_title} onChange={put("success_title")} maxLength={120} /></Field>
          <Field label="رسالة النجاح" required error={errs.success_message} hint={`تظهر بعد إتمام التسجيل. يمكنك استخدام: ${PLACEHOLDERS.join("  ")}`}>
            <textarea className="inp" rows={4} maxLength={1000} value={form.success_message} onChange={put("success_message")} />
          </Field>
          <div className="cmp-preview" aria-live="polite"><small>معاينة</small><p>{sample}</p></div>
          <Field label="رسالة اكتمال العدد / انتهاء العرض" error={errs.closed_message}>
            <textarea className="inp" rows={2} maxLength={500} value={form.closed_message} onChange={put("closed_message")} />
          </Field>
        </section>
      </div>
    </Modal>
  );
}

/* ------------------------------------------------------------------ detail */
export function CampaignDetailPage() {
  const { id } = useParams();
  const api = useApi(() => controlApi.campaign(id), [id]);
  return (
    <Async api={api} rows={8}>
      {(c) => <CampaignBody key={c.id} c={c} reload={api.reload} />}
    </Async>
  );
}

function CampaignBody({ c, reload }) {
  const can = useCan();
  const toast = useToast();
  const nav = useNavigate();
  const manage = can("campaigns.manage");
  const [edit, setEdit] = useState(false);
  const [confirm, setConfirm] = useState(null); // "close" | "rotate" | "delete"
  const url = campaignUrl(window.location.origin, c.token);
  const live = c.status === "active";

  const setStatus = async (status, ok) => {
    try {
      await controlApi.setCampaignStatus(c.id, status);
      toast(ok);
      reload();
    } catch (e) {
      toast(errText(e), "err");
    }
  };
  const share = `${c.title}\n${c.reward_days} يومًا مجانيًا بكل مزايا مدار للمعلّمين، والمقاعد محدودة.\n${url}`;

  return (
    <>
      <PageHead title={c.title} desc={c.description || undefined} crumbs={[{ label: "الحملات", to: "/team/campaigns" }, { label: c.title }]}>
        <StatusBadge map={STATUS} value={c.status} />
        {manage && c.status === "draft" && <Btn onClick={() => setStatus("active", "نُشرت الحملة")}><Play size={15} /> نشر الحملة</Btn>}
        {manage && c.status === "active" && <Btn variant="secondary" onClick={() => setStatus("paused", "أُوقفت الحملة مؤقتًا")}><Pause size={15} /> إيقاف مؤقت</Btn>}
        {manage && c.status === "paused" && <Btn onClick={() => setStatus("active", "استؤنفت الحملة")}><Play size={15} /> استئناف</Btn>}
        {manage && (c.status === "active" || c.status === "paused") && <Btn variant="secondary" onClick={() => setConfirm("close")}><Square size={14} /> إغلاق</Btn>}
        {manage && c.status === "closed" && <Btn variant="secondary" onClick={() => setStatus("active", "أُعيد فتح الحملة")}><Play size={15} /> إعادة فتح</Btn>}
        {manage && <Btn variant="secondary" onClick={() => setEdit(true)}><Pencil size={14} /> تعديل</Btn>}
        {manage && c.status === "draft" && c.taken + c.cancelled === 0 && <Btn variant="ghost" onClick={() => setConfirm("delete")} aria-label="حذف الحملة"><Trash2 size={15} /></Btn>}
      </PageHead>

      <div className="cc-grid c21 cmp-top">
        <Card title="رابط التسجيل" sub={live ? "الرابط يعمل الآن. شاركه في إعلاناتك." : "الرابط لا يستقبل تسجيلات حاليًا — انشر الحملة أولًا."}>
          <div className={"cmp-link" + (live ? "" : " off")}>
            <input className="cc-input" dir="ltr" readOnly value={url} aria-label="رابط التسجيل" onFocus={(e) => e.target.select()} />
            <CopyBtn text={url} />
          </div>
          <div className="cc-actions cmp-share">
            <a className="abtn abtn-secondary" href={whatsappUrl(share)} target="_blank" rel="noopener noreferrer"><Share2 size={15} /> مشاركة واتساب</a>
            <a className="abtn abtn-secondary" href={url} target="_blank" rel="noopener noreferrer"><ExternalLink size={15} /> فتح الصفحة</a>
            {manage && <Btn variant="ghost" onClick={() => setConfirm("rotate")}><RefreshCw size={14} /> رابط جديد</Btn>}
          </div>
          {manage && <p className="cmp-note">«رابط جديد» يُبطل الرابط الحالي فورًا (مفيد لو تسرّب لجهة غير مقصودة). من سجّلوا بالفعل لا يتأثرون.</p>}
        </Card>
        <Card title="رمز QR" sub="للمطبوعات والبوسترات">
          <div className="cmp-qr"><QrImage text={url} size={190} alt="رمز QR لرابط الحملة" fallback={<span className="sub">جارٍ التوليد…</span>} /></div>
        </Card>
      </div>

      <Stats c={c} />

      <div className="cc-grid c2">
        <Card title="إعدادات الحملة">
          <KV items={[
            ["حالة الرابط للزائر", <StatusBadge key="s" map={PUBLIC_STATE} value={c.public_state} />],
            ["الهدية الأساسية", `${num(c.reward_days)} يومًا مجانيًا`],
            ["شرائح الهدية", c.reward_tiers.length ? c.reward_tiers.map((t) => `${num(t.min_students)}+ طالب = ${num(t.days)} يومًا`).join(" · ") : "لا توجد"],
            ["حقول الفورم", FIELD_DEFS.filter((d) => c.extra_fields[d.key] !== "off").map((d) => `${d.label}${c.extra_fields[d.key] === "required" ? " (إجباري)" : ""}`).join("، ") || "الأساسية فقط"],
            ["يبدأ", c.opens_at ? dt(c.opens_at) : "فورًا عند النشر"],
            ["ينتهي", c.closes_at ? dt(c.closes_at) : "عند اكتمال العدد أو الإغلاق اليدوي"],
            ["عرض المقاعد للزائر", c.show_remaining ? "نعم" : "لا"],
            ["أنشأها", c.created_by || "—"],
          ]} />
        </Card>
        <Card title="ما يقرؤه المعلّم بعد التسجيل">
          <div className="cmp-preview"><small>{c.success_title}</small><p>{renderMessage(c.success_message, { name: "أحمد", days: c.reward_days, campaign: c.title })}</p></div>
          <p className="cmp-note">عند اكتمال العدد: {c.closed_message}</p>
        </Card>
      </div>

      <Applications c={c} manage={manage} onChanged={reload} />

      {edit && <CampaignForm campaign={c} onClose={() => setEdit(false)} onSaved={reload} />}
      {confirm === "close" && (
        <Confirm danger title="إغلاق الحملة" text="سيتوقف الرابط عن استقبال أي تسجيلات. من سجّلوا يحتفظون بمقاعدهم وهداياهم، ويمكنك إعادة فتحها لاحقًا." confirmLabel="إغلاق الحملة" onClose={() => setConfirm(null)}
          onConfirm={async () => { await setStatus("closed", "أُغلقت الحملة"); }} />
      )}
      {confirm === "rotate" && (
        <Confirm danger title="إنشاء رابط جديد" text="الرابط القديم سيتوقف فورًا، وأي إعلان يحمله لن يفتح. هل أنت متأكد؟" confirmLabel="إنشاء رابط جديد" onClose={() => setConfirm(null)}
          onConfirm={async () => { try { await controlApi.rotateCampaignLink(c.id); toast("تم إنشاء رابط جديد"); reload(); } catch (e) { toast(errText(e), "err"); return false; } }} />
      )}
      {confirm === "delete" && (
        <Confirm danger title="حذف الحملة" text="ستُحذف المسودة نهائيًا. (الحملة التي بدأت أو لها طلبات لا تُحذف، بل تُغلق.)" confirmLabel="حذف" onClose={() => setConfirm(null)}
          onConfirm={async () => { try { await controlApi.deleteCampaign(c.id); toast("حُذفت الحملة"); nav("/team/campaigns"); } catch (e) { toast(errText(e), "err"); return false; } }} />
      )}
    </>
  );
}

function CopyBtn({ text }) {
  const [ok, setOk] = useState(false);
  return (
    <Btn variant="secondary" onClick={async () => { try { await navigator.clipboard.writeText(text); setOk(true); setTimeout(() => setOk(false), 1800); } catch { /* clipboard unavailable: the field is selectable */ } }}>
      {ok ? <Check size={15} /> : <Copy size={15} />} {ok ? "تم النسخ" : "نسخ"}
    </Btn>
  );
}

function Stats({ c }) {
  const items = [
    ["المقاعد المحجوزة", `${num(c.taken)} / ${num(c.capacity)}`, Megaphone],
    ["المقاعد المتبقية", num(c.remaining), null],
    ["هدايا مُفعّلة", num(c.granted), Gift],
    ["بانتظار إنشاء حساب", num(c.reserved), null],
  ];
  return (
    <div className="cc-grid kpi">
      {items.map(([k, v, Icon]) => (
        <div className="cc-card kpi" key={k}>
          <div className="top"><span>{k}</span>{Icon && <span className="ico"><Icon size={16} /></span>}</div>
          <div className="val">{v}</div>
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ applications */
function Applications({ c, manage, onChanged }) {
  const toast = useToast();
  const [f, set, setPage] = useFilters({ search: "", status: "" });
  const search = useDebounce(f.search);
  const params = { ...f, search };
  const api = useApi(() => controlApi.campaignApplications(c.id, params), [c.id, JSON.stringify(params)]);
  const [cancel, setCancel] = useState(null);
  const reloadAll = () => { api.reload(); onChanged(); };
  return (
    <>
      <Card
        title="المسجّلون"
        sub={api.data ? `إجمالي أيام الهدايا: ${num(api.data.totals.free_days)} · مجموع طلاب المسجّلين: ${num(api.data.totals.students_reach)}` : undefined}
        pad={false}
        actions={manage ? <Btn variant="secondary" onClick={() => controlApi.exportCampaign(c.id, { ...params, page: undefined }).catch((e) => toast(errText(e), "err"))}><Download size={15} /> تصدير CSV</Btn> : undefined}
      >
        <div className="cc-tools">
          <SearchBox value={f.search} onChange={(v) => set({ search: v })} placeholder="الاسم أو الهاتف أو البريد…" />
          <Select label="الحالة" value={f.status} onChange={(v) => set({ status: v })} options={APP_STATUS_OPTS} />
        </div>
        <Async api={api}>
          {(d) => (
            <>
              <DataTable
                rows={d.results}
                empty={<EmptyState title="لا يوجد مسجّلون" text="سيظهر هنا كل من يملأ الفورم عبر رابط الحملة." />}
                columns={[
                  { key: "name", label: "المعلّم", render: (a) => (<><div className="strong">{a.name}</div><div className="sub ltr">{a.email}</div></>) },
                  { key: "phone", label: "الهاتف", render: (a) => <span className="ltr">{a.phone}</span> },
                  { key: "teach", label: "المادة / المرحلة", render: (a) => [a.subject, a.stage].filter(Boolean).join(" · ") || "—" },
                  { key: "students", label: "الطلاب", render: (a) => (a.students_count == null ? "—" : num(a.students_count)) },
                  { key: "status", label: "الحالة", render: (a) => <StatusBadge map={APPLICATION_STATUS} value={a.status} /> },
                  { key: "days", label: "الهدية", render: (a) => `${num(a.reward_days)} يومًا` },
                  { key: "account", label: "الحساب", render: (a) => (a.account ? <Link to={`/team/users/${a.account.id}`}>{a.account.name || "عرض"}</Link> : <span className="sub">لم يُنشأ بعد</span>) },
                  { key: "created", label: "سجّل", render: (a) => ago(a.created_at) },
                  ...(manage ? [{ key: "act", label: "", render: (a) => (a.status === "reserved" ? <Btn variant="ghost" onClick={() => setCancel(a)} aria-label={`إلغاء طلب ${a.name}`}><Ban size={14} /> إلغاء</Btn> : null) }] : []),
                ]}
              />
              <Pager page={d.page} pages={d.pages} count={d.count} onPage={setPage} />
            </>
          )}
        </Async>
      </Card>
      {cancel && (
        <Confirm danger title={`إلغاء طلب «${cancel.name}»`} text="سيُحرَّر مقعده لمعلّم آخر، ولن يحصل على الهدية عند إنشاء حسابه. لا يمكن إلغاء طلب فُعّلت هديته بالفعل."
          confirmLabel="إلغاء الطلب" onClose={() => setCancel(null)}
          onConfirm={async () => { try { await controlApi.cancelCampaignApplication(cancel.id); toast("أُلغي الطلب وتحرّر المقعد"); reloadAll(); } catch (e) { toast(errText(e), "err"); reloadAll(); return false; } }} />
      )}
    </>
  );
}
