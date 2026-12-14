from datetime import date, datetime
from datetime import timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from config.test_permissions import PASSWORD, RoleAdminBase, role_user, run_setup
from core import roles
from core.models import Currency
from inventory.models import Unit

from .templatetags.ui_extras import jdate, money


class FilterTests(TestCase):
    def setUp(self):
        Currency.objects.create(code="IRT", name="تومان", decimal_places=0)

    def test_money(self):
        self.assertEqual(money(Decimal("1500000.00")), "1,500,000")
        self.assertEqual(money(0), "0")
        self.assertEqual(money(Decimal("-7500000")), "-7,500,000")

    def test_money_without_a_value(self):
        self.assertEqual(money(None), "-")
        self.assertEqual(money(""), "-")

    def test_jdate(self):
        self.assertEqual(jdate(date(2026, 10, 5)), "1405/07/13")

    def test_jdate_without_a_value(self):
        self.assertEqual(jdate(None), "")

    def test_jdate_of_a_naive_datetime_uses_its_own_date(self):
        self.assertEqual(jdate(datetime(2026, 10, 5, 23, 0)), "1405/07/13")

    def test_jdate_converts_aware_datetimes_to_local_time(self):
        value = datetime(2026, 10, 5, 23, 0, tzinfo=dt_timezone.utc)
        self.assertEqual(jdate(value), "1405/07/14")


class LoginTests(TestCase):
    def setUp(self):
        run_setup()
        self.user = role_user(roles.ROLE_ACCOUNTANT)

    def test_anonymous_users_are_sent_to_the_login_page(self):
        for name in ["ui:dashboard", "ui:units", "ui:parties"]:
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response["Location"].startswith(reverse("ui:login")))

    def test_login_page_opens_without_a_menu(self):
        response = self.client.get(reverse("ui:login"))
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context.get("menu"))

    def test_valid_login_goes_to_the_dashboard(self):
        response = self.client.post(
            reverse("ui:login"),
            {"username": self.user.username, "password": PASSWORD},
        )
        self.assertRedirects(response, reverse("ui:dashboard"))

    def test_wrong_password_shows_the_form_again(self):
        response = self.client.post(
            reverse("ui:login"),
            {"username": self.user.username, "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)

    def test_logged_in_users_skip_the_login_page(self):
        self.client.force_login(self.user)
        self.assertRedirects(
            self.client.get(reverse("ui:login")), reverse("ui:dashboard")
        )

    def test_logout(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("ui:logout"))
        self.assertRedirects(response, reverse("ui:login"))
        self.assertEqual(self.client.get(reverse("ui:dashboard")).status_code, 302)


class MenuTests(RoleAdminBase):
    def labels(self, role, party=None):
        self.login_as(role, party)
        response = self.client.get(reverse("ui:dashboard"))
        self.assertEqual(response.status_code, 200)
        return [item["label"] for item in response.context["menu"]]

    def test_accountant_menu(self):
        labels = self.labels(roles.ROLE_ACCOUNTANT)
        for label in ["داشبورد", "موجودی دستگاه‌ها", "اشخاص و حساب‌ها", "ورود از اکسل"]:
            self.assertIn(label, labels)

    def test_seller_menu_has_no_excel_import(self):
        labels = self.labels(roles.ROLE_SELLER, self.seller)
        self.assertIn("موجودی دستگاه‌ها", labels)
        self.assertNotIn("ورود از اکسل", labels)

    def test_partner_menu_is_minimal(self):
        labels = self.labels(roles.ROLE_PARTNER, self.partner)
        self.assertIn("داشبورد", labels)
        self.assertNotIn("موجودی دستگاه‌ها", labels)
        self.assertNotIn("اشخاص و حساب‌ها", labels)

    def test_active_item_is_marked(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:units"))
        active = [i["label"] for i in response.context["menu"] if i["active"]]
        self.assertEqual(active, ["موجودی دستگاه‌ها"])

    def test_store_name_is_shown(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.client.get(reverse("ui:dashboard"))
        self.assertEqual(response.context["store_name"], "فروشگاه")


class DashboardTests(RoleAdminBase):
    def get(self, role, party=None):
        self.login_as(role, party)
        with patch("ui.views.timezone.localdate", return_value=date(2026, 10, 20)):
            return self.client.get(reverse("ui:dashboard"))

    def test_accountant_sees_every_card(self):
        context = self.get(roles.ROLE_ACCOUNTANT).context
        self.assertEqual(context["units_in_stock"], 3)
        self.assertEqual(context["stock_value"], Decimal("4500000"))
        self.assertEqual(context["draft_purchases"], 0)
        self.assertEqual(context["sales_count"], 2)
        self.assertEqual(context["sales_total"], Decimal("3700000"))

    def test_seller_sees_only_own_sales_and_no_cost(self):
        context = self.get(roles.ROLE_SELLER, self.seller).context
        self.assertEqual(context["units_in_stock"], 3)
        self.assertIsNone(context["stock_value"])
        self.assertIsNone(context["draft_purchases"])
        self.assertEqual(context["sales_count"], 1)
        self.assertEqual(context["sales_total"], Decimal("1800000"))

    def test_partner_sees_no_cards(self):
        context = self.get(roles.ROLE_PARTNER, self.partner).context
        self.assertFalse(context["has_cards"])
        self.assertIsNone(context["units_in_stock"])
        self.assertIsNone(context["sales_total"])

    def test_sales_outside_the_current_jalali_month_are_ignored(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        with patch("ui.views.timezone.localdate", return_value=date(2026, 10, 20)):
            response = self.client.get(reverse("ui:dashboard"))
        self.assertEqual(response.context["sales_count"], 2)
        with patch("ui.views.timezone.localdate", return_value=date(2026, 10, 25)):
            response = self.client.get(reverse("ui:dashboard"))
        self.assertEqual(response.context["sales_count"], 0)
        with patch("ui.views.timezone.localdate", return_value=date(2026, 9, 22)):
            response = self.client.get(reverse("ui:dashboard"))
        self.assertEqual(response.context["sales_count"], 0)

    def test_draft_purchases_are_counted(self):
        self.new_purchase_draft()
        context = self.get(roles.ROLE_ACCOUNTANT).context
        self.assertEqual(context["draft_purchases"], 1)

    def new_purchase_draft(self):
        from purchasing.models import Purchase

        Purchase.objects.create(
            supplier=self.supplier, date=date(2026, 10, 8), invoice_no="DRAFT-1"
        )


class UnitsPageTests(RoleAdminBase):
    def page(self, role=roles.ROLE_ACCOUNTANT, party=None, **params):
        if not self.client.session.get("_auth_user_id"):
            self.login_as(role, party)
        response = self.client.get(reverse("ui:units"), params)
        self.assertEqual(response.status_code, 200)
        return response

    def test_lists_every_unit(self):
        self.assertEqual(self.page().context["page"].paginator.count, 5)

    def test_filter_by_status(self):
        response = self.page(status="in_stock")
        self.assertEqual(response.context["page"].paginator.count, 3)
        response = self.page(status="sold")
        self.assertEqual(response.context["page"].paginator.count, 2)

    def test_unknown_status_is_ignored(self):
        self.assertEqual(self.page(status="bogus").context["page"].paginator.count, 5)

    def test_filter_by_condition(self):
        Unit.objects.filter(pk=self.units[0].pk).update(condition=Unit.Condition.USED)
        self.assertEqual(self.page(condition="used").context["page"].paginator.count, 1)

    def test_search_by_uid(self):
        response = self.page(q=self.units[0].uid)
        self.assertEqual([u.pk for u in response.context["page"]], [self.units[0].pk])

    def test_search_by_serial_number(self):
        Unit.objects.filter(pk=self.units[1].pk).update(serial_number="SN-ABC-77")
        response = self.page(q="abc-77")
        self.assertEqual([u.pk for u in response.context["page"]], [self.units[1].pk])

    def test_search_by_brand_ignores_case(self):
        self.assertEqual(self.page(q="dell").context["page"].paginator.count, 5)

    def test_search_without_results_shows_a_message(self):
        response = self.page(q="no-such-thing")
        self.assertEqual(response.context["page"].paginator.count, 0)
        self.assertContains(response, "موردی پیدا نشد")

    def test_pagination(self):
        with patch("ui.views.PAGE_SIZE", 2):
            response = self.page()
            self.assertEqual(len(response.context["page"]), 2)
            self.assertEqual(response.context["page"].paginator.num_pages, 3)
            last = self.page(page="99")
            self.assertEqual(last.context["page"].number, 3)
            self.assertEqual(len(last.context["page"]), 1)

    def test_filters_are_kept_in_pagination_links(self):
        with patch("ui.views.PAGE_SIZE", 2):
            response = self.page(q="dell")
            self.assertContains(response, "q=dell")

    def test_accountant_sees_the_cost_column(self):
        response = self.page()
        self.assertTrue(response.context["can_see_cost"])
        self.assertContains(response, "بهای خرید")
        self.assertContains(response, "1,500,000")

    def test_seller_does_not_see_the_cost_column(self):
        response = self.page(roles.ROLE_SELLER, self.seller)
        self.assertFalse(response.context["can_see_cost"])
        self.assertNotContains(response, "بهای خرید")

    def test_selling_price_falls_back_to_the_variant_price(self):
        self.assertContains(self.page(), "1,800,000")

    def test_partner_cannot_open_the_page(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        self.assertEqual(self.client.get(reverse("ui:units")).status_code, 403)


class PartiesPageTests(RoleAdminBase):
    def page(self, user_role=roles.ROLE_ACCOUNTANT, party=None, **params):
        if not self.client.session.get("_auth_user_id"):
            self.login_as(user_role, party)
        response = self.client.get(reverse("ui:parties"), params)
        self.assertEqual(response.status_code, 200)
        return response

    def names(self, response):
        return {party.name for party in response.context["page"]}

    def balances(self, response):
        return {party.name: party.balance for party in response.context["page"]}

    def test_accountant_sees_balances(self):
        response = self.page()
        self.assertTrue(response.context["show_balance"])
        balances = self.balances(response)
        self.assertEqual(balances["Supplier A"], Decimal("-7500000"))
        self.assertEqual(balances["Customer B"], Decimal("1800000"))
        self.assertEqual(balances["Customer C"], Decimal("1900000"))
        self.assertEqual(balances["Partner"], Decimal("-100"))
        self.assertEqual(balances["Seller D"], Decimal("0"))

    def test_labels_show_who_owes_whom(self):
        response = self.page()
        self.assertContains(response, "بدهی ما")
        self.assertContains(response, "طلب ما")

    def test_seller_sees_parties_without_balances(self):
        response = self.page(roles.ROLE_SELLER, self.seller)
        self.assertFalse(response.context["show_balance"])
        self.assertNotContains(response, "بدهی ما")
        self.assertNotContains(response, "طلب ما")
        self.assertNotContains(response, "مانده")
        self.assertFalse(hasattr(response.context["page"][0], "balance"))

    def test_filter_by_each_role_uses_the_right_flag(self):
        for role, expected in [
            ("supplier", {"Supplier A"}),
            ("customer", {"Customer B", "Customer C"}),
            ("partner", {"Partner", "Partner2"}),
            ("owner", {"Owner"}),
        ]:
            with self.subTest(role=role):
                self.assertEqual(self.names(self.page(role=role)), expected)

    def test_unknown_role_is_ignored(self):
        response = self.page(role="is_active")
        self.assertGreaterEqual(len(self.names(response)), 8)

    def test_search_by_name(self):
        response = self.page(q="customer")
        self.assertEqual(self.names(response), {"Customer B", "Customer C"})

    def test_search_by_phone(self):
        from core.models import Party

        Party.objects.filter(pk=self.customer.pk).update(phone="09121234567")
        response = self.page(q="0912123")
        self.assertEqual(self.names(response), {"Customer B"})

    def test_pagination_is_stable(self):
        with patch("ui.views.PAGE_SIZE", 3):
            first = [p.pk for p in self.page().context["page"]]
            second = [p.pk for p in self.page(page="2").context["page"]]
        self.assertEqual(len(set(first) & set(second)), 0)

    def test_partner_cannot_open_the_page(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        self.assertEqual(self.client.get(reverse("ui:parties")).status_code, 403)
