from .access import rows_for_user


class OwnRowsAdminMixin:
    """کاربری که مجوز «دیدن همه» را ندارد فقط ردیف‌های خودش را می‌بیند."""

    own_rows_field = None
    view_all_permission = None
    partners_toggle_field = None

    def get_queryset(self, request):
        return rows_for_user(
            super().get_queryset(request),
            request.user,
            self.own_rows_field,
            self.view_all_permission,
            self.partners_toggle_field,
        )
