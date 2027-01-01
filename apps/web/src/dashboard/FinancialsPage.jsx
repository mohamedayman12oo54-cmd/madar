import { useEffect, useState } from "react";
import { Check, History, Search, Undo2 } from "lucide-react";
import { Banner, Modal } from "../auth/ui.jsx";
import { financialsApi } from "../lib/dashboardApi.js";
import { ApiError } from "../lib/api.js";
import { useGrades } from "./useGrades.js";
import { useGroups } from "./useGroups.js";
import {
  Empty,
  MonthInput,
  PageHeader,
  currentMonthValue,
  fmtDateTime,
  fmtMonth,
  fmtMoney,
  useDebounced,
} from "./common.jsx";
import "./financials.css";

const num = (n) => Number(n).toLocaleString("ar-EG");
const RING = 2 * Math.PI * 52;

/** The month at a glance: how much came in, and how much is still out. */
function MonthSummary({ s }) {
  const expected = Number(s.expected_total);
  const share = expected > 0 ? Math.min(1, Number(s.collected_total) / expected) : 0;
  const percent = Math.floor(share * 100);
  return (
    <section className="fin-sum" aria-label="ملخص الشهر">
      <div className="fin-ring" role="img" aria-label={`تم تحصيل ${num(percent)} بالمئة`}>
        <svg viewBox="0 0 120 120" aria-hidden="true">
          <circle className="fin-ring-bg" cx="60" cy="60" r="52" />
          {share > 0 && <circle className="fin-ring-fg" cx="60" cy="60" r="52" strokeDasharray={`${RING * share} ${RING}`} />}
        </svg>
        <b aria-hidden="true">{num(percent)}٪</b>
      </div>
      <div className="fin-main">
        <span className="fin-k">المتحصَّل</span>
        <strong>{fmtMoney(s.collected_total)}</strong>
        <span className="fin-k">من أصل {fmtMoney(s.expected_total)}</span>
      </div>
      <dl className="fin-side">
        <div>
          <dt>المتبقي</dt>
          <dd>{fmtMoney(s.outstanding_total)}</dd>
        </div>
        <div>
          <dt>دفعوا</dt>
          <dd>{num(s.paid)} من {num(s.students)}</dd>
        </div>
      </dl>
    </section>
  );
}

function HistoryModal({ row, onClose }) {
  const [items, setItems] = useState(null);
  useEffect(() => {
    financialsApi
      .history(row.enrollment_id)
      .then((d) => setItems(Array.isArray(d) ? d : d.results || []))
      .catch(() => setItems([]));
  }, [row.enrollment_id]);
  return (
    <Modal
      size="md"
      title={`سجل مدفوعات ${row.name}`}
      text="الأشهر المسجّلة فقط. الشهر غير المسجل يُعدّ غير مدفوع."
      onClose={onClose}
    >
      {items === null ? (
        <p className="field-msg">جاري التحميل...</p>
      ) : items.length === 0 ? (
        <p className="field-msg">لا توجد أشهر مسجلة.</p>
      ) : (
        <div className="list-rows">
          {items.map((p) => (
            <div key={p.id} className="list-row">
              <strong>{fmtMonth(p.month)}</strong>
              <span className={"chip-s " + (p.status === "paid" ? "good" : "bad")}>
                {p.status === "paid" ? "مدفوع" : "غير مدفوع"} — {fmtMoney(p.amount)}
              </span>
              {p.paid_at && <span className="stat-sub">{fmtDateTime(p.paid_at)}</span>}
            </div>
          ))}
        </div>
      )}
    </Modal>
  );
}

export default function FinancialsPage() {
  const { grades } = useGrades();
  const { groups } = useGroups();
  const [month, setMonth] = useState(currentMonthValue());
  const [gradeId, setGradeId] = useState("");
  const [groupId, setGroupId] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [search, setSearch] = useState("");
  const q = useDebounced(search);
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(null);
  const [history, setHistory] = useState(null);

  const load = () =>
    financialsApi
      .sheet({ month, grade_id: gradeId, group_id: groupId, status: statusFilter, search: q })
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) =>
        setError(
          e instanceof ApiError
            ? e.fields
              ? Object.values(e.fields).flat().join(" ")
              : e.message
            : "تعذّر تحميل المدفوعات."
        )
      );
  useEffect(() => {
    load();
  }, [month, gradeId, groupId, statusFilter, q]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggle = async (row) => {
    const next = row.status === "paid" ? "unpaid" : "paid";
    setSaving(row.enrollment_id);
    try {
      await financialsApi.mark(row.enrollment_id, month, next);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "تعذّر الحفظ.");
    } finally {
      setSaving(null);
    }
  };

  const s = data?.summary;
  return (
    <>
      <PageHeader infoKey="financials" title="المدفوعات">
        <MonthInput value={month} onChange={setMonth} />
      </PageHeader>
      {error && <Banner tone="err">{error}</Banner>}
      {s && <MonthSummary s={s} />}
      {s && (
        <div className="fin-tabs" role="group" aria-label="حالة الدفع">
          {[
            ["", "الكل", s.students],
            ["unpaid", "لم يدفعوا", s.unpaid],
            ["paid", "دفعوا", s.paid],
          ].map(([key, label, count]) => (
            <button key={key} type="button" aria-pressed={statusFilter === key} onClick={() => setStatusFilter(key)}>
              {label} <i>{num(count)}</i>
            </button>
          ))}
        </div>
      )}
      <div className="dash-filters">
        <div className="dash-search">
          <Search size={16} />
          <input
            aria-label="بحث بالاسم"
            placeholder="ابحث بالاسم"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <select className="inp" aria-label="الصف" value={gradeId} onChange={(e) => setGradeId(e.target.value)}>
          <option value="">كل الصفوف</option>
          {grades.map((g) => (
            <option key={g.id} value={g.id}>
              {g.name}
            </option>
          ))}
        </select>
        <select className="inp" aria-label="المجموعة" value={groupId} onChange={(e) => setGroupId(e.target.value)}>
          <option value="">كل المجموعات</option>
          {groups.map((g) => (
            <option key={g.id} value={g.id}>
              {g.name}
            </option>
          ))}
        </select>
      </div>
      {!data && !error && <p className="field-msg">جاري تحميل البيانات...</p>}
      {data && data.rows.length === 0 &&
        (statusFilter === "unpaid" && s.students > 0 && s.unpaid === 0 ? (
          <Empty title="الكل دفع" text="لا يوجد طالب متأخر في هذه الاختيارات." />
        ) : (
          <Empty title="لا توجد نتائج" text="لا يوجد طلاب نشطون مطابقون لهذه الاختيارات." />
        ))}
      {data && data.rows.length > 0 && (
        <ul className="fin-list">
          {data.rows.map((r) => {
            const paid = r.status === "paid";
            return (
              <li key={r.enrollment_id} data-paid={paid ? 1 : 0}>
                <span className="fin-avatar" aria-hidden="true">{paid ? <Check size={18} /> : r.name.trim().charAt(0)}</span>
                <div className="fin-who">
                  <strong>{r.name}</strong>
                  <small>{r.grade}{paid && r.paid_at ? ` • دفع ${fmtDateTime(r.paid_at)}` : ""}</small>
                </div>
                <b className="fin-amount">{fmtMoney(r.amount)}</b>
                <div className="fin-actions">
                  {paid ? (
                    <>
                      <span className="fin-done">مدفوع</span>
                      <button type="button" className="fin-quiet" disabled={saving === r.enrollment_id}
                        onClick={() => toggle(r)} aria-label="تحويل إلى غير مدفوع">
                        <Undo2 size={14} aria-hidden="true" /> تراجع
                      </button>
                    </>
                  ) : (
                    <button type="button" className="fin-pay" disabled={saving === r.enrollment_id}
                      onClick={() => toggle(r)} aria-label="تسجيل كمدفوع">
                      {saving === r.enrollment_id ? "جارٍ الحفظ…" : "سجّل الدفع"}
                    </button>
                  )}
                  <button type="button" className="fin-quiet" onClick={() => setHistory(r)}>
                    <History size={14} aria-hidden="true" /> السجل
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {history && <HistoryModal row={history} onClose={() => setHistory(null)} />}
    </>
  );
}
