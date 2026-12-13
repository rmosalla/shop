import io
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core import roles
from core.models import Period, StoreSettings
from ledger.models import LedgerEntry, Payment
from purchasing.models import Purchase
from sales.models import ProfitAllocation, Sale, SaleLine
from sales.services import confirm_sale
from sales.test_commission import CommissionBase

User = get_user_model()
PASSWORD = "x12345678"


def run_setup():
    call_command("setup_roles", stdout=io.StringIO())


def codes_of(group):
    return {
        f"{perm.content_type.app_label}.{perm.codename}"
        for perm in group.permissions.select_related("content_type")
    }


def role_user(role, username=None):
    user = User.objects.create_user(
        username=username or f"user_{role}", password=PASSWORD, is_staff=True
    )
    user.groups.add(Group.objects.get(name=role))
    return User.objects.get(pk=user.pk)


def user_with(*codes, username="custom"):
    user = User.objects.create_user(username=username, password=PASSWORD, is_staff=True)
    for code in codes:
        app, codename = code.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app, codename=codename)
        )
    return User.objects.get(pk=user.pk)


def request_for(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


class RoleCommandTests(TestCase):
    def test_creates_the_four_groups(self):
        run_setup()
        names = set(Group.objects.values_list("name", flat=True))
        self.assertEqual(
            names,
            {
                roles.ROLE_MANAGER,
                roles.ROLE_ACCOUNTANT,
                roles.ROLE_SELLER,
                roles.ROLE_PARTNER,
            },
        )

    def test_is_idempotent(self):
        run_setup()
        first = {g.name: codes_of(g) for g in Group.objects.all()}
        run_setup()
        second = {g.name: codes_of(g) for g in Group.objects.all()}
        self.assertEqual(first, second)
        self.assertEqual(Group.objects.count(), 4)

    def test_extra_permissions_are_removed_on_rerun(self):
        run_setup()
        group = Group.objects.get(name=roles.ROLE_PARTNER)
        group.permissions.add(Permission.objects.get(codename="add_party"))
        run_setup()
        self.assertNotIn("core.add_party", codes_of(group))

    def test_unknown_permission_is_reported_and_nothing_is_saved(self):
        broken = {"گروه آزمایشی": {"models": {"core.nothing": ("view",)}}}
        with patch("core.roles.ROLES", broken):
            with self.assertRaises(CommandError):
                run_setup()
        self.assertEqual(Group.objects.count(), 0)

    def test_manager_has_every_permission_of_the_project_apps(self):
        run_setup()
        manager = codes_of(Group.objects.get(name=roles.ROLE_MANAGER))
        expected = {
            f"{perm.content_type.app_label}.{perm.codename}"
            for perm in Permission.objects.filter(
                content_type__app_label__in=roles.PROJECT_APPS
            ).select_related("content_type")
        }
        self.assertEqual(manager, expected)
        self.assertIn("sales.cancel_sale", manager)
        self.assertIn("core.settle_period", manager)
        self.assertIn("accounts.add_user", manager)

    def test_accountant_permissions(self):
        run_setup()
        codes = codes_of(Group.objects.get(name=roles.ROLE_ACCOUNTANT))
        for code in [
            "purchasing.confirm_purchase",
            "purchasing.cancel_purchase",
            "sales.confirm_sale",
            "sales.return_saleline",
            "core.settle_period",
            "inventory.view_unit_cost",
            "ledger.void_payment",
            "ledger.view_all_ledger",
            "sales.view_all_profit",
        ]:
            self.assertIn(code, codes)
        for code in [
            "core.change_storesettings",
            "core.add_currency",
            "core.delete_period",
            "accounts.add_user",
            "ledger.add_ledgerentry",
            "ledger.change_payment",
            "sales.add_profitallocation",
        ]:
            self.assertNotIn(code, codes)

    def test_seller_permissions(self):
        run_setup()
        codes = codes_of(Group.objects.get(name=roles.ROLE_SELLER))
        for code in [
            "sales.add_sale",
            "sales.confirm_sale",
            "inventory.view_unit",
            "sales.view_commissionentry",
        ]:
            self.assertIn(code, codes)
        for code in [
            "sales.cancel_sale",
            "sales.view_all_sales",
            "sales.view_all_commissions",
            "inventory.view_unit_cost",
            "sales.view_profitallocation",
            "sales.return_saleline",
        ]:
            self.assertNotIn(code, codes)
        apps = {code.split(".")[0] for code in codes}
        self.assertFalse(apps & {"purchasing", "ledger", "settlement", "accounts"})

    def test_partner_is_read_only(self):
        run_setup()
        codes = codes_of(Group.objects.get(name=roles.ROLE_PARTNER))
        self.assertEqual(
            codes,
            {
                "sales.view_profitallocation",
                "ledger.view_ledgerentry",
                "ledger.view_payment",
            },
        )


class ActionPermissionTests(TestCase):
    def setUp(self):
        run_setup()

    def actions(self, model, user):
        model_admin = admin.site._registry[model]
        return set(model_admin.get_actions(request_for(user)))

    def test_viewer_cannot_confirm_or_cancel_purchases(self):
        user = user_with("purchasing.view_purchase")
        names = self.actions(Purchase, user)
        self.assertNotIn("confirm_selected", names)
        self.assertNotIn("cancel_selected", names)

    def test_each_purchase_action_needs_its_own_permission(self):
        user = user_with("purchasing.view_purchase", "purchasing.confirm_purchase")
        names = self.actions(Purchase, user)
        self.assertIn("confirm_selected", names)
        self.assertNotIn("cancel_selected", names)

    def test_accountant_has_both_purchase_actions(self):
        names = self.actions(Purchase, role_user(roles.ROLE_ACCOUNTANT))
        self.assertTrue({"confirm_selected", "cancel_selected"} <= names)

    def test_seller_can_confirm_but_not_cancel_sales(self):
        names = self.actions(Sale, role_user(roles.ROLE_SELLER))
        self.assertIn("confirm_selected", names)
        self.assertNotIn("cancel_selected", names)

    def test_accountant_can_confirm_and_cancel_sales(self):
        names = self.actions(Sale, role_user(roles.ROLE_ACCOUNTANT))
        self.assertTrue({"confirm_selected", "cancel_selected"} <= names)

    def test_only_accountant_can_return_sale_lines(self):
        self.assertIn(
            "return_today", self.actions(SaleLine, role_user(roles.ROLE_ACCOUNTANT))
        )
        self.assertNotIn(
            "return_today", self.actions(SaleLine, role_user(roles.ROLE_SELLER))
        )

    def test_only_accountant_can_void_payments(self):
        self.assertIn(
            "void_selected", self.actions(Payment, role_user(roles.ROLE_ACCOUNTANT))
        )
        self.assertNotIn(
            "void_selected", self.actions(Payment, role_user(roles.ROLE_PARTNER))
        )

    def test_settlement_needs_its_own_permission(self):
        viewer = user_with("core.view_period")
        names = self.actions(Period, viewer)
        self.assertIn("preview_selected", names)
        self.assertNotIn("settle_selected", names)
        accountant = self.actions(Period, role_user(roles.ROLE_ACCOUNTANT))
        self.assertTrue({"preview_selected", "settle_selected"} <= accountant)

    def test_superuser_has_every_action(self):
        superuser = User.objects.create_superuser(username="root", password=PASSWORD)
        self.assertTrue(
            {"confirm_selected", "cancel_selected"} <= self.actions(Purchase, superuser)
        )


class RoleAdminBase(CommissionBase):
    def setUp(self):
        super().setUp()
        run_setup()
        self.rule()
        unit = self.unit_with_shares([(self.owner, "60"), (self.partner, "40")])
        self.add_line(unit=unit, price="1800000")
        confirm_sale(self.sale)
        unit2 = self.unit_with_shares([(self.owner, "100")])
        self.sale2 = self.new_sale(
            customer=self.other_customer, seller=self.seller2, date=date(2026, 10, 6)
        )
        self.add_line(unit=unit2, sale=self.sale2, price="1900000")
        confirm_sale(self.sale2)
        for party in (self.partner, self.owner):
            LedgerEntry.objects.create(
                party=party,
                date=date(2026, 10, 10),
                kind=LedgerEntry.Kind.ADJUSTMENT,
                amount=Decimal("-100"),
                currency="IRT",
                exchange_rate=1,
                base_amount=Decimal("-100"),
            )

    def login_as(self, role, party=None):
        user = role_user(role, username=f"u_{role}")
        if party is not None:
            party.user = user
            party.save()
        self.client.force_login(user)
        return user

    def get(self, name, *args):
        return self.client.get(reverse(name, args=args))

    def queryset_of(self, name):
        response = self.get(name)
        self.assertEqual(response.status_code, 200)
        return response.context["cl"].queryset


class PartnerAccessTests(RoleAdminBase):
    def test_partner_sees_only_own_profit_rows(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        rows = self.queryset_of("admin:sales_profitallocation_changelist")
        self.assertEqual(set(rows.values_list("party__name", flat=True)), {"Partner"})

    def test_accountant_sees_all_profit_rows(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        rows = self.queryset_of("admin:sales_profitallocation_changelist")
        self.assertEqual(rows.count(), ProfitAllocation.objects.count())

    def test_superuser_sees_all_profit_rows(self):
        self.client.force_login(
            User.objects.create_superuser(username="root", password=PASSWORD)
        )
        rows = self.queryset_of("admin:sales_profitallocation_changelist")
        self.assertEqual(rows.count(), 3)

    def test_partner_cannot_open_someone_elses_row(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        others = ProfitAllocation.objects.get(
            party=self.owner, sale_line__sale=self.sale
        )
        mine = ProfitAllocation.objects.get(party=self.partner)
        url = "admin:sales_profitallocation_change"
        self.assertEqual(self.get(url, others.pk).status_code, 302)
        self.assertEqual(self.get(url, mine.pk).status_code, 200)

    def test_partner_sees_only_own_ledger_entries(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        rows = self.queryset_of("admin:ledger_ledgerentry_changelist")
        self.assertEqual(set(rows.values_list("party__name", flat=True)), {"Partner"})

    def test_partner_without_linked_party_sees_nothing(self):
        self.login_as(roles.ROLE_PARTNER)
        rows = self.queryset_of("admin:sales_profitallocation_changelist")
        self.assertEqual(rows.count(), 0)

    def test_partner_has_no_access_to_sales_or_purchases(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        for name in [
            "admin:sales_sale_changelist",
            "admin:purchasing_purchase_changelist",
            "admin:inventory_unit_changelist",
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.get(name).status_code, 403)

    def test_partner_cannot_add_anything(self):
        self.login_as(roles.ROLE_PARTNER, self.partner)
        self.assertEqual(self.get("admin:ledger_payment_add").status_code, 403)


class SellerAccessTests(RoleAdminBase):
    def test_seller_sees_only_own_sales(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        rows = self.queryset_of("admin:sales_sale_changelist")
        self.assertEqual(list(rows), [self.sale])

    def test_seller_cannot_open_someone_elses_sale(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        self.assertEqual(
            self.get("admin:sales_sale_change", self.sale2.pk).status_code, 302
        )
        self.assertEqual(
            self.get("admin:sales_sale_change", self.sale.pk).status_code, 200
        )

    def test_seller_sees_only_own_commissions(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        rows = self.queryset_of("admin:sales_commissionentry_changelist")
        self.assertEqual(set(rows.values_list("seller__name", flat=True)), {"Seller D"})

    def test_seller_sees_only_own_sale_lines(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        rows = self.queryset_of("admin:sales_saleline_changelist")
        self.assertEqual(set(rows.values_list("sale_id", flat=True)), {self.sale.pk})

    def test_accountant_sees_all_sales(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        rows = self.queryset_of("admin:sales_sale_changelist")
        self.assertEqual(set(rows), {self.sale, self.sale2})

    def test_seller_has_no_access_to_finance_pages(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        for name in [
            "admin:purchasing_purchase_changelist",
            "admin:ledger_ledgerentry_changelist",
            "admin:ledger_payment_changelist",
            "admin:settlement_settlement_changelist",
            "admin:sales_profitallocation_changelist",
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.get(name).status_code, 403)

    def test_seller_cannot_see_unit_costs_in_the_list(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        response = self.get("admin:inventory_unit_changelist")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "بهای خرید (ارز فاکتور)")

    def test_accountant_sees_unit_costs_in_the_list(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.get("admin:inventory_unit_changelist")
        self.assertContains(response, "بهای خرید (ارز فاکتور)")

    def test_seller_cannot_see_unit_costs_on_the_page(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        unit = self.units[0]
        response = self.get("admin:inventory_unit_change", unit.pk)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "بهای خرید")

    def test_accountant_sees_unit_costs_but_cannot_edit_them(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.get("admin:inventory_unit_change", self.units[0].pk)
        self.assertContains(response, "بهای خرید (ارز پایه)")
        self.assertNotContains(response, 'name="cost_base"')

    def test_seller_cannot_see_line_profit(self):
        self.login_as(roles.ROLE_SELLER, self.seller)
        response = self.get("admin:sales_saleline_changelist")
        self.assertNotContains(response, "سود ردیف")

    def test_accountant_sees_line_profit(self):
        self.login_as(roles.ROLE_ACCOUNTANT)
        response = self.get("admin:sales_saleline_changelist")
        self.assertContains(response, "سود ردیف")

    def test_seller_field_is_read_only_for_a_seller(self):
        sale_admin = admin.site._registry[Sale]
        seller_user = role_user(roles.ROLE_SELLER, "s1")
        accountant = role_user(roles.ROLE_ACCOUNTANT, "a1")
        self.assertIn(
            "seller", sale_admin.get_readonly_fields(request_for(seller_user))
        )
        self.assertNotIn(
            "seller", sale_admin.get_readonly_fields(request_for(accountant))
        )

    def test_new_sale_gets_the_sellers_own_party(self):
        sale_admin = admin.site._registry[Sale]
        user = self.login_as(roles.ROLE_SELLER, self.seller)
        sale = Sale(customer=self.customer, date=date(2026, 10, 8))
        sale_admin.save_model(request_for(user), sale, None, False)
        self.assertEqual(sale.seller, self.seller)

    def test_accountant_chooses_the_seller_freely(self):
        sale_admin = admin.site._registry[Sale]
        user = role_user(roles.ROLE_ACCOUNTANT, "a2")
        sale = Sale(customer=self.customer, date=date(2026, 10, 8))
        sale_admin.save_model(request_for(user), sale, None, False)
        self.assertIsNone(sale.seller)


class LockedAdminPathsTests(RoleAdminBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(
            User.objects.create_superuser(username="root", password=PASSWORD)
        )

    def test_units_cannot_be_added_by_hand(self):
        self.assertEqual(self.get("admin:inventory_unit_add").status_code, 403)

    def test_units_cannot_be_deleted_in_admin(self):
        self.assertEqual(
            self.get("admin:inventory_unit_delete", self.units[0].pk).status_code, 403
        )

    def test_ledger_entries_cannot_be_added_by_hand(self):
        self.assertEqual(self.get("admin:ledger_ledgerentry_add").status_code, 403)

    def test_unit_status_and_cost_are_not_editable_fields(self):
        response = self.get("admin:inventory_unit_change", self.units[0].pk)
        self.assertEqual(response.status_code, 200)
        for name in ["status", "cost_amount", "cost_base", "variant", "purchase_line"]:
            with self.subTest(name=name):
                self.assertNotContains(response, f'name="{name}"')


class UserAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(
            User.objects.create_superuser(username="root", password=PASSWORD)
        )

    def test_user_model_is_registered(self):
        self.assertTrue(admin.site.is_registered(User))

    def test_add_page_opens(self):
        self.assertEqual(
            self.client.get(reverse("admin:accounts_user_add")).status_code, 200
        )

    def test_user_can_be_created(self):
        response = self.client.post(
            reverse("admin:accounts_user_add"),
            {
                "username": "newuser",
                "usable_password": "true",
                "password1": "Vf7!kq93-zLm2",
                "password2": "Vf7!kq93-zLm2",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username="newuser").exists())

    def test_change_page_opens(self):
        user = User.objects.get(username="root")
        response = self.client.get(
            reverse("admin:accounts_user_change", args=[user.pk])
        )
        self.assertEqual(response.status_code, 200)


class PartnerVisibilityToggleTests(RoleAdminBase):
    def enable(self):
        return StoreSettings.objects.create(
            store_name="S", partners_see_all_profit=True
        )

    def profit_names(self):
        rows = self.queryset_of("admin:sales_profitallocation_changelist")
        return set(rows.values_list("party__name", flat=True))

    def test_flag_is_off_by_default(self):
        field = StoreSettings._meta.get_field("partners_see_all_profit")
        self.assertFalse(field.default)
        self.login_as(roles.ROLE_PARTNER, self.partner)
        self.assertEqual(self.profit_names(), {"Partner"})

    def test_partner_sees_everyone_when_enabled(self):
        self.enable()
        self.login_as(roles.ROLE_PARTNER, self.partner)
        rows = self.queryset_of("admin:sales_profitallocation_changelist")
        self.assertEqual(rows.count(), ProfitAllocation.objects.count())
        self.assertEqual(self.profit_names(), {"Owner", "Partner"})

    def test_partner_can_open_another_row_when_enabled(self):
        self.enable()
        self.login_as(roles.ROLE_PARTNER, self.partner)
        other = ProfitAllocation.objects.get(
            party=self.owner, sale_line__sale=self.sale
        )
        response = self.get("admin:sales_profitallocation_change", other.pk)
        self.assertEqual(response.status_code, 200)

    def test_toggle_does_not_open_the_ledger(self):
        self.enable()
        self.login_as(roles.ROLE_PARTNER, self.partner)
        rows = self.queryset_of("admin:ledger_ledgerentry_changelist")
        self.assertEqual(set(rows.values_list("party__name", flat=True)), {"Partner"})

    def test_only_partners_benefit_from_the_toggle(self):
        self.enable()
        self.login_as(roles.ROLE_PARTNER, self.owner)
        self.assertEqual(self.profit_names(), {"Owner"})

    def test_unlinked_user_sees_nothing_even_when_enabled(self):
        self.enable()
        self.login_as(roles.ROLE_PARTNER)
        rows = self.queryset_of("admin:sales_profitallocation_changelist")
        self.assertEqual(rows.count(), 0)

    def test_turning_it_off_hides_other_rows_again(self):
        store = self.enable()
        self.login_as(roles.ROLE_PARTNER, self.partner)
        self.assertEqual(self.profit_names(), {"Owner", "Partner"})
        store.partners_see_all_profit = False
        store.save()
        self.assertEqual(self.profit_names(), {"Partner"})
