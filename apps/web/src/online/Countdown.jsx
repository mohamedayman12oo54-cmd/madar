import { useEffect, useState } from "react";

const two = (n) => new Intl.NumberFormat("ar-EG", { minimumIntegerDigits: 2, useGrouping: false }).format(n);
const one = (n) => new Intl.NumberFormat("ar-EG").format(n);
const daysText = (d) => (d === 1 ? "يوم" : d === 2 ? "يومان" : d <= 10 ? `${one(d)} أيام` : `${one(d)} يومًا`);

/** A clock that re-renders every second. `offset` corrects a device whose time is wrong (server minus device). */
function useNow(offset) {
  const [now, setNow] = useState(() => Date.now() + offset);
  useEffect(() => {
    setNow(Date.now() + offset);
    const t = setInterval(() => setNow(Date.now() + offset), 1000);
    return () => clearInterval(t);
  }, [offset]);
  return now;
}

/** "How long until the lesson": days when it is far, ticking hours/minutes/seconds on the day. */
export default function Countdown({ to, offset = 0, started = "حان الموعد" }) {
  const left = Math.max(0, new Date(to).getTime() - useNow(offset));
  if (!left) return <p className="cd-started">{started}</p>;
  const seconds = Math.floor(left / 1000);
  const days = Math.floor(seconds / 86400);
  const parts = [
    [Math.floor(seconds / 3600) % 24, "ساعة"],
    [Math.floor(seconds / 60) % 60, "دقيقة"],
    [seconds % 60, "ثانية"],
  ];
  return (
    <div className="cd" role="timer" aria-label={`متبقٍ ${days ? daysText(days) + " و" : ""}${one(parts[0][0])} ساعة و${one(parts[1][0])} دقيقة`}>
      <span className="cd-lead" aria-hidden="true">{days ? `تبدأ بعد ${daysText(days)} و` : "تبدأ بعد"}</span>
      <div className="cd-boxes" dir="ltr" aria-hidden="true">
        {parts.map(([n, label]) => (
          <span key={label} className="cd-box">
            <b>{two(n)}</b>
            <i>{label}</i>
          </span>
        ))}
      </div>
    </div>
  );
}
