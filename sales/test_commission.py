from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import ProtectedError

from catalog.models import Category, Product
from core.models import Party
from inventory.models import Unit

from .models import CommissionEntry, CommissionRule
from .services import cancel_sale, confirm_sale
from .test_profit import ProfitBase

Basis = CommissionRule.Basis


class CommissionBase(ProfitBase):
    def setUp(self):
        super().setUp()
        self.seller2 = Party.objects.create(name="Seller E", is_seller=True)
        self.sale.seller = self.seller
        self.sale.save()

    def rule(self, **overrides):
        data = {"name": "r", "basis": Basis.PERCENT_OF_SALE, "value": Decimal("2")}
        data.update(overrides)
        return CommissionRule.objects.create(**data)

    def amounts(self):
        return [e.amount_base for e in CommissionEntry.objects.order_by("id")]

    def sell(self, **line_kwargs):
        line = self.add_line(**line_kwargs)
        confirm_sale(self.sale)
        return line


class CommissionRuleModelTests(CommissionBase):
    def make(self, **overrides):
        data = {"name": "r", "basis": Basis.PERCENT_OF_SALE, "value": Decimal("2")}
        data.update(overrides)
        return CommissionRule(**data)

    def test_defaults(self):
        rule = self.rule()
        self.assertEqual(rule.priority, 100)
        self.assertTrue(rule.is_active)
        self.assertIsNone(rule.seller)
        self.assertIsNone(rule.category)
        self.assertIsNone(rule.product)
        self.assertIsNone(rule.valid_from)
        self.assertIsNone(rule.valid_to)

    def test_str(self):
        self.assertEqual(str(self.rule(name="قانون ۱")), "قانون ۱")

    def test_valid_rule_accepted(self):
        self.make().full_clean()

    def test_value_must_be_positive(self):
        for value in ["0", "-1"]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.make(value=Decimal(value)).full_clean()

    def test_percent_cannot_exceed_hundred(self):
        for basis in (Basis.PERCENT_OF_SALE, Basis.PERCENT_OF_PROFIT):
            with self.subTest(basis=basis):
                self.make(basis=basis, value=Decimal("100")).full_clean()
                with self.assertRaises(ValidationError):
                    self.make(basis=basis, value=Decimal("100.01")).full_clean()

    def test_fixed_amount_may_exceed_hundred(self):
        self.make(basis=Basis.FIXED_PER_ITEM, value=Decimal("50000")).full_clean()

    def test_fixed_amount_follows_base_currency_decimals(self):
        with self.assertRaises(ValidationError):
            self.make(
                basis=Basis.FIXED_PER_ITEM, value=Decimal("50000.50")
            ).full_clean()
        self.make(basis=Basis.FIXED_PER_ITEM, value=Decimal("50000.00")).full_clean()

    def test_fractional_percent_accepted_but_three_decimals_rejected(self):
        self.make(value=Decimal("2.5")).full_clean()
        with self.assertRaises(ValidationError):
            self.make(value=Decimal("2.555")).full_clean()

    def test_invalid_basis_rejected(self):
        with self.assertRaises(ValidationError):
            self.make(basis="bogus").full_clean()

    def test_seller_must_have_seller_role(self):
        with self.assertRaises(ValidationError):
            self.make(seller=self.customer).full_clean()
        self.make(seller=self.seller).full_clean()

    def test_date_window(self):
        self.make(valid_from=date(2026, 10, 1), valid_to=date(2026, 10, 1)).full_clean()
        self.make(valid_from=date(2026, 10, 1)).full_clean()
        self.make(valid_to=date(2026, 10, 1)).full_clean()
        with self.assertRaises(ValidationError):
            self.make(
                valid_from=date(2026, 10, 2), valid_to=date(2026, 10, 1)
            ).full_clean()

    def test_negative_priority_rejected(self):
        with self.assertRaises(ValidationError):
            self.make(priority=-1).full_clean()

    def test_rules_are_ordered_by_priority_then_id(self):
        late = self.rule(name="late", priority=200)
        first = self.rule(name="first", priority=10)
        second = self.rule(name="second", priority=10)
        self.assertEqual(list(CommissionRule.objects.all()), [first, second, late])

    def test_missing_required_fields_rejected(self):
        for field in ["name", "basis", "value"]:
            with self.subTest(field=field):
                rule = self.make()
                setattr(rule, field, None if field == "value" else "")
                with self.assertRaises(ValidationError):
                    rule.full_clean()


class CommissionCalculationTests(CommissionBase):
    def test_no_rule_means_no_commission(self):
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_no_seller_means_no_commission(self):
        self.rule()
        self.sale.seller = None
        self.sale.save()
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_percent_of_sale(self):
        self.rule(value=Decimal("2"))
        self.sell(price="1800000")
        self.assertEqual(self.amounts(), [Decimal("36000")])

    def test_percent_of_sale_uses_the_discounted_price(self):
        self.rule(value=Decimal("2"))
        self.sell(price="1800000", discount="100000")
        self.assertEqual(self.amounts(), [Decimal("34000")])

    def test_percent_of_profit(self):
        self.rule(basis=Basis.PERCENT_OF_PROFIT, value=Decimal("10"))
        self.sell(price="1800000")
        self.assertEqual(self.amounts(), [Decimal("30000")])

    def test_percent_of_profit_is_zero_for_a_loss(self):
        self.rule(basis=Basis.PERCENT_OF_PROFIT, value=Decimal("10"))
        self.sell(price="1400000")
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_percent_of_sale_is_paid_even_on_a_loss(self):
        self.rule(value=Decimal("2"))
        self.sell(price="1400000")
        self.assertEqual(self.amounts(), [Decimal("28000")])

    def test_fixed_amount_per_item(self):
        self.rule(basis=Basis.FIXED_PER_ITEM, value=Decimal("50000"))
        self.sell()
        self.assertEqual(self.amounts(), [Decimal("50000")])

    def test_amount_is_rounded_half_up(self):
        self.rule(value=Decimal("2.5"))
        self.sell(price="1600020")
        self.assertEqual(self.amounts(), [Decimal("40001")])

    def test_zero_amount_creates_no_entry(self):
        self.rule(value=Decimal("2"))
        self.sell(price="0")
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_each_line_gets_its_own_entry(self):
        self.rule(value=Decimal("2"))
        self.add_line(price="1800000")
        self.add_line(unit=self.units[1], price="1900000")
        confirm_sale(self.sale)
        self.assertEqual(self.amounts(), [Decimal("36000"), Decimal("38000")])

    def test_entry_fields(self):
        rule = self.rule(name="پورسانت عادی", value=Decimal("2"))
        line = self.sell()
        entry = CommissionEntry.objects.get()
        self.assertEqual(entry.sale_line, line)
        self.assertEqual(entry.seller, self.seller)
        self.assertEqual(entry.rule, rule)
        self.assertEqual(entry.rule_name, "پورسانت عادی")
        self.assertEqual(entry.basis, Basis.PERCENT_OF_SALE)
        self.assertEqual(entry.rule_value, Decimal("2"))
        self.assertEqual(entry.kind, CommissionEntry.Kind.SALE)
        self.assertEqual(entry.date, date(2026, 10, 5))

    def test_entries_are_reachable_from_seller_and_line(self):
        self.rule()
        line = self.sell()
        self.assertEqual(self.seller.commissions.count(), 1)
        self.assertEqual(line.commissions.count(), 1)


class CommissionRuleSelectionTests(CommissionBase):
    def test_inactive_rule_is_ignored(self):
        self.rule(is_active=False)
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_lower_priority_number_wins(self):
        self.rule(name="a", priority=50, value=Decimal("1"))
        self.rule(name="b", priority=10, value=Decimal("3"))
        self.sell(price="1800000")
        self.assertEqual(self.amounts(), [Decimal("54000")])
        self.assertEqual(CommissionEntry.objects.get().rule_name, "b")

    def test_oldest_rule_wins_on_equal_priority(self):
        self.rule(name="a", priority=10, value=Decimal("1"))
        self.rule(name="b", priority=10, value=Decimal("3"))
        self.sell(price="1800000")
        self.assertEqual(self.amounts(), [Decimal("18000")])

    def test_rules_are_not_added_together(self):
        self.rule(name="a", value=Decimal("1"))
        self.rule(name="b", basis=Basis.FIXED_PER_ITEM, value=Decimal("5000"))
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 1)

    def test_rule_of_another_seller_is_ignored(self):
        self.rule(seller=self.seller2)
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_rule_of_this_seller_matches(self):
        self.rule(seller=self.seller, value=Decimal("3"))
        self.sell(price="1800000")
        self.assertEqual(self.amounts(), [Decimal("54000")])

    def test_general_rule_matches_every_seller(self):
        self.rule(value=Decimal("2"))
        self.sale.seller = self.seller2
        self.sale.save()
        self.sell(price="1800000")
        self.assertEqual(CommissionEntry.objects.get().seller, self.seller2)

    def test_category_rule(self):
        category = self.variant.product.category
        self.rule(category=category)
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 1)

    def test_rule_of_another_category_is_ignored(self):
        self.rule(category=Category.objects.create(name="Phone"))
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_parent_category_rule_covers_subcategories(self):
        parent = Category.objects.create(name="Electronics")
        Category.objects.filter(pk=self.variant.product.category_id).update(
            parent=parent
        )
        self.rule(category=parent)
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 1)

    def test_product_rule(self):
        self.rule(product=self.variant.product)
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 1)

    def test_rule_of_another_product_is_ignored(self):
        other = Product.objects.create(
            category=self.variant.product.category, model_name="Other"
        )
        self.rule(product=other)
        self.sell()
        self.assertEqual(CommissionEntry.objects.count(), 0)

    def test_date_window_is_inclusive(self):
        cases = [
            ({"valid_from": date(2026, 10, 5)}, 1),
            ({"valid_from": date(2026, 10, 6)}, 0),
            ({"valid_to": date(2026, 10, 5)}, 1),
            ({"valid_to": date(2026, 10, 4)}, 0),
            ({"valid_from": date(2026, 10, 1), "valid_to": date(2026, 10, 30)}, 1),
        ]
        for window, expected in cases:
            with self.subTest(window=window):
                CommissionRule.objects.all().delete()
                self.rule(**window)
                sale = self.new_sale(customer=self.other_customer, seller=self.seller)
                unit = self.unit_with_shares([(self.owner, "100")])
                self.add_line(unit=unit, sale=sale)
                confirm_sale(sale)
                count = CommissionEntry.objects.filter(sale_line__sale=sale).count()
                self.assertEqual(count, expected)

    def test_more_specific_rule_needs_a_better_priority_to_win(self):
        self.rule(name="general", priority=100, value=Decimal("1"))
        self.rule(
            name="specific",
            priority=10,
            category=self.variant.product.category,
            value=Decimal("4"),
        )
        self.sell(price="1800000")
        self.assertEqual(CommissionEntry.objects.get().rule_name, "specific")


class CommissionSnapshotTests(CommissionBase):
    def test_changing_the_rule_does_not_change_the_entry(self):
        rule = self.rule(value=Decimal("2"))
        self.sell(price="1800000")
        CommissionRule.objects.filter(pk=rule.pk).update(
            value=Decimal("9"), name="changed"
        )
        entry = CommissionEntry.objects.get()
        self.assertEqual(entry.amount_base, Decimal("36000"))
        self.assertEqual(entry.rule_value, Decimal("2"))
        self.assertEqual(entry.rule_name, "r")

    def test_deleting_the_rule_keeps_the_entry(self):
        rule = self.rule(value=Decimal("2"))
        self.sell(price="1800000")
        rule.delete()
        entry = CommissionEntry.objects.get()
        self.assertIsNone(entry.rule)
        self.assertEqual(entry.rule_name, "r")
        self.assertEqual(entry.amount_base, Decimal("36000"))

    def test_failed_confirmation_creates_no_commission(self):
        self.rule()
        self.add_line()
        self.add_line(unit=self.units[1])
        Unit.objects.filter(pk=self.units[1].pk).update(status=Unit.Status.SOLD)
        with self.assertRaises(ValidationError):
            confirm_sale(self.sale)
        self.assertEqual(CommissionEntry.objects.count(), 0)


class CommissionOnCancelTests(CommissionBase):
    def test_cancel_creates_linked_reversals(self):
        self.rule(value=Decimal("2"))
        self.add_line(price="1800000")
        self.add_line(unit=self.units[1], price="1900000")
        confirm_sale(self.sale)
        originals = list(CommissionEntry.objects.filter(kind="sale"))
        cancel_sale(self.sale)
        self.assertEqual(CommissionEntry.objects.filter(kind="reversal").count(), 2)
        for original in originals:
            reversal = original.reversed_by
            self.assertEqual(reversal.reverses, original)
            self.assertEqual(reversal.seller, original.seller)
            self.assertEqual(reversal.amount_base, -original.amount_base)
            self.assertEqual(reversal.date, original.date)
            self.assertEqual(reversal.sale_line, original.sale_line)
            self.assertEqual(reversal.rule_name, original.rule_name)
            self.assertEqual(reversal.rule_value, original.rule_value)

    def test_net_commission_returns_to_zero(self):
        self.rule(value=Decimal("2"))
        self.sell(price="1800000")
        cancel_sale(self.sale)
        total = sum(e.amount_base for e in CommissionEntry.objects.all())
        self.assertEqual(total, Decimal("0"))

    def test_reversal_uses_the_original_amount_even_if_the_rule_changed(self):
        rule = self.rule(value=Decimal("2"))
        self.sell(price="1800000")
        CommissionRule.objects.filter(pk=rule.pk).update(value=Decimal("9"))
        cancel_sale(self.sale)
        reversal = CommissionEntry.objects.get(kind="reversal")
        self.assertEqual(reversal.amount_base, Decimal("-36000"))

    def test_originals_are_untouched(self):
        self.rule(value=Decimal("2"))
        self.sell(price="1800000")
        cancel_sale(self.sale)
        original = CommissionEntry.objects.get(kind="sale")
        self.assertEqual(original.amount_base, Decimal("36000"))
        self.assertEqual(CommissionEntry.objects.count(), 2)

    def test_blocked_cancellation_creates_no_reversal(self):
        self.rule()
        self.sell()
        self.close_october()
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)
        self.assertEqual(CommissionEntry.objects.filter(kind="reversal").count(), 0)

    def test_second_cancellation_does_not_duplicate_reversals(self):
        self.rule()
        self.sell()
        cancel_sale(self.sale)
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)
        self.assertEqual(CommissionEntry.objects.filter(kind="reversal").count(), 1)

    def test_cancelling_a_sale_without_commission_needs_no_reversal(self):
        self.sell()
        cancel_sale(self.sale)
        self.assertEqual(CommissionEntry.objects.count(), 0)


class CommissionEntryModelTests(CommissionBase):
    def setUp(self):
        super().setUp()
        self.line = self.add_line()

    def make(self, **overrides):
        data = {
            "sale_line": self.line,
            "seller": self.seller,
            "rule_name": "r",
            "basis": Basis.PERCENT_OF_SALE,
            "rule_value": Decimal("2"),
            "kind": CommissionEntry.Kind.SALE,
            "date": date(2026, 10, 5),
            "amount_base": Decimal("36000"),
        }
        data.update(overrides)
        return CommissionEntry(**data)

    def test_valid_entry_accepted(self):
        self.make().full_clean()

    def test_zero_amount_rejected(self):
        entry = self.make(amount_base=Decimal("0"))
        with self.assertRaises(ValidationError):
            entry.full_clean()
        with self.assertRaises(ValidationError):
            entry.save()

    def test_negative_amount_accepted(self):
        self.make(amount_base=Decimal("-5")).full_clean()

    def test_invalid_kind_or_basis_rejected(self):
        for field in ["kind", "basis"]:
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    self.make(**{field: "bogus"}).full_clean()

    def test_str(self):
        entry = self.make()
        entry.save()
        entry.refresh_from_db()
        self.assertEqual(str(entry), "Seller D: 36000.00")

    def test_saved_entry_cannot_be_edited(self):
        entry = self.make()
        entry.save()
        entry.amount_base = Decimal("1")
        with self.assertRaises(ValidationError):
            entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.amount_base, Decimal("36000"))

    def test_saved_entry_cannot_be_deleted(self):
        entry = self.make()
        entry.save()
        with self.assertRaises(ValidationError):
            entry.delete()
        self.assertEqual(CommissionEntry.objects.count(), 1)

    def test_an_entry_can_be_reversed_only_once(self):
        original = self.make()
        original.save()
        self.make(
            kind=CommissionEntry.Kind.REVERSAL,
            amount_base=Decimal("-36000"),
            reverses=original,
        ).save()
        second = self.make(
            kind=CommissionEntry.Kind.REVERSAL,
            amount_base=Decimal("-36000"),
            reverses=original,
        )
        with self.assertRaises(ValidationError):
            second.full_clean()

    def test_cannot_delete_seller_with_commissions(self):
        self.make().save()
        with self.assertRaises(ProtectedError):
            self.seller.delete()
