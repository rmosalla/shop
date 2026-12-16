from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from config.test_permissions import RoleAdminBase
from core import roles
from core.models import Currency, Party, Period
from ledger.models import LedgerEntry, Payment

from .fields import JalaliDateField
from .forms import PartyForm, PaymentForm

JALALI_OCT_5 = date(2026, 10, 5)


class JalaliDateFieldTests(SimpleTestCase):
    def clean(self, value, **kwargs):
        return JalaliDateField(**kwargs).clean(value)

    def test_jalali_text(self):
        self.assertEqual(self.clean("1405/07/13"), JALALI_OCT_5)

    def test_single_digit_parts(self):
        self.assertEqual(self.clean("1405/7/13"), JALALI_OCT_5)

    def test_other_separators(self):
        for text in ["1405-07-13", "1405.07.13"]:
            with self.subTest(text=text):
                self.assertEqual(self.clean(text), JALALI_OCT_5)

    def test_persian_and_arabic_digits(self):
        for text in ["۱۴۰۵/۰۷/۱۳", "١٤٠٥/٠٧/١٣"]:
            with self.subTest(text=text):
                self.assertEqual(self.clean(text), JALALI_OCT_5)

    def test_gregorian_text(self):
        self.assertEqual(self.clean("2026-10-05"), JALALI_OCT_5)

    def test_surrounding_spaces_are_ignored(self):
        self.assertEqual(self.clean("  1405/07/13 "), JALALI_OCT_5)

    def test_date_objects(self):
        field = JalaliDateField()
        self.assertEqual(field.to_python(datetime(2026, 10, 5, 12, 30)), JALALI_OCT_5)
        self.assertEqual(field.to_python(JALALI_OCT_5), JALALI_OCT_5)

    def test_invalid_values(self):
        for text in [
            "abc",
            "1405/13/01",
            "1405/07",
            "14/07/13",
            "1405/7/32",
            "1405/07/13/1",
        ]:
            with self.subTest(text=text):
                with self.assertRaises(ValidationError):
                    self.clean(text)

    def test_required_by_default(self):
        with self.assertRaises(ValidationError):
            self.clean("")

    def test_optional_empty_value(self):
        self.assertIsNone(self.clean("", required=False))

    def test_prepare_value(self):
        field = JalaliDateField()
        self.assertEqual(field.prepare_value(JALALI_OCT_5), "1405/07/13")
        self.assertEqual(field.prepare_value(datetime(2026, 10, 5, 9)), "1405/07/13")
        self.assertEqual(field.prepare_value("abc"), "abc")
        self.assertIsNone(field.prepare_value(None))

    def test_widget_is_a_left_to_right_text_input(self):
        widget = JalaliDateField().widget
        self.assertEqual(widget.attrs["dir"], "ltr")
        self.assertEqual(widget.input_type, "text")


class PartyFormTests(TestCase):
    def test_minimal_form_is_valid(self):
        form = PartyForm({"name": "Ali"})
        self.assertTrue(form.is_valid(), form.errors)

    def test_name_is_required(self):
        form = PartyForm({"name": ""})
        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_roles_are_saved(self):
        form = PartyForm(
            {"name": "Ali", "is_supplier": "on", "is_partner": "on", "is_active": "on"}
        )
        party = form.save()
        self.assertTrue(party.is_supplier)
        self.assertTrue(party.is_partner)
        self.assertFalse(party.is_customer)
        self.assertTrue(party.is_active)

    def test_second_owner_is_rejected(self):
        Party.objects.create(name="A", is_owner=True)
        form = PartyForm({"name": "B", "is_owner": "on"})
        self.assertFalse(form.is_valid())
        self.assertIn("is_owner", form.errors)

    def test_the_owner_can_be_edited(self):
        owner = Party.objects.create(name="A", is_owner=True)
        form = PartyForm({"name": "A2", "is_owner": "on"}, instance=owner)
        self.assertTrue(form.is_valid(), form.errors)

    def test_user_can_be_linked(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        form = PartyForm({"name": "Ali", "user": user.pk})
        party = form.save()
        self.assertEqual(party.user, user)

    def test_a_user_cannot_belong_to_two_parties(self):
        user = get_user_model().objects.create_user(username="u", password="x12345678")
        Party.objects.create(name="A", user=user)
        form = PartyForm({"name": "B", "user": user.pk})
        self.assertFalse(form.is_valid())
        self.assertIn("user", form.errors)

    def test_labels_are_persian(self):
        form = PartyForm()
        self.assertEqual(form.fields["name"].label, "نام")
        self.assertEqual(form.fields["is_owner"].label, "صاحب فروشگاه")


class PaymentFormTests(TestCase):
    def setUp(self):
        Currency.objects.create(code="IRT", name="تومان", decimal_places=0)
        Currency.objects.create(code="USD", name="دلار")
        self.supplier = Party.objects.create(name="Supplier A", is_supplier=True)

    def data(self, **overrides):
        data = {
            "party": self.supplier.pk,
            "direction": "out",
            "method": "cash",
            "date": "1405/07/18",
            "amount": "500000",
            "currency": "IRT",
            "exchange_rate": "1",
            "description": "",
        }
        data.update(overrides)
        return data

    def test_valid_data(self):
        form = PaymentForm(self.data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["date"], date(2026, 10, 10))

    def test_currency_choices_are_the_active_currencies(self):
        Currency.objects.create(code="EUR", name="یورو", is_active=False)
        codes = [code for code, _label in PaymentForm().fields["currency"].choices]
        self.assertEqual(sorted(codes), ["IRT", "USD"])

    def test_base_currency_is_the_initial_currency(self):
        self.assertEqual(PaymentForm().fields["currency"].initial, "IRT")

    def test_only_active_parties_are_offered(self):
        Party.objects.create(name="Gone", is_active=False)
        names = set(
            PaymentForm().fields["party"].queryset.values_list("name", flat=True)
        )
        self.assertEqual(names, {"Supplier A"})

    def test_initial_date_is_shown_in_jalali(self):
        value = PaymentForm()["date"].value()
        self.assertRegex(value, r"^1\d{3}/\d{2}/\d{2}$")

    def test_invalid_date(self):
        form = PaymentForm(self.data(date="yesterday"))
        self.assertFalse(form.is_valid())
        self.assertIn("date", form.errors)

    def test_non_positive_amount(self):
        for value in ["0", "-5"]:
            with self.subTest(value=value):
                form = PaymentForm(self.data(amount=value))
                self.assertFalse(form.is_valid())
                self.assertIn("amount", form.errors)

    def test_fractional_amount_for_zero_decimal_currency(self):
        form = PaymentForm(self.data(amount="500000.50"))
        self.assertFalse(form.is_valid())
        self.assertIn("amount", form.errors)

    def test_base_currency_requires_rate_one(self):
        form = PaymentForm(self.data(exchange_rate="2"))
        self.assertFalse(form.is_valid())
        self.assertIn("exchange_rate", form.errors)

    def test_unknown_currency(self):
        form = PaymentForm(self.data(currency="XYZ"))
        self.assertFalse(form.is_valid())
        self.assertIn("currency", form.errors)

    def test_closed_period_is_reported_as_a_form_error(self):
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )
        form = PaymentForm(self.data())
        self.assertFalse(form.is_valid())
        self.assertTrue(form.non_field_errors())


class PartyViewTests(RoleAdminBase):
    def data(self, **overrides):
        data = {
            "name": "New Supplier",
            "phone": "0912",
            "is_supplier": "on",
            "is_active": "on",
        }
        data.update(overrides)
        return data

    def test_anonymous_users_are_sent_to_login(self):
        for url in [
            reverse("ui:party_create"),
            reverse("ui:party_detail", args=[self.supplier.pk]),
            reverse("ui:my_account"),
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_accountant_creates_a_party(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.post(reverse("ui:party_create"), self.data())
        party = Party.objects.get(name="New Supplier")
        self.assertRedirects(response, reverse("ui:party_detail", args=[party.pk]))
        self.assertTrue(party.is_supplier)
        self.assertEqual(party.phone, "0912")

    def test_create_form_opens(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:party_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "شخص جدید")

    def test_invalid_form_shows_errors_and_saves_nothing(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        before = Party.objects.count()
        response = self.client.post(reverse("ui:party_create"), self.data(name=""))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertEqual(Party.objects.count(), before)

    def test_second_owner_is_refused_in_the_page(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        before = Party.objects.count()
        response = self.client.post(
            reverse("ui:party_create"), self.data(is_owner="on")
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("is_owner", response.context["form"].errors)
        self.assertEqual(Party.objects.count(), before)

    def test_seller_cannot_create_parties(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        self.assertEqual(self.client.get(reverse("ui:party_create")).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("ui:party_create"), self.data()).status_code, 403
        )
        self.assertFalse(Party.objects.filter(name="New Supplier").exists())

    def test_accountant_edits_a_party(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        url = reverse("ui:party_edit", args=[self.supplier.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, self.data(name="Renamed"))
        self.assertRedirects(
            response, reverse("ui:party_detail", args=[self.supplier.pk])
        )
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.name, "Renamed")

    def test_editing_the_owner_is_allowed(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        url = reverse("ui:party_edit", args=[self.owner.pk])
        response = self.client.post(url, self.data(name="Owner2", is_owner="on"))
        self.assertEqual(response.status_code, 302)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.name, "Owner2")

    def test_seller_cannot_edit_parties(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        url = reverse("ui:party_edit", args=[self.supplier.pk])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_missing_party_is_a_404(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        self.assertEqual(
            self.client.get(reverse("ui:party_detail", args=[999999])).status_code, 404
        )

    def test_accountant_sees_the_account_on_the_detail_page(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:party_detail", args=[self.supplier.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["show_account"])
        self.assertEqual(response.context["base_total"], Decimal("-7500000"))
        self.assertEqual(response.context["balances"][0]["code"], "IRT")
        self.assertContains(response, "ریز حساب")
        self.assertContains(response, "بدهی ما")
        self.assertContains(response, "پرداخت به او")

    def test_seller_sees_the_party_without_the_account(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        response = self.client.get(reverse("ui:party_detail", args=[self.supplier.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["show_account"])
        self.assertNotContains(response, "ریز حساب")
        self.assertNotContains(response, "پرداخت به او")

    def test_partner_cannot_open_the_party_pages(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        url = reverse("ui:party_detail", args=[self.supplier.pk])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_parties_list_links_to_detail_and_shows_the_new_button(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:parties"))
        self.assertContains(
            response, reverse("ui:party_detail", args=[self.supplier.pk])
        )
        self.assertContains(response, reverse("ui:party_create"))

    def test_seller_does_not_see_the_new_button(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        response = self.client.get(reverse("ui:parties"))
        self.assertNotContains(response, reverse("ui:party_create"))

    def test_detail_page_highlights_the_parties_menu_item(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:party_detail", args=[self.supplier.pk]))
        active = [item["label"] for item in response.context["menu"] if item["active"]]
        self.assertEqual(active, ["اشخاص و حساب‌ها"])


class PaymentViewTests(RoleAdminBase):
    def data(self, **overrides):
        data = {
            "party": self.supplier.pk,
            "direction": "out",
            "method": "cash",
            "date": "1405/07/18",
            "amount": "500000",
            "currency": "IRT",
            "exchange_rate": "1",
            "description": "",
        }
        data.update(overrides)
        return data

    def make_payment(self, party=None, **overrides):
        values = {
            "party": party or self.supplier,
            "direction": Payment.Direction.OUT,
            "date": date(2026, 10, 10),
            "amount": Decimal("500000"),
            "currency": "IRT",
            "exchange_rate": Decimal("1"),
        }
        values.update(overrides)
        return Payment.objects.create(**values)

    def test_create_form_opens_with_defaults(self):
        user = self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:payment_create"))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.fields["currency"].initial, "IRT")
        self.assertRegex(form["date"].value(), r"^1\d{3}/\d{2}/\d{2}$")
        self.assertIsNotNone(user)

    def test_party_and_direction_can_be_preselected(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(
            reverse("ui:payment_create"),
            {"party": self.supplier.pk, "direction": "in"},
        )
        initial = response.context["form"].initial
        self.assertEqual(initial["party"], self.supplier.pk)
        self.assertEqual(initial["direction"], "in")

    def test_bad_preselection_is_ignored(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(
            reverse("ui:payment_create"), {"party": "abc", "direction": "x"}
        )
        self.assertEqual(response.context["form"].initial, {})

    def test_payment_is_created_with_ledger_entry_and_user(self):
        user = self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.post(reverse("ui:payment_create"), self.data())
        self.assertRedirects(
            response, reverse("ui:party_detail", args=[self.supplier.pk])
        )
        payment = Payment.objects.get()
        self.assertEqual(payment.created_by, user)
        self.assertEqual(payment.date, date(2026, 10, 10))
        self.assertEqual(payment.entry.amount, Decimal("500000"))
        self.assertEqual(payment.entry.created_by, user)

    def test_gregorian_dates_are_accepted_too(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        self.client.post(reverse("ui:payment_create"), self.data(date="2026-10-10"))
        self.assertEqual(Payment.objects.get().date, date(2026, 10, 10))

    def test_receipt_from_a_customer(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        self.client.post(
            reverse("ui:payment_create"),
            self.data(party=self.customer.pk, direction="in"),
        )
        self.assertEqual(Payment.objects.get().entry.amount, Decimal("-500000"))

    def test_invalid_payment_shows_errors_and_saves_nothing(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        before = (Payment.objects.count(), LedgerEntry.objects.count())
        response = self.client.post(reverse("ui:payment_create"), self.data(amount="0"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("amount", response.context["form"].errors)
        self.assertEqual((Payment.objects.count(), LedgerEntry.objects.count()), before)

    def test_closed_period_is_refused(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )
        response = self.client.post(reverse("ui:payment_create"), self.data())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].non_field_errors())
        self.assertEqual(Payment.objects.count(), 0)

    def test_seller_and_partner_cannot_create_payments(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        self.assertEqual(self.client.get(reverse("ui:payment_create")).status_code, 403)
        self.client.logout()
        self.login_as(roles.ROLE_PARTNER, self.partner)
        response = self.client.post(reverse("ui:payment_create"), self.data())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Payment.objects.count(), 0)

    def test_accountant_sees_every_payment(self):
        self.make_payment()
        self.make_payment(party=self.partner)
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:payments"))
        names = {row["payment"].party.name for row in response.context["rows"]}
        self.assertEqual(names, {"Supplier A", "Partner"})
        self.assertTrue(response.context["can_add"])
        self.assertTrue(response.context["can_void"])

    def test_partner_sees_only_own_payments(self):
        self.make_payment()
        self.make_payment(party=self.partner)
        self.login_as(roles.ROLE_PARTNER, self.partner)
        response = self.client.get(reverse("ui:payments"))
        names = {row["payment"].party.name for row in response.context["rows"]}
        self.assertEqual(names, {"Partner"})
        self.assertFalse(response.context["can_add"])
        self.assertFalse(response.context["can_void"])
        self.assertNotContains(response, "ابطال")

    def test_payment_amounts_are_formatted(self):
        self.make_payment()
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:payments"))
        row = response.context["rows"][0]
        self.assertEqual(row["amount"], "500,000")
        self.assertEqual(row["base"], "500,000")

    def test_filters(self):
        self.make_payment()
        incoming = self.make_payment(
            party=self.customer, direction=Payment.Direction.IN
        )
        incoming.void()
        self.login_as(roles.ROLE_ACCOUNTANT)
        url = reverse("ui:payments")
        by_direction = self.client.get(url, {"direction": "in"})
        self.assertEqual(by_direction.context["page"].paginator.count, 1)
        by_status = self.client.get(url, {"status": "voided"})
        self.assertEqual(by_status.context["page"].paginator.count, 1)
        by_name = self.client.get(url, {"q": "supplier"})
        self.assertEqual(by_name.context["page"].paginator.count, 1)
        ignored = self.client.get(url, {"direction": "bogus"})
        self.assertEqual(ignored.context["page"].paginator.count, 2)

    def test_void_button_only_for_posted_payments(self):
        posted = self.make_payment()
        voided = self.make_payment(party=self.customer)
        voided.void()
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:payments"))
        self.assertContains(response, reverse("ui:payment_void", args=[posted.pk]))
        self.assertNotContains(response, reverse("ui:payment_void", args=[voided.pk]))

    def test_accountant_voids_a_payment(self):
        payment = self.make_payment()
        user = self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.post(reverse("ui:payment_void", args=[payment.pk]))
        self.assertRedirects(response, reverse("ui:payments"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.VOIDED)
        reversal = LedgerEntry.objects.get(kind=LedgerEntry.Kind.REVERSAL)
        self.assertEqual(reversal.created_by, user)

    def test_voiding_needs_post(self):
        payment = self.make_payment()
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:payment_void", args=[payment.pk]))
        self.assertEqual(response.status_code, 405)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.POSTED)

    def test_voiding_twice_shows_an_error_message(self):
        payment = self.make_payment()
        payment.void()
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.post(
            reverse("ui:payment_void", args=[payment.pk]), follow=True
        )
        texts = [str(message) for message in response.context["messages"]]
        self.assertTrue(any("فقط پرداخت ثبت‌شده" in text for text in texts))

    def test_partner_cannot_void(self):
        payment = self.make_payment(party=self.partner)
        self.login_as(roles.ROLE_PARTNER, self.partner)
        response = self.client.post(reverse("ui:payment_void", args=[payment.pk]))
        self.assertEqual(response.status_code, 403)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.POSTED)

    def test_seller_cannot_open_the_payments_list(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        self.assertEqual(self.client.get(reverse("ui:payments")).status_code, 403)


class MyAccountTests(RoleAdminBase):
    def test_partner_sees_own_ledger_only(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        response = self.client.get(reverse("ui:my_account"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertEqual(response.context["base_total"], Decimal("-100"))
        self.assertContains(response, "فروشگاه به شما بدهکار است")
        self.assertNotContains(response, "بدهی ما")

    def test_user_without_a_party_gets_403(self):
        self.login_as(roles.ROLE_PARTNER)
        self.assertEqual(self.client.get(reverse("ui:my_account")).status_code, 403)

    def test_seller_without_ledger_permission_gets_403(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        self.assertEqual(self.client.get(reverse("ui:my_account")).status_code, 403)

    def test_menu_item_appears_only_for_linked_users(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        labels = [
            i["label"] for i in self.client.get(reverse("ui:dashboard")).context["menu"]
        ]
        self.assertIn("حساب من", labels)
        self.client.logout()
        self.login_as(roles.ROLE_ACCOUNTANT)
        labels = [
            i["label"] for i in self.client.get(reverse("ui:dashboard")).context["menu"]
        ]
        self.assertNotIn("حساب من", labels)

    def test_payments_item_is_in_the_menu(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        labels = [
            i["label"] for i in self.client.get(reverse("ui:dashboard")).context["menu"]
        ]
        self.assertIn("پرداخت‌ها", labels)
