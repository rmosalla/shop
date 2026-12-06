from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.test import TestCase

from catalog.models import Category, Product, Variant
from core.models import Currency, Party, Period, StoreSettings
from inventory.models import Unit
from inventory.services import confirm_purchase
from ledger.models import LedgerEntry, party_balance
from purchasing.models import Purchase, PurchaseLine

from .models import Sale, SaleLine
from .services import cancel_sale, confirm_sale


class SalesBase(TestCase):
    Status = Sale.Status

    def setUp(self):
        Currency.objects.create(code="IRT", name="تومان", decimal_places=0)
        self.owner = Party.objects.create(name="Owner", is_owner=True)
        self.supplier = Party.objects.create(name="Supplier A", is_supplier=True)
        self.customer = Party.objects.create(name="Customer B", is_customer=True)
        self.other_customer = Party.objects.create(name="Customer C", is_customer=True)
        self.seller = Party.objects.create(name="Seller D", is_seller=True)
        category = Category.objects.create(name="Laptop")
        product = Product.objects.create(
            category=category, brand="Dell", model_name="Latitude 5420"
        )
        self.variant = Variant.objects.create(
            product=product, default_price_base=Decimal("1800000")
        )
        purchase = Purchase.objects.create(
            supplier=self.supplier, date=date(2026, 10, 1)
        )
        PurchaseLine.objects.create(
            purchase=purchase,
            variant=self.variant,
            qty=3,
            unit_price=Decimal("1500000"),
        )
        self.units = confirm_purchase(purchase)
        self.sale = self.new_sale()

    def new_sale(self, **overrides):
        data = {"customer": self.customer, "date": date(2026, 10, 5)}
        data.update(overrides)
        return Sale.objects.create(**data)

    def add_line(self, unit=None, sale=None, price="1800000", discount="0"):
        return SaleLine.objects.create(
            sale=sale or self.sale,
            unit=unit or self.units[0],
            price=Decimal(price),
            discount=Decimal(discount),
        )

    def force_status(self, sale, status):
        Sale.objects.filter(pk=sale.pk).update(status=status)
        sale.refresh_from_db()

    def close_october(self):
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )

    def unit_status(self, unit):
        unit.refresh_from_db()
        return unit.status


class SaleModelTests(SalesBase):
    def test_defaults(self):
        self.assertEqual(self.sale.status, Sale.Status.DRAFT)
        self.assertEqual(self.sale.invoice_no, "")
        self.assertIsNone(self.sale.seller)

    def test_str(self):
        self.assertEqual(str(self.sale), "Customer B - 2026-10-05")

    def test_valid_sale_accepted(self):
        Sale(customer=self.customer, date=date(2026, 10, 5)).full_clean()

    def test_customer_must_have_customer_role(self):
        with self.assertRaises(ValidationError):
            Sale(customer=self.supplier, date=date(2026, 10, 5)).full_clean()

    def test_seller_must_have_seller_role(self):
        with self.assertRaises(ValidationError):
            Sale(
                customer=self.customer, seller=self.customer, date=date(2026, 10, 5)
            ).full_clean()

    def test_seller_can_be_set(self):
        Sale(
            customer=self.customer, seller=self.seller, date=date(2026, 10, 5)
        ).full_clean()

    def test_date_in_closed_period_rejected_for_draft(self):
        self.close_october()
        with self.assertRaises(ValidationError):
            self.sale.full_clean()

    def test_subtotal_sums_net_prices(self):
        self.add_line(price="1800000", discount="100000")
        self.add_line(unit=self.units[1], price="1900000")
        self.assertEqual(self.sale.subtotal, Decimal("3600000"))

    def test_empty_sale_subtotal_is_zero(self):
        self.assertEqual(self.sale.subtotal, Decimal("0"))


class SaleStatusTests(SalesBase):
    def test_allowed_transitions(self):
        self.sale.status = Sale.Status.CONFIRMED
        self.sale.save()
        self.sale.status = Sale.Status.CANCELLED
        self.sale.save()
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, Sale.Status.CANCELLED)

    def test_forbidden_transitions(self):
        S = Sale.Status
        for start, target in [
            (S.DRAFT, S.CANCELLED),
            (S.CONFIRMED, S.DRAFT),
            (S.CANCELLED, S.DRAFT),
            (S.CANCELLED, S.CONFIRMED),
        ]:
            with self.subTest(start=start, target=target):
                self.force_status(self.sale, start)
                self.sale.status = target
                with self.assertRaises(ValidationError):
                    self.sale.save()

    def test_locked_fields_after_confirmation(self):
        self.force_status(self.sale, Sale.Status.CONFIRMED)
        changes = {
            "customer": self.other_customer,
            "seller": self.seller,
            "date": date(2026, 10, 6),
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                original = getattr(self.sale, field)
                setattr(self.sale, field, value)
                with self.assertRaises(ValidationError):
                    self.sale.save()
                setattr(self.sale, field, original)

    def test_note_and_invoice_number_stay_editable(self):
        self.force_status(self.sale, Sale.Status.CONFIRMED)
        self.sale.note = "changed"
        self.sale.invoice_no = "S-1"
        self.sale.save()
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.invoice_no, "S-1")

    def test_draft_can_be_deleted(self):
        self.sale.delete()
        self.assertEqual(Sale.objects.count(), 0)

    def test_confirmed_sale_cannot_be_deleted(self):
        self.force_status(self.sale, Sale.Status.CONFIRMED)
        with self.assertRaises(ValidationError):
            self.sale.delete()

    def test_confirmed_sale_in_closed_period_passes_full_clean(self):
        self.force_status(self.sale, Sale.Status.CONFIRMED)
        self.close_october()
        self.sale.full_clean()

    def test_cannot_delete_customer_with_sales(self):
        with self.assertRaises(ProtectedError):
            self.customer.delete()


class SaleLineTests(SalesBase):
    def make(self, **overrides):
        data = {
            "sale": self.sale,
            "unit": self.units[0],
            "price": Decimal("1800000"),
            "discount": Decimal("0"),
        }
        data.update(overrides)
        return SaleLine(**data)

    def test_valid_line_accepted(self):
        self.make().full_clean()

    def test_str(self):
        line = self.add_line()
        self.assertEqual(str(line), f"{self.units[0].uid}: 1800000")

    def test_net_price(self):
        line = self.make(discount=Decimal("100000"))
        self.assertEqual(line.net_price, Decimal("1700000"))

    def test_discount_cannot_exceed_price(self):
        with self.assertRaises(ValidationError):
            self.make(discount=Decimal("1800001")).full_clean()

    def test_negative_values_rejected(self):
        for field in ["price", "discount"]:
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    self.make(**{field: Decimal("-1")}).full_clean()

    def test_fractional_price_rejected_for_zero_decimal_base(self):
        with self.assertRaises(ValidationError):
            self.make(price=Decimal("1800000.50")).full_clean()

    def test_zero_price_accepted_for_free_item(self):
        self.make(price=Decimal("0")).full_clean()

    def test_unit_must_be_in_stock(self):
        Unit.objects.filter(pk=self.units[0].pk).update(status=Unit.Status.SOLD)
        with self.assertRaises(ValidationError):
            self.make().full_clean()

    def test_unit_in_another_draft_sale_rejected(self):
        self.add_line(sale=self.new_sale(customer=self.other_customer))
        with self.assertRaises(ValidationError):
            self.make().full_clean()

    def test_same_unit_twice_in_one_sale_rejected(self):
        self.add_line()
        with self.assertRaises(ValidationError):
            self.make().full_clean()

    def test_existing_line_passes_full_clean(self):
        line = self.add_line()
        line.full_clean()

    def test_lines_reachable_from_sale(self):
        line = self.add_line()
        self.assertEqual(list(self.sale.lines.all()), [line])

    def test_cannot_delete_unit_with_sale_lines(self):
        self.add_line()
        with self.assertRaises(ProtectedError):
            self.units[0].delete()

    def test_deleting_sale_deletes_lines(self):
        self.add_line()
        self.sale.delete()
        self.assertEqual(SaleLine.objects.count(), 0)

    def test_cost_is_not_editable(self):
        self.assertFalse(SaleLine._meta.get_field("cost_base").editable)

    def test_lines_locked_after_confirmation(self):
        line = self.add_line()
        self.force_status(self.sale, Sale.Status.CONFIRMED)
        line.price = Decimal("1")
        with self.assertRaises(ValidationError):
            line.save()
        with self.assertRaises(ValidationError):
            line.delete()
        with self.assertRaises(ValidationError):
            self.add_line(unit=self.units[1])


class ConfirmSaleTests(SalesBase):
    def test_confirm_marks_units_sold(self):
        self.add_line()
        self.add_line(unit=self.units[1])
        confirm_sale(self.sale)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.SOLD)
        self.assertEqual(self.unit_status(self.units[1]), Unit.Status.SOLD)
        self.assertEqual(self.unit_status(self.units[2]), Unit.Status.IN_STOCK)

    def test_confirm_changes_status_and_returns_lines(self):
        self.add_line()
        lines = confirm_sale(self.sale)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, Sale.Status.CONFIRMED)
        self.assertEqual(len(lines), 1)

    def test_cost_is_copied_to_line(self):
        line = self.add_line()
        confirm_sale(self.sale)
        line.refresh_from_db()
        self.assertEqual(line.cost_base, Decimal("1500000"))

    def test_receivable_entry_is_created(self):
        self.add_line(discount="100000")
        self.add_line(unit=self.units[1], price="1900000")
        confirm_sale(self.sale)
        entry = LedgerEntry.objects.get(kind=LedgerEntry.Kind.SALE)
        self.assertEqual(entry.party, self.customer)
        self.assertEqual(entry.amount, Decimal("3600000"))
        self.assertEqual(entry.base_amount, Decimal("3600000"))
        self.assertEqual(entry.currency, "IRT")
        self.assertEqual(entry.date, date(2026, 10, 5))
        self.assertEqual(entry.ref_model, "sales.Sale")
        self.assertEqual(entry.ref_id, self.sale.pk)

    def test_customer_balance_is_positive(self):
        self.add_line()
        confirm_sale(self.sale)
        self.assertEqual(
            party_balance(self.customer)["by_currency"], {"IRT": Decimal("1800000")}
        )

    def test_user_is_recorded_on_entry(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        self.add_line()
        confirm_sale(self.sale, user=user)
        self.assertEqual(LedgerEntry.objects.get(kind="sale").created_by, user)

    def test_free_sale_creates_no_entry(self):
        self.add_line(price="0")
        confirm_sale(self.sale)
        self.assertFalse(LedgerEntry.objects.filter(kind="sale").exists())

    def test_sale_without_lines_rejected(self):
        with self.assertRaises(ValidationError):
            confirm_sale(self.sale)

    def test_unsaved_sale_rejected(self):
        with self.assertRaises(ValidationError):
            confirm_sale(Sale(customer=self.customer, date=date(2026, 10, 5)))

    def test_already_confirmed_sale_rejected(self):
        self.add_line()
        confirm_sale(self.sale)
        with self.assertRaises(ValidationError):
            confirm_sale(self.sale)
        self.assertEqual(LedgerEntry.objects.filter(kind="sale").count(), 1)

    def test_sold_unit_rejected_and_nothing_changes(self):
        self.add_line()
        self.add_line(unit=self.units[1])
        Unit.objects.filter(pk=self.units[1].pk).update(status=Unit.Status.SOLD)
        with self.assertRaises(ValidationError):
            confirm_sale(self.sale)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.IN_STOCK)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, Sale.Status.DRAFT)
        self.assertFalse(LedgerEntry.objects.filter(kind="sale").exists())

    def test_date_in_closed_period_rejected(self):
        self.add_line()
        self.close_october()
        with self.assertRaises(ValidationError):
            confirm_sale(self.sale)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.IN_STOCK)

    def test_confirmed_sale_locks_the_variant(self):
        self.add_line()
        confirm_sale(self.sale)
        self.assertTrue(self.variant.has_documents())

    def test_base_currency_is_locked_after_first_sale(self):
        self.add_line()
        confirm_sale(self.sale)
        store = StoreSettings.objects.create(store_name="S")
        store.base_currency = "USD"
        with self.assertRaises(ValidationError):
            store.save()


class CancelSaleTests(SalesBase):
    def confirmed(self):
        self.add_line()
        self.add_line(unit=self.units[1], price="1900000")
        confirm_sale(self.sale)

    def test_cancel_returns_units_to_stock(self):
        self.confirmed()
        cancel_sale(self.sale)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.IN_STOCK)
        self.assertEqual(self.unit_status(self.units[1]), Unit.Status.IN_STOCK)

    def test_cancel_changes_status(self):
        self.confirmed()
        cancel_sale(self.sale)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, Sale.Status.CANCELLED)

    def test_cancel_reverses_the_receivable(self):
        self.confirmed()
        original = LedgerEntry.objects.get(kind="sale")
        cancel_sale(self.sale)
        reversal = LedgerEntry.objects.get(kind="reversal")
        self.assertEqual(reversal.reverses, original)
        self.assertEqual(reversal.amount, Decimal("-3700000"))
        self.assertEqual(reversal.date, original.date)
        self.assertEqual(
            party_balance(self.customer)["by_currency"], {"IRT": Decimal("0")}
        )

    def test_cancelled_units_can_be_sold_again(self):
        self.confirmed()
        cancel_sale(self.sale)
        second = self.new_sale(customer=self.other_customer)
        self.add_line(sale=second)
        confirm_sale(second)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.SOLD)

    def test_draft_sale_cannot_be_cancelled(self):
        self.add_line()
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)

    def test_second_cancellation_rejected(self):
        self.confirmed()
        cancel_sale(self.sale)
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)
        self.assertEqual(LedgerEntry.objects.filter(kind="reversal").count(), 1)

    def test_closed_period_blocks_cancellation(self):
        self.confirmed()
        self.close_october()
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)
        self.assertEqual(self.unit_status(self.units[0]), Unit.Status.SOLD)

    def test_unit_that_is_no_longer_sold_blocks_cancellation(self):
        self.confirmed()
        Unit.objects.filter(pk=self.units[0].pk).update(status=Unit.Status.WRITTEN_OFF)
        with self.assertRaises(ValidationError):
            cancel_sale(self.sale)
        self.assertEqual(self.unit_status(self.units[1]), Unit.Status.SOLD)
        self.assertFalse(LedgerEntry.objects.filter(kind="reversal").exists())

    def test_purchase_cannot_be_cancelled_while_unit_is_sold(self):
        from inventory.services import cancel_purchase

        self.confirmed()
        purchase = self.units[0].purchase_line.purchase
        with self.assertRaises(ValidationError):
            cancel_purchase(purchase)

    def test_purchase_can_be_cancelled_after_sale_is_cancelled(self):
        from inventory.services import cancel_purchase

        self.confirmed()
        cancel_sale(self.sale)
        purchase = self.units[0].purchase_line.purchase
        cancel_purchase(purchase)
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, Purchase.Status.CANCELLED)
