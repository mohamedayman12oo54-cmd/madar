import test from "node:test";
import assert from "node:assert/strict";
import { parseQuestions } from "./examPaste.js";

const right = (q) => q.choices.findIndex((c) => c.is_correct);

test("numbered Arabic questions with lettered choices, star and answer line", () => {
  const { questions, errors, ignored } = parseQuestions(`
اختر الإجابة الصحيحة:
١- ما عاصمة مصر؟ (درجتان)
أ) الإسكندرية
*ب) القاهرة
جـ) أسوان

٢.\tناتج ٢ + ٣ =
أ. 4
ب. 5
الإجابة: ب
`);
  assert.deepEqual(errors, []);
  assert.deepEqual(ignored, ["اختر الإجابة الصحيحة:"]);
  assert.deepEqual(questions.map((q) => [q.text, q.points, q.choices.length, right(q)]),
    [["ما عاصمة مصر؟", 2, 3, 1], ["ناتج ٢ + ٣ =", 1, 2, 1]]);
  assert.equal(questions[0].choices[2].text, "أسوان");
});

test("English, ticks, number or text as the answer, and a points line", () => {
  const { questions, errors } = parseQuestions(`1) Capital of France?
a) Rome
b) Paris ✓
Points: 3
2) Pick two
- one
- two
Answer: 2
3) Colour of the sky
- green
- blue
answer: blue`);
  assert.deepEqual(errors, []);
  assert.deepEqual(questions.map((q) => [q.points, right(q)]), [[3, 1], [1, 1], [1, 1]]);
});

test("true / false by a mark after the question or an answer line, with and without numbers", () => {
  for (const text of ["1- الشمس تشرق من الشرق (صح)\n2- القمر نجم (خطأ)\n3- الماء يغلي عند 100\nالإجابة: صح",
    "الشمس تشرق من الشرق (✓)\nالقمر نجم (✗)\nالماء يغلي عند 100\nالإجابة: صح"]) {
    const { questions, errors } = parseQuestions(text);
    assert.deepEqual(errors, [], text);
    assert.deepEqual(questions.map((q) => right(q)), [0, 1, 0]);
    assert.equal(questions[1].text, "القمر نجم");
    assert.deepEqual(questions[1].choices.map((c) => c.text), ["صح", "خطأ"]);
  }
});

test("unnumbered questions separated by their choices", () => {
  const { questions } = parseQuestions("ما 1+1؟\nأ) 2 *\nب) 3\nما 2+2؟\nأ) 5\nب) 4 (صح)");
  assert.deepEqual(questions.map((q) => right(q)), [0, 1]);
});

test("a decimal is not a question number, and direction marks are dropped", () => {
  const { questions, errors } = parseQuestions("\u200f1- قيمة ط تقريبا\n3.14 أم غير ذلك؟\nأ) نعم *\nب) لا");
  assert.deepEqual(errors, []);
  assert.equal(questions[0].text, "قيمة ط تقريبا 3.14 أم غير ذلك؟");
});

test("problems are reported per question and nothing half-read is returned", () => {
  const { questions, errors } = parseQuestions(`1- بدون إجابة
أ) x
ب) y
2- بدون اختيارات
3- إجابتان
*أ) x
*ب) y
4- سليم
*أ) x
ب) y`);
  assert.deepEqual(errors.map((e) => e.number), [1, 2, 3]);
  assert.deepEqual(questions.map((q) => q.text), ["سليم"]);
  assert.deepEqual(parseQuestions(""), { questions: [], errors: [], ignored: [] });
});
