from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import ProtectedError

from core.models import Party
from inventory.models import Unit, UnitOwnership
from inventory.services import confirm_purchase
from purchasing.models import Purchase, PurchaseLine, PurchaseLineOwnership

from .models import ProfitAllocation, SaleLine
from .profit import split_profit
from .services import cancel_sale, confirm_sale
from .tests import SalesBase


class SplitProfitTests(SalesBase):
    def setUp(self):
        super().setUp()
        self.a = Party.objects.create(name="A", is_partner=True)
        self.b = Party.objects.create(name="B", is_partner=True)
        self.c = Party.objects.create(name="C", is_partner=True)

    def amounts(self, profit, shares):
        result = split_profit(Decimal(profit), [(p, Decimal(s)) for p, s in shares])
        return [(party.name, amount) for party, _percent, amount in result]

    def test_single_owner_gets_everything(self):
        self.assertEqual(
            self.amounts("300000", [(self.a, "100")]), [("A", Decimal("300000"))]
        )

    def test_even_split(self):
        self.assertEqual(
            self.amounts("300000", [(self.a, "60"), (self.b, "40")]),
            [("A", Decimal("180000")), ("B", Decimal("120000"))],
        )

    def test_remainder_goes_to_the_largest_share(self):
        shares = [(self.a, "33.33"), (self.b, "33.33"), (self.c, "33.34")]
        self.assertEqual(
            self.amounts("100", shares),
            [("A", Decimal("33")), ("B", Decimal("33")), ("C", Decimal("34"))],
        )

    def test_remainder_goes_to_the_first_when_shares_are_equal(self):
        self.assertEqual(
            self.amounts("101", [(self.a, "50"), (self.b, "50")]),
            [("A", Decimal("50")), ("B", Decimal("51"))],
        )

    def test_total_always_equals_profit(self):
        shares = [(self.a, "33.33"), (self.b, "33.33"), (self.c, "33.34")]
        for profit in ["10", "11", "100", "7", "-10", "-11", "999999"]:
            with self.subTest(profit=profit):
                total = sum(amount for _name, amount in self.amounts(profit, shares))
                self.assertEqual(total, Decimal(profit))

    def test_loss_is_split_with_negative_amounts(self):
        self.assertEqual(
            self.amounts("-100", [(self.a, "60"), (self.b, "40")]),
            [("A", Decimal("-60")), ("B", Decimal("-40"))],
        )

    def test_loss_remainder(self):
        self.assertEqual(
            self.amounts("-101", [(self.a, "50"), (self.b, "50")]),
            [("A", Decimal("-50")), ("B", Decimal("-51"))],
        )

    def test_zero_profit_gives_nothing(self):
        self.assertEqual(self.amounts("0", [(self.a, "60"), (self.b, "40")]), [])

    def test_zero_amounts_are_dropped(self):
        self.assertEqual(
            self.amounts("1", [(self.a, "99.99"), (self.b, "0.01")]),
            [("A", Decimal("1"))],
        )

    def test_percent_is_returned_unchanged(self):
        result = split_profit(Decimal("100"), [(self.a, Decimal("60"))])
        self.assertEqual(result[0][1], Decimal("60"))


class ProfitBase(SalesBase):
    def setUp(self):
        super().setUp()
        self.partner = Party.objects.create(name="Partner", is_partner=True)
        self.partner2 = Party.objects.create(name="Partner2", is_partner=True)
        self.supplier_counter = 0

    def unit_with_shares(self, shares, price="1500000"):
        self.supplier_counter += 1
        purchase = Purchase.objects.create(
            supplier=self.supplier,
            date=date(2026, 10, 2),
            invoice_no=f"P{self.supplier_counter}",
        )
        line = PurchaseLine.objects.create(
            purchase=purchase,
            variant=self.variant,
            qty=1,
            unit_price=Decimal(price),
        )
        for party, percent in shares:
            PurchaseLineOwnership.objects.create(
                line=line, party=party, share_percent=Decimal(percent)
            )
        return confirm_purchase(purchase)[0]

    def allocation_amounts(self, **filters):
        rows = ProfitAllocation.objects.filter(**filters)
        return {row.party.name: row.amount_base for row in rows}


class ProfitOnConfirmTests(ProfitBase):
    def test_line_profit_is_stored(self):
        line = self.add_line(price="1800000")
        confirm_sale(self.sale)
        line.refresh_from_db()
        self.assertEqual(line.profit_base, Decimal("300000"))

    def test_profit_is_empty_before_confirmation(self):
        line = self.add_line()
        self.assertIsNone(line.profit_base)

    def test_profit_is_not_editable(self):
        self.assertFalse(SaleLine._meta.get_field("profit_base").editable)

    def test_discount_reduces_profit(self):
        line = self.add_line(price="1800000", discount="100000")
        confirm_sale(self.sale)
        line.refresh_from_db()
        self.assertEqual(line.profit_base, Decimal("200000"))

    def test_default_owner_gets_all_profit(self):
        line = self.add_line(price="1800000")
        confirm_sale(self.sale)
        allocation = ProfitAllocation.objects.get()
        self.assertEqual(allocation.party, self.owner)
        self.assertEqual(allocation.sale_line, line)
        self.assertEqual(allocation.kind, ProfitAllocation.Kind.SALE)
        self.assertEqual(allocation.share_percent, Decimal("100"))
        self.assertEqual(allocation.amount_base, Decimal("300000"))
        self.assertEqual(allocation.date, date(2026, 10, 5))
        self.assertIsNone(allocation.reverses)

    def test_profit_is_split_by_unit_ownership(self):
        unit = self.unit_with_shares([(self.owner, "60"), (self.partner, "40")])
        self.add_line(unit=unit, price="1800000")
        confirm_sale(self.sale)
        self.assertEqual(
            self.allocation_amounts(),
            {"Owner": Decimal("180000"), "Partner": Decimal("120000")},
        )

    def test_percentages_are_copied_to_allocations(self):
        unit = self.unit_with_shares([(self.owner, "60"), (self.partner, "40")])
        self.add_line(unit=unit, price="1800000")
        confirm_sale(self.sale)
        percents = {
            a.party.name: a.share_percent for a in ProfitAllocation.objects.all()
        }
        self.assertEqual(percents, {"Owner": Decimal("60"), "Partner": Decimal("40")})

    def test_loss_is_allocated_with_negative_amounts(self):
        unit = self.unit_with_shares([(self.owner, "50"), (self.partner, "50")])
        line = self.add_line(unit=unit, price="1400000")
        confirm_sale(self.sale)
        line.refresh_from_db()
        self.assertEqual(line.profit_base, Decimal("-100000"))
        self.assertEqual(
            self.allocation_amounts(),
            {"Owner": Decimal("-50000"), "Partner": Decimal("-50000")},
        )

    def test_zero_profit_creates_no_allocation(self):
        line = self.add_line(price="1500000")
        confirm_sale(self.sale)
        line.refresh_from_db()
        self.assertEqual(line.profit_base, Decimal("0"))
        self.assertEqual(ProfitAllocation.objects.count(), 0)

    def test_each_line_has_its_own_allocations(self):
        first = self.add_line(price="1800000")
        second = self.add_line(unit=self.units[1], price="1700000")
        confirm_sale(self.sale)
        self.assertEqual(
            ProfitAllocation.objects.get(sale_line=first).amount_base,
            Decimal("300000"),
        )
        self.assertEqual(
            ProfitAllocation.objects.get(sale_line=second).amount_base,
            Decimal("200000"),
        )

    def test_allocations_sum_to_the_line_profit_with_uneven_shares(self):
        unit = self.unit_with_shares(
            [(self.owner, "33.33"), (self.partner, "33.33"), (self.partner2, "33.34")]
        )
        line = self.add_line(unit=unit, price="1500100")
        confirm_sale(self.sale)
        line.refresh_from_db()
        self.assertEqual(line.profit_base, Decimal("100"))
        self.assertEqual(
            self.allocation_amounts(),
            {
                "Owner": Decimal("33"),
                "Partner": Decimal("33"),
                "Partner2": Decimal("34"),
            },
        )

    def test_incomplete_ownership_blocks_the_sale(self):
        self.add_line()
        UnitOwnership.objects.filter(unit=self.units[0]).delete()
        with self.assertRaises(ValidationError):
            confirm_sale(self.sale)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.IN_STOCK)
        self.assertEqual(ProfitAllocation.objects.count(), 0)

    def test_failed_confirmation_leaves_no_trace(self):
        first = self.add_line(price="1800000")
        self.add_line(unit=self.units[1], price="1800000")
        Unit.objects.filter(pk=self.units[1].pk).update(status=Unit.Status.SOLD)
        with self.assertRaises(ValidationError):
            confirm_sale(self.sale)
        first.refresh_from_db()
        self.assertIsNone(first.profit_base)
        self.assertEqual(ProfitAllocation.objects.count(), 0)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.IN_STOCK)

    def test_allocations_are_reachable_from_the_line(self):
        line = self.add_line(price="1800000")
        confirm_sale(self.sale)
        self.assertEqual(line.allocations.count(), 1)
        self.assertEqual(self.owner.profit_allocations.count(), 1)


class ProfitOnCancelTests(ProfitBase):
    def confirmed(self):
        unit = self.unit_with_shares([(self.owner, "60"), (self.partner, "40")])
        self.add_line(unit=unit, price="1800000")
        confirm_sale(self.sale)
        return unit

    def test_cancel_creates_linked_reversals(self):
        self.confirmed()
        originals = list(ProfitAllocation.objects.filter(kind="sale"))
        cancel_sale(self.sale)
        reversals = ProfitAllocation.objects.filter(kind="reversal")
        self.assertEqual(reversals.count(), 2)
        for original in originals:
            reversal = original.reversed_by
            self.assertEqual(reversal.reverses, original)
            self.assertEqual(reversal.party, original.party)
            self.assertEqual(reversal.amount_base, -original.amount_base)
            self.assertEqual(reversal.share_percent, original.share_percent)
            self.assertEqual(reversal.date, original.date)
            self.assertEqual(reversal.sale_line, original.sale_line)

    def test_net_profit_per_person_returns_to_zero(self):
        self.confirmed()
        cancel_sale(self.sale)
        totals = {}
        for row in ProfitAllocation.objects.all():
            totals[row.party.name] = totals.get(row.party.name, 0) + row.amount_base
        self.assertEqual(totals, {"Owner": Decimal("0"), "Partner": Decimal("0")})

    def test_originals_are_untouched(self):
        self.confirmed()
        before = self.allocation_amounts(kind="sale")
        cancel_sale(self.sale)
        self.assertEqual(self.allocation_amounts(kind="sale"), before)
        self.assertEqual(ProfitAllocation.objects.count(), 4)

    def test_blocked_cancellation_creates_no_reversal(self):
        self.confirmed()
        self.close_october()
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)
        self.assertEqual(ProfitAllocation.objects.filter(kind="reversal").count(), 0)

    def test_second_cancellation_does_not_duplicate_reversals(self):
        self.confirmed()
        cancel_sale(self.sale)
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)
        self.assertEqual(ProfitAllocation.objects.filter(kind="reversal").count(), 2)

    def test_selling_again_after_cancellation_allocates_new_profit(self):
        unit = self.confirmed()
        cancel_sale(self.sale)
        second = self.new_sale(customer=self.other_customer)
        self.add_line(unit=unit, sale=second, price="1900000")
        confirm_sale(second)
        totals = {}
        for row in ProfitAllocation.objects.all():
            totals[row.party.name] = totals.get(row.party.name, 0) + row.amount_base
        self.assertEqual(
            totals, {"Owner": Decimal("240000"), "Partner": Decimal("160000")}
        )

    def test_cancelling_a_zero_profit_sale_needs_no_reversal(self):
        self.add_line(price="1500000")
        confirm_sale(self.sale)
        cancel_sale(self.sale)
        self.assertEqual(ProfitAllocation.objects.count(), 0)


class ProfitAllocationModelTests(ProfitBase):
    def setUp(self):
        super().setUp()
        self.line = self.add_line()

    def make(self, **overrides):
        data = {
            "sale_line": self.line,
            "party": self.owner,
            "kind": ProfitAllocation.Kind.SALE,
            "date": date(2026, 10, 5),
            "share_percent": Decimal("100"),
            "amount_base": Decimal("300000"),
        }
        data.update(overrides)
        return ProfitAllocation(**data)

    def test_valid_allocation_accepted(self):
        self.make().full_clean()

    def test_zero_amount_rejected(self):
        allocation = self.make(amount_base=Decimal("0"))
        with self.assertRaises(ValidationError):
            allocation.full_clean()
        with self.assertRaises(ValidationError):
            allocation.save()

    def test_negative_amount_accepted(self):
        self.make(amount_base=Decimal("-5")).full_clean()

    def test_share_range(self):
        for value in ["0", "100.01", "-1"]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.make(share_percent=Decimal(value)).full_clean()

    def test_three_decimals_rejected(self):
        with self.assertRaises(ValidationError):
            self.make(amount_base=Decimal("10.001")).full_clean()

    def test_invalid_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.make(kind="bogus").full_clean()

    def test_str(self):
        allocation = self.make()
        allocation.save()
        allocation.refresh_from_db()
        self.assertEqual(str(allocation), "Owner: 300000.00")

    def test_saved_allocation_cannot_be_edited(self):
        allocation = self.make()
        allocation.save()
        allocation.amount_base = Decimal("1")
        with self.assertRaises(ValidationError):
            allocation.save()
        allocation.refresh_from_db()
        self.assertEqual(allocation.amount_base, Decimal("300000"))

    def test_saved_allocation_cannot_be_deleted(self):
        allocation = self.make()
        allocation.save()
        with self.assertRaises(ValidationError):
            allocation.delete()
        self.assertEqual(ProfitAllocation.objects.count(), 1)

    def test_an_allocation_can_be_reversed_only_once(self):
        original = self.make()
        original.save()
        self.make(
            kind=ProfitAllocation.Kind.REVERSAL,
            amount_base=Decimal("-300000"),
            reverses=original,
        ).save()
        second = self.make(
            kind=ProfitAllocation.Kind.REVERSAL,
            amount_base=Decimal("-300000"),
            reverses=original,
        )
        with self.assertRaises(ValidationError):
            second.full_clean()

    def test_cannot_delete_party_with_allocations(self):
        self.make().save()
        with self.assertRaises(ProtectedError):
            self.owner.delete()

    def test_cannot_delete_line_with_allocations(self):
        self.make().save()
        with self.assertRaises(ProtectedError):
            SaleLine.objects.filter(pk=self.line.pk).delete()
