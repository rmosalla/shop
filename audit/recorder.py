import hashlib
from datetime import date, datetime
from decimal import Decimal

from django.db import connection

from . import context
from .models import AuditEntry

IGNORED_FIELDS = {"created_at", "updated_at"}
SECRET_FIELDS = {"password"}
EXCLUDED_MODELS = {
    "audit.auditentry",
    "admin.logentry",
    "sessions.session",
    "contenttypes.contenttype",
    "auth.permission",
    "migrations.migration",
}
_SNAPSHOT_ATTR = "_audit_snapshot"

_table_ready = False


def table_exists():
    """آیا جدول حسابرسی ساخته شده است؟ (هنگام migrate هنوز نیست.)"""
    global _table_ready
    if _table_ready:
        return True
    _table_ready = AuditEntry._meta.db_table in connection.introspection.table_names()
    return _table_ready


def is_audited(sender):
    if sender._meta.label_lower in EXCLUDED_MODELS:
        return False
    return table_exists()


def _plain(value):
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Decimal | date | datetime):
        return str(value)
    return str(value)


def _fingerprint(value):
    """اثر انگشت یک مقدار محرمانه: برای تشخیص تغییر، بدون ذخیره‌ی خود مقدار."""
    if not value:
        return ""
    return "secret:" + hashlib.sha256(str(value).encode()).hexdigest()[:12]


def snapshot(instance):
    """مقدار فیلدهای ذخیره‌شده‌ی یک رکورد (فقط ستون‌های خود جدول)."""
    data = {}
    for field in instance._meta.concrete_fields:
        if field.name in IGNORED_FIELDS:
            continue
        value = getattr(instance, field.attname)
        if field.name in SECRET_FIELDS:
            data[field.name] = _fingerprint(value)
            continue
        data[field.name] = _plain(value)
    return data


def remember(instance):
    """وضعیت فعلی رکورد در دیتابیس را قبل از ذخیره نگه می‌دارد."""
    stored = type(instance)._base_manager.filter(pk=instance.pk).first()
    setattr(instance, _SNAPSHOT_ATTR, snapshot(stored) if stored else None)


def diff(before, after):
    changes = {}
    for key, new in after.items():
        old = before.get(key)
        if old != new:
            changes[key] = {"old": old, "new": new}
    return changes


def _write(action, instance=None, changes=None, **extra):
    user = context.current_user()
    entry = {
        "user": user,
        "username": user.get_username() if user else extra.pop("username", ""),
        "ip": context.current_ip(),
        "action": action,
        "changes": changes or {},
    }
    if instance is not None:
        entry["model"] = instance._meta.label_lower
        entry["object_id"] = str(instance.pk)
        entry["object_repr"] = str(instance)[:300]
    entry.update(extra)
    AuditEntry.objects.create(**entry)


def record_save(instance, created):
    after = snapshot(instance)
    if created:
        changes = {k: {"old": None, "new": v} for k, v in after.items()}
        _write(AuditEntry.Action.CREATE, instance, changes)
        return
    before = getattr(instance, _SNAPSHOT_ATTR, None) or {}
    changes = diff(before, after)
    if changes:
        _write(AuditEntry.Action.UPDATE, instance, changes)


def record_delete(instance):
    before = snapshot(instance)
    changes = {k: {"old": v, "new": None} for k, v in before.items()}
    _write(AuditEntry.Action.DELETE, instance, changes)


def record_auth(action, username=""):
    _write(action, username=username)
