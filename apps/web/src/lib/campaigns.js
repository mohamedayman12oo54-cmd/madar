// Pure helpers for launch campaigns (team console + public page). Dependency-free so they run under Node tests.
//
// The SERVER is the authority on everything here (capacity, reward, who gets what). These helpers only shape what
// is shown, validate before sending to save a round trip, and mirror the server's message placeholders for the
// team's live preview.

export const STATUS = {
  draft: ["مسودة", "plain"],
  active: ["نشطة", "ok"],
  paused: ["متوقفة مؤقتًا", "warn"],
  closed: ["مُغلقة", "bad"],
};

// What the PUBLIC link is doing right now (the server derives it: it also depends on dates and seats).
export const PUBLIC_STATE = {
  draft: ["غير منشورة", "plain"],
  open: ["مفتوحة للتسجيل", "ok"],
  upcoming: ["لم تبدأ بعد", "info"],
  paused: ["متوقفة مؤقتًا", "warn"],
  closed: ["انتهت", "bad"],
  full: ["اكتمل العدد", "warn"],
};

export const APPLICATION_STATUS = {
  reserved: ["محجوز · بانتظار إنشاء الحساب", "info"],
  granted: ["مُفعّل", "ok"],
  cancelled: ["ملغى", "plain"],
};

// Optional form fields the team can switch on per campaign. Name, phone and email are always asked.
export const FIELD_DEFS = [
  { key: "subject", label: "المادة التي يدرّسها", type: "text", max: 100, placeholder: "مثال: رياضيات" },
  { key: "stage", label: "المرحلة الدراسية", type: "text", max: 100, placeholder: "مثال: الثانوية العامة" },
  { key: "students_count", label: "عدد الطلاب تقريبًا", type: "number", max: 100000 },
  { key: "city", label: "المدينة", type: "text", max: 100 },
  { key: "notes", label: "ملاحظات", type: "textarea", max: 500 },
];
export const FIELD_MODES = { off: "غير مطلوب", optional: "اختياري", required: "إجباري" };

export const DEFAULT_SUCCESS_TITLE = "تم تسجيلك بنجاح";
export const DEFAULT_SUCCESS_MESSAGE =
  "شكرًا {name}! حجزنا لك {days} يومًا مجانيًا بكل مزايا منصة مدار. يُفعَّل العرض تلقائيًا على حسابك، وإن لم يكن لديك حساب بعد فسيُضاف فور إنشائه بنفس رقم الهاتف أو البريد الذي سجّلت به هنا.";
export const DEFAULT_CLOSED_MESSAGE = "اكتمل العدد المخصص لهذا العرض. تابعنا ليصلك العرض القادم.";
export const PLACEHOLDERS = ["{name}", "{days}", "{campaign}"];

/** The public link for a campaign token. `origin` is injected so this stays testable. */
export const campaignUrl = (origin, token) => `${String(origin || "").replace(/\/+$/, "")}/join/${encodeURIComponent(token || "")}`;

/** Same plain substitution the server does (never a template engine). */
export const renderMessage = (template, { name = "", days = "", campaign = "" } = {}) =>
  String(template || "").split("{name}").join(name).split("{days}").join(String(days)).split("{campaign}").join(campaign);

/** A ready-to-send WhatsApp share link. Only the text is user-controlled and it is URL-encoded. */
export const whatsappUrl = (text) => `https://wa.me/?text=${encodeURIComponent(text || "")}`;

/** Free days an applicant would get — only a PREVIEW; the server computes the real value. */
export function previewReward(base, tiers, students) {
  let days = Number(base) || 0;
  if (Number.isFinite(students)) for (const t of tiers || []) if (students >= t.min_students) days = Math.max(days, t.days);
  return days;
}

/** ISO (UTC) -> value for <input type="datetime-local"> in the viewer's own timezone. */
export function toLocalInput(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
/** <input type="datetime-local"> value -> ISO string (or null when empty/invalid). */
export function fromLocalInput(value) {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

/** Client-side check of the team's campaign form. Returns {field: message}; empty object = fine to send. */
export function validateCampaign(f) {
  const e = {};
  if ((f.title || "").trim().length < 3) e.title = "اكتب عنوانًا للحملة (3 أحرف على الأقل).";
  const cap = Number(f.capacity);
  if (!Number.isInteger(cap) || cap < 1 || cap > 100000) e.capacity = "العدد من 1 إلى 100,000.";
  const days = Number(f.reward_days);
  if (!Number.isInteger(days) || days < 1 || days > 365) e.reward_days = "الأيام من 1 إلى 365.";
  if (!(f.success_title || "").trim()) e.success_title = "اكتب عنوان رسالة النجاح.";
  if (!(f.success_message || "").trim()) e.success_message = "اكتب الرسالة التي ستظهر للمعلّم بعد التسجيل.";
  const tiers = f.reward_tiers || [];
  if (tiers.length) {
    if (f.extra_fields?.students_count === "off") e.reward_tiers = "الشرائح تعتمد على «عدد الطلاب»: اجعله اختياريًا أو إجباريًا.";
    else {
      let prev = { min_students: 0, days };
      for (const t of [...tiers].sort((a, b) => a.min_students - b.min_students)) {
        if (!Number.isInteger(t.min_students) || t.min_students < 1 || !Number.isInteger(t.days) || t.days < 1 || t.days > 365) {
          e.reward_tiers = "كل شريحة تحتاج عدد طلاب وأيامًا صحيحة.";
          break;
        }
        if (t.min_students === prev.min_students || t.days <= prev.days) {
          e.reward_tiers = "كلما زاد عدد الطلاب يجب أن تزيد الأيام عن الشريحة السابقة وعن الأيام الأساسية.";
          break;
        }
        prev = t;
      }
    }
  }
  if (f.opens_at && f.closes_at && new Date(f.closes_at) <= new Date(f.opens_at)) e.closes_at = "وقت الإغلاق يجب أن يكون بعد وقت الفتح.";
  return e;
}

/** Client-side check of the PUBLIC form against the campaign's field settings. `phoneError` is injected. */
export function validateApplication(f, fields, phoneError) {
  const e = {};
  if ((f.name || "").trim().length < 2) e.name = "أدخل اسمك (حرفان على الأقل).";
  const pe = phoneError ? phoneError(f.phone) : null;
  if (pe) e.phone = pe;
  if (!EMAIL.test((f.email || "").trim())) e.email = "أدخل بريدًا إلكترونيًا صحيحًا.";
  for (const def of FIELD_DEFS) {
    if (fields?.[def.key] !== "required") continue;
    const v = f[def.key];
    if (v === undefined || v === null || String(v).trim() === "") e[def.key] = "هذا الحقل مطلوب.";
  }
  if (fields?.students_count && f.students_count !== "" && f.students_count != null) {
    const n = Number(f.students_count);
    if (!Number.isInteger(n) || n < 0 || n > 100000) e.students_count = "أدخل رقمًا صحيحًا.";
  }
  return e;
}

/** Body for the public submit: only the fields the campaign asks for, trimmed; numbers as numbers. */
export function applicationBody(f, fields) {
  const body = { name: f.name.trim(), phone: f.phone, email: f.email.trim(), website: f.website || "" };
  for (const def of FIELD_DEFS) {
    if (!fields?.[def.key]) continue;
    const raw = f[def.key];
    if (raw === undefined || raw === null || String(raw).trim() === "") continue;
    body[def.key] = def.type === "number" ? Number(raw) : String(raw).trim();
  }
  return body;
}
