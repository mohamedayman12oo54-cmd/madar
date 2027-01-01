import { useEffect, useState } from "react";
import "./ExamImage.css";

/**
 * A question's picture. `load` fetches it with the session's token and `cacheKey` says which picture that is.
 * Tapping it enlarges it (diagrams are unreadable at phone width).
 */
export default function ExamImage({ load, cacheKey, alt = "صورة السؤال" }) {
  const [url, setUrl] = useState(null);
  const [failed, setFailed] = useState(false);
  const [big, setBig] = useState(false);
  const [tries, setTries] = useState(0);

  useEffect(() => {
    let alive = true;
    let made = null;
    setUrl(null);
    setFailed(false);
    load()
      .then((blob) => {
        if (!alive) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      if (made) URL.revokeObjectURL(made);
    };
    // `load` is a new function on every render; the picture only changes with its key.
  }, [cacheKey, tries]); // eslint-disable-line react-hooks/exhaustive-deps

  if (failed)
    return (
      <button type="button" className="eimg-retry" onClick={() => setTries((n) => n + 1)}>
        تعذّر تحميل الصورة — اضغط للمحاولة مرة أخرى
      </button>
    );
  if (!url) return <div className="eimg-wait" role="status">جارٍ تحميل الصورة…</div>;
  return (
    <button type="button" className={"eimg" + (big ? " is-big" : "")} onClick={() => setBig((b) => !b)} aria-pressed={big}
      title={big ? "تصغير الصورة" : "تكبير الصورة"}>
      <img src={url} alt={alt} draggable={false} />
    </button>
  );
}
