from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from core.models import Period
from inventory.models import Unit
from ledger.models import LedgerEntry, party_balance
from settlement.models import SettledAllocation
from settlement.services import compute_settlement, finalize_settlement

from .models import CommissionEntry, ProfitAllocation, SaleReturn
from .services import cancel_sale, confirm_sale, return_sale_line
from .test_commission import CommissionBase

RETURN_DAY = date(2026, 10, 20)


class ReturnBase(CommissionBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(
            username="u", password="x12345678"
        )
        self.rule()

    def sold(self, price="1800000", shares=None):
        unit = self.unit_with_shares(
            shares or [(self.owner, "60"), (self.partner, "40")]
        )
        line = self.add_line(unit=unit, price=price)
        confirm_sale(self.sale)
        return line

    def total_profit(self):
        totals = {}
        for row in ProfitAllocation.objects.all():
            totals[row.party.name] = totals.get(row.party.name, 0) + row.amount_base
        return totals


class ReturnEffectsTests(ReturnBase):
    def test_unit_goes_back_to_stock(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY)
        self.assertEqual(self.unit_status(line.unit), Unit.Status.IN_STOCK)

    def test_return_record_is_created(self):
        line = self.sold()
        sale_return = return_sale_line(
            line, RETURN_DAY, reason="خراب بود", user=self.user
        )
        sale_return.refresh_from_db()
        self.assertEqual(sale_return.sale_line, line)
        self.assertEqual(sale_return.date, RETURN_DAY)
        self.assertEqual(sale_return.amount_base, Decimal("1800000"))
        self.assertEqual(sale_return.reason, "خراب بود")
        self.assertEqual(sale_return.created_by, self.user)
        self.assertEqual(line.sale_return, sale_return)

    def test_return_amount_is_the_net_price(self):
        line = self.sold()
        line.discount = Decimal("100000")
        type(line).objects.filter(pk=line.pk).update(discount=Decimal("100000"))
        sale_return = return_sale_line(line, RETURN_DAY)
        self.assertEqual(sale_return.amount_base, Decimal("1700000"))

    def test_receivable_is_reduced_with_the_return_date(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY, user=self.user)
        entry = LedgerEntry.objects.get(kind=LedgerEntry.Kind.RETURN)
        self.assertEqual(entry.party, self.customer)
        self.assertEqual(entry.amount, Decimal("-1800000"))
        self.assertEqual(entry.base_amount, Decimal("-1800000"))
        self.assertEqual(entry.date, RETURN_DAY)
        self.assertEqual(entry.ref_model, "sales.SaleReturn")
        self.assertEqual(entry.ref_id, line.pk)
        self.assertEqual(entry.created_by, self.user)
        self.assertEqual(party_balance(self.customer)["base"], Decimal("0"))

    def test_partially_paid_customer_ends_with_a_credit(self):
        line = self.sold()
        LedgerEntry.objects.create(
            party=self.customer,
            date=date(2026, 10, 10),
            kind=LedgerEntry.Kind.PAYMENT_IN,
            amount=Decimal("-1000000"),
            currency="IRT",
            exchange_rate=1,
            base_amount=Decimal("-1000000"),
        )
        return_sale_line(line, RETURN_DAY)
        self.assertEqual(party_balance(self.customer)["base"], Decimal("-1000000"))

    def test_profit_is_reversed_with_the_return_date(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY)
        reversals = ProfitAllocation.objects.filter(kind="reversal")
        self.assertEqual(reversals.count(), 2)
        for reversal in reversals:
            self.assertEqual(reversal.date, RETURN_DAY)
            self.assertEqual(reversal.sale_line, line)
            self.assertEqual(reversal.amount_base, -reversal.reverses.amount_base)
            self.assertEqual(reversal.share_percent, reversal.reverses.share_percent)
        self.assertEqual(
            self.total_profit(), {"Owner": Decimal("0"), "Partner": Decimal("0")}
        )

    def test_commission_is_reversed_with_the_return_date(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY)
        reversal = CommissionEntry.objects.get(kind="reversal")
        self.assertEqual(reversal.date, RETURN_DAY)
        self.assertEqual(reversal.sale_line, line)
        self.assertEqual(reversal.amount_base, Decimal("-36000"))
        self.assertEqual(reversal.reverses.amount_base, Decimal("36000"))
        self.assertEqual(reversal.rule_name, "r")

    def test_original_records_are_untouched(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY)
        self.assertEqual(ProfitAllocation.objects.filter(kind="sale").count(), 2)
        self.assertEqual(
            LedgerEntry.objects.get(kind=LedgerEntry.Kind.SALE).amount,
            Decimal("1800000"),
        )
        for allocation in ProfitAllocation.objects.filter(kind="sale"):
            self.assertEqual(allocation.date, date(2026, 10, 5))

    def test_one_line_of_many_can_be_returned(self):
        first_unit = self.unit_with_shares([(self.owner, "60"), (self.partner, "40")])
        second_unit = self.unit_with_shares([(self.owner, "100")])
        first = self.add_line(unit=first_unit, price="1800000")
        second = self.add_line(unit=second_unit, price="1900000")
        confirm_sale(self.sale)
        return_sale_line(first, RETURN_DAY)
        self.assertEqual(self.unit_status(first_unit), Unit.Status.IN_STOCK)
        self.assertEqual(self.unit_status(second_unit), Unit.Status.SOLD)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, "confirmed")
        self.assertFalse(SaleReturn.objects.filter(sale_line=second).exists())

    def test_returned_unit_can_be_sold_again(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY)
        second = self.new_sale(customer=self.other_customer, seller=self.seller)
        self.add_line(unit=line.unit, sale=second, price="1900000")
        confirm_sale(second)
        self.assertEqual(self.unit_status(line.unit), Unit.Status.SOLD)
        self.assertEqual(
            self.total_profit(),
            {"Owner": Decimal("240000"), "Partner": Decimal("160000")},
        )

    def test_return_on_the_sale_day_is_allowed(self):
        line = self.sold()
        return_sale_line(line, date(2026, 10, 5))
        self.assertTrue(SaleReturn.objects.filter(sale_line=line).exists())

    def test_return_without_commission_or_profit(self):
        self.sale.seller = None
        self.sale.save()
        line = self.sold(price="1500000")
        return_sale_line(line, RETURN_DAY)
        self.assertEqual(CommissionEntry.objects.filter(kind="reversal").count(), 0)
        self.assertEqual(ProfitAllocation.objects.count(), 0)


class ReturnRejectionTests(ReturnBase):
    def assert_rejected(self, line, day=RETURN_DAY):
        before = (
            SaleReturn.objects.count(),
            LedgerEntry.objects.count(),
            ProfitAllocation.objects.count(),
            CommissionEntry.objects.count(),
        )
        with self.assertRaises(ValidationError):
            return_sale_line(line, day)
        after = (
            SaleReturn.objects.count(),
            LedgerEntry.objects.count(),
            ProfitAllocation.objects.count(),
            CommissionEntry.objects.count(),
        )
        self.assertEqual(before, after)

    def test_draft_sale_line_rejected(self):
        line = self.add_line()
        self.assert_rejected(line)

    def test_cancelled_sale_line_rejected(self):
        line = self.sold()
        cancel_sale(self.sale)
        self.assert_rejected(line)

    def test_second_return_of_the_same_line_rejected(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY)
        self.assert_rejected(line)

    def test_date_before_the_sale_rejected(self):
        line = self.sold()
        self.assert_rejected(line, day=date(2026, 10, 4))
        self.assertEqual(self.unit_status(line.unit), Unit.Status.SOLD)

    def test_date_in_a_closed_period_rejected(self):
        line = self.sold()
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 15),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )
        self.assert_rejected(line)

    def test_unit_no_longer_sold_rejected(self):
        line = self.sold()
        Unit.objects.filter(pk=line.unit_id).update(status=Unit.Status.WRITTEN_OFF)
        self.assert_rejected(line)

    def test_whole_sale_cannot_be_cancelled_after_a_return(self):
        line = self.sold()
        return_sale_line(line, RETURN_DAY)
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)

    def test_unsaved_line_rejected(self):
        from .models import SaleLine

        with self.assertRaises(ValidationError):
            return_sale_line(SaleLine(pk=999999), RETURN_DAY)


class ReturnAfterSettlementTests(ReturnBase):
    def setUp(self):
        super().setUp()
        self.october = Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 10),
        )
        self.november = Period.objects.create(
            name="november",
            start_date=date(2026, 10, 11),
            end_date=date(2026, 10, 31),
        )

    def test_return_after_settlement_lands_in_the_current_period(self):
        line = self.sold()
        settlement = finalize_settlement(self.october, user=self.user)
        self.assertEqual(settlement.total_profit_base, Decimal("300000"))
        return_sale_line(line, RETURN_DAY, user=self.user)
        rows = {row.party.name: row for row in compute_settlement(self.november)}
        self.assertEqual(rows["Owner"].profit_base, Decimal("-180000"))
        self.assertEqual(rows["Partner"].profit_base, Decimal("-120000"))
        self.assertEqual(rows["Seller D"].commission_base, Decimal("-36000"))

    def test_the_closed_period_is_not_touched(self):
        line = self.sold()
        settlement = finalize_settlement(self.october, user=self.user)
        return_sale_line(line, RETURN_DAY)
        self.assertEqual(compute_settlement(self.october), [])
        self.assertEqual(settlement.settled_allocations.count(), 2)
        self.assertEqual(
            ProfitAllocation.objects.filter(settlement_item__isnull=True).count(), 2
        )

    def test_returns_net_against_new_sales_in_the_same_settlement(self):
        line = self.sold()
        later_unit = self.unit_with_shares([(self.owner, "100")])
        finalize_settlement(self.october, user=self.user)
        return_sale_line(line, RETURN_DAY)
        later = self.new_sale(
            customer=self.other_customer, seller=self.seller, date=date(2026, 10, 25)
        )
        self.add_line(unit=later_unit, sale=later, price="1900000")
        confirm_sale(later)
        rows = {row.party.name: row for row in compute_settlement(self.november)}
        self.assertEqual(
            rows["Owner"].profit_base, Decimal("-180000") + Decimal("400000")
        )
        self.assertEqual(rows["Partner"].profit_base, Decimal("-120000"))

    def test_settling_the_return_creates_the_ledger_correction(self):
        line = self.sold()
        finalize_settlement(self.october, user=self.user)
        return_sale_line(line, RETURN_DAY)
        finalize_settlement(self.november, user=self.user)
        self.assertEqual(
            party_balance(self.partner)["base"],
            Decimal("-120000") + Decimal("120000"),
        )
        self.assertEqual(
            party_balance(self.seller)["base"],
            Decimal("-36000") + Decimal("36000"),
        )

    def test_settled_original_rows_are_not_settled_again(self):
        line = self.sold()
        finalize_settlement(self.october, user=self.user)
        return_sale_line(line, RETURN_DAY)
        finalize_settlement(self.november, user=self.user)
        self.assertEqual(
            SettledAllocation.objects.filter(
                allocation__kind="sale", settlement__period=self.november
            ).count(),
            0,
        )
        self.assertEqual(
            SettledAllocation.objects.filter(
                allocation__kind="reversal", settlement__period=self.november
            ).count(),
            2,
        )


class SaleReturnModelTests(ReturnBase):
    def setUp(self):
        super().setUp()
        self.line = self.sold()
        self.sale_return = return_sale_line(self.line, RETURN_DAY)

    def test_str(self):
        self.assertEqual(str(self.sale_return), f"برگشت {self.line.unit.uid}")

    def test_saved_return_cannot_be_edited(self):
        self.sale_return.reason = "x"
        with self.assertRaises(ValidationError):
            self.sale_return.save()

    def test_saved_return_cannot_be_deleted(self):
        with self.assertRaises(ValidationError):
            self.sale_return.delete()
        self.assertEqual(SaleReturn.objects.count(), 1)

    def test_one_return_per_line(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SaleReturn.objects.create(
                    sale_line=self.line, date=RETURN_DAY, amount_base=Decimal("1")
                )

    def test_cannot_delete_a_line_with_a_return(self):
        from .models import SaleLine

        with self.assertRaises(ProtectedError):
            SaleLine.objects.filter(pk=self.line.pk).delete()
