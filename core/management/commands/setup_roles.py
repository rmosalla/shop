from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core import roles


class Command(BaseCommand):
    help = "گروه‌های کاربری (نقش‌ها) و دسترسی‌های آن‌ها را می‌سازد یا به‌روز می‌کند."

    def handle(self, *args, **options):
        available = {
            (perm.content_type.app_label, perm.codename): perm
            for perm in Permission.objects.select_related("content_type")
        }
        plan = {}
        missing = []
        for role, spec in roles.ROLES.items():
            chosen = set()
            for app in spec.get("all_apps", ()):
                chosen.update(
                    perm for (label, _), perm in available.items() if label == app
                )
            for key in roles.spec_permissions(spec):
                perm = available.get(key)
                if perm is None:
                    missing.append(f"{role}: {key[0]}.{key[1]}")
                else:
                    chosen.add(perm)
            plan[role] = chosen
        if missing:
            raise CommandError("دسترسی‌های زیر پیدا نشد:\n" + "\n".join(missing))
        with transaction.atomic():
            for role, permissions in plan.items():
                group, created = Group.objects.get_or_create(name=role)
                group.permissions.set(permissions)
                state = "ساخته شد" if created else "به‌روز شد"
                self.stdout.write(f"{role}: {state} ({len(permissions)} دسترسی)")
