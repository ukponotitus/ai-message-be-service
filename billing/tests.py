from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from automation.models import Business, BusinessMember
from .models import Subscription, Transaction


def paystack(**data):
    return mock.Mock(json=lambda: {"status": True, "data": data})


class PaymentTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username="a", email="a@example.com")
        self.business = Business.objects.create(name="A", slug="a")
        BusinessMember.objects.create(user=self.user, business=self.business, role="owner")
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def start(self, plan="pro", cycle="monthly"):
        with mock.patch("billing.views.requests.post", return_value=paystack(authorization_url="x")) as post:
            res = self.api.post("/billing/initialize/", {"business_id": self.business.id, "plan": plan, "billing_cycle": cycle}, format="json")
        return res, post

    def verify(self, reference, **data):
        data = {"status": "success", "currency": "NGN", "amount": 5500000, **data}
        with mock.patch("billing.views.requests.get", return_value=paystack(**data)):
            return self.api.post("/billing/verify/", {"reference": reference, "business_id": self.business.id, "plan": "advanced"}, format="json")

    def test_paid_plan_switches_on_once(self):
        res, post = self.start()
        self.assertEqual(post.call_args.kwargs["json"]["amount"], "5500000")
        first = self.verify(res.data["reference"])
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["plan"], "pro")  # not the "advanced" the browser asked for
        again = self.verify(res.data["reference"])
        self.assertEqual(again.data["expires_at"], first.data["expires_at"])
        self.assertEqual(Transaction.objects.get().status, "success")

    def test_unpaid_or_underpaid_stays_off(self):
        ref = self.start()[0].data["reference"]
        for data in ({"status": "abandoned"}, {"amount": 100}, {"currency": "USD"}):
            self.assertEqual(self.verify(ref, **data).status_code, 400)
        self.assertFalse(Subscription.objects.filter(plan="pro").exists())

    def test_other_people_cannot_use_my_business(self):
        ref = self.start()[0].data["reference"]
        self.api.force_authenticate(get_user_model().objects.create(username="b", email="b@example.com"))
        self.assertEqual(self.verify(ref).status_code, 404)
        self.assertEqual(self.start()[0].status_code, 404)
        self.assertEqual(self.api.get(f"/billing/subscription/?business_id={self.business.id}").status_code, 404)

    def test_paused_plan_is_refused(self):
        res, post = self.start("essential")
        self.assertEqual(res.status_code, 400)
        post.assert_not_called()
