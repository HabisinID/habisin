"""Modul 8 (mobile): JSON cashier endpoints in kasir_api.py."""
from datetime import timedelta
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from .models import Profile, Reservation, VerificationLog
from .test_listing_revision import create_store
from .test_verification import food

CHECK = "/api/partner/verify/check"
RECENT = "/api/partner/verify/recent"


class KasirApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.partner = User.objects.create_user(username="api_partner")
        self.other = User.objects.create_user(username="api_other")
        self.buyer = User.objects.create_user(username="api_buyer", first_name="Rani", last_name="Ayu")
        for user, role in [(self.partner, "partner"), (self.other, "partner"), (self.buyer, "buyer")]:
            Profile.objects.create(user=user, role=role)
        self.store = create_store(self.partner, "Dapur Rani")
        self.listing = food(self.partner, self.store)
        self.client.force_login(self.partner)

    def order(self, code="H7K49", status="paid"):
        return Reservation.objects.create(user=self.buyer, listing=self.listing, quantity=2, total=10000, code=code, status=status, paid_at=timezone.now() if status != "pending" else None)

    def check(self, code):
        return self.client.post(CHECK, {"code": code}, content_type="application/json")

    def test_only_partners_get_in(self):
        self.client.force_login(self.buyer)
        self.assertEqual(self.check("H7K49").status_code, 403)
        self.client.logout()
        self.assertEqual(self.check("H7K49").status_code, 403)
        self.assertEqual(self.client.get(RECENT).status_code, 403)

    def test_match_returns_order_as_json_without_logging(self):
        order = self.order()
        body = self.check("h7k 49").json()
        self.assertEqual(body["outcome"], "match")
        self.assertEqual(body["order"]["id"], order.pk)
        self.assertEqual(body["order"]["buyer"], "Rani A.")
        self.assertEqual(body["waiting"], 1)
        self.assertFalse(VerificationLog.objects.exists())

    def test_invalid_code_is_400(self):
        self.assertEqual(self.check("12").status_code, 400)

    def test_unknown_and_other_store_codes_hide_order_and_are_logged(self):
        other_store = create_store(self.other, "Toko Lain")
        Reservation.objects.create(user=self.buyer, listing=food(self.other, other_store), quantity=1, total=0, code="ACDEF", status="paid")
        for code, outcome in [("XXXXX", "not_found"), ("ACDEF", "other_store")]:
            body = self.check(code).json()
            self.assertEqual(body["outcome"], outcome)
            self.assertIsNone(body["order"])
        self.assertEqual(VerificationLog.objects.filter(partner=self.partner).count(), 2)

    def test_pickup_then_second_pickup_conflicts(self):
        order = self.order()
        response = self.client.post(f"/api/partner/verify/{order.pk}/pickup")
        self.assertEqual(response.json()["outcome"], "handed_over")
        self.assertIsNotNone(response.json()["order"]["undo_until"])
        order.refresh_from_db()
        self.assertEqual(order.status, "picked_up")
        again = self.client.post(f"/api/partner/verify/{order.pk}/pickup")
        self.assertEqual((again.status_code, again.json()["outcome"]), (409, "used"))

    def test_undo_within_window_only(self):
        order = self.order()
        self.client.post(f"/api/partner/verify/{order.pk}/pickup")
        self.assertEqual(self.client.post(f"/api/partner/verify/{order.pk}/undo").json()["outcome"], "match")
        order.refresh_from_db()
        self.assertEqual(order.status, "paid")
        self.client.post(f"/api/partner/verify/{order.pk}/pickup")
        Reservation.objects.filter(pk=order.pk).update(picked_up_at=timezone.now() - timedelta(seconds=61))
        self.assertEqual(self.client.post(f"/api/partner/verify/{order.pk}/undo").status_code, 409)

    def test_other_partner_cannot_touch_order(self):
        order = self.order()
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(f"/api/partner/verify/{order.pk}/pickup").status_code, 404)

    def test_recent_lists_verifications(self):
        order = self.order()
        self.check("XXXXX")
        self.client.post(f"/api/partner/verify/{order.pk}/pickup")
        results = self.client.get(RECENT).json()["results"]
        self.assertEqual([r["outcome"] for r in results], ["picked_up", "not_found"])
        self.assertEqual(results[0]["listing_name"], self.listing.name)
