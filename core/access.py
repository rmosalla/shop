from .models import Party, StoreSettings


def sees_all_rows(user, view_all_permission, toggle_field=None):
    """آیا این کاربر همه‌ی ردیف‌ها را می‌بیند (نه فقط ردیف‌های خودش)؟"""
    if user.has_perm(view_all_permission):
        return True
    if toggle_field is None:
        return False
    enabled = StoreSettings.objects.values_list(toggle_field, flat=True).first()
    return bool(enabled) and Party.objects.filter(user=user, is_partner=True).exists()


def rows_for_user(queryset, user, own_field, view_all_permission, toggle_field=None):
    """ردیف‌هایی که این کاربر مجاز به دیدنشان است."""
    if sees_all_rows(user, view_all_permission, toggle_field):
        return queryset
    return queryset.filter(**{f"{own_field}__user": user})
