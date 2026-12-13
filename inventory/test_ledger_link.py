from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from ledger.models import LedgerEntry, party_balance
from purchasing.models import PurchaseLineOwnership

from .models import Unit
from .services import cancel_purchase, confirm_purchase
from .test_confirm import ConfirmPurchaseBase


class ConfirmCreatesDebtTests(ConfirmPurchaseBase):
    def test_confirm_creates_one_entry_for_the_supplier(self):
        self.add_line(qty=2)
        confirm_purchase(self.purchase)
        entry = LedgerEntry.objects.get()
        self.assertEqual(entry.party, self.supplier)
        self.assertEqual(entry.kind, LedgerEntry.Kind.PURCHASE)
        self.assertEqual(entry.amount, Decimal("-3000000"))
        self.assertEqual(entry.currency, "IRT")
        self.assertEqual(entry.exchange_rate, Decimal("1"))
        self.assertEqual(entry.base_amount, Decimal("-3000000"))
        self.assertEqual(entry.date, date(2026, 10, 5))

    def test_entry_points_to_the_purchase(self):
        self.add_line()
        confirm_purchase(self.purchase)
        entry = LedgerEntry.objects.get()
        self.assertEqual(entry.ref_model, "purchasing.Purchase")
        self.assertEqual(entry.ref_id, self.purchase.pk)

    def test_all_lines_are_summed(self):
        self.add_line(qty=2)
        self.add_line(qty=1, price="1600000")
        confirm_purchase(self.purchase)
        self.assertEqual(LedgerEntry.objects.get().amount, Decimal("-4600000"))

    def test_foreign_currency_purchase(self):
        purchase = self.new_purchase(currency="AED", exchange_rate=Decimal("2.5"))
        self.add_line(qty=2, price="10.00", purchase=purchase)
        confirm_purchase(purchase)
        entry = LedgerEntry.objects.get()
        self.assertEqual(entry.amount, Decimal("-20"))
        self.assertEqual(entry.currency, "AED")
        self.assertEqual(entry.exchange_rate, Decimal("2.5"))
        self.assertEqual(entry.base_amount, Decimal("-50"))

    def test_balance_after_confirmation(self):
        self.add_line(qty=2)
        confirm_purchase(self.purchase)
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {"IRT": Decimal("-3000000")}, "base": Decimal("-3000000")},
        )

    def test_created_by_is_recorded(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        self.add_line()
        confirm_purchase(self.purchase, user=user)
        self.assertEqual(LedgerEntry.objects.get().created_by, user)

    def test_created_by_is_empty_without_user(self):
        self.add_line()
        confirm_purchase(self.purchase)
        self.assertIsNone(LedgerEntry.objects.get().created_by)

    def test_free_purchase_creates_no_entry(self):
        self.add_line(qty=2, price="0")
        confirm_purchase(self.purchase)
        self.assertEqual(LedgerEntry.objects.count(), 0)
        self.assertEqual(Unit.objects.count(), 2)

    def test_failed_confirmation_creates_no_entry(self):
        self.add_line(qty=2)
        bad = self.add_line(qty=1, price="1600000")
        PurchaseLineOwnership.objects.create(
            line=bad, party=self.owner, share_percent=Decimal("60")
        )
        with self.assertRaises(ValidationError):
            confirm_purchase(self.purchase)
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_second_confirmation_does_not_duplicate_entry(self):
        self.add_line()
        confirm_purchase(self.purchase)
        with self.assertRaises(ValidationError):
            confirm_purchase(self.purchase)
        self.assertEqual(LedgerEntry.objects.count(), 1)


class CancelReversesDebtTests(ConfirmPurchaseBase):
    def confirmed(self, **kwargs):
        self.add_line(qty=2, **kwargs)
        return confirm_purchase(self.purchase)

    def test_cancel_creates_reversal_linked_to_original(self):
        self.confirmed()
        original = LedgerEntry.objects.get()
        cancel_purchase(self.purchase)
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.reverses, original)
        self.assertEqual(reversal.party, self.supplier)
        self.assertEqual(reversal.amount, Decimal("3000000"))
        self.assertEqual(reversal.base_amount, Decimal("3000000"))
        self.assertEqual(reversal.currency, "IRT")
        self.assertEqual(reversal.date, original.date)
        self.assertEqual(reversal.ref_model, "purchasing.Purchase")
        self.assertEqual(reversal.ref_id, self.purchase.pk)

    def test_balance_returns_to_zero(self):
        self.confirmed()
        cancel_purchase(self.purchase)
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {"IRT": Decimal("0")}, "base": Decimal("0")},
        )

    def test_original_entry_is_not_touched(self):
        self.confirmed()
        original = LedgerEntry.objects.get()
        cancel_purchase(self.purchase)
        original.refresh_from_db()
        self.assertEqual(original.amount, Decimal("-3000000"))
        self.assertEqual(LedgerEntry.objects.count(), 2)

    def test_foreign_currency_reversal(self):
        purchase = self.new_purchase(currency="AED", exchange_rate=Decimal("2.5"))
        self.add_line(qty=2, price="10.00", purchase=purchase)
        confirm_purchase(purchase)
        cancel_purchase(purchase)
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.amount, Decimal("20"))
        self.assertEqual(reversal.base_amount, Decimal("50"))
        self.assertEqual(reversal.exchange_rate, Decimal("2.5"))
        self.assertEqual(
            party_balance(self.supplier)["by_currency"], {"AED": Decimal("0")}
        )

    def test_cancel_works_after_currency_was_deactivated(self):
        from core.models import Currency

        purchase = self.new_purchase(currency="AED", exchange_rate=Decimal("2.5"))
        self.add_line(qty=1, price="10.00", purchase=purchase)
        confirm_purchase(purchase)
        Currency.objects.filter(code="AED").update(is_active=False)
        cancel_purchase(purchase)
        self.assertEqual(
            LedgerEntry.objects.filter(kind=LedgerEntry.Kind.REVERSAL).count(), 1
        )

    def test_created_by_is_recorded(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        self.confirmed()
        cancel_purchase(self.purchase, user=user)
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.created_by, user)

    def test_blocked_cancellation_creates_no_reversal(self):
        self.confirmed()
        Unit.objects.filter(pk=Unit.objects.first().pk).update(status=Unit.Status.SOLD)
        with self.assertRaises(ValidationError):
            cancel_purchase(self.purchase)
        self.assertEqual(LedgerEntry.objects.count(), 1)
        self.assertEqual(party_balance(self.supplier)["base"], Decimal("-3000000"))

    def test_cancelling_free_purchase_needs_no_entry(self):
        self.confirmed(price="0")
        cancel_purchase(self.purchase)
        self.assertEqual(LedgerEntry.objects.count(), 0)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.status, "cancelled")

    def test_cancelling_purchase_without_ledger_entry(self):
        self.confirmed()
        LedgerEntry.objects.all().delete()
        cancel_purchase(self.purchase)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.status, "cancelled")
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_second_cancellation_does_not_duplicate_reversal(self):
        self.confirmed()
        cancel_purchase(self.purchase)
        with self.assertRaises(ValidationError):
            cancel_purchase(self.purchase)
        self.assertEqual(LedgerEntry.objects.count(), 2)
