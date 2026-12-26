import { Link } from "react-router-dom";
import { ArrowLeft, Hammer } from "lucide-react";
import "./agent.css";

/** What the student and the guardian see while the performance agent is still being built. */
export default function AgentComingSoon({ audience }) {
  const guardian = audience === "parent";
  return (
    <section className="ag-soon">
      <span className="ag-soon-ic" aria-hidden="true">
        <Hammer size={28} />
      </span>
      <span className="chip-s warn">قيد التطوير</span>
      <h1>وكيل مدار لمتابعة {guardian ? "أداء ابنكم" : "أدائك"}</h1>
      <p>
        {guardian ? "ولي الأمر الكريم، " : "عزيزي الطالب، "}
        نعمل حاليًا على تطوير هذه الخدمة لتقدّم متابعة دقيقة ومفيدة للأداء الدراسي، وسنتيحها فور اكتمالها بإذن الله.
        نشكر لكم ثقتكم وصبركم.
      </p>
      {guardian ? (
        <Link className="abtn abtn-primary ag-soon-cta" to="/parent/agent/preview">
          اطّلعوا على شكل الخدمة المنتظر <ArrowLeft size={17} />
        </Link>
      ) : (
        <Link className="abtn abtn-primary ag-soon-cta" to="/learn/agent/preview">
          اطّلع على شكل الخدمة المنتظر <ArrowLeft size={17} />
        </Link>
      )}
      <p className="ag-soon-note">المعاينة تعرض بيانات افتراضية للتوضيح فقط، ولا تمثّل {guardian ? "بيانات ابنكم" : "بياناتك"}.</p>
    </section>
  );
}
