from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError

from core.models import Currency, Party, Period

from .models import LedgerEntry, Payment, party_balance
from .tests import LedgerBase


class PaymentBase(LedgerBase):
    def setUp(self):
        super().setUp()
        self.customer = Party.objects.create(name="Customer", is_customer=True)

    def new_payment(self, **overrides):
        data = {
            "party": self.supplier,
            "direction": Payment.Direction.OUT,
            "date": date(2026, 10, 10),
            "amount": Decimal("500000"),
            "currency": "IRT",
            "exchange_rate": Decimal("1"),
        }
        data.update(overrides)
        return Payment(**data)

    def pay(self, **overrides):
        payment = self.new_payment(**overrides)
        payment.save()
        return payment

    def owe(self, party=None, amount="-1500000", kind=LedgerEntry.Kind.PURCHASE):
        return LedgerEntry.objects.create(
            party=party or self.supplier,
            date=date(2026, 10, 5),
            kind=kind,
            amount=Decimal(amount),
            currency="IRT",
            exchange_rate=Decimal("1"),
            base_amount=Decimal(amount),
        )

    def close_october(self):
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )


class PaymentCreationTests(PaymentBase):
    def test_outgoing_payment_creates_positive_entry(self):
        payment = self.pay()
        entry = payment.entry
        self.assertEqual(entry.kind, LedgerEntry.Kind.PAYMENT_OUT)
        self.assertEqual(entry.party, self.supplier)
        self.assertEqual(entry.amount, Decimal("500000"))
        self.assertEqual(entry.base_amount, Decimal("500000"))
        self.assertEqual(entry.currency, "IRT")
        self.assertEqual(entry.date, date(2026, 10, 10))

    def test_incoming_payment_creates_negative_entry(self):
        payment = self.pay(party=self.customer, direction=Payment.Direction.IN)
        entry = payment.entry
        self.assertEqual(entry.kind, LedgerEntry.Kind.PAYMENT_IN)
        self.assertEqual(entry.amount, Decimal("-500000"))
        self.assertEqual(entry.base_amount, Decimal("-500000"))

    def test_entry_is_linked_to_payment(self):
        payment = self.pay()
        payment.refresh_from_db()
        self.assertEqual(payment.entry.payment, payment)
        self.assertEqual(payment.entry.ref_model, "ledger.Payment")
        self.assertEqual(payment.entry.ref_id, payment.pk)

    def test_defaults(self):
        payment = self.pay()
        self.assertEqual(payment.status, Payment.Status.POSTED)
        self.assertEqual(payment.method, Payment.Method.CASH)
        self.assertEqual(payment.description, "")
        self.assertTrue(payment.entry.description)

    def test_custom_description_is_copied_to_entry(self):
        payment = self.pay(description="قسط اول")
        self.assertEqual(payment.entry.description, "قسط اول")

    def test_foreign_currency_payment(self):
        payment = self.pay(
            currency="USD", amount=Decimal("100"), exchange_rate=Decimal("275000")
        )
        entry = payment.entry
        self.assertEqual(entry.currency, "USD")
        self.assertEqual(entry.amount, Decimal("100"))
        self.assertEqual(entry.exchange_rate, Decimal("275000"))
        self.assertEqual(entry.base_amount, Decimal("27500000"))

    def test_incoming_foreign_currency_payment(self):
        payment = self.pay(
            party=self.customer,
            direction=Payment.Direction.IN,
            currency="USD",
            amount=Decimal("100"),
            exchange_rate=Decimal("275000"),
        )
        self.assertEqual(payment.entry.amount, Decimal("-100"))
        self.assertEqual(payment.entry.base_amount, Decimal("-27500000"))

    def test_base_amount_is_rounded_half_up_to_base_decimals(self):
        payment = self.pay(
            currency="USD", amount=Decimal("10.55"), exchange_rate=Decimal("275000.5")
        )
        self.assertEqual(payment.entry.base_amount, Decimal("2901255"))

    def test_created_by_is_recorded(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        payment = self.pay(created_by=user)
        self.assertEqual(payment.created_by, user)
        self.assertEqual(payment.entry.created_by, user)

    def test_currency_is_stored_uppercase(self):
        payment = self.pay(
            currency="usd", amount=Decimal("10"), exchange_rate=Decimal("275000")
        )
        payment.refresh_from_db()
        self.assertEqual(payment.currency, "USD")
        self.assertEqual(payment.entry.currency, "USD")

    def test_str(self):
        payment = self.pay()
        payment.refresh_from_db()
        self.assertEqual(str(payment), "Supplier A: 500000.00 IRT")

    def test_status_and_links_are_not_editable_fields(self):
        for name in ["status", "entry", "created_by"]:
            with self.subTest(name=name):
                self.assertFalse(Payment._meta.get_field(name).editable)


class PaymentValidationTests(PaymentBase):
    def assert_rejected(self, payment):
        with self.assertRaises(ValidationError):
            payment.full_clean()
        with self.assertRaises(ValidationError):
            payment.save()
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_valid_payment_accepted(self):
        self.new_payment().full_clean()

    def test_non_positive_amount_rejected(self):
        for value in ["0", "-5"]:
            with self.subTest(value=value):
                self.assert_rejected(self.new_payment(amount=Decimal(value)))

    def test_fractional_amount_rejected_for_zero_decimal_currency(self):
        self.assert_rejected(self.new_payment(amount=Decimal("500000.50")))

    def test_whole_amount_with_trailing_zeros_accepted(self):
        self.new_payment(amount=Decimal("500000.00")).full_clean()

    def test_two_decimals_accepted_for_dollar(self):
        self.new_payment(
            currency="USD", amount=Decimal("10.55"), exchange_rate=Decimal("275000")
        ).full_clean()

    def test_three_decimals_rejected(self):
        payment = self.new_payment(
            currency="USD", amount=Decimal("10.555"), exchange_rate=Decimal("275000")
        )
        with self.assertRaises(ValidationError):
            payment.full_clean()

    def test_base_currency_requires_rate_one(self):
        self.assert_rejected(self.new_payment(exchange_rate=Decimal("2")))

    def test_amount_too_small_for_base_currency_rejected(self):
        self.assert_rejected(
            self.new_payment(
                currency="USD",
                amount=Decimal("0.01"),
                exchange_rate=Decimal("0.0001"),
            )
        )

    def test_unknown_currency_rejected(self):
        self.assert_rejected(self.new_payment(currency="XYZ"))

    def test_inactive_currency_rejected(self):
        Currency.objects.filter(code="USD").update(is_active=False)
        self.assert_rejected(
            self.new_payment(currency="USD", exchange_rate=Decimal("275000"))
        )

    def test_date_in_closed_period_rejected(self):
        self.close_october()
        self.assert_rejected(self.new_payment())

    def test_invalid_direction_rejected(self):
        self.assert_rejected(self.new_payment(direction="x"))

    def test_invalid_method_rejected(self):
        with self.assertRaises(ValidationError):
            self.new_payment(method="bogus").full_clean()

    def test_missing_required_fields_rejected(self):
        for field in ["party", "date", "amount"]:
            with self.subTest(field=field):
                payment = self.new_payment()
                setattr(payment, field, None)
                with self.assertRaises(ValidationError):
                    payment.full_clean()


class PaymentBalanceTests(PaymentBase):
    def test_partial_payment_reduces_debt(self):
        self.owe()
        self.pay()
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {"IRT": Decimal("-1000000")}, "base": Decimal("-1000000")},
        )

    def test_full_payment_settles_debt(self):
        self.owe()
        self.pay(amount=Decimal("1500000"))
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {"IRT": Decimal("0")}, "base": Decimal("0")},
        )

    def test_overpayment_makes_balance_positive(self):
        self.owe()
        self.pay(amount=Decimal("2000000"))
        self.assertEqual(
            party_balance(self.supplier)["by_currency"], {"IRT": Decimal("500000")}
        )

    def test_receipt_reduces_receivable(self):
        self.owe(self.customer, amount="2000000", kind=LedgerEntry.Kind.SALE)
        self.pay(party=self.customer, direction=Payment.Direction.IN)
        self.assertEqual(
            party_balance(self.customer)["by_currency"], {"IRT": Decimal("1500000")}
        )

    def test_foreign_debt_is_paid_in_its_own_currency(self):
        self.add(**self.usd("-100"))
        self.pay(currency="USD", amount=Decimal("40"), exchange_rate=Decimal("275000"))
        balance = party_balance(self.supplier)
        self.assertEqual(balance["by_currency"], {"USD": Decimal("-60")})
        self.assertEqual(balance["base"], Decimal("-16500000"))

    def test_balance_until_date_excludes_later_payments(self):
        self.owe()
        self.pay(date=date(2026, 10, 10))
        before = party_balance(self.supplier, until=date(2026, 10, 9))
        after = party_balance(self.supplier, until=date(2026, 10, 10))
        self.assertEqual(before["base"], Decimal("-1500000"))
        self.assertEqual(after["base"], Decimal("-1000000"))


class PaymentImmutabilityTests(PaymentBase):
    def test_saved_payment_cannot_be_edited(self):
        payment = self.pay()
        payment.description = "changed"
        with self.assertRaises(ValidationError):
            payment.save()
        payment.refresh_from_db()
        self.assertEqual(payment.description, "")

    def test_saved_payment_amount_cannot_be_edited(self):
        payment = self.pay()
        payment.amount = Decimal("1")
        with self.assertRaises(ValidationError):
            payment.save()
        payment.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("500000"))

    def test_payment_cannot_be_deleted(self):
        payment = self.pay()
        with self.assertRaises(ValidationError):
            payment.delete()
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_existing_payment_passes_full_clean_later(self):
        payment = self.pay(
            currency="USD", amount=Decimal("10"), exchange_rate=Decimal("275000")
        )
        self.close_october()
        Currency.objects.filter(code="USD").update(is_active=False)
        payment.full_clean()

    def test_cannot_delete_party_with_payments(self):
        self.pay()
        with self.assertRaises(ProtectedError):
            self.supplier.delete()


class PaymentVoidTests(PaymentBase):
    def test_void_creates_reversal_entry(self):
        payment = self.pay()
        original = payment.entry
        payment.void()
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.reverses, original)
        self.assertEqual(reversal.party, self.supplier)
        self.assertEqual(reversal.amount, Decimal("-500000"))
        self.assertEqual(reversal.base_amount, Decimal("-500000"))
        self.assertEqual(reversal.date, payment.date)
        self.assertEqual(reversal.ref_model, "ledger.Payment")
        self.assertEqual(reversal.ref_id, payment.pk)

    def test_void_marks_payment_voided(self):
        payment = self.pay()
        payment.void()
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.VOIDED)

    def test_void_restores_the_balance(self):
        self.owe()
        payment = self.pay()
        payment.void()
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {"IRT": Decimal("-1500000")}, "base": Decimal("-1500000")},
        )

    def test_void_foreign_currency_payment(self):
        payment = self.pay(
            currency="USD", amount=Decimal("100"), exchange_rate=Decimal("275000")
        )
        payment.void()
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.amount, Decimal("-100"))
        self.assertEqual(reversal.base_amount, Decimal("-27500000"))
        self.assertEqual(
            party_balance(self.supplier)["by_currency"], {"USD": Decimal("0")}
        )

    def test_void_incoming_payment(self):
        payment = self.pay(party=self.customer, direction=Payment.Direction.IN)
        payment.void()
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.amount, Decimal("500000"))

    def test_void_keeps_the_original_entry(self):
        payment = self.pay()
        payment.void()
        self.assertEqual(LedgerEntry.objects.count(), 2)
        payment.entry.refresh_from_db()
        self.assertEqual(payment.entry.amount, Decimal("500000"))

    def test_void_records_user(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        payment = self.pay()
        payment.void(user=user)
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.created_by, user)

    def test_second_void_rejected(self):
        payment = self.pay()
        payment.void()
        with self.assertRaises(ValidationError):
            payment.void()
        self.assertEqual(LedgerEntry.objects.count(), 2)

    def test_unsaved_payment_cannot_be_voided(self):
        with self.assertRaises(ValidationError):
            self.new_payment().void()

    def test_void_in_closed_period_rejected(self):
        payment = self.pay()
        self.close_october()
        with self.assertRaises(ValidationError):
            payment.void()
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.POSTED)
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_voided_payment_cannot_be_edited(self):
        payment = self.pay()
        payment.void()
        payment.description = "changed"
        with self.assertRaises(ValidationError):
            payment.save()

    def test_voided_payment_cannot_be_deleted(self):
        payment = self.pay()
        payment.void()
        with self.assertRaises(ValidationError):
            payment.delete()
