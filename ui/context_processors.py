from django.urls import reverse

from core.models import StoreSettings

MENU = (
    ("داشبورد", "ui:dashboard", None),
    ("موجودی دستگاه‌ها", "ui:units", "inventory.view_unit"),
    ("اشخاص و حساب‌ها", "ui:parties", "core.view_party"),
    ("ورود از اکسل", "data_import:import", "catalog.add_product"),
)


def navigation(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    match = getattr(request, "resolver_match", None)
    current = match.view_name if match else ""
    items = [
        {"label": label, "url": reverse(name), "active": name == current}
        for label, name, permission in MENU
        if permission is None or user.has_perm(permission)
    ]
    if user.is_staff:
        items.append(
            {"label": "مدیریت پیشرفته", "url": reverse("admin:index"), "active": False}
        )
    store_name = StoreSettings.objects.values_list("store_name", flat=True).first()
    return {"menu": items, "store_name": store_name or "فروشگاه"}
