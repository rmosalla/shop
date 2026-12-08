from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from core.models import format_base

from .models import (
    CommissionEntry,
    CommissionRule,
    ProfitAllocation,
    Sale,
    SaleLine,
    SaleReturn,
)
from .services import cancel_sale, confirm_sale, return_sale_line


class SaleLineInline(admin.TabularInline):
    model = SaleLine
    extra = 1
    readonly_fields = ("net_price_display", "cost_base", "profit_base", "returned")

    @admin.display(description="برگشت‌خورده", boolean=True)
    def returned(self, obj):
        return obj.pk is not None and hasattr(obj, "sale_return")

    @admin.display(description="مبلغ خالص")
    def net_price_display(self, obj):
        if obj.pk is None:
            return "-"
        return format_base(obj.net_price)

    def has_add_permission(self, request, obj=None):
        if obj is not None and not obj.is_draft:
            return False
        return super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        if obj is not None and not obj.is_draft:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and not obj.is_draft:
            return False
        return super().has_delete_permission(request, obj)


@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    list_display = (
        "date",
        "customer",
        "seller",
        "invoice_no",
        "status",
        "subtotal_display",
    )
    list_filter = ("status",)
    search_fields = ("invoice_no", "customer__name", "seller__name")
    inlines = (SaleLineInline,)
    actions = ("confirm_selected", "cancel_selected")

    @admin.display(description="جمع")
    def subtotal_display(self, obj):
        return format_base(obj.subtotal)

    def get_readonly_fields(self, request, obj=None):
        fields = ["status"]
        if obj is not None and not obj.is_draft:
            fields += ["customer", "seller", "date"]
        return tuple(fields)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and not obj.is_draft:
            return False
        return super().has_delete_permission(request, obj)

    @admin.action(description="ثبت فاکتورهای فروش انتخاب‌شده")
    def confirm_selected(self, request, queryset):
        done = 0
        for sale in queryset:
            try:
                confirm_sale(sale, user=request.user)
            except ValidationError as error:
                reason = " ".join(error.messages)
                self.message_user(
                    request,
                    f"فاکتور {sale.customer.name} ({sale.date}): {reason}",
                    messages.ERROR,
                )
            else:
                done += 1
        if done > 0:
            self.message_user(request, f"{done} فاکتور فروش ثبت شد.")
        else:
            self.message_user(request, "فاکتوری ثبت نشد", messages.ERROR)

    @admin.action(description="ابطال فاکتورهای فروش انتخاب‌شده")
    def cancel_selected(self, request, queryset):
        done = 0
        for sale in queryset:
            try:
                cancel_sale(sale, user=request.user)
            except ValidationError as error:
                reason = " ".join(error.messages)
                self.message_user(
                    request,
                    f"فاکتور {sale.customer.name} ({sale.date}): {reason}",
                    messages.ERROR,
                )
            else:
                done += 1
        if done > 0:
            self.message_user(request, f"{done} فاکتور فروش باطل شد.")
        else:
            self.message_user(request, "فاکتوری باطل نشد", messages.ERROR)


@admin.register(ProfitAllocation)
class ProfitAllocationAdmin(admin.ModelAdmin):
    list_display = (
        "date",
        "party",
        "kind",
        "amount_base",
        "share_percent",
        "sale_line",
    )
    list_filter = ("kind",)
    search_fields = ("party__name", "sale_line__unit__uid")
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CommissionRule)
class CommissionRuleAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "basis",
        "value",
        "seller",
        "category",
        "product",
        "priority",
        "is_active",
    )
    list_filter = ("basis", "is_active")
    search_fields = ("name", "seller__name")


@admin.register(CommissionEntry)
class CommissionEntryAdmin(admin.ModelAdmin):
    list_display = ("date", "seller", "kind", "amount_base", "rule_name", "sale_line")
    list_filter = ("kind", "basis")
    search_fields = ("seller__name", "rule_name", "sale_line__unit__uid")
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SaleReturn)
class SaleReturnAdmin(admin.ModelAdmin):
    list_display = ("date", "sale_line", "amount_base", "reason", "created_by")
    search_fields = ("sale_line__unit__uid", "sale_line__sale__customer__name")
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SaleLine)
class SaleLineAdmin(admin.ModelAdmin):
    list_display = ("sale", "unit", "price", "discount", "profit_base", "returned")
    search_fields = ("unit__uid", "sale__customer__name")
    actions = ("return_today",)

    @admin.display(description="برگشت‌خورده", boolean=True)
    def returned(self, obj):
        return hasattr(obj, "sale_return")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="برگشت از فروش (با تاریخ امروز)")
    def return_today(self, request, queryset):
        from django.utils import timezone

        done = 0
        for line in queryset:
            try:
                return_sale_line(line, timezone.localdate(), user=request.user)
            except ValidationError as error:
                reason = " ".join(error.messages)
                self.message_user(request, f"{line.unit.uid}: {reason}", messages.ERROR)
            else:
                done += 1
        if done > 0:
            self.message_user(request, f"{done} دستگاه برگشت خورد.")
        else:
            self.message_user(request, "برگشتی ثبت نشد", messages.ERROR)
