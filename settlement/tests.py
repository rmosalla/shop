from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from core.models import Currency, Period
from ledger.models import LedgerEntry, party_balance
from purchasing.models import Purchase
from sales.models import CommissionEntry, ProfitAllocation
from sales.services import cancel_sale, confirm_sale
from sales.test_commission import CommissionBase

from .models import (
    SettledAllocation,
    SettledCommission,
    Settlement,
    SettlementLine,
)
from .services import compute_settlement, finalize_settlement


class SettlementBase(CommissionBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(
            username="u", password="x12345678"
        )
        self.period = Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
        )
        self.rule()

    def shared_sale(self, price="1800000"):
        """فروش self.sale با دستگاهی که ۶۰٪ صاحب و ۴۰٪ شریک دارد."""
        unit = self.unit_with_shares([(self.owner, "60"), (self.partner, "40")])
        line = self.add_line(unit=unit, price=price)
        confirm_sale(self.sale)
        return line

    def sell_on(self, day, price="1800000"):
        """یک فروش جدا در تاریخ دلخواه، با ۱۰۰٪ مالکیت صاحب فروشگاه."""
        unit = self.unit_with_shares([(self.owner, "100")])
        sale = self.new_sale(customer=self.other_customer, seller=self.seller, date=day)
        self.add_line(unit=unit, sale=sale, price=price)
        confirm_sale(sale)
        return sale


class ComputeSettlementTests(SettlementBase):
    def rows(self):
        return {row.party.name: row for row in compute_settlement(self.period)}

    def test_empty_period_has_no_rows(self):
        self.assertEqual(compute_settlement(self.period), [])

    def test_profit_and_commission_are_summed_per_party(self):
        self.shared_sale()
        rows = self.rows()
        self.assertEqual(set(rows), {"Owner", "Partner", "Seller D"})
        self.assertEqual(rows["Owner"].profit_base, Decimal("180000"))
        self.assertEqual(rows["Owner"].commission_base, Decimal("0"))
        self.assertEqual(rows["Partner"].profit_base, Decimal("120000"))
        self.assertEqual(rows["Seller D"].profit_base, Decimal("0"))
        self.assertEqual(rows["Seller D"].commission_base, Decimal("36000"))

    def test_net_is_profit_plus_commission(self):
        self.shared_sale()
        rows = self.rows()
        self.assertEqual(rows["Partner"].net_base, Decimal("120000"))
        self.assertEqual(rows["Seller D"].net_base, Decimal("36000"))

    def test_rows_are_sorted_by_party_name(self):
        self.shared_sale()
        names = [row.party.name for row in compute_settlement(self.period)]
        self.assertEqual(names, ["Owner", "Partner", "Seller D"])

    def test_several_sales_are_added_together(self):
        self.shared_sale()
        self.sell_on(date(2026, 10, 6), price="1900000")
        rows = self.rows()
        self.assertEqual(rows["Owner"].profit_base, Decimal("580000"))
        self.assertEqual(rows["Seller D"].commission_base, Decimal("74000"))

    def test_period_bounds_are_inclusive_and_outside_dates_are_ignored(self):
        for day in [
            date(2026, 9, 30),
            date(2026, 10, 1),
            date(2026, 10, 30),
            date(2026, 10, 31),
        ]:
            self.sell_on(day)
        self.sale.delete()
        rows = self.rows()
        self.assertEqual(rows["Owner"].profit_base, Decimal("600000"))
        self.assertEqual(rows["Seller D"].commission_base, Decimal("72000"))

    def test_loss_gives_negative_profit(self):
        unit = self.unit_with_shares([(self.owner, "50"), (self.partner, "50")])
        self.add_line(unit=unit, price="1400000")
        confirm_sale(self.sale)
        rows = self.rows()
        self.assertEqual(rows["Partner"].profit_base, Decimal("-50000"))
        self.assertEqual(rows["Seller D"].commission_base, Decimal("28000"))

    def test_reversed_sale_nets_to_nothing(self):
        self.shared_sale()
        cancel_sale(self.sale)
        self.assertEqual(compute_settlement(self.period), [])

    def test_settled_items_are_not_counted_again(self):
        self.shared_sale()
        finalize_settlement(self.period, user=self.user)
        self.assertEqual(compute_settlement(self.period), [])

    def test_preview_changes_nothing(self):
        self.shared_sale()
        compute_settlement(self.period)
        self.assertEqual(Settlement.objects.count(), 0)
        self.assertEqual(SettledAllocation.objects.count(), 0)
        self.assertEqual(
            LedgerEntry.objects.filter(kind=LedgerEntry.Kind.SETTLEMENT).count(), 0
        )
        self.period.refresh_from_db()
        self.assertEqual(self.period.status, Period.Status.OPEN)


class FinalizeSettlementTests(SettlementBase):
    def test_creates_the_settlement(self):
        self.shared_sale()
        settlement = finalize_settlement(self.period, user=self.user, note="n")
        settlement.refresh_from_db()
        self.assertEqual(settlement.period, self.period)
        self.assertEqual(settlement.finalized_by, self.user)
        self.assertEqual(settlement.note, "n")
        self.assertEqual(settlement.total_profit_base, Decimal("300000"))
        self.assertEqual(settlement.total_commission_base, Decimal("36000"))
        self.assertEqual(str(settlement), "تسویه october")

    def test_user_and_note_are_optional(self):
        self.shared_sale()
        settlement = finalize_settlement(self.period)
        self.assertIsNone(settlement.finalized_by)
        self.assertEqual(settlement.note, "")

    def test_lines_per_party(self):
        self.shared_sale()
        settlement = finalize_settlement(self.period, user=self.user)
        lines = {line.party.name: line for line in settlement.lines.all()}
        self.assertEqual(set(lines), {"Owner", "Partner", "Seller D"})
        self.assertEqual(lines["Owner"].profit_base, Decimal("180000"))
        self.assertEqual(lines["Partner"].profit_base, Decimal("120000"))
        self.assertEqual(lines["Partner"].net_base, Decimal("120000"))
        self.assertEqual(lines["Seller D"].commission_base, Decimal("36000"))
        self.assertEqual(lines["Seller D"].net_base, Decimal("36000"))

    def test_partner_and_seller_get_ledger_entries(self):
        self.shared_sale()
        settlement = finalize_settlement(self.period, user=self.user)
        partner_line = settlement.lines.get(party=self.partner)
        entry = partner_line.entry
        self.assertEqual(entry.kind, LedgerEntry.Kind.SETTLEMENT)
        self.assertEqual(entry.party, self.partner)
        self.assertEqual(entry.amount, Decimal("-120000"))
        self.assertEqual(entry.base_amount, Decimal("-120000"))
        self.assertEqual(entry.currency, "IRT")
        self.assertEqual(entry.date, date(2026, 10, 30))
        self.assertEqual(entry.ref_model, "settlement.Settlement")
        self.assertEqual(entry.ref_id, settlement.pk)
        self.assertEqual(entry.created_by, self.user)
        self.assertIn("october", entry.description)
        seller_entry = settlement.lines.get(party=self.seller).entry
        self.assertEqual(seller_entry.amount, Decimal("-36000"))

    def test_balances_after_settlement(self):
        self.shared_sale()
        finalize_settlement(self.period, user=self.user)
        self.assertEqual(party_balance(self.partner)["base"], Decimal("-120000"))
        self.assertEqual(party_balance(self.seller)["base"], Decimal("-36000"))

    def test_owner_has_a_line_but_no_ledger_entry(self):
        self.shared_sale()
        settlement = finalize_settlement(self.period, user=self.user)
        self.assertIsNone(settlement.lines.get(party=self.owner).entry)
        self.assertEqual(LedgerEntry.objects.filter(party=self.owner).count(), 0)

    def test_partner_with_a_net_loss_owes_us(self):
        unit = self.unit_with_shares([(self.owner, "50"), (self.partner, "50")])
        self.add_line(unit=unit, price="1400000")
        confirm_sale(self.sale)
        settlement = finalize_settlement(self.period, user=self.user)
        line = settlement.lines.get(party=self.partner)
        self.assertEqual(line.net_base, Decimal("-50000"))
        self.assertEqual(line.entry.amount, Decimal("50000"))
        self.assertEqual(party_balance(self.partner)["base"], Decimal("50000"))

    def test_all_items_are_marked_as_settled(self):
        self.shared_sale()
        settlement = finalize_settlement(self.period, user=self.user)
        self.assertEqual(
            ProfitAllocation.objects.filter(settlement_item__isnull=True).count(), 0
        )
        self.assertEqual(
            CommissionEntry.objects.filter(settlement_item__isnull=True).count(), 0
        )
        self.assertEqual(settlement.settled_allocations.count(), 2)
        self.assertEqual(settlement.settled_commissions.count(), 1)

    def test_reversed_pairs_are_marked_even_though_they_net_to_zero(self):
        self.shared_sale()
        cancel_sale(self.sale)
        settlement = finalize_settlement(self.period, user=self.user)
        self.assertEqual(settlement.lines.count(), 0)
        self.assertEqual(settlement.settled_allocations.count(), 4)
        self.assertEqual(settlement.settled_commissions.count(), 2)

    def test_period_is_closed(self):
        self.shared_sale()
        finalize_settlement(self.period, user=self.user)
        self.period.refresh_from_db()
        self.assertEqual(self.period.status, Period.Status.CLOSED)
        self.assertEqual(self.period.closed_by, self.user)
        self.assertIsNotNone(self.period.closed_at)

    def test_empty_period_can_be_settled(self):
        self.sale.delete()
        settlement = finalize_settlement(self.period, user=self.user)
        self.assertEqual(settlement.lines.count(), 0)
        self.assertEqual(settlement.total_profit_base, Decimal("0"))
        self.period.refresh_from_db()
        self.assertEqual(self.period.status, Period.Status.CLOSED)

    def test_other_periods_items_stay_unsettled(self):
        self.shared_sale()
        november = self.sell_on(date(2026, 11, 5))
        finalize_settlement(self.period, user=self.user)
        allocation = ProfitAllocation.objects.get(sale_line__sale=november)
        self.assertFalse(hasattr(allocation, "settlement_item"))
        november_period = Period.objects.create(
            name="november",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
        )
        rows = compute_settlement(november_period)
        self.assertEqual([row.party.name for row in rows], ["Owner", "Seller D"])

    def test_closed_period_blocks_cancelling_a_settled_sale(self):
        self.shared_sale()
        finalize_settlement(self.period, user=self.user)
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)

    def test_closed_period_blocks_new_confirmations(self):
        self.shared_sale()
        finalize_settlement(self.period, user=self.user)
        later = self.new_sale(customer=self.other_customer, date=date(2026, 10, 6))
        self.add_line(unit=self.units[1], sale=later)
        with self.assertRaises(ValidationError):
            confirm_sale(later)


class FinalizeRejectionTests(SettlementBase):
    def assert_nothing_changed(self):
        self.assertEqual(Settlement.objects.count(), 0)
        self.assertEqual(SettlementLine.objects.count(), 0)
        self.assertEqual(SettledAllocation.objects.count(), 0)
        self.assertEqual(SettledCommission.objects.count(), 0)
        self.assertEqual(
            LedgerEntry.objects.filter(kind=LedgerEntry.Kind.SETTLEMENT).count(), 0
        )
        self.period.refresh_from_db()
        self.assertEqual(self.period.status, Period.Status.OPEN)

    def test_second_settlement_for_the_same_period_rejected(self):
        self.shared_sale()
        finalize_settlement(self.period, user=self.user)
        with self.assertRaises(ValidationError):
            finalize_settlement(self.period, user=self.user)
        self.assertEqual(Settlement.objects.count(), 1)

    def test_closed_period_rejected(self):
        self.shared_sale()
        self.period.close(self.user)
        with self.assertRaises(ValidationError):
            finalize_settlement(self.period, user=self.user)
        self.assertEqual(Settlement.objects.count(), 0)

    def test_unsaved_period_rejected(self):
        unsaved = Period(
            name="x", start_date=date(2026, 12, 1), end_date=date(2026, 12, 30)
        )
        with self.assertRaises(ValidationError):
            finalize_settlement(unsaved)

    def test_in_memory_status_is_not_trusted(self):
        self.shared_sale()
        self.period.close(self.user)
        stale = Period.objects.get(pk=self.period.pk)
        stale.status = Period.Status.OPEN
        with self.assertRaises(ValidationError):
            finalize_settlement(stale)

    def test_draft_sale_in_the_period_blocks(self):
        self.add_line()
        with self.assertRaises(ValidationError):
            finalize_settlement(self.period, user=self.user)
        self.assert_nothing_changed()

    def test_draft_purchase_in_the_period_blocks(self):
        self.shared_sale()
        Purchase.objects.create(
            supplier=self.supplier, date=date(2026, 10, 3), invoice_no="D1"
        )
        with self.assertRaises(ValidationError):
            finalize_settlement(self.period, user=self.user)
        self.assert_nothing_changed()

    def test_draft_sale_outside_the_period_does_not_block(self):
        self.shared_sale()
        self.new_sale(date=date(2026, 11, 5))
        finalize_settlement(self.period, user=self.user)
        self.assertEqual(Settlement.objects.count(), 1)

    def test_failure_while_posting_rolls_everything_back(self):
        self.shared_sale()
        Currency.objects.filter(code="IRT").update(is_active=False)
        with self.assertRaises(ValidationError):
            finalize_settlement(self.period, user=self.user)
        self.assert_nothing_changed()


class SettlementImmutabilityTests(SettlementBase):
    def setUp(self):
        super().setUp()
        self.shared_sale()
        self.settlement = finalize_settlement(self.period, user=self.user)

    def assert_locked(self, record):
        record.refresh_from_db()
        with self.assertRaises(ValidationError):
            record.save()
        with self.assertRaises(ValidationError):
            record.delete()

    def test_settlement_is_locked(self):
        self.settlement.note = "x"
        self.assert_locked(self.settlement)

    def test_line_is_locked(self):
        self.assert_locked(self.settlement.lines.first())

    def test_settled_allocation_is_locked(self):
        self.assert_locked(SettledAllocation.objects.first())

    def test_settled_commission_is_locked(self):
        self.assert_locked(SettledCommission.objects.first())

    def test_period_cannot_be_deleted(self):
        with self.assertRaises(ValidationError):
            self.period.delete()

    def test_period_has_only_one_settlement(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Settlement.objects.create(period=self.period)

    def test_an_allocation_cannot_be_settled_twice(self):
        allocation = ProfitAllocation.objects.first()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SettledAllocation.objects.create(
                    settlement=self.settlement, allocation=allocation
                )

    def test_a_commission_cannot_be_settled_twice(self):
        commission = CommissionEntry.objects.first()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SettledCommission.objects.create(
                    settlement=self.settlement, entry=commission
                )

    def test_settlement_is_reachable_from_the_period(self):
        self.assertEqual(self.period.settlement, self.settlement)

    def test_cannot_delete_party_with_settlement_lines(self):
        with self.assertRaises(ProtectedError):
            self.partner.delete()
