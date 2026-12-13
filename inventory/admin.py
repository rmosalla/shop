from django.contrib import admin

from core.models import format_base

from .models import StockMovement, Unit, UnitOwnership, VariantDefaultOwnership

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


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    list_display = (
        "date",
        "variant",
        "kind",
        "qty",
        "total_cost_base",
        "unit_cost_display",
    )
    list_filter = ("kind",)
    search_fields = ("variant__sku", "variant__product__model_name")
    date_hierarchy = "date"

    @admin.display(description="بهای هر واحد")
    def unit_cost_display(self, obj):
        cost = obj.unit_cost
        return "-" if cost is None else format_base(cost)

    def _can_see_cost(self, request):
        return request.user.has_perm(COST_PERMISSION)

    def get_list_display(self, request):
        columns = super().get_list_display(request)
        if self._can_see_cost(request):
            return columns
        return tuple(
            c for c in columns if c not in ("total_cost_base", "unit_cost_display")
        )

    def get_exclude(self, request, obj=None):
        if self._can_see_cost(request):
            return super().get_exclude(request, obj)
        return ("total_cost_base",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(VariantDefaultOwnership)
class VariantDefaultOwnershipAdmin(admin.ModelAdmin):
    list_display = ("variant", "party", "share_percent")
    search_fields = ("variant__sku", "party__name")
