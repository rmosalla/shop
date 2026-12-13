from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError

from core.models import Party, Period
from ledger.models import LedgerEntry, party_balance
from purchasing.models import Purchase, PurchaseLineOwnership

from .models import StockMovement, Unit, VariantDefaultOwnership
from .services import cancel_purchase, confirm_purchase
from .stock import (
    available_qty,
    average_cost,
    default_shares,
    issue_cost,
    stock_on_hand,
    stock_value,
)
from .test_confirm import ConfirmPurchaseBase

Kind = StockMovement.Kind


class StockBase(ConfirmPurchaseBase):
    def setUp(self):
        super().setUp()
        self.mouse = self.quantity_variant()

    def build(self, **overrides):
        data = {
            "variant": self.mouse,
            "kind": Kind.PURCHASE,
            "date": date(2026, 10, 5),
            "qty": 10,
            "total_cost_base": Decimal("1000"),
        }
        data.update(overrides)
        return StockMovement(**data)

    def move(
        self, kind=Kind.PURCHASE, qty=10, total="1000", day=date(2026, 10, 5), **extra
    ):
        extra.setdefault("variant", self.mouse)
        return StockMovement.objects.create(
            kind=kind, date=day, qty=qty, total_cost_base=Decimal(total), **extra
        )

    def close_october(self):
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )


class StockMovementModelTests(StockBase):
    def test_valid_movement_accepted(self):
        self.build().full_clean()

    def test_defaults(self):
        movement = self.move()
        self.assertEqual(movement.note, "")
        self.assertEqual(movement.ref_model, "")
        self.assertIsNone(movement.ref_id)
        self.assertIsNone(movement.reverses)
        self.assertIsNone(movement.created_by)

    def test_str(self):
        self.assertEqual(str(self.move()), "MOUSE: +10")

    def test_unit_cost(self):
        self.assertEqual(self.move(qty=4, total="1000").unit_cost, Decimal("250"))

    def test_zero_quantity_rejected(self):
        movement = self.build(qty=0, total_cost_base=Decimal("0"))
        with self.assertRaises(ValidationError):
            movement.full_clean()
        with self.assertRaises(ValidationError):
            movement.save()

    def test_kind_and_sign_must_agree(self):
        cases = [
            (Kind.PURCHASE, -1, "-100"),
            (Kind.SALE_RETURN, -1, "-100"),
            (Kind.SALE, 1, "100"),
            (Kind.PURCHASE_CANCEL, 1, "100"),
        ]
        for kind, qty, total in cases:
            with self.subTest(kind=kind):
                movement = self.build(
                    kind=kind, qty=qty, total_cost_base=Decimal(total)
                )
                with self.assertRaises(ValidationError):
                    movement.full_clean()

    def test_adjustment_may_go_either_way(self):
        self.move()
        self.build(
            kind=Kind.ADJUSTMENT, qty=3, total_cost_base=Decimal("300")
        ).full_clean()
        self.build(
            kind=Kind.ADJUSTMENT, qty=-3, total_cost_base=Decimal("-300")
        ).full_clean()

    def test_cost_sign_must_follow_quantity(self):
        self.move()
        for qty, total in [(5, "-100"), (-5, "100")]:
            with self.subTest(qty=qty):
                movement = self.build(
                    kind=Kind.ADJUSTMENT, qty=qty, total_cost_base=Decimal(total)
                )
                with self.assertRaises(ValidationError):
                    movement.full_clean()

    def test_zero_cost_is_allowed(self):
        self.build(total_cost_base=Decimal("0")).full_clean()

    def test_cost_follows_base_currency_decimals(self):
        with self.assertRaises(ValidationError):
            self.build(total_cost_base=Decimal("100.50")).full_clean()

    def test_serialized_variant_rejected(self):
        movement = self.build(variant=self.variant)
        with self.assertRaises(ValidationError):
            movement.full_clean()
        with self.assertRaises(ValidationError):
            movement.save()

    def test_negative_stock_rejected(self):
        self.move()
        movement = self.build(kind=Kind.SALE, qty=-11, total_cost_base=Decimal("-1100"))
        with self.assertRaises(ValidationError):
            movement.full_clean()
        with self.assertRaises(ValidationError):
            movement.save()
        self.assertEqual(stock_on_hand(self.mouse), 10)

    def test_taking_out_exactly_the_stock_is_allowed(self):
        self.move()
        self.build(
            kind=Kind.SALE, qty=-10, total_cost_base=Decimal("-1000")
        ).full_clean()

    def test_stock_of_other_variants_does_not_count(self):
        other = self.quantity_variant()
        self.move(variant=other)
        movement = self.build(kind=Kind.SALE, qty=-1, total_cost_base=Decimal("-100"))
        with self.assertRaises(ValidationError):
            movement.full_clean()

    def test_date_in_closed_period_rejected_on_create(self):
        self.close_october()
        movement = self.build()
        with self.assertRaises(ValidationError):
            movement.full_clean()
        with self.assertRaises(ValidationError):
            movement.save()

    def test_existing_movement_passes_full_clean_after_period_closes(self):
        self.move()
        self.move(kind=Kind.SALE, qty=-10, total="-1000", day=date(2026, 10, 6))
        self.close_october()
        for movement in StockMovement.objects.all():
            movement.full_clean()

    def test_invalid_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.build(kind="bogus").full_clean()

    def test_missing_required_fields_rejected(self):
        for field in ["variant", "date", "qty", "total_cost_base"]:
            with self.subTest(field=field):
                movement = self.build()
                setattr(movement, field, None)
                with self.assertRaises(ValidationError):
                    movement.full_clean()

    def test_saved_movement_cannot_be_edited_or_deleted(self):
        movement = self.move()
        movement.note = "x"
        with self.assertRaises(ValidationError):
            movement.save()
        with self.assertRaises(ValidationError):
            movement.delete()
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_cannot_delete_variant_with_movements(self):
        self.move()
        with self.assertRaises(ProtectedError):
            self.mouse.delete()

    def test_movements_lock_the_variant(self):
        self.assertFalse(self.mouse.has_documents())
        self.move()
        self.assertTrue(self.mouse.has_documents())


class StockReversalRulesTests(StockBase):
    def reversal(self, original, **overrides):
        data = {
            "variant": original.variant,
            "kind": Kind.PURCHASE_CANCEL,
            "date": original.date,
            "qty": -original.qty,
            "total_cost_base": -original.total_cost_base,
            "reverses": original,
        }
        data.update(overrides)
        return StockMovement(**data)

    def test_exact_reversal_accepted(self):
        original = self.move()
        self.reversal(original).full_clean()

    def test_purchase_cancel_needs_an_original(self):
        self.move()
        movement = self.build(
            kind=Kind.PURCHASE_CANCEL, qty=-1, total_cost_base=Decimal("-100")
        )
        with self.assertRaises(ValidationError):
            movement.full_clean()

    def test_reversal_must_match_amounts(self):
        original = self.move()
        for overrides in [
            {"qty": -9},
            {"total_cost_base": Decimal("-999")},
        ]:
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValidationError):
                    self.reversal(original, **overrides).full_clean()

    def test_reversal_must_target_a_purchase(self):
        adjustment = self.move(kind=Kind.ADJUSTMENT)
        with self.assertRaises(ValidationError):
            self.reversal(adjustment).full_clean()

    def test_reversal_must_use_the_same_variant(self):
        original = self.move()
        with self.assertRaises(ValidationError):
            self.reversal(original, variant=self.quantity_variant()).full_clean()

    def test_other_kinds_cannot_point_to_an_original(self):
        original = self.move()
        movement = self.reversal(original, kind=Kind.ADJUSTMENT)
        with self.assertRaises(ValidationError):
            movement.full_clean()

    def test_a_purchase_can_be_reversed_only_once(self):
        original = self.move()
        self.reversal(original).save()
        with self.assertRaises(ValidationError):
            self.reversal(original).full_clean()

    def test_original_knows_its_reversal(self):
        original = self.move()
        reversal = self.reversal(original)
        reversal.save()
        self.assertEqual(original.reversed_by, reversal)


class StockFunctionTests(StockBase):
    def test_empty_stock(self):
        self.assertEqual(stock_on_hand(self.mouse), 0)
        self.assertEqual(stock_value(self.mouse), Decimal("0"))
        self.assertIsNone(average_cost(self.mouse))

    def test_stock_sums_signed_quantities(self):
        self.move()
        self.move(kind=Kind.SALE, qty=-3, total="-300", day=date(2026, 10, 6))
        self.assertEqual(stock_on_hand(self.mouse), 7)
        self.assertEqual(stock_value(self.mouse), Decimal("700"))

    def test_until_date_is_inclusive(self):
        self.move(qty=10, total="1000", day=date(2026, 10, 5))
        self.move(qty=5, total="500", day=date(2026, 10, 10))
        cases = [(4, 0), (5, 10), (9, 10), (10, 15)]
        for day, expected in cases:
            with self.subTest(day=day):
                self.assertEqual(
                    stock_on_hand(self.mouse, until=date(2026, 10, day)), expected
                )

    def test_other_variants_are_ignored(self):
        self.move(variant=self.quantity_variant())
        self.assertEqual(stock_on_hand(self.mouse), 0)

    def test_average_cost_is_value_over_quantity(self):
        self.move(qty=10, total="1000")
        self.move(qty=10, total="2000")
        self.assertEqual(average_cost(self.mouse), Decimal("150"))

    def test_average_cost_rounds_half_up(self):
        self.move(qty=2, total="1001")
        self.assertEqual(average_cost(self.mouse), Decimal("501"))

    def test_average_cost_is_none_when_stock_is_empty(self):
        self.move()
        self.move(kind=Kind.SALE, qty=-10, total="-1000", day=date(2026, 10, 6))
        self.assertIsNone(average_cost(self.mouse))

    def test_issue_cost_is_proportional(self):
        self.move(qty=10, total="1000")
        self.move(qty=10, total="2000")
        self.assertEqual(issue_cost(self.mouse, 5), Decimal("750"))

    def test_issuing_everything_costs_exactly_the_value(self):
        self.move(qty=2, total="1001")
        self.assertEqual(issue_cost(self.mouse, 2), Decimal("1001"))
        self.assertEqual(issue_cost(self.mouse, 1), Decimal("501"))

    def test_issue_cost_rejects_bad_quantities(self):
        self.move()
        for qty in [0, -1, 11]:
            with self.subTest(qty=qty):
                with self.assertRaises(ValidationError):
                    issue_cost(self.mouse, qty)

    def test_issuing_one_by_one_costs_exactly_what_was_paid(self):
        self.move(qty=3, total="1000")
        costs = []
        for _ in range(3):
            cost = issue_cost(self.mouse, 1)
            costs.append(cost)
            self.move(kind=Kind.SALE, qty=-1, total=str(-cost), day=date(2026, 10, 6))
        self.assertEqual(costs, [Decimal("333"), Decimal("334"), Decimal("333")])
        self.assertEqual(sum(costs), Decimal("1000"))
        self.assertEqual(stock_value(self.mouse), Decimal("0"))
        self.assertEqual(stock_on_hand(self.mouse), 0)

    def test_available_qty_for_quantity_goods(self):
        self.move()
        self.move(kind=Kind.SALE, qty=-4, total="-400", day=date(2026, 10, 6))
        self.assertEqual(available_qty(self.mouse), 6)

    def test_available_qty_for_serialized_goods(self):
        self.add_line(qty=2)
        confirm_purchase(self.purchase)
        self.assertEqual(available_qty(self.variant), 2)
        Unit.objects.filter(pk=Unit.objects.first().pk).update(status=Unit.Status.SOLD)
        self.assertEqual(available_qty(self.variant), 1)


class DefaultOwnershipTests(StockBase):
    def make(self, **overrides):
        data = {
            "variant": self.mouse,
            "party": self.partner,
            "share_percent": Decimal("40"),
        }
        data.update(overrides)
        return VariantDefaultOwnership(**data)

    def test_valid_share_accepted(self):
        self.make().full_clean()

    def test_str(self):
        share = self.make()
        share.save()
        share.refresh_from_db()
        self.assertEqual(str(share), "Partner: 40.00%")

    def test_party_needs_an_ownership_role(self):
        with self.assertRaises(ValidationError):
            self.make(party=self.supplier).full_clean()

    def test_share_range(self):
        for value in ["0.01", "100"]:
            with self.subTest(value=value):
                self.make(share_percent=Decimal(value)).full_clean()
        for value in ["0", "100.01"]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.make(share_percent=Decimal(value)).full_clean()

    def test_party_appears_once_per_variant(self):
        self.make().save()
        with self.assertRaises(ValidationError):
            self.make(share_percent=Decimal("10")).full_clean()

    def test_only_quantity_goods_accepted(self):
        with self.assertRaises(ValidationError):
            self.make(variant=self.variant).full_clean()

    def test_party_with_shares_cannot_be_deleted(self):
        self.make().save()
        with self.assertRaises(ProtectedError):
            self.partner.delete()

    def test_default_shares_do_not_lock_the_variant(self):
        self.make().save()
        self.assertFalse(self.mouse.has_documents())

    def test_default_shares_fall_back_to_the_owner(self):
        self.assertEqual(default_shares(self.mouse), [(self.owner, Decimal("100"))])

    def test_default_shares_use_the_configured_split(self):
        self.make(party=self.owner, share_percent=Decimal("60")).save()
        self.make(share_percent=Decimal("40")).save()
        self.assertEqual(
            default_shares(self.mouse),
            [(self.owner, Decimal("60")), (self.partner, Decimal("40"))],
        )

    def test_default_shares_must_total_hundred(self):
        self.make(party=self.owner, share_percent=Decimal("60")).save()
        self.make(share_percent=Decimal("30")).save()
        with self.assertRaises(ValidationError):
            default_shares(self.mouse)

    def test_default_shares_need_an_owner_when_nothing_is_set(self):
        Party.objects.filter(pk=self.owner.pk).update(is_owner=False)
        with self.assertRaises(ValidationError):
            default_shares(self.mouse)


class StockPurchaseTests(StockBase):
    def mouse_line(self, qty=10, price="1000", purchase=None):
        return self.add_line(
            qty=qty, price=price, variant=self.mouse, purchase=purchase
        )

    def test_confirm_creates_a_stock_movement(self):
        line = self.mouse_line()
        confirm_purchase(self.purchase)
        movement = StockMovement.objects.get()
        self.assertEqual(movement.variant, self.mouse)
        self.assertEqual(movement.kind, Kind.PURCHASE)
        self.assertEqual(movement.date, date(2026, 10, 5))
        self.assertEqual(movement.qty, 10)
        self.assertEqual(movement.total_cost_base, Decimal("10000"))
        self.assertEqual(movement.ref_model, "purchasing.PurchaseLine")
        self.assertEqual(movement.ref_id, line.pk)

    def test_quantity_goods_create_no_units(self):
        self.mouse_line()
        units = confirm_purchase(self.purchase)
        self.assertEqual(units, [])
        self.assertEqual(Unit.objects.count(), 0)
        self.assertEqual(stock_on_hand(self.mouse), 10)

    def test_movement_records_the_user(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        self.mouse_line()
        confirm_purchase(self.purchase, user=user)
        self.assertEqual(StockMovement.objects.get().created_by, user)

    def test_mixed_purchase(self):
        self.add_line(qty=2)
        self.mouse_line(qty=5, price="200")
        units = confirm_purchase(self.purchase)
        self.assertEqual(len(units), 2)
        self.assertEqual(stock_on_hand(self.mouse), 5)
        entry = LedgerEntry.objects.get()
        self.assertEqual(entry.amount, Decimal("-3001000"))

    def test_debt_includes_quantity_lines(self):
        self.mouse_line(qty=10, price="1000")
        confirm_purchase(self.purchase)
        self.assertEqual(party_balance(self.supplier)["base"], Decimal("-10000"))

    def test_foreign_currency_cost_matches_the_line_total(self):
        purchase = self.new_purchase(currency="AED", exchange_rate=Decimal("2.5"))
        self.mouse_line(qty=4, price="10.10", purchase=purchase)
        confirm_purchase(purchase)
        movement = StockMovement.objects.get()
        self.assertEqual(movement.total_cost_base, Decimal("101"))
        self.assertEqual(LedgerEntry.objects.get().base_amount, Decimal("-101"))

    def test_average_cost_over_two_purchases(self):
        self.mouse_line(qty=10, price="100")
        confirm_purchase(self.purchase)
        second = self.new_purchase(invoice_no="B")
        self.mouse_line(qty=10, price="200", purchase=second)
        confirm_purchase(second)
        self.assertEqual(stock_on_hand(self.mouse), 20)
        self.assertEqual(average_cost(self.mouse), Decimal("150"))

    def test_free_purchase_adds_stock_without_debt(self):
        self.mouse_line(price="0")
        confirm_purchase(self.purchase)
        self.assertEqual(stock_on_hand(self.mouse), 10)
        self.assertEqual(stock_value(self.mouse), Decimal("0"))
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_explicit_line_shares_are_rejected_for_quantity_goods(self):
        line = self.mouse_line()
        PurchaseLineOwnership.objects.create(
            line=line, party=self.owner, share_percent=Decimal("100")
        )
        self.assert_rejected_and_nothing_changed()

    def test_failure_in_a_later_line_leaves_no_movement(self):
        self.mouse_line()
        bad = self.add_line(qty=1, price="1600000")
        PurchaseLineOwnership.objects.create(
            line=bad, party=self.owner, share_percent=Decimal("60")
        )
        self.assert_rejected_and_nothing_changed()

    def test_closed_period_blocks_confirmation(self):
        self.mouse_line()
        self.close_october()
        self.assert_rejected_and_nothing_changed()

    def test_variant_is_locked_after_confirmation(self):
        self.mouse_line()
        confirm_purchase(self.purchase)
        self.assertTrue(self.mouse.has_documents())

    def test_second_confirmation_does_not_duplicate_stock(self):
        self.mouse_line()
        confirm_purchase(self.purchase)
        with self.assertRaises(ValidationError):
            confirm_purchase(self.purchase)
        self.assertEqual(stock_on_hand(self.mouse), 10)


class StockCancelTests(StockBase):
    def confirmed(self, qty=10, price="100", purchase=None, variant=None):
        purchase = purchase or self.purchase
        self.add_line(
            qty=qty, price=price, variant=variant or self.mouse, purchase=purchase
        )
        return confirm_purchase(purchase)

    def test_cancel_creates_an_exact_reversal(self):
        self.confirmed()
        original = StockMovement.objects.get()
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        cancel_purchase(self.purchase, user=user)
        reversal = StockMovement.objects.get(kind=Kind.PURCHASE_CANCEL)
        self.assertEqual(reversal.reverses, original)
        self.assertEqual(reversal.variant, self.mouse)
        self.assertEqual(reversal.qty, -10)
        self.assertEqual(reversal.total_cost_base, Decimal("-1000"))
        self.assertEqual(reversal.date, original.date)
        self.assertEqual(reversal.ref_model, original.ref_model)
        self.assertEqual(reversal.ref_id, original.ref_id)
        self.assertEqual(reversal.created_by, user)

    def test_stock_and_value_return_to_zero(self):
        self.confirmed()
        cancel_purchase(self.purchase)
        self.assertEqual(stock_on_hand(self.mouse), 0)
        self.assertEqual(stock_value(self.mouse), Decimal("0"))

    def test_original_movement_is_untouched(self):
        self.confirmed()
        cancel_purchase(self.purchase)
        original = StockMovement.objects.get(kind=Kind.PURCHASE)
        self.assertEqual(original.qty, 10)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_debt_is_reversed_too(self):
        self.confirmed()
        cancel_purchase(self.purchase)
        self.assertEqual(party_balance(self.supplier)["base"], Decimal("0"))

    def test_a_later_sale_blocks_cancellation(self):
        self.confirmed()
        self.move(kind=Kind.SALE, qty=-3, total="-300", day=date(2026, 10, 6))
        with self.assertRaises(ValidationError) as caught:
            cancel_purchase(self.purchase)
        self.assertIn(self.mouse.sku, str(caught.exception))
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.status, Purchase.Status.CONFIRMED)
        self.assertEqual(
            StockMovement.objects.filter(kind=Kind.PURCHASE_CANCEL).count(), 0
        )
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_a_later_sale_return_blocks_cancellation(self):
        self.confirmed()
        self.move(kind=Kind.SALE_RETURN, qty=1, total="100", day=date(2026, 10, 6))
        with self.assertRaises(ValidationError):
            cancel_purchase(self.purchase)

    def test_a_later_adjustment_blocks_cancellation(self):
        self.confirmed()
        self.move(kind=Kind.ADJUSTMENT, qty=-1, total="-100", day=date(2026, 10, 6))
        with self.assertRaises(ValidationError):
            cancel_purchase(self.purchase)

    def test_a_later_purchase_does_not_block_cancellation(self):
        self.confirmed(qty=10, price="100")
        second = self.new_purchase(invoice_no="B")
        self.confirmed(qty=5, price="200", purchase=second)
        cancel_purchase(self.purchase)
        self.assertEqual(stock_on_hand(self.mouse), 5)
        self.assertEqual(stock_value(self.mouse), Decimal("1000"))
        self.assertEqual(average_cost(self.mouse), Decimal("200"))

    def test_an_earlier_sale_does_not_block_cancellation(self):
        self.confirmed(qty=10, price="100")
        self.move(kind=Kind.SALE, qty=-10, total="-1000", day=date(2026, 10, 6))
        second = self.new_purchase(invoice_no="B", date=date(2026, 10, 7))
        self.confirmed(qty=5, price="200", purchase=second)
        cancel_purchase(second)
        self.assertEqual(stock_on_hand(self.mouse), 0)
        self.assertEqual(stock_value(self.mouse), Decimal("0"))

    def test_other_variants_are_untouched(self):
        other = self.quantity_variant()
        self.confirmed(variant=other, qty=3, price="50")
        second = self.new_purchase(invoice_no="B")
        self.confirmed(qty=10, price="100", purchase=second)
        cancel_purchase(second)
        self.assertEqual(stock_on_hand(other), 3)
        self.assertEqual(stock_on_hand(self.mouse), 0)

    def test_mixed_purchase_is_fully_reversed(self):
        self.add_line(qty=2)
        self.add_line(qty=10, price="100", variant=self.mouse)
        confirm_purchase(self.purchase)
        cancel_purchase(self.purchase)
        self.assertEqual(
            set(Unit.objects.values_list("status", flat=True)),
            {Unit.Status.WRITTEN_OFF},
        )
        self.assertEqual(stock_on_hand(self.mouse), 0)
        self.assertEqual(party_balance(self.supplier)["base"], Decimal("0"))

    def test_a_sold_unit_blocks_everything(self):
        self.add_line(qty=2)
        self.add_line(qty=10, price="100", variant=self.mouse)
        confirm_purchase(self.purchase)
        Unit.objects.filter(pk=Unit.objects.first().pk).update(status=Unit.Status.SOLD)
        with self.assertRaises(ValidationError):
            cancel_purchase(self.purchase)
        self.assertEqual(StockMovement.objects.count(), 1)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.status, Purchase.Status.CONFIRMED)

    def test_second_cancellation_does_not_duplicate_reversals(self):
        self.confirmed()
        cancel_purchase(self.purchase)
        with self.assertRaises(ValidationError):
            cancel_purchase(self.purchase)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_closed_period_blocks_cancellation(self):
        self.confirmed()
        self.close_october()
        with self.assertRaises(ValidationError):
            cancel_purchase(self.purchase)
        self.assertEqual(StockMovement.objects.count(), 1)
