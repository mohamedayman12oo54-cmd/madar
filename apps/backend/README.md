# مدار — Madar Backend

Django + Django REST Framework API for the Madar frontend (`../madar-frontend`).
Built from scratch to match every auth screen in that frontend exactly —
field names, error shapes, and flow order all mirror the UI.

## Requirements
- Python 3.11+

## Getting started
```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env            # then edit — see "Environment variables" below
python manage.py migrate
python manage.py seed_demo      # creates ready-to-use demo accounts (see below)
python manage.py runserver
```

The API is now at `http://127.0.0.1:8000/api/v1/`. Point the frontend at it via
`madar-frontend/.env` → `VITE_API_URL=http://127.0.0.1:8000/api/v1`.

Run the test suite (1,150+ tests covering every flow, including negative, permission and tenant-isolation cases):
```bash
python manage.py test
```

## Demo accounts (`seed_demo`)
Password for every seeded account is `Demo1234!`.
| Role | How to log in |
|---|---|
| Team | identifier `team@madar` |
| Teacher | identifier `ahmed@madar.test` or phone `201001234567` |
| Student (already claimed) | phone `201119998888` |
| Student (try the claim flow) | phone `201117776666` |

There's no "team signup" screen anywhere in the product, so team accounts are
provisioned by whoever runs the backend:
```bash
python manage.py create_team_user "team@madar" --name "اسم الفريق" --role super_admin
```

## Architecture
- **`accounts`** — the custom `User` model (one table for teacher/student/team,
  see the model's docstring for why), `PendingAuth` (backs every OTP-gated
  multi-step flow statelessly — the SPA just carries a `pending_id` from one
  step to the next instead of the server holding a session), serializers,
  views, JWT issuing.
- **`environments`** — `Environment` (a teacher's class/teaching space) and
  `EnvironmentMembership` (who can enter which environment, and when they
  last did — powers both env-select screens' "آخر دخول" line).

## Every endpoint, mapped to the screen that calls it
| Endpoint | Screen |
|---|---|
| `POST /auth/team/login/` | Team login |
| `POST /auth/teacher/login/` | Teacher login |
| `POST /auth/teacher/signup/` → `POST /auth/otp/teacher-signup/verify/` → `POST /auth/teacher/signup/environment/` | Teacher signup (3 steps) |
| `POST /auth/teacher/forgot/` → `POST /auth/otp/teacher-reset/verify/` → `POST /auth/teacher/forgot/reset/` | Teacher forgot-password |
| `POST /auth/student/login/` | Student login |
| `POST /auth/student/claim/` → `POST /auth/otp/student-claim/verify/` → `POST /auth/student/claim/activate/` | Student claim |
| `POST /auth/student/forgot/` → `POST /auth/otp/student-reset/verify/` → `POST /auth/student/forgot/reset/` | Student forgot-password |
| `POST /auth/otp/<flow>/resend/` | every OTP screen's "إعادة إرسال" timer |
| `POST /auth/token/refresh/`, `POST /auth/logout/`, `GET /auth/me/` | session plumbing |
| `GET /environments/teacher/`, `POST /environments/teacher/<id>/enter/` | Teacher environment select |
| `GET /environments/student/`, `POST /environments/student/<id>/enter/` | Student environment select |
| `POST /environments/students/` | *(new — see below)* |
| `GET /api/v1/health/` | load balancer / uptime checks (no auth) |

All under `/api/v1`. `<flow>` is one of `teacher-signup` / `teacher-reset` /
`student-claim` / `student-reset`.

## Madar Control Center (`/team`, API `/api/v1/control/`)
The internal team's operating console: users, environments, support tickets & complaints, finance (read-only),
AI monitoring, notifications, reports, audit log, system health and settings. App: `control/`.

* **Roles & permissions.** `team` accounts get a `TeamProfile` (role + per-person grants/revocations). Roles:
  `super_admin`, `admin`, `support_manager`, `support_agent`, `technical_support`, `finance_manager`,
  `content_manager`, `analyst` (editable in the UI; catalog in `control/permissions_catalog.py`). Every endpoint
  declares its permission and the server checks it on each request (`control/access.py`); hidden buttons are cosmetic.
  A team account **without** a profile (every account created before this feature) keeps only `knowledge.manage` —
  nothing widens by upgrading. Provision team members with
  `python manage.py create_team_user <id> --name … --role <role_key>`; there is no in-app or public team signup.
* **Escalation rules.** Nobody edits their own role/permissions/state, nobody grants a permission they lack, only a
  super admin touches a super admin, the last active super admin cannot be demoted or deactivated.
* **Audit log.** `AuditLog` is append-only (the model refuses update/delete). Writes: user edits/suspension, team and
  role changes, every ticket change, settings, notices. Reads of another person's/environment's private detail are
  logged too (`view`, de-duplicated for 10 minutes). Secret-looking keys are scrubbed before storage.
* **Support.** `Ticket` / `TicketMessage` (customer, agent, **internal** note) / `TicketEvent` (history). Teachers and
  students open and follow their own tickets (`/app/support`, `/learn/support`); the customer API filters internal
  notes at the query. Guardians have no account: staff log tickets for them. Attachments: png/jpg/gif/webp/pdf/txt,
  ≤3 per message, ≤5 MB, magic bytes checked, random stored names, served only through authenticated endpoints.
  Support metrics are computed from ticket timestamps/events.
* **Background jobs.** `process_notifications`, `process_ai_operations`, `process_guardian_alerts`,
  `purge_pending_auth` and the new `process_platform_notices` write a `JobRun` per execution; System Health shows only
  those records ("never recorded" when there are none).
* **Platform notices** go through the existing Web Push module. "Sent" means the push service accepted it — never
  "delivered". Sending is refused (409) when VAPID keys are not configured.
* **Finance** is read-only (no write endpoint exists); card tokens / agreement ids are never selected.

## Launch campaigns (`campaigns` app, Control Center → «الحملات»)

The team publishes a public link; teachers fill a short form on it; the first N are accepted and rewarded with free days.

* **Public** (`/api/v1/campaigns/<token>/` and `.../submit/`, page `/join/<token>`): shows the offer and adds ONE application. The token is a 192-bit bearer secret; a draft and an unknown link answer the same 404. Throttled per IP, per phone and per link; a honeypot field swallows bots; a phone/email that already applied gets the same answer as a new one (no oracle).
* **Capacity is exact**: `submit` runs under a row lock on the campaign, so two teachers racing for the last seat cannot both win. A cancelled application frees its seat.
* **The reward is free access, not money**: it is handed to `billing.services.grant_complimentary_days`, which writes a `ComplimentaryGrant` window (idempotent by `(source, source_ref)`, stacked AFTER the running trial/paid period so nothing is wasted). `entitlements.decide()` reads it as basis `complimentary` — every capability, no student cap. No payment, period or amount-owed row is ever created for it. A percentage off a paid plan is deliberately not built (it would touch the Kashier charge path).
* **Who is rewarded**: a teacher who already has an account is rewarded at once (by phone or email). Someone who applies first is `reserved`; at signup the reward is claimed ONLY for the contact they proved by OTP (a phone code proves the phone, an email code the email), so nobody can steal another person's reservation by signing up with their number. A campaign problem can never block signup.
* **Tiers**: optional bigger gifts by `students_count`, computed server-side at submission and stored on the application.
* **Team side**: `campaigns.view` / `campaigns.manage` (the built-in `admin` role gets both via migration `control/0004`; `super_admin` always has everything). Create/edit/publish/pause/close, rotate the link (kills the old one at once), list/filter applicants, cancel a reserved application, CSV export (needs `manage`, formula-safe). Opening the applicant list and every change are audited.

## What I added beyond the given screens (and why)
The provided frontend has no teacher dashboard, so **there was no screen
anywhere that actually creates a student record for the Claim flow to
claim** — Student Claim would otherwise always dead-end at "not found."
`POST /environments/students/` (teacher-only, phone + name + environment id)
is the minimum piece of real infrastructure needed to make that flow
genuinely work end-to-end. It's covered by tests and by `seed_demo`, but has
no frontend UI yet — wire it up wherever the real teacher dashboard lands.

I also found and fixed one real gap while wiring things up: the Student
Login screen's "نسيت كلمة المرور؟" link pointed at the **teacher's**
forgot-password screen (there simply wasn't a student one). I built a
proper student forgot-password flow (phone → OTP → new password), mirroring
the teacher one, and pointed the link at it.

## Security posture
- **Passwords**: hashed with Django's default (PBKDF2); the password policy
  (`accounts/validators.py`) is kept in exact lockstep with the frontend's
  `PW_RULES` in `src/auth/ui.jsx` — if one changes, update the other.
- **JWT** via `djangorestframework-simplest`: short-lived access tokens (30
  min), rotating refresh tokens with blacklisting (`/auth/logout/` actually
  revokes the refresh token, not just a client-side "forget the token").
- **OTP**: 6 digits, 5-minute expiry, hashed at rest (never stored in
  plaintext), max 5 attempts before lockout, purpose-scoped (a signup OTP
  cannot be replayed against the reset endpoint even with the same
  `pending_id` shape — tested explicitly).
- **Anti-enumeration**: forgot-password endpoints (teacher and student)
  return an identical response whether or not the identifier exists — tested
  explicitly. (Student Claim is deliberately the *opposite*: "no account
  found" is the product's own designed UX, since a teacher explicitly tells
  a student "I registered you with this number," so confirming that is the
  point, not a leak.)
- **Rate limiting** (DRF throttling): login endpoints, OTP request/verify,
  and other sensitive writes all have scoped rate limits (see
  `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]` in `settings.py`).
- **CORS**: explicit origin allow-list only, never a wildcard; no cookies/
  credentials involved (auth is header-based JWT), which keeps CSRF out of
  scope for the API itself.
- **Authorization**: every view requires authentication by default
  (`DEFAULT_PERMISSION_CLASSES`) unless a view explicitly opts out — a
  forgotten `permission_classes` can never accidentally expose an endpoint.
  Role checks (`IsTeacher`/`IsStudent`) are enforced on every environment
  endpoint (tested: a teacher cannot list/enter another teacher's
  environment; a student cannot hit teacher-only endpoints, and vice versa).
- **Production hardening auto-enables on `DJANGO_DEBUG=False`**: HSTS,
  secure cookies, SSL redirect, and the app refuses to boot at all with
  `DEBUG=False` and no real `DJANGO_SECRET_KEY` set. Verified with
  `manage.py check --deploy`.
- **No SMS/email provider is wired up** (that requires a paid third-party
  account I can't provision here). In `DEBUG` mode only, every OTP endpoint
  echoes the generated code back in the response (`debug_otp`) so the whole
  flow is testable without one — this is impossible to accidentally enable
  in production because it's gated on `DEBUG`, not just an env flag. Wire
  `accounts/models.py PendingAuth.set_new_otp()`'s caller sites to your SMS/
  email provider of choice before going live — search the codebase for
  `debug_otp`.

## Testing
- `python manage.py test` — the full unit/integration suite (1,152 tests at the last full run) (Django's test client),
  covering every flow's happy path plus the security-relevant edge cases
  above (wrong password, replayed/cross-purpose OTP, attempt lockout,
  enumeration, cross-tenant access, weak passwords, mismatched passwords,
  duplicate email/phone, already-claimed re-claim, blacklisted token reuse).
- The whole thing was also verified with real HTTP requests (not just
  Django's test client) — every endpoint, in the exact sequence and JSON
  shape the frontend actually sends — including a real CORS preflight
  check against the configured origin allow-list.

## Environment variables (`.env`)
See `.env.example` for the full list with comments. The important ones:
- `DJANGO_SECRET_KEY` — required in production; the app refuses to start
  with `DEBUG=False` and no real key set.
- `DJANGO_DEBUG` — defaults to `False` (secure by default).
- `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`,
  `DJANGO_CSRF_TRUSTED_ORIGINS` — comma-separated, no wildcards.
- `DB_NAME`/`DB_USER`/`DB_PASSWORD`/`DB_HOST`/`DB_PORT` — PostgreSQL connection (required; SQLite is no longer supported).

## Known limitations (being upfront about scope)
- No real SMS/email sending (see above).
- No teacher dashboard exists in the given frontend, so there's no UI for
  `POST /environments/students/` yet — it's real and tested, just needs a
  screen.
- PostgreSQL only (see `POSTGRESQL.md`; `docker-compose.yml` starts one locally).

## Deploying for real
`manage.py runserver` is dev-only (Django says so itself). For production:
```bash
pip install gunicorn
python manage.py collectstatic --noinput
gunicorn config.wsgi:application --bind 0.0.0.0:8000
```
Put this behind a real reverse proxy (nginx/Caddy) that terminates TLS —
`SECURE_SSL_REDIRECT`/HSTS assume HTTPS reaches Django already, whether
directly or via `X-Forwarded-Proto` from the proxy. Set every variable in
`.env.example` for real (especially `DJANGO_SECRET_KEY`,
`DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`) — the app refuses to boot
with `DEBUG=False` and the placeholder secret key, on purpose.


## لوحة المعلم (v2) — ما تغيّر
- مراجعة الأمان: `SECURITY.md` • المطابقة للوثائق: `../CONFORMANCE.md`
- بعد سحب هذه النسخة: `python manage.py migrate` (يحافظ على بياناتك؛ خذ نسخة احتياطية من قاعدة PostgreSQL أولًا).
- الـ workers (عمليات منفصلة في الإنتاج):
  ```bash
  python manage.py process_notifications     # تسليم الإشعارات (غير متزامن)
  python manage.py process_ai_operations     # المساعد + اقتراح الحالة
  python manage.py purge_pending_auth        # يوميًا: حذف تدفقات OTP المنتهية
  python manage.py process_guardian_alerts --loop   # تحذيرات أولياء الأمور التلقائية (كل ساعة افتراضيًا)
  ```
- نقاط جديدة (كلها داخل بيئة المعلم النشطة `X-Madar-Environment` ومحصورة بها):
  `scheduling/{schedules,sessions/generate,sessions/<id>/roster,attendance/mark,recitation/mark}` •
  `financials/monthly` • `evaluation/{monthly,ratings,ratings/publish,states,notes}` •
  `ai/state-recommendations` • `content/<id>/publish` • `notifications/{broadcast,summary,retry-failed}` •
  `environments/{overview,current}` • `auth/{change-password,sign-out-everywhere}` والتعديل `PATCH auth/me`.
- أرقام الهاتف: ترسلها دائمًا برمز الدولة (`+20 100 …`). تُخزَّن بصيغة `201001234567`.
- الاختبارات: `python manage.py test` (280).

> **مهم بعد التحديث:** شغّل `python manage.py migrate` — الـ migration `0004_canonical_phones` يوحّد صيغة أرقام الحسابات القديمة (وإلا يفشل دخول من سُجّل قبل التحديث). للتشخيص: `python manage.py diagnose_login <رقم أو بريد>` (وضع DEBUG فقط).


## لوحة الطالب
- نقاط `/api/v1/student/*` (تتطلب دور طالب + `X-Madar-Environment` لبيئة هو نشط فيها): `overview` • `attendance` • `recitation` • `payments` • `evaluation` • `videos` • `notifications` (+`read-all`, `<id>/read`) • `quizzes` (+`operations/<id>`, `<id>`, `<id>/submit`) • `assistant`.
- `python manage.py migrate` (يضيف `studentarea` و`ContentItem.quiz_source` وأنواع جديدة في `ai`).
- الاختبارات والمساعد الدراسي يُعالَجان داخل الخادم نفسه فور الطلب (`AI_WORKER_MODE=thread`، الافتراضي) فلا حاجة لتشغيل worker منفصل؛ والأمر `process_ai_operations` يبقى متاحًا كشبكة أمان (يلتقط ما فاته أو ما تعطّل) ويمكن تشغيله بجانبه بأمان (كل عملية تُعالَج مرة واحدة فقط).
- الاختبارات: `python manage.py test` (312).


## لوحة ولي الأمر
ولي الأمر بلا حساب: يدخل برقم هاتفه المسجّل عند المعلم + كود الطالب، فيحصل على جلسة قصيرة مرتبطة بطالب واحد (`Authorization: Parent <token>`). كل ما يلي للقراءة، عدا استثنائين مذكورين.
- **ما يراه** (`GET /api/v1/parent/overview/`): الحضور والتسميع والمدفوعات والتقييم الشهري • درجات الامتحانات (أعلى محاولة) • الفيديوهات ونسب مشاهدتها • كويزات الذكاء الاصطناعي • مواعيد الحصص والقادمة منها • رسم تطور 6 أشهر • رسائل المعلم وردوده • الترتيب بين الزملاء (إن فعّله المعلم). ملاحظات المعلم الخاصة لا تظهر أبدًا.
- **ما يكتبه ولي الأمر (الاستثناءان الوحيدان):** `POST parent/messages/<id>/read/` يسجّل وقت فتح رسالة عن ابنه • `POST parent/messages/<id>/reply/` رد قصير (500 حرف، 3 ردود لكل رسالة، 20/ساعة لكل طالب).
- **المعلم** (داخل بيئته فقط، `X-Madar-Environment`):
  - `guardian-messages/` — `POST` إرسال تحذير/ملاحظة عن طالب، `GET ?enrollment=<id>` سجل الرسائل مع وقت القراءة والردود.
  - `guardian-messages/unread/` و`read-replies/` — عدّاد الردود الجديدة لكل طالب وتصفيره.
  - `guardian-messages/settings/` — `GET/PUT` التحذيرات التلقائية (مغلقة افتراضيًا): حدّ الغياب، نسبة الامتحان، يوم تذكير المصروفات (القيمة 0 تعطّل القاعدة)، وإظهار الترتيب لولي الأمر.
- **التحذيرات التلقائية** يكتبها `process_guardian_alerts` (آمن للتكرار: رسالة واحدة لكل طالب لكل شهر/امتحان). يعمل تلقائيًا من داخل خادم الويب (انظر «الحصص الأونلاين وتذكيراتها»)؛ مع `external` شغّله كخدمة دائمة.
- لا يصل لولي الأمر أي إشعار خارج البوابة (لا SMS ولا واتساب) قبل ربط مزوّد في `OTP_SMS_BACKEND`.
- بعد السحب: `python manage.py migrate` (تطبيق `parents` له جداول الآن).


## الذكاء الاصطناعي — السرعة والإعداد
- `AI_PROVIDER=llm` يفعّل النموذج الحقيقي في **توليد الاختبارات** و**المساعد الدراسي** (إجابته من مواد قاعدة المعرفة المنشورة فقط؛ بلا مادة لا يُستدعى النموذج ويُقال للطالب ذلك). اقتراح حالة الطالب الشهري يبقى قاعدة حسابية شفافة.
- `AI_WORKER_MODE=thread` (الافتراضي) يبدأ المعالجة لحظة حفظ الطلب؛ `external` يترك كل شيء للأمر `process_ai_operations`. `AI_INLINE_WORKERS=4` حدّ الاتصالات المتزامنة بالنموذج من هذه العملية.
- `QUIZ_VALIDATION_PARALLEL=True` يشغّل فحص «هل المحتوى تعليمي؟» بالتوازي مع أول محاولة توليد (ينتظر الطالب استدعاءً واحدًا لا اثنين)، مع بقاء القاعدة: لا يصل طالبًا اختبار من محتوى مرفوض. `QUIZ_VALIDATION_SAMPLE_CHARS=9000` يحدّد ما يقرؤه المصنِّف من النص الطويل (البداية والوسط والنهاية).
- `GEMINI_THINKING` اختياري: النماذج «المفكِّرة» أبطأ؛ جرّب `0` (Gemini 2.5) أو `low`/`minimal` (Gemini 3) ثم `python manage.py check_llm_provider` للتأكد أن النموذج يقبله.
- أزمنة كل اختبار مولَّد محفوظة في `AIOperation.metadata["timings_ms"]` (`content_check` / `generation` / `total`) للمتابعة.

## الحصص الأونلاين وتذكيراتها

**بعد سحب هذه النسخة:** `python manage.py migrate` (إضافة فقط: لا تحذف ولا تغيّر بيانات موجودة؛ خذ نسخة احتياطية أولًا)
ثم أعد تشغيل الخادم.

**المعلم:** عند إنشاء مجموعة يفعّل «حصص أونلاين» ويضع رابط الاجتماع (Teams أو Zoom أو Google Meet، ‏https فقط) وأيام الحصة ووقتها.
يمكن تغيير الرابط أو حذفه لاحقًا من «تعديل»، والمواعيد من «المواعيد».

**التذكير:** قبل كل حصة بساعة.
* الطالب: إشعار داخل مدار + إشعار على الجهاز.
* ولي الأمر: إشعار على الأجهزة التي فعّلها من صفحة المتابعة (ليس له حساب أو صندوق إشعارات).
  لا يصله شيء قبل أن يفعّل الإشعارات مرة واحدة.

**من يرسل التذكير:** خيط داخل خادم الويب يعمل كل دقيقة (`NOTIFICATION_WORKER_MODE=thread`، الافتراضي)، فيلزم أن يبقى الخادم
يعمل (الاستضافة التي تُنيم الخدمة عند الخمول تؤخّر التذكيرات). البديل مع `external`:

```bash
python manage.py process_class_reminders --loop      # أو من cron كل دقيقة بدون --loop
python manage.py process_notifications --loop
```

التشغيل من أكثر من عملية آمن: قيد فريد في قاعدة البيانات يمنع تكرار التذكير.

**الأمان:**
* الرابط لا يوجد في نص أي إشعار، ولا في قوائم الطالب أو ولي الأمر؛ يُسلَّم فقط عند طلب الدخول، بعد التحقق من العضوية
  في المجموعة، ومن قبل الموعد بساعة حتى نهاية الحصة.
* إشعار ولي الأمر يفتح رابطًا موقّعًا لحصة واحدة (ينتهي خلال 24 ساعة، ويتوقف إذا خرج الطالب من المجموعة أو تغيّر رقم ولي الأمر).
  من يحصل على هذا الرابط نفسه يقدر يفتحه، لذلك لا يُشارك.
* رابط Teams بعد ظهوره يمكن نسخه وإرساله لغير الأعضاء: فعّل **غرفة الانتظار (Lobby)** في الاجتماع.

**كل الإشعارات تصل للموبايل والتطبيق مغلق** (بعد أن يضغط كل مستخدم «تفعيل الإشعارات» مرة على جهازه):
* الطالب: كل إشعارات صندوقه.
* ولي الأمر: كل إشعار يخص ابنه (غياب، لم يذاكر، فيديو/ملف/امتحان، التقييم، رسالة جماعية)، ورسائل المعلم وتنبيهاته،
  والتحذيرات التلقائية، وتذكير الحصة.
* المعلم: ردود أولياء الأمور، وردود الدعم، وإشعارات المنصة. والطالب كذلك تصله ردود الدعم.

الإرسال فوري من داخل خادم الويب، وما تعذّر تسليمه يُعاد (حتى 5 مرات). التحذيرات التلقائية التي فعّلها المعلم تعمل الآن
وحدها كل ساعة بين 9 صباحًا و9 مساءً (بتوقيت الخادم المحدد في `DJANGO_TIME_ZONE`). مع `NOTIFICATION_WORKER_MODE=external`
شغّل أيضًا `process_platform_notices --loop` و`process_guardian_alerts --loop`.

**تشغيل الإشعارات على الأجهزة:** تحتاج `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` (أمر `generate_vapid_keys` مرة واحدة فقط)،
والموقع على **HTTPS** (أو localhost للتجربة). على iPhone/iPad (‏iOS 16.4 أو أحدث) يجب إضافة الموقع إلى الشاشة الرئيسية أولًا.
زر «إرسال إشعار تجريبي» يؤكد أن الجهاز يستقبل.
