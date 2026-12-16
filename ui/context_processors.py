from django.urls import reverse

from core.models import Party, StoreSettings

MENU = (
    ("داشبورد", "ui:dashboard", None),
    ("موجودی دستگاه‌ها", "ui:units", "inventory.view_unit"),
    ("اشخاص و حساب‌ها", "ui:parties", "core.view_party"),
    ("پرداخت‌ها", "ui:payments", "ledger.view_payment"),
    ("ورود از اکسل", "data_import:import", "catalog.add_product"),
)

# صفحه‌های زیرمجموعه، آیتم منوی والدشان را روشن می‌کنند.
ACTIVE_ALIASES = {
    "ui:party_create": "ui:parties",
    "ui:party_detail": "ui:parties",
    "ui:party_edit": "ui:parties",
    "ui:payment_create": "ui:payments",
}


def _allowed(user):
    for label, name, permission in MENU:
        if permission is None or user.has_perm(permission):
            yield label, name
    if (
        user.has_perm("ledger.view_ledgerentry")
        and Party.objects.filter(user=user).exists()
    ):
        yield "حساب من", "ui:my_account"


def navigation(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    match = getattr(request, "resolver_match", None)
    current = match.view_name if match else ""
    current = ACTIVE_ALIASES.get(current, current)
    items = [
        {"label": label, "url": reverse(name), "active": name == current}
        for label, name in _allowed(user)
    ]
    if user.is_staff:
        items.append(
            {"label": "مدیریت پیشرفته", "url": reverse("admin:index"), "active": False}
        )
    store_name = StoreSettings.objects.values_list("store_name", flat=True).first()
    return {"menu": items, "store_name": store_name or "فروشگاه"}
