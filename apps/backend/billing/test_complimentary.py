"""
Complimentary (free) access granted by Madar itself — a campaign's free month.

What is proven (each is a rule a mistake here would silently break):
  * a gift is never wasted and never overlaps: it starts after the running trial / paid period / earlier gift;
  * it is IDEMPOTENT: the same (source, source_ref) is granted at most once;
  * `decide()` reports it as its own basis, with every capability and no student cap, and stops at the exact end;
  * a teacher who really pays is reported as paying; a live gift beats the failed-renewal grace;
  * a gift is not money: it never creates a payment, period or amount-owed row;
  * bad input can never create a grant.
"""
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.testing import TestCase
from environments.tenancy_testing import TenantTestCase

from . import capabilities, entitlements, services
from .entitlements import Basis, ReasonCode, decide
from .models import AmountOwed, BillingPeriod, ComplimentaryGrant, PaymentAttempt, Plan, Subscription
from .tests import make_environment, make_subscription

D = timezone.timedelta


class GrantTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.env = make_environment()
        self.sub = make_subscription(self.env, trial_started_at=self.now)

    def grant(self, days=30, ref="app-1", now=None):
        return services.grant_complimentary_days(environment=self.env, days=days, source="campaign",
                                                 source_ref=ref, now=now or self.now)

    def test_a_gift_waits_behind_the_running_trial_so_nothing_is_wasted(self):
        g, created = self.grant()
        self.assertTrue(created)
        self.assertEqual(g.starts_at, self.now + D(days=16))
        self.assertEqual(g.ends_at, self.now + D(days=46))
        self.assertEqual(decide(self.env, now=self.now + D(days=1)).basis, Basis.TRIAL)
        d = decide(self.env, now=self.now + D(days=17))
        self.assertTrue(d.access_granted)
        self.assertEqual((d.basis, d.reason_code), (Basis.COMPLIMENTARY, ReasonCode.COMPLIMENTARY_ACTIVE))
        self.assertEqual(d.period_end, g.ends_at)

    def test_the_gift_has_every_capability_and_no_student_cap(self):
        self.grant()
        d = decide(self.env, now=self.now + D(days=20))
        self.assertEqual(d.capabilities, capabilities.ALL_CAPABILITIES)
        self.assertIsNone(d.student_cap)

    def test_access_stops_at_the_exact_end(self):
        g, _ = self.grant()
        self.assertTrue(decide(self.env, now=g.ends_at - D(microseconds=1)).access_granted)
        after = decide(self.env, now=g.ends_at)
        self.assertFalse(after.access_granted)
        self.assertEqual(after.reason_code, ReasonCode.TRIAL_EXPIRED)

    def test_with_no_trial_running_it_starts_now(self):
        self.sub.trial_started_at = self.now - D(days=40)
        self.sub.save()
        g, _ = self.grant()
        self.assertEqual(g.starts_at, self.now)
        self.assertEqual(decide(self.env, now=self.now).basis, Basis.COMPLIMENTARY)

    def test_gifts_stack_back_to_back_without_overlap_and_read_as_one_run(self):
        a, _ = self.grant(30, "app-1")
        b, _ = self.grant(15, "app-2")
        self.assertEqual(b.starts_at, a.ends_at)
        self.assertEqual(b.ends_at, a.ends_at + D(days=15))
        mid_first = decide(self.env, now=a.starts_at + D(days=3))
        self.assertEqual(mid_first.basis, Basis.COMPLIMENTARY)
        self.assertEqual(mid_first.period_end, b.ends_at)   # the teacher is shown the end of the whole run

    def test_granting_the_same_application_twice_changes_nothing(self):
        first, c1 = self.grant()
        again, c2 = self.grant()
        self.assertEqual((c1, c2), (True, False))
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(ComplimentaryGrant.objects.count(), 1)

    def test_the_database_itself_refuses_a_duplicate_source_ref(self):
        self.grant()
        with self.assertRaises(IntegrityError), transaction.atomic():
            ComplimentaryGrant.objects.create(environment=self.env, starts_at=self.now, ends_at=self.now + D(days=1),
                                              days=1, source="campaign", source_ref="app-1")

    def test_bad_input_never_creates_a_grant(self):
        for bad in (0, -5, 366, 1.5, "30", None, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                services.grant_complimentary_days(environment=self.env, days=bad, source="campaign",
                                                  source_ref="x", now=self.now)
        for src, ref in (("", "x"), ("campaign", "")):
            with self.assertRaises(ValueError):
                services.grant_complimentary_days(environment=self.env, days=5, source=src, source_ref=ref, now=self.now)
        self.assertEqual(ComplimentaryGrant.objects.count(), 0)

    def test_a_gift_is_not_money(self):
        before = (PaymentAttempt.objects.count(), BillingPeriod.objects.count(), AmountOwed.objects.count())
        self.grant()
        self.assertEqual((PaymentAttempt.objects.count(), BillingPeriod.objects.count(), AmountOwed.objects.count()), before)

    def test_an_environment_without_a_subscription_row_gets_one_and_the_gift(self):
        env = make_environment()
        g, created = services.grant_complimentary_days(environment=env, days=10, source="campaign",
                                                       source_ref="solo", now=self.now)
        self.assertTrue(created)
        self.assertTrue(Subscription.objects.filter(environment=env).exists())
        self.assertEqual(decide(env, now=self.now + D(days=1)).basis, Basis.COMPLIMENTARY)

    def test_each_environment_only_sees_its_own_gift(self):
        self.grant()
        other = make_environment()
        make_subscription(other, trial_started_at=self.now - D(days=40))
        self.assertFalse(decide(other, now=self.now + D(days=20)).access_granted)


class InteractionTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.plan = Plan.objects.get(key=Plan.Key.MONTHLY)
        self.env = make_environment()
        self.sub = make_subscription(self.env, plan=self.plan)

    def _period(self, start, end, status):
        self.sub.current_period_start, self.sub.current_period_end = start, end
        self.sub.save()
        period = BillingPeriod.objects.create(environment=self.env, subscription=self.sub, period_start=start,
                                              period_end=end)
        PaymentAttempt.objects.create(environment=self.env, subscription=self.sub, billing_period=period,
                                      status=status, merchant_order_id=f"o-{start.timestamp()}-{status}",
                                      amount_minor_units=self.plan.price_minor_units)

    def grant(self, days=30):
        return services.grant_complimentary_days(environment=self.env, days=days, source="campaign",
                                                 source_ref="r1", now=self.now)[0]

    def test_a_paying_teacher_is_reported_as_paying_and_the_gift_follows_the_paid_period(self):
        self._period(self.now - D(days=10), self.now + D(days=20), PaymentAttempt.Status.SUCCEEDED)
        g = self.grant()
        self.assertEqual(g.starts_at, self.now + D(days=20))
        self.assertEqual(decide(self.env, now=self.now).basis, Basis.PAID_ACTIVE)
        self.assertEqual(decide(self.env, now=self.now + D(days=25)).basis, Basis.COMPLIMENTARY)

    def test_a_live_gift_beats_the_failed_renewal_grace(self):
        self._period(self.now - D(days=40), self.now - D(days=10), PaymentAttempt.Status.FAILED)
        self.assertEqual(decide(self.env, now=self.now).basis, Basis.PAYMENT_FAILED_PENDING_POLICY)
        self.grant()
        d = decide(self.env, now=self.now)
        self.assertEqual(d.basis, Basis.COMPLIMENTARY)
        self.assertIsNone(d.student_cap)


class StatusEndpointTests(TenantTestCase):
    def test_the_teacher_is_shown_what_was_promised_even_while_it_waits_behind_the_trial(self):
        now = timezone.now()
        Subscription.objects.create(environment=self.env_a, trial_started_at=now)
        g, _ = services.grant_complimentary_days(environment=self.env_a, days=30, source="campaign", source_ref="s1")
        r = self.client_a.get("/api/v1/billing/subscription/", HTTP_X_MADAR_ENVIRONMENT=str(self.env_a.pk))
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["entitlement"]["basis"], "trial")
        self.assertEqual(parse_datetime(body["complimentary_until"]), g.ends_at)

    def test_no_gift_means_null(self):
        Subscription.objects.create(environment=self.env_a, trial_started_at=timezone.now())
        r = self.client_a.get("/api/v1/billing/subscription/", HTTP_X_MADAR_ENVIRONMENT=str(self.env_a.pk))
        self.assertIsNone(r.json()["complimentary_until"])

    def test_other_teachers_gift_is_not_visible(self):
        Subscription.objects.create(environment=self.env_a, trial_started_at=timezone.now())
        Subscription.objects.create(environment=self.env_b, trial_started_at=timezone.now())
        services.grant_complimentary_days(environment=self.env_a, days=30, source="campaign", source_ref="s2")
        r = self.client_b.get("/api/v1/billing/subscription/", HTTP_X_MADAR_ENVIRONMENT=str(self.env_b.pk))
        self.assertIsNone(r.json()["complimentary_until"])
