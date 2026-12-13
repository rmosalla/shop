from django.contrib import admin

from .models import Unit, UnitOwnership

COST_FIELDS = ("cost_amount", "cost_currency", "cost_rate", "cost_base")
LOCKED_FIELDS = ("uid", "variant", "purchase_line", "in_stock_since", "status")
COST_PERMISSION = "inventory.view_unit_cost"


class UnitOwnershipInline(admin.TabularInline):
    model = UnitOwnership
    extra = 0


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = (
        "uid",
        "variant",
        "serial_number",
        "condition",
        "status",
        "cost_amount",
        "cost_currency",
        "in_stock_since",
    )
    list_filter = ("status", "condition")
    search_fields = ("uid", "serial_number", "variant__sku")
    inlines = (UnitOwnershipInline,)

    def _can_see_cost(self, request):
        return request.user.has_perm(COST_PERMISSION)

    def get_list_display(self, request):
        columns = super().get_list_display(request)
        if self._can_see_cost(request):
            return columns
        return tuple(column for column in columns if column not in COST_FIELDS)

    def get_readonly_fields(self, request, obj=None):
        if self._can_see_cost(request):
            return LOCKED_FIELDS + COST_FIELDS
        return LOCKED_FIELDS

    def get_exclude(self, request, obj=None):
        if self._can_see_cost(request):
            return super().get_exclude(request, obj)
        return COST_FIELDS

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
