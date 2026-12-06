"""
Launch campaigns — behaviour of the public link, the team console and the reward.

Proven here: a draft/unknown link reveals nothing; capacity is exact (also under concurrent submissions); duplicate
applicants cost no seat and reveal nothing; the reward is computed server-side from tiers; an existing teacher is
rewarded at once and a new one only for the contact they PROVE at signup; a reward failure never loses an
application or blocks signup; the team console is permission-checked, audited, and its CSV cannot run formulas.
"""
import csv
import io
import threading
from unittest import mock

from django.core.cache import cache
from django.db import connections
from django.test import SimpleTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.testing import TestCase
from billing.entitlements import Basis, decide
from billing.models import ComplimentaryGrant, Subscription
from billing.services import start_trial
from control.models import AuditLog, Role, TeamProfile
from environments.models import Environment, EnvironmentMembership

from . import services
from .models import Application, Campaign

D = timezone.timedelta
PW = "Str0ng!Pass"
P = "/api/v1/campaigns/"
C = "/api/v1/control/campaigns/"
_n = [0]


def phone(n):
    return f"2010{n:08d}"


def make_campaign(**kw):
    kw.setdefault("title", "عرض الإطلاق")
    kw.setdefault("capacity", 10)
    kw.setdefault("status", Campaign.Status.ACTIVE)
    return Campaign.objects.create(**kw)


def form(n=1, **over):
    d = {"name": f"معلم {n}", "phone": phone(n), "email": f"t{n}@example.com", "subject": "رياضيات"}
    d.update(over)
    return d


def team(role="admin"):
    _n[0] += 1
    u = User.objects.create_user(username=f"c{_n[0]}@madar", role="team", name=f"عضو {_n[0]}", password=PW,
                                 is_active=True, is_verified=True)
    TeamProfile.objects.create(user=u, role=Role.objects.get(key=role))
    return u


def client_for(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


def teacher(n=1, trial=True):
    t = User.objects.create_user(role="teacher", name=f"مدرس {n}", email=f"exist{n}@example.com", phone=phone(500 + n),
                                 password=PW, is_active=True, is_verified=True)
    env = Environment.objects.create(owner=t, name=f"بيئة {n}")
    EnvironmentMembership.objects.create(user=t, environment=env, role="owner")
    if trial:
        start_trial(environment=env, activated_at=timezone.now())
    return t, env


class PublicInfoTests(TestCase):
    def test_unknown_and_draft_links_are_the_same_404(self):
        draft = make_campaign(status="draft")
        a = APIClient().get(P + "nope/")
        b = APIClient().get(P + draft.token + "/")
        self.assertEqual((a.status_code, b.status_code), (404, 404))
        self.assertEqual(a.json(), b.json())
        self.assertEqual(APIClient().post(P + draft.token + "/submit/", form()).status_code, 404)
        self.assertEqual(Application.objects.count(), 0)

    def test_open_campaign_shows_only_marketing_content(self):
        c = make_campaign(description="وصف", reward_days=30, capacity=5,
                          extra_fields={"subject": "required", "city": "off", "stage": "off",
                                        "students_count": "optional", "notes": "off"})
        Application.objects.create(campaign=c, name="س", phone=phone(9), email="s@e.com", reward_days=30)
        body = APIClient().get(P + c.token + "/").json()
        self.assertEqual(body["state"], "open")
        self.assertEqual((body["capacity"], body["remaining"], body["reward_days"]), (5, 4, 30))
        self.assertEqual(body["fields"], {"subject": "required", "students_count": "optional"})
        flat = str(body)
        for secret in ("id", "token", "phone", "email", "t9@"):
            self.assertNotIn(f"'{secret}'", flat)

    def test_remaining_can_be_hidden(self):
        c = make_campaign(show_remaining=False)
        body = APIClient().get(P + c.token + "/").json()
        self.assertIsNone(body["remaining"])
        self.assertIsNone(body["capacity"])

    def test_states(self):
        now = timezone.now()
        cases = {
            "paused": dict(status="paused"), "closed": dict(status="closed"),
            "upcoming": dict(opens_at=now + D(days=1)), "closed ": dict(closes_at=now - D(minutes=1)),
        }
        for want, kw in cases.items():
            c = make_campaign(**kw)
            self.assertEqual(APIClient().get(P + c.token + "/").json()["state"], want.strip(), want)
        full = make_campaign(capacity=1)
        Application.objects.create(campaign=full, name="س", phone=phone(1), email="a@e.com", reward_days=30)
        body = APIClient().get(P + full.token + "/").json()
        self.assertEqual(body["state"], "full")
        self.assertEqual(body["unavailable_message"], full.closed_message)


class SubmitTests(TestCase):
    def setUp(self):
        super().setUp()
        self.c = make_campaign(capacity=3)
        self.api = APIClient()

    def post(self, data, campaign=None):
        return self.api.post(P + (campaign or self.c).token + "/submit/", data)

    def test_success_stores_normalised_data_and_renders_the_teams_message(self):
        self.c.success_title = "أهلًا {name}"
        self.c.success_message = "حجزنا لك {days} يومًا في {campaign}. {0} {name.__class__}"
        self.c.save()
        r = self.post(form(1, name="  أحمد   علي ", phone="+20 10 0000 0001", email="  A@Example.COM "))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["title"], "أهلًا أحمد علي")
        self.assertEqual(r.json()["message"], "حجزنا لك 30 يومًا في عرض الإطلاق. {0} {name.__class__}")
        a = Application.objects.get()
        self.assertEqual((a.name, a.phone, a.email, a.status, a.reward_days),
                         ("أحمد علي", phone(1), "a@example.com", "reserved", 30))

    def test_validation(self):
        bad = [
            form(1, phone="123"), form(1, phone="01000000001"), form(1, email="nope"), form(1, name="ا"),
            form(1, name="   "), {k: v for k, v in form(1).items() if k != "subject"}, form(1, subject=""),
        ]
        for data in bad:
            cache.clear()   # the per-phone throttle (tested separately) must not mask the validation under test
            r = self.post(data)
            self.assertEqual(r.status_code, 400, data)
            self.assertEqual(r.json()["code"], "validation_error")
        self.assertEqual(Application.objects.count(), 0)

    def test_switched_off_fields_are_not_accepted_and_numbers_are_bounded(self):
        self.c.extra_fields = {"subject": "off", "stage": "off", "city": "off", "notes": "off",
                               "students_count": "optional"}
        self.c.save()
        self.assertEqual(self.post(form(1, city="القاهرة", notes="x")).status_code, 201)
        a = Application.objects.get()
        self.assertEqual((a.city, a.notes, a.subject), ("", "", ""))
        for n in (-1, 100001, "abc", 1.5):
            self.assertEqual(self.post(form(2, students_count=n)).status_code, 400, n)

    def test_hostile_bodies_are_400_not_500(self):
        for body in ([], [1, 2], "x", {"name": {"a": 1}, "phone": [1], "email": None}):
            r = APIClient(raise_request_exception=False).post(P + self.c.token + "/submit/", body, format="json")
            self.assertEqual(r.status_code, 400, body)

    def test_control_and_bidi_characters_are_stripped(self):
        self.post(form(1, name="علي\u202e\x07 حسن"))
        self.assertEqual(Application.objects.get().name, "علي حسن")

    def test_duplicate_phone_or_email_costs_no_seat_and_looks_identical(self):
        first = self.post(form(1))
        same_phone = self.post(form(1, email="other@example.com"))
        same_email = self.post(form(1, phone=phone(2)))
        for r in (same_phone, same_email):
            self.assertEqual(r.status_code, first.status_code)
            self.assertEqual(r.json().keys(), first.json().keys())
        self.assertEqual(Application.objects.count(), 1)

    def test_capacity_is_exact(self):
        codes = [self.post(form(i)).status_code for i in range(1, 6)]
        self.assertEqual(codes, [201, 201, 201, 409, 409])
        r = self.post(form(9))
        self.assertEqual(r.json()["code"], "campaign_full")
        self.assertEqual(r.json()["detail"], self.c.closed_message)
        self.assertEqual(Application.objects.count(), 3)

    def test_a_cancelled_application_frees_its_seat_and_its_phone(self):
        for i in (1, 2, 3):
            self.post(form(i))
        self.assertEqual(self.post(form(4)).status_code, 409)
        services.cancel_application(Application.objects.get(phone=phone(1)).pk)
        self.assertEqual(self.post(form(1)).status_code, 201)   # same person may apply again
        self.assertEqual(Application.objects.exclude(status="cancelled").count(), 3)

    def test_not_open_states_refuse_with_409(self):
        now = timezone.now()
        for kw, state in ((dict(status="paused"), "paused"), (dict(status="closed"), "closed"),
                          (dict(opens_at=now + D(hours=1)), "upcoming"), (dict(closes_at=now - D(hours=1)), "closed")):
            c = make_campaign(**kw)
            r = self.post(form(1), c)
            self.assertEqual((r.status_code, r.json()["state"]), (409, state))
        self.assertEqual(Application.objects.count(), 0)

    def test_honeypot_looks_like_success_and_stores_nothing(self):
        r = self.post(form(1, website="http://spam"))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(Application.objects.count(), 0)

    def test_reward_tiers_are_computed_server_side(self):
        self.c.reward_days = 30
        self.c.reward_tiers = [{"min_students": 50, "days": 40}, {"min_students": 200, "days": 60}]
        self.c.extra_fields = {**self.c.extra_fields, "students_count": "optional"}
        self.c.capacity = 10
        self.c.save()
        expect = {1: (None, 30), 2: (10, 30), 3: (50, 40), 4: (199, 40), 5: (200, 60), 6: (5000, 60)}
        for i, (n, days) in expect.items():
            r = self.post(form(i, **({"students_count": n} if n is not None else {}), reward_days=999))
            self.assertEqual(r.json()["reward_days"], days, i)
            self.assertEqual(Application.objects.get(phone=phone(i)).reward_days, days)

    def test_editing_the_campaign_later_does_not_change_a_promise_already_made(self):
        self.post(form(1))
        self.c.reward_days = 5
        self.c.save()
        self.assertEqual(Application.objects.get().reward_days, 30)

    def test_the_phone_is_throttled(self):
        codes = [self.post(form(1, email=f"x{i}@e.com")).status_code for i in range(7)]
        self.assertEqual(codes[:5], [201] * 5)
        self.assertEqual(codes[5:], [429, 429])


class RewardTests(TestCase):
    def setUp(self):
        super().setUp()
        self.c = make_campaign(reward_days=30)
        self.api = APIClient()

    def post(self, data):
        return self.api.post(P + self.c.token + "/submit/", data)

    def test_an_existing_teacher_is_rewarded_at_once_by_phone(self):
        t, env = teacher(1)
        self.post(form(1, phone=phone(501), email="different@example.com"))
        a = Application.objects.get()
        self.assertEqual((a.status, a.user_id, a.environment_id), ("granted", t.id, env.id))
        self.assertIsNotNone(a.granted_at)
        g = ComplimentaryGrant.objects.get(environment=env)
        self.assertEqual((g.days, g.source, g.source_ref), (30, "campaign", str(a.id)))
        self.assertEqual(decide(env, now=g.starts_at + D(days=1)).basis, Basis.COMPLIMENTARY)

    def test_an_existing_teacher_is_rewarded_by_email_too(self):
        t, env = teacher(2)
        self.post(form(1, email="EXIST2@example.com"))
        self.assertEqual(Application.objects.get().status, "granted")

    def test_inactive_teachers_and_students_are_not_rewarded(self):
        t, env = teacher(3)
        t.is_active = False
        t.save()
        User.objects.create_user(role="student", name="طالب", phone=phone(77), password=PW, is_active=True)
        self.post(form(1, phone=phone(503), email="z1@e.com"))
        self.post(form(2, phone=phone(77), email="z2@e.com"))
        self.assertEqual(set(Application.objects.values_list("status", flat=True)), {"reserved"})
        self.assertEqual(ComplimentaryGrant.objects.count(), 0)

    def test_a_failed_reward_never_loses_the_application(self):
        teacher(4)
        with mock.patch("campaigns.services.grant_complimentary_days", side_effect=RuntimeError("boom")):
            r = self.post(form(1, phone=phone(504)))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(Application.objects.get().status, "reserved")
        self.assertEqual(ComplimentaryGrant.objects.count(), 0)

    def test_a_granted_application_cannot_be_granted_again(self):
        t, env = teacher(5)
        self.post(form(1, phone=phone(505)))
        a = Application.objects.get()
        self.assertIsNone(services._grant_application(a.pk, t, env, timezone.now()))
        self.assertEqual(ComplimentaryGrant.objects.count(), 1)


class SignupClaimTests(TestCase):
    """The reward for someone who applies BEFORE having an account: given at signup, only for the contact they
    proved by OTP."""

    def setUp(self):
        super().setUp()
        self.c = make_campaign(reward_days=30)
        self.api = APIClient()

    def apply(self, ph, email):
        r = self.api.post(P + self.c.token + "/submit/", form(1, phone=ph, email=email))
        self.assertEqual(r.status_code, 201, r.content)

    def signup(self, ph, email, channel):
        r = self.api.post("/api/v1/auth/teacher/signup/", {
            "name": "سارة", "email": email, "phone": ph, "password": PW, "password2": PW, "otp_channel": channel})
        self.assertEqual(r.status_code, 200, r.content)
        pid = r.data["pending_id"]
        ok = self.api.post("/api/v1/auth/otp/teacher-signup/verify/", {"pending_id": pid, "code": r.data["debug_otp"]})
        self.assertEqual(ok.status_code, 200, ok.content)
        env = self.api.post("/api/v1/auth/teacher/signup/environment/", {"pending_id": pid, "name": "بيئتي"})
        self.assertEqual(env.status_code, 201, env.content)
        return User.objects.get(email=email.lower())

    def test_phone_verified_signup_claims_the_phone_reservation_after_the_trial(self):
        self.apply(phone(31), "claim@example.com")
        user = self.signup(phone(31), "claim@example.com", "phone")
        a = Application.objects.get()
        self.assertEqual((a.status, a.user_id), ("granted", user.id))
        env = Environment.objects.get(owner=user)
        sub = Subscription.objects.get(environment=env)
        g = ComplimentaryGrant.objects.get(environment=env)
        self.assertEqual(g.starts_at, sub.trial_started_at + D(days=16))
        self.assertEqual(decide(env).basis, Basis.TRIAL)
        self.assertEqual(decide(env, now=g.starts_at + D(days=1)).basis, Basis.COMPLIMENTARY)

    def test_signing_up_with_someones_phone_through_the_EMAIL_code_does_not_claim_their_reward(self):
        self.apply(phone(32), "victim@example.com")
        self.signup(phone(32), "attacker@example.com", "email")
        self.assertEqual(Application.objects.get().status, "reserved")
        self.assertEqual(ComplimentaryGrant.objects.count(), 0)

    def test_signing_up_with_someones_email_through_the_PHONE_code_does_not_claim_it_either(self):
        self.apply(phone(33), "owner@example.com")
        self.signup(phone(34), "owner@example.com", "phone")
        self.assertEqual(Application.objects.get().status, "reserved")

    def test_email_verified_signup_claims_the_email_reservation(self):
        self.apply(phone(35), "mail@example.com")
        self.signup(phone(36), "mail@example.com", "email")
        self.assertEqual(Application.objects.get().status, "granted")

    def test_a_campaign_failure_never_blocks_signup(self):
        self.apply(phone(37), "ok@example.com")
        with mock.patch("campaigns.services.grant_complimentary_days", side_effect=RuntimeError("boom")):
            user = self.signup(phone(37), "ok@example.com", "phone")
        self.assertTrue(Environment.objects.filter(owner=user).exists())
        self.assertTrue(Subscription.objects.filter(environment__owner=user).exists())
        self.assertEqual(Application.objects.get().status, "reserved")

    def test_a_cancelled_reservation_is_never_claimed(self):
        self.apply(phone(38), "gone@example.com")
        services.cancel_application(Application.objects.get().pk)
        self.signup(phone(38), "gone@example.com", "phone")
        self.assertEqual(ComplimentaryGrant.objects.count(), 0)


class ConcurrencyTests(SimpleTestCase):
    """Real threads, real commits. Not a TestCase (its wrapping transaction hides rows from other connections) and
    not a TransactionTestCase (that would empty the seeded plans/roles other tests need): the rows are created for
    real, in autocommit, and removed in `finally`."""

    databases = {"default"}

    def test_the_last_seats_are_never_oversold(self):
        c = Campaign.objects.create(title="سباق", capacity=3, status="active")
        results, lock = [], threading.Lock()

        def worker(i):
            try:
                try:
                    services.submit(c.pk, {"name": f"م{i}", "phone": phone(900 + i), "email": f"r{i}@e.com"})
                    out = "ok"
                except services.CampaignUnavailable as e:
                    out = e.state
                with lock:
                    results.append(out)
            finally:
                connections.close_all()

        try:
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(sorted(results), ["full"] * 9 + ["ok"] * 3, results)
            self.assertEqual(Application.objects.filter(campaign=c).count(), 3)
        finally:
            Application.objects.filter(campaign=c).delete()
            c.delete()


class TeamApiTests(TestCase):
    def setUp(self):
        super().setUp()
        self.admin = team("admin")
        self.api = client_for(self.admin)
        self.body = {"title": "عرض الإطلاق الكبير", "capacity": 50, "reward_days": 30,
                     "success_message": "شكرًا {name}", "success_title": "تم"}

    def create(self, **over):
        r = self.api.post(C, {**self.body, **over})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    # ---- permissions
    def test_permissions_are_enforced_by_the_server(self):
        c = self.create()
        no_perm = client_for(team("support_agent"))
        for call in (lambda a: a.get(C), lambda a: a.post(C, self.body), lambda a: a.get(f"{C}{c['id']}/applications/"),
                     lambda a: a.get(f"{C}{c['id']}/export/")):
            self.assertEqual(call(no_perm).status_code, 403)
        viewer = team("support_agent")
        TeamProfile.objects.filter(user=viewer).update(extra_permissions=["campaigns.view"])
        v = client_for(User.objects.get(pk=viewer.pk))
        self.assertEqual(v.get(C).status_code, 200)
        self.assertEqual(v.get(f"{C}{c['id']}/applications/").status_code, 200)
        for call in (lambda a: a.post(C, self.body), lambda a: a.patch(f"{C}{c['id']}/", {"title": "x" * 5}),
                     lambda a: a.post(f"{C}{c['id']}/status/", {"status": "active"}),
                     lambda a: a.post(f"{C}{c['id']}/rotate-link/"), lambda a: a.get(f"{C}{c['id']}/export/"),
                     lambda a: a.delete(f"{C}{c['id']}/")):
            self.assertEqual(call(v).status_code, 403)

    def test_teachers_and_students_never_reach_it(self):
        t, _ = teacher(8)
        self.assertEqual(client_for(t).get(C).status_code, 403)

    def test_built_in_roles(self):
        self.assertEqual(client_for(team("admin")).get(C).status_code, 200)
        self.assertEqual(client_for(team("super_admin")).get(C).status_code, 200)
        self.assertEqual(client_for(team("finance_manager")).get(C).status_code, 403)

    # ---- create / edit
    def test_create_starts_as_a_draft_and_is_audited(self):
        c = self.create()
        self.assertEqual((c["status"], c["taken"], c["remaining"], c["public_state"]), ("draft", 0, 50, "draft"))
        self.assertEqual(len(c["token"]), 32)
        self.assertTrue(AuditLog.objects.filter(action="campaign.create", entity_id=str(c["id"])).exists())

    def test_validation(self):
        bad = [
            {"title": "ab"}, {"capacity": 0}, {"capacity": 100001}, {"reward_days": 0}, {"reward_days": 366},
            {"success_message": "  "}, {"extra_fields": {"hack": "required"}}, {"extra_fields": {"city": "maybe"}},
            {"extra_fields": "x"},
            {"opens_at": "2030-01-02T00:00:00Z", "closes_at": "2030-01-01T00:00:00Z"},
            {"reward_tiers": [{"min_students": 10, "days": 40}]},   # students_count is off by default? see below
            {"reward_tiers": "x"}, {"reward_tiers": [1]},
        ]
        for extra in bad:
            payload = {**self.body, **extra}
            if "reward_tiers" in extra:
                payload["extra_fields"] = {"students_count": "off"} if extra["reward_tiers"] != "x" else {}
            r = self.api.post(C, payload)
            self.assertEqual(r.status_code, 400, extra)
        self.assertEqual(Campaign.objects.count(), 0)

    def test_tier_rules(self):
        ok = {"extra_fields": {"students_count": "optional"}}
        self.assertEqual(self.api.post(C, {**self.body, **ok, "reward_tiers": [
            {"min_students": 100, "days": 60}, {"min_students": 50, "days": 40}]}).status_code, 201)
        for tiers in ([{"min_students": 50, "days": 30}],                                   # not above base
                      [{"min_students": 50, "days": 40}, {"min_students": 50, "days": 50}],   # duplicate threshold
                      [{"min_students": 50, "days": 40}, {"min_students": 100, "days": 40}],  # not increasing
                      [{"min_students": 0, "days": 40}], [{"min_students": 5, "days": 400}],
                      [{"min_students": i + 1, "days": 31 + i} for i in range(6)]):
            r = self.api.post(C, {**self.body, **ok, "reward_tiers": tiers})
            self.assertEqual(r.status_code, 400, tiers)

    def test_capacity_cannot_drop_below_the_seats_in_use(self):
        c = self.create(capacity=5)
        camp = Campaign.objects.get(pk=c["id"])
        for i in range(3):
            Application.objects.create(campaign=camp, name="س", phone=phone(i), email=f"{i}@e.com", reward_days=30)
        self.assertEqual(self.api.patch(f"{C}{c['id']}/", {"capacity": 2}).status_code, 400)
        r = self.api.patch(f"{C}{c['id']}/", {"capacity": 3})
        self.assertEqual((r.status_code, r.json()["remaining"]), (200, 0))

    def test_edit_is_audited_with_a_diff_and_a_noop_is_not(self):
        c = self.create()
        self.api.patch(f"{C}{c['id']}/", {"title": "عنوان جديد تمامًا"})
        row = AuditLog.objects.get(action="campaign.update")
        self.assertEqual(row.before, {"title": "عرض الإطلاق الكبير"})
        self.api.patch(f"{C}{c['id']}/", {"title": "عنوان جديد تمامًا"})
        self.assertEqual(AuditLog.objects.filter(action="campaign.update").count(), 1)

    # ---- lifecycle
    def test_status_transitions(self):
        c = self.create()
        url = f"{C}{c['id']}/status/"
        self.assertEqual(self.api.post(url, {"status": "paused"}).status_code, 400)     # draft -> paused no
        self.assertEqual(self.api.post(url, {"status": "draft"}).status_code, 400)
        self.assertEqual(self.api.post(url, {"status": "active"}).json()["public_state"], "open")
        self.assertEqual(self.api.post(url, {"status": "active"}).status_code, 200)     # idempotent
        self.assertEqual(self.api.post(url, {"status": "paused"}).json()["public_state"], "paused")
        self.assertEqual(self.api.post(url, {"status": "closed"}).json()["public_state"], "closed")
        self.assertEqual(self.api.post(url, {"status": "active"}).status_code, 200)     # reopen
        self.assertEqual(AuditLog.objects.filter(action="campaign.status").count(), 4)

    def test_cannot_activate_an_already_expired_campaign(self):
        c = self.create(closes_at=(timezone.now() - D(days=1)).isoformat())
        self.assertEqual(self.api.post(f"{C}{c['id']}/status/", {"status": "active"}).status_code, 400)

    def test_rotating_the_link_kills_the_old_one_at_once(self):
        c = self.create()
        self.api.post(f"{C}{c['id']}/status/", {"status": "active"})
        old = c["token"]
        self.assertEqual(APIClient().get(P + old + "/").status_code, 200)
        new = self.api.post(f"{C}{c['id']}/rotate-link/").json()["token"]
        self.assertNotEqual(old, new)
        self.assertEqual(APIClient().get(P + old + "/").status_code, 404)
        self.assertEqual(APIClient().post(P + old + "/submit/", form()).status_code, 404)
        self.assertEqual(APIClient().get(P + new + "/").status_code, 200)

    def test_only_an_untouched_draft_can_be_deleted(self):
        c = self.create()
        self.assertEqual(self.api.delete(f"{C}{c['id']}/").status_code, 204)
        c2 = self.create()
        self.api.post(f"{C}{c2['id']}/status/", {"status": "active"})
        self.assertEqual(self.api.delete(f"{C}{c2['id']}/").status_code, 409)
        c3 = self.create()
        Application.objects.create(campaign_id=c3["id"], name="س", phone=phone(1), email="a@e.com", reward_days=1)
        self.assertEqual(self.api.delete(f"{C}{c3['id']}/").status_code, 409)

    def test_list_counts_and_filters(self):
        a = self.create(title="الأولى هنا")
        self.create(title="الثانية هنا")
        camp = Campaign.objects.get(pk=a["id"])
        Application.objects.create(campaign=camp, name="س", phone=phone(1), email="1@e.com", reward_days=30)
        Application.objects.create(campaign=camp, name="ع", phone=phone(2), email="2@e.com", reward_days=30,
                                   status="granted")
        Application.objects.create(campaign=camp, name="ص", phone=phone(3), email="3@e.com", reward_days=30,
                                   status="cancelled")
        body = self.api.get(C, {"search": "الأولى"}).json()
        self.assertEqual(body["count"], 1)
        row = body["results"][0]
        self.assertEqual((row["reserved"], row["granted"], row["cancelled"], row["taken"], row["remaining"]),
                         (1, 1, 1, 2, 48))
        self.assertEqual(self.api.get(C, {"status": "active"}).json()["count"], 0)

    # ---- applications
    def seed(self):
        c = self.create()
        camp = Campaign.objects.get(pk=c["id"])
        rows = [("أحمد", 1, "reserved", 120), ("منى", 2, "granted", 30), ("كريم", 3, "cancelled", 500)]
        for name, i, st, n in rows:
            Application.objects.create(campaign=camp, name=name, phone=phone(i), email=f"{name}{i}@e.com",
                                       reward_days=30, status=st, students_count=n)
        return camp

    def test_applications_list_filter_search_totals_and_view_audit(self):
        camp = self.seed()
        url = f"{C}{camp.id}/applications/"
        body = self.api.get(url).json()
        self.assertEqual(body["count"], 3)
        self.assertEqual(body["totals"], {"students_reach": 150, "free_days": 60})   # cancelled excluded
        self.assertEqual(self.api.get(url, {"status": "granted"}).json()["count"], 1)
        self.assertEqual(self.api.get(url, {"search": phone(1)}).json()["results"][0]["name"], "أحمد")
        self.assertEqual(self.api.get(url, {"search": "منى"}).json()["count"], 1)
        self.assertEqual(AuditLog.objects.filter(action="view", entity_type="campaign").count(), 1)  # de-duplicated

    def test_export_is_audited_and_cannot_run_formulas(self):
        camp = self.seed()
        Application.objects.create(campaign=camp, name="=HYPERLINK(\"http://evil\")", phone=phone(4),
                                   email="e4@e.com", reward_days=30, notes="+cmd|' /C calc'!A0")
        r = self.api.get(f"{C}{camp.id}/export/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/csv", r["Content-Type"])
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 5)
        evil = next(x for x in rows if "evil" in x[0])
        self.assertTrue(evil[0].startswith("'="))
        self.assertTrue(evil[7].startswith("'+"))
        self.assertTrue(AuditLog.objects.filter(action="campaign.export").exists())

    def test_cancel_frees_a_seat_but_never_takes_back_a_granted_reward(self):
        camp = self.seed()
        reserved = Application.objects.get(status="reserved")
        granted = Application.objects.get(status="granted")
        r = self.api.post(f"{C}applications/{reserved.pk}/cancel/")
        self.assertEqual((r.status_code, r.json()["status"]), (200, "cancelled"))
        self.assertEqual(self.api.post(f"{C}applications/{reserved.pk}/cancel/").status_code, 200)  # idempotent
        r = self.api.post(f"{C}applications/{granted.pk}/cancel/")
        self.assertEqual((r.status_code, r.json()["code"]), (409, "already_granted"))
        granted.refresh_from_db()
        self.assertEqual(granted.status, "granted")
        self.assertEqual(self.api.post(f"{C}applications/999999/cancel/").status_code, 404)

    def test_unknown_ids_are_404(self):
        for url in (f"{C}999999/", f"{C}999999/applications/", f"{C}999999/export/"):
            self.assertEqual(self.api.get(url).status_code, 404, url)
        self.assertEqual(self.api.post(f"{C}999999/status/", {"status": "active"}).status_code, 404)
        self.assertEqual(self.api.post(f"{C}999999/rotate-link/").status_code, 404)
        self.assertEqual(self.api.get(C + "99999999999/").status_code, 404)


class CatalogTests(TestCase):
    def test_new_permissions_are_in_the_catalog_and_the_seeded_admin_role(self):
        from control.access import effective_permissions

        perms = effective_permissions(team("admin"))
        self.assertIn("campaigns.view", perms)
        self.assertIn("campaigns.manage", perms)
        self.assertNotIn("campaigns.manage", effective_permissions(team("support_manager")))
        self.assertIn("campaigns.manage", effective_permissions(team("super_admin")))
