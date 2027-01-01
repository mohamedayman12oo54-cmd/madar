// Turns questions pasted from Word / WhatsApp / a PDF into the editor's question objects. Pure text work:
// nothing here is sent anywhere until the teacher reviews the result and saves the exam.
export const MAX_QUESTIONS = 100;
const MAX_TEXT = 1500;
const MAX_CHOICE = 400;

const toLatin = (s) => s.replace(/[٠-٩۰-۹]/g, (d) => String((d.charCodeAt(0) - (d >= "۰" ? 0x06f0 : 0x0660))));
// Direction marks and odd spaces come along with Arabic text copied from Word.
const clean = (line) => line.replace(/[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069\ufeff]/g, "").replace(/[\t\u00a0]+/g, " ").trim();

const NUMBERED = /^[([]?\s*(?:(?:السؤال|سؤال|س)\s*)?([0-9٠-٩۰-۹]{1,3})\s*(?:[.)\]:\-–ـ/])(?![0-9٠-٩۰-۹])\s*(.*)$/;
const UNNUMBERED_PREFIX = /^(?:السؤال|سؤال|س)\s*[:/)\-]\s*(.*)$/;
const LETTERED = /^(\*+\s*)?[([]?\s*(أ|إ|آ|ا|ب|جـ|ج|د|هـ|ه|و|[A-Fa-f])\s*(?:[)\].\-–:/])\s*(.+)$/;
const BULLETED = /^(?:(\*+)\s*|[-–•·▪○●□]\s+)(.+)$/;
const ANSWER = /^(?:الإجابة|الاجابة|الإجابه|الاجابه|إجابة|اجابة|الجواب|الحل|answer|ans)(?:\s+(?:الصحيحة|الصحيحه))?\s*[:=\-–]\s*(.+)$/i;
const POINTS_LINE = /^(?:الدرجة|الدرجه|درجة|الدرجات|points?|marks?)\s*[:=\-–]\s*([0-9٠-٩]{1,3})$/i;
const POINTS_TAIL = /\s*[([]\s*(?:([0-9٠-٩]{1,3})\s*(?:درجة|درجه|درجات|points?|pts?|marks?)|(درجتان|درجتين))\s*[)\]]\s*$/i;
const CORRECT_TAIL = /\s*(?:\*+|✓|✔️|✔|✅|[([]\s*(?:صح|صحيح|صحيحة|الصحيحة|correct)\s*[)\]])\s*$/i;
const TF_TAIL = /\s*[([]\s*(صح|صحيح|صواب|✓|✔|true|خطأ|خطا|غلط|✗|✘|×|false)\s*[)\]]\s*$/i;

const LETTER_INDEX = { أ: 0, ب: 1, ج: 2, د: 3, ه: 4, و: 5, a: 0, b: 1, c: 2, d: 3, e: 4, f: 5 };
const letterKey = (s) => s.replace(/ـ/g, "").replace(/[إآا]/, "أ").toLowerCase();
const truth = (s) => {
  const t = s.trim().toLowerCase().replace(/[.()[\]]/g, "");
  if (["صح", "صحيح", "صواب", "true", "✓", "✔"].includes(t)) return true;
  if (["خطأ", "خطا", "غلط", "false", "✗", "✘", "×"].includes(t)) return false;
  return null;
};

function blocksOf(text) {
  const blocks = [];
  let cur = null;
  const start = (body, numbered) => {
    cur = { text: body, numbered, choices: [], answer: null, points: null };
    blocks.push(cur);
  };
  let blank = false;
  for (const raw of String(text || "").split(/\r\n|\r|\n/)) {
    const line = clean(raw);
    if (!line) { blank = true; continue; }
    const wasBlank = blank;
    blank = false;
    let m;
    if (cur && (m = line.match(ANSWER))) { cur.answer = m[1].trim(); continue; }
    if (cur && (m = line.match(POINTS_LINE))) { cur.points = Number(toLatin(m[1])); continue; }
    if ((m = line.match(NUMBERED))) { start(m[2], true); continue; }
    if ((m = line.match(UNNUMBERED_PREFIX))) { start(m[1], true); continue; }
    if (cur && cur.text && (m = line.match(LETTERED))) {
      cur.choices.push({ letter: letterKey(m[2]), text: m[3], starred: Boolean(m[1]) });
      continue;
    }
    if (cur && cur.text && (m = line.match(BULLETED))) {
      cur.choices.push({ letter: null, text: m[2], starred: Boolean(m[1]) });
      continue;
    }
    if (cur && !cur.choices.length && cur.answer === null) {
      // The question itself goes on over another line - unless the last line already closed a true/false item.
      if (!cur.text) { cur.text = line; continue; }
      if (!TF_TAIL.test(cur.text) && !(wasBlank && cur.numbered === false)) { cur.text += " " + line; continue; }
    }
    start(line, false);
  }
  return blocks;
}

function finish(block) {
  let body = block.text.trim();
  let points = block.points;
  const takePoints = () => {
    const m = body.match(POINTS_TAIL);
    if (m) { points = points ?? (m[2] ? 2 : Number(toLatin(m[1]))); body = body.slice(0, m.index).trim(); }
  };
  takePoints();
  let choices = block.choices.map((c) => {
    const correct = c.starred || CORRECT_TAIL.test(c.text);
    return { letter: c.letter, text: c.text.replace(CORRECT_TAIL, "").trim(), is_correct: correct };
  });
  let trueFalse = null;
  if (!choices.length) {
    const tail = body.match(TF_TAIL);
    if (tail) { trueFalse = truth(tail[1]); body = body.slice(0, tail.index).trim(); takePoints(); }
    if (block.answer !== null && truth(block.answer) !== null) trueFalse = truth(block.answer);
    if (trueFalse !== null) {
      choices = [{ text: "صح", is_correct: trueFalse }, { text: "خطأ", is_correct: !trueFalse }];
    }
  } else if (block.answer !== null && !choices.some((c) => c.is_correct)) {
    // "الإجابة: ب" / "Answer: 2" / the choice's own words.
    const a = block.answer.replace(/[()[\].]/g, "").trim();
    const key = letterKey(a);
    let at = choices.findIndex((c) => c.text === block.answer.trim() || c.text === a);
    if (at < 0 && key in LETTER_INDEX) {
      at = choices.findIndex((c) => c.letter === key);
      if (at < 0) at = LETTER_INDEX[key];
    }
    if (at < 0 && /^[0-9٠-٩]$/.test(a)) at = Number(toLatin(a)) - 1;
    if (choices[at]) choices[at] = { ...choices[at], is_correct: true };
  }
  return { text: body, points: points ?? 1, choices: choices.map(({ text, is_correct }) => ({ text, is_correct })) };
}

function problemOf(q) {
  if (!q.text) return "نص السؤال فارغ.";
  if (q.text.length > MAX_TEXT) return "نص السؤال أطول من المسموح.";
  if (q.choices.length < 2) return "ليس له اختيارات. اكتب كل اختيار في سطر: أ) ... أو اكتب (صح) / (خطأ) بعد السؤال.";
  if (q.choices.length > 6) return "له أكثر من 6 اختيارات.";
  if (q.choices.some((c) => !c.text || c.text.length > MAX_CHOICE)) return "فيه اختيار فارغ أو طويل جدًا.";
  const right = q.choices.filter((c) => c.is_correct).length;
  if (right === 0) return "لم تُحدَّد الإجابة الصحيحة. ضع * قبلها أو اكتب سطر: الإجابة: ب";
  if (right > 1) return "أكثر من إجابة صحيحة.";
  if (q.points < 1 || q.points > 100) return "الدرجة يجب أن تكون بين 1 و 100.";
  return null;
}

/** -> { questions: [...ready], errors: [{number, preview, message}], ignored: [headings that were skipped] } */
export function parseQuestions(text) {
  const blocks = blocksOf(text);
  const numbered = blocks.some((b) => b.numbered);
  const questions = [];
  const errors = [];
  const ignored = [];
  let number = 0;
  for (const block of blocks) {
    const q = finish(block);
    // In a numbered paper, a loose line with no choices and no answer is a heading ("اختر الإجابة الصحيحة").
    if (numbered && !block.numbered && !q.choices.length && block.answer === null) { ignored.push(q.text); continue; }
    number += 1;
    const message = problemOf(q);
    if (message) errors.push({ number, preview: q.text.slice(0, 60), message });
    else questions.push(q);
  }
  return { questions, errors, ignored };
}
