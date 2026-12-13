from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from audit import context
from audit.models import AuditEntry
from catalog.models import Category
from core import roles
from core.models import Currency, Party

User = get_user_model()
PASSWORD = "x12345678"


def entries(**filters):
    return AuditEntry.objects.filter(**filters)


class RecordingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="u1", password=PASSWORD)
        AuditEntry.objects.all().delete()

    def as_user(self):
        return context.set_context(self.user, "10.0.0.5")

    def test_create_is_recorded(self):
        party = Party.objects.create(name="Ali", is_supplier=True)
        entry = entries(model="core.party", action="create").get()
        self.assertEqual(entry.object_id, str(party.pk))
        self.assertEqual(entry.object_repr, "Ali")
        self.assertEqual(entry.changes["name"], {"old": None, "new": "Ali"})
        self.assertEqual(entry.changes["is_supplier"]["new"], True)

    def test_update_records_only_changed_fields(self):
        party = Party.objects.create(name="Ali")
        AuditEntry.objects.all().delete()
        party.name = "Reza"
        party.save()
        entry = entries(model="core.party", action="update").get()
        self.assertEqual(entry.changes, {"name": {"old": "Ali", "new": "Reza"}})

    def test_save_without_changes_records_nothing(self):
        party = Party.objects.create(name="Ali")
        AuditEntry.objects.all().delete()
        party.save()
        self.assertEqual(AuditEntry.objects.count(), 0)

    def test_timestamps_do_not_count_as_changes(self):
        party = Party.objects.create(name="Ali")
        entry = entries(action="create").get()
        self.assertNotIn("created_at", entry.changes)
        self.assertNotIn("updated_at", entry.changes)
        AuditEntry.objects.all().delete()
        party.save()
        self.assertEqual(AuditEntry.objects.count(), 0)

    def test_delete_is_recorded_with_old_values(self):
        party = Party.objects.create(name="Ali")
        AuditEntry.objects.all().delete()
        pk = party.pk
        party.delete()
        entry = entries(action="delete").get()
        self.assertEqual(entry.object_id, str(pk))
        self.assertEqual(entry.changes["name"], {"old": "Ali", "new": None})

    def test_money_is_stored_as_text(self):
        Currency.objects.create(code="IRT", name="تومان", decimal_places=0)
        category = Category.objects.create(name="Laptop")
        AuditEntry.objects.all().delete()
        from catalog.models import Product, Variant

        product = Product.objects.create(category=category, model_name="x")
        Variant.objects.create(
            product=product, default_price_base=Decimal("1500000.50")
        )
        entry = entries(model="catalog.variant", action="create").get()
        self.assertEqual(entry.changes["default_price_base"]["new"], "1500000.50")

    def test_dates_are_stored_as_text(self):
        from core.models import Period

        Period.objects.create(
            name="p", start_date=date(2026, 10, 1), end_date=date(2026, 10, 30)
        )
        entry = entries(model="core.period", action="create").get()
        self.assertEqual(entry.changes["start_date"]["new"], "2026-10-01")

    def test_foreign_keys_are_recorded_as_ids(self):
        parent = Category.objects.create(name="A")
        AuditEntry.objects.all().delete()
        child = Category.objects.create(name="B", parent=parent)
        entry = entries(model="catalog.category", action="create").get()
        self.assertEqual(entry.changes["parent"]["new"], parent.pk)
        self.assertEqual(entry.object_id, str(child.pk))

    def test_passwords_are_never_stored(self):
        AuditEntry.objects.all().delete()
        user = User.objects.create_user(username="u2", password=PASSWORD)
        entry = entries(model="accounts.user", action="create").get()
        stored = entry.changes["password"]["new"]
        self.assertTrue(stored.startswith("secret:"))
        self.assertNotIn(PASSWORD, str(entry.changes))
        self.assertNotEqual(stored, user.password)

    def test_a_password_change_is_recorded_without_the_value(self):
        user = User.objects.create_user(username="u2", password=PASSWORD)
        AuditEntry.objects.all().delete()
        user.set_password("another-pass-1")
        user.save()
        entry = entries(model="accounts.user", action="update").get()
        change = entry.changes["password"]
        self.assertTrue(change["old"].startswith("secret:"))
        self.assertTrue(change["new"].startswith("secret:"))
        self.assertNotEqual(change["old"], change["new"])
        self.assertNotIn("another-pass-1", str(entry.changes))
        self.assertNotIn(user.password, str(entry.changes))

    def test_saving_the_same_password_records_nothing(self):
        user = User.objects.create_user(username="u2", password=PASSWORD)
        AuditEntry.objects.all().delete()
        user.save()
        self.assertEqual(AuditEntry.objects.count(), 0)

    def test_user_and_ip_come_from_the_context(self):
        tokens = self.as_user()
        try:
            Party.objects.create(name="Ali")
        finally:
            context.reset_context(tokens)
        entry = entries(model="core.party").get()
        self.assertEqual(entry.user, self.user)
        self.assertEqual(entry.username, "u1")
        self.assertEqual(entry.ip, "10.0.0.5")

    def test_changes_outside_a_request_have_no_user(self):
        Party.objects.create(name="Ali")
        entry = entries(model="core.party").get()
        self.assertIsNone(entry.user)
        self.assertEqual(entry.username, "")
        self.assertIsNone(entry.ip)

    def test_context_is_restored_after_use(self):
        tokens = self.as_user()
        context.reset_context(tokens)
        self.assertIsNone(context.current_user())

    def test_anonymous_user_is_treated_as_no_user(self):
        from django.contrib.auth.models import AnonymousUser

        tokens = context.set_context(AnonymousUser(), None)
        try:
            Party.objects.create(name="Ali")
        finally:
            context.reset_context(tokens)
        self.assertIsNone(entries(model="core.party").get().user)

    def test_audit_entries_are_not_audited(self):
        Party.objects.create(name="Ali")
        self.assertFalse(entries(model="audit.auditentry").exists())

    def test_sessions_and_permissions_are_not_audited(self):
        call_command("setup_roles", stdout=__import__("io").StringIO())
        models_seen = set(AuditEntry.objects.values_list("model", flat=True))
        self.assertNotIn("auth.permission", models_seen)
        self.assertNotIn("contenttypes.contenttype", models_seen)

    def test_each_save_creates_exactly_one_entry(self):
        Party.objects.create(name="Ali")
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_deleted_user_keeps_the_username_on_old_entries(self):
        tokens = self.as_user()
        try:
            Party.objects.create(name="Ali")
        finally:
            context.reset_context(tokens)
        self.user.delete()
        entry = entries(model="core.party", action="create").get()
        self.assertIsNone(entry.user)
        self.assertEqual(entry.username, "u1")


class ImmutabilityTests(TestCase):
    def setUp(self):
        Party.objects.create(name="Ali")
        self.entry = AuditEntry.objects.first()

    def test_entry_cannot_be_edited(self):
        self.entry.object_repr = "x"
        with self.assertRaises(ValidationError):
            self.entry.save()

    def test_entry_cannot_be_deleted(self):
        with self.assertRaises(ValidationError):
            self.entry.delete()
        self.assertTrue(AuditEntry.objects.filter(pk=self.entry.pk).exists())

    def test_str(self):
        self.assertIn("core.party", str(self.entry))


class LoginTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="u1", password=PASSWORD)
        AuditEntry.objects.all().delete()

    def test_login_is_recorded(self):
        self.client.login(username="u1", password=PASSWORD)
        entry = entries(action="login").get()
        self.assertEqual(entry.username, "u1")

    def test_failed_login_is_recorded_without_the_password(self):
        self.client.login(username="u1", password="wrong-password")
        entry = entries(action="login_failed").get()
        self.assertEqual(entry.username, "u1")
        self.assertNotIn("wrong-password", str(entry.changes))
        self.assertNotIn("wrong-password", entry.object_repr)

    def test_logout_is_recorded(self):
        self.client.login(username="u1", password=PASSWORD)
        self.client.logout()
        self.assertEqual(entries(action="logout").count(), 1)


class MiddlewareTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username="root", password=PASSWORD)
        self.client.force_login(self.admin)
        AuditEntry.objects.all().delete()

    def test_admin_change_records_the_request_user_and_ip(self):
        party = Party.objects.create(name="Ali")
        AuditEntry.objects.all().delete()
        response = self.client.post(
            reverse("admin:core_party_change", args=[party.pk]),
            {"name": "Reza", "phone": "", "note": "", "is_active": "on"},
            REMOTE_ADDR="192.168.1.20",
        )
        self.assertEqual(response.status_code, 302)
        entry = entries(model="core.party", action="update").get()
        self.assertEqual(entry.user, self.admin)
        self.assertEqual(entry.ip, "192.168.1.20")
        self.assertEqual(entry.changes["name"]["new"], "Reza")

    def test_forwarded_address_is_used_when_present(self):
        party = Party.objects.create(name="Ali")
        AuditEntry.objects.all().delete()
        self.client.post(
            reverse("admin:core_party_change", args=[party.pk]),
            {"name": "Reza", "phone": "", "note": "", "is_active": "on"},
            HTTP_X_FORWARDED_FOR="203.0.113.9, 10.0.0.1",
        )
        self.assertEqual(entries(action="update").get().ip, "203.0.113.9")

    def test_context_is_cleared_after_the_request(self):
        self.client.get(reverse("admin:index"))
        self.assertIsNone(context.current_user())


class AuditAdminTests(TestCase):
    def setUp(self):
        call_command("setup_roles", stdout=__import__("io").StringIO())
        Party.objects.create(name="Ali")

    def login(self, role):
        user = User.objects.create_user(
            username=f"u_{role}", password=PASSWORD, is_staff=True
        )
        user.groups.add(Group.objects.get(name=role))
        self.client.force_login(user)

    def test_manager_can_view_the_log(self):
        self.login(roles.ROLE_MANAGER)
        response = self.client.get(reverse("admin:audit_auditentry_changelist"))
        self.assertEqual(response.status_code, 200)

    def test_other_roles_cannot_view_the_log(self):
        for role in (roles.ROLE_ACCOUNTANT, roles.ROLE_SELLER, roles.ROLE_PARTNER):
            with self.subTest(role=role):
                self.login(role)
                response = self.client.get(reverse("admin:audit_auditentry_changelist"))
                self.assertEqual(response.status_code, 403)

    def test_log_cannot_be_added_changed_or_deleted_even_by_a_superuser(self):
        root = User.objects.create_superuser(username="root", password=PASSWORD)
        self.client.force_login(root)
        entry = AuditEntry.objects.first()
        self.assertEqual(
            self.client.get(reverse("admin:audit_auditentry_add")).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                reverse("admin:audit_auditentry_delete", args=[entry.pk]),
                {"post": "yes"},
            ).status_code,
            403,
        )
        self.assertTrue(AuditEntry.objects.filter(pk=entry.pk).exists())

    def test_detail_page_opens_read_only(self):
        self.login(roles.ROLE_MANAGER)
        entry = AuditEntry.objects.first()
        response = self.client.get(
            reverse("admin:audit_auditentry_change", args=[entry.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="_save"')


class MissingTableTests(TestCase):
    def test_nothing_is_recorded_while_the_table_is_missing(self):
        from audit import recorder

        with (
            patch.object(recorder, "_table_ready", False),
            patch(
                "audit.recorder.connection.introspection.table_names", return_value=[]
            ),
        ):
            Party.objects.create(name="Ali")
        self.assertEqual(AuditEntry.objects.count(), 0)

    def test_recording_resumes_when_the_table_exists(self):
        Party.objects.create(name="Ali")
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_migration_records_are_not_audited(self):
        from django.db.migrations.recorder import MigrationRecorder

        MigrationRecorder.Migration.objects.create(app="x", name="0001_test")
        self.assertFalse(
            AuditEntry.objects.filter(model="migrations.migration").exists()
        )
