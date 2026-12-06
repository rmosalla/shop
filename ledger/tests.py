from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.test import TestCase

from core.models import Currency, Party, Period, StoreSettings, any_documents_exist

from .models import LedgerEntry, party_balance


class LedgerBase(TestCase):
    def setUp(self):
        Currency.objects.create(code="IRT", name="تومان", decimal_places=0)
        Currency.objects.create(code="USD", name="دلار")
        self.supplier = Party.objects.create(name="Supplier A", is_supplier=True)
        self.other = Party.objects.create(name="Supplier B", is_supplier=True)

    def make(self, **overrides):
        data = {
            "party": self.supplier,
            "date": date(2026, 10, 5),
            "kind": LedgerEntry.Kind.PURCHASE,
            "amount": Decimal("-1500000"),
            "currency": "IRT",
            "exchange_rate": Decimal("1"),
            "base_amount": Decimal("-1500000"),
        }
        data.update(overrides)
        return LedgerEntry(**data)

    def add(self, **overrides):
        entry = self.make(**overrides)
        entry.save()
        return entry

    def usd(self, amount, **overrides):
        data = {
            "currency": "USD",
            "exchange_rate": Decimal("275000"),
            "amount": Decimal(amount),
            "base_amount": Decimal(amount) * Decimal("275000"),
        }
        data.update(overrides)
        return data


class LedgerEntryTests(LedgerBase):
    def test_valid_entry_accepted(self):
        self.make().full_clean()

    def test_defaults(self):
        entry = self.add()
        self.assertEqual(entry.description, "")
        self.assertEqual(entry.ref_model, "")
        self.assertIsNone(entry.ref_id)
        self.assertIsNone(entry.reverses)
        self.assertIsNone(entry.created_by)

    def test_str(self):
        entry = self.add()
        entry.refresh_from_db()
        self.assertEqual(str(entry), "Supplier A: -1500000.00 IRT")

    def test_foreign_currency_entry_accepted(self):
        self.make(**self.usd("-100")).full_clean()

    def test_positive_amount_accepted(self):
        self.make(
            kind=LedgerEntry.Kind.PAYMENT_OUT,
            amount=Decimal("500000"),
            base_amount=Decimal("500000"),
        ).full_clean()

    def test_zero_amount_rejected(self):
        entry = self.make(amount=Decimal("0"), base_amount=Decimal("0"))
        with self.assertRaises(ValidationError):
            entry.full_clean()
        with self.assertRaises(ValidationError):
            entry.save()
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_amount_and_base_with_different_signs_rejected(self):
        entry = self.make(**self.usd("-100", base_amount=Decimal("27500000")))
        with self.assertRaises(ValidationError):
            entry.full_clean()
        with self.assertRaises(ValidationError):
            entry.save()

    def test_base_currency_requires_rate_one(self):
        entry = self.make(exchange_rate=Decimal("2"))
        with self.assertRaises(ValidationError):
            entry.full_clean()
        with self.assertRaises(ValidationError):
            entry.save()

    def test_base_currency_requires_equal_base_amount(self):
        entry = self.make(base_amount=Decimal("-1499999"))
        with self.assertRaises(ValidationError):
            entry.full_clean()
        with self.assertRaises(ValidationError):
            entry.save()

    def test_base_currency_follows_store_settings(self):
        Currency.objects.create(code="AED", name="درهم")
        StoreSettings.objects.create(store_name="S", base_currency="AED")
        entry = self.make(currency="AED", exchange_rate=Decimal("2"))
        with self.assertRaises(ValidationError):
            entry.full_clean()

    def test_unknown_currency_rejected_in_clean(self):
        with self.assertRaises(ValidationError):
            self.make(currency="XYZ").full_clean()

    def test_inactive_currency_rejected_in_clean(self):
        Currency.objects.filter(code="USD").update(is_active=False)
        with self.assertRaises(ValidationError):
            self.make(**self.usd("-100")).full_clean()

    def test_currency_is_stored_uppercase(self):
        entry = self.add(**self.usd("-100", currency="usd"))
        entry.refresh_from_db()
        self.assertEqual(entry.currency, "USD")

    def test_currency_is_normalized_in_clean(self):
        entry = self.make(**self.usd("-100", currency="usd"))
        entry.full_clean()
        self.assertEqual(entry.currency, "USD")

    def test_three_decimal_amount_rejected(self):
        entry = self.make(**self.usd("-10.001"))
        with self.assertRaises(ValidationError):
            entry.full_clean()

    def test_zero_exchange_rate_rejected(self):
        entry = self.make(**self.usd("-100", exchange_rate=Decimal("0")))
        with self.assertRaises(ValidationError):
            entry.full_clean()

    def test_invalid_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.make(kind="bogus").full_clean()

    def test_missing_required_fields_rejected(self):
        for field in ["party", "date", "amount", "base_amount"]:
            with self.subTest(field=field):
                entry = self.make()
                setattr(entry, field, None)
                with self.assertRaises(ValidationError):
                    entry.full_clean()

    def test_date_in_closed_period_rejected_on_create(self):
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )
        entry = self.make()
        with self.assertRaises(ValidationError):
            entry.full_clean()
        with self.assertRaises(ValidationError):
            entry.save()
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_date_in_open_period_accepted(self):
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
        )
        self.make().full_clean()

    def test_existing_entry_passes_clean_after_period_is_closed(self):
        entry = self.add()
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )
        entry.full_clean()

    def test_cannot_delete_party_with_entries(self):
        self.add()
        with self.assertRaises(ProtectedError):
            self.supplier.delete()


class LedgerImmutabilityTests(LedgerBase):
    def test_saved_entry_cannot_be_edited(self):
        entry = self.add()
        entry.description = "changed"
        with self.assertRaises(ValidationError):
            entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.description, "")

    def test_saved_entry_amount_cannot_be_edited(self):
        entry = self.add()
        entry.amount = Decimal("-1")
        entry.base_amount = Decimal("-1")
        with self.assertRaises(ValidationError):
            entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.amount, Decimal("-1500000"))

    def test_saved_entry_cannot_be_deleted(self):
        entry = self.add()
        with self.assertRaises(ValidationError):
            entry.delete()
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_one_entry_can_be_reversed_only_once(self):
        original = self.add()
        first = self.add(
            kind=LedgerEntry.Kind.REVERSAL,
            amount=Decimal("1500000"),
            base_amount=Decimal("1500000"),
            reverses=original,
        )
        self.assertEqual(original.reversed_by, first)
        second = self.make(
            kind=LedgerEntry.Kind.REVERSAL,
            amount=Decimal("1500000"),
            base_amount=Decimal("1500000"),
            reverses=original,
        )
        with self.assertRaises(ValidationError):
            second.full_clean()


class PartyBalanceTests(LedgerBase):
    def test_no_entries(self):
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {}, "base": Decimal("0")},
        )

    def test_sums_one_currency(self):
        self.add()
        self.add(
            kind=LedgerEntry.Kind.PAYMENT_OUT,
            amount=Decimal("500000"),
            base_amount=Decimal("500000"),
        )
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {"IRT": Decimal("-1000000")}, "base": Decimal("-1000000")},
        )

    def test_currencies_are_kept_separate(self):
        self.add()
        self.add(**self.usd("-100"))
        balance = party_balance(self.supplier)
        self.assertEqual(
            balance["by_currency"],
            {"IRT": Decimal("-1500000"), "USD": Decimal("-100")},
        )
        self.assertEqual(balance["base"], Decimal("-29000000"))

    def test_zero_balance_currency_is_kept(self):
        self.add()
        self.add(
            kind=LedgerEntry.Kind.PAYMENT_OUT,
            amount=Decimal("1500000"),
            base_amount=Decimal("1500000"),
        )
        self.assertEqual(
            party_balance(self.supplier),
            {"by_currency": {"IRT": Decimal("0")}, "base": Decimal("0")},
        )

    def test_positive_balance_when_party_owes_us(self):
        self.add(
            kind=LedgerEntry.Kind.SALE,
            amount=Decimal("2000000"),
            base_amount=Decimal("2000000"),
        )
        self.assertEqual(
            party_balance(self.supplier)["by_currency"], {"IRT": Decimal("2000000")}
        )

    def test_other_parties_are_ignored(self):
        self.add()
        self.add(party=self.other, amount=Decimal("-7"), base_amount=Decimal("-7"))
        self.assertEqual(
            party_balance(self.supplier)["by_currency"], {"IRT": Decimal("-1500000")}
        )

    def test_until_includes_the_day_itself(self):
        self.add(date=date(2026, 10, 5))
        self.add(
            date=date(2026, 10, 10),
            amount=Decimal("-100"),
            base_amount=Decimal("-100"),
        )
        self.assertEqual(
            party_balance(self.supplier, until=date(2026, 10, 5))["by_currency"],
            {"IRT": Decimal("-1500000")},
        )
        self.assertEqual(
            party_balance(self.supplier, until=date(2026, 10, 10))["by_currency"],
            {"IRT": Decimal("-1500100")},
        )

    def test_until_before_all_entries(self):
        self.add(date=date(2026, 10, 5))
        self.assertEqual(
            party_balance(self.supplier, until=date(2026, 10, 4)),
            {"by_currency": {}, "base": Decimal("0")},
        )


class LedgerDocumentSourceTests(LedgerBase):
    def test_no_entries_means_no_documents(self):
        self.assertFalse(any_documents_exist())

    def test_entry_counts_as_document(self):
        self.add()
        self.assertTrue(any_documents_exist())

    def test_currency_used_by_entry_is_in_use(self):
        self.add(**self.usd("-100"))
        self.assertTrue(Currency.objects.get(code="USD").is_in_use())

    def test_untouched_currency_is_free(self):
        Currency.objects.create(code="EUR", name="یورو")
        self.add(**self.usd("-100"))
        self.assertFalse(Currency.objects.get(code="EUR").is_in_use())

    def test_used_currency_decimals_are_locked(self):
        self.add(**self.usd("-100"))
        usd = Currency.objects.get(code="USD")
        usd.decimal_places = 0
        with self.assertRaises(ValidationError):
            usd.save()

    def test_base_currency_setting_is_locked_after_first_entry(self):
        store = StoreSettings.objects.create(store_name="S")
        self.add()
        store.base_currency = "USD"
        with self.assertRaises(ValidationError):
            store.save()
