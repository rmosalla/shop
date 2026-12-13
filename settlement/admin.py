from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from core.admin import PeriodAdmin
from core.models import Period, format_base

from .models import Settlement, SettlementLine
from .services import compute_settlement, finalize_settlement


class SettlementLineInline(admin.TabularInline):
    model = SettlementLine
    extra = 0
    fields = ("party", "profit_base", "commission_base", "net_base")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Settlement)
class SettlementAdmin(admin.ModelAdmin):
    list_display = (
        "period",
        "finalized_by",
        "total_profit_base",
        "total_commission_base",
        "created_at",
    )
    inlines = (SettlementLineInline,)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.unregister(Period)


@admin.register(Period)
class PeriodSettlementAdmin(PeriodAdmin):
    actions = ("preview_selected", "settle_selected")

    @admin.action(description="پیش‌نمایش تسویه‌ی دوره‌های انتخاب‌شده", permissions=["view"])
    def preview_selected(self, request, queryset):
        for period in queryset:
            if period.status != Period.Status.OPEN:
                self.message_user(
                    request,
                    f"دوره «{period.name}» قبلاً بسته شده است.",
                    messages.WARNING,
                )
                continue
            rows = compute_settlement(period)
            if not rows:
                self.message_user(
                    request, f"دوره «{period.name}»: موردی برای تسویه نیست."
                )
            for row in rows:
                self.message_user(
                    request,
                    f"{period.name} - {row.party.name}: "
                    f"سود {format_base(row.profit_base)}، "
                    f"پورسانت {format_base(row.commission_base)}، "
                    f"جمع {format_base(row.net_base)}",
                )

    @admin.action(description="تسویه و بستن دوره‌های انتخاب‌شده", permissions=["settle"])
    def settle_selected(self, request, queryset):
        done = 0
        for period in queryset:
            try:
                finalize_settlement(period, user=request.user)
            except ValidationError as error:
                reason = " ".join(error.messages)
                self.message_user(
                    request, f"دوره «{period.name}»: {reason}", messages.ERROR
                )
            else:
                done += 1
        if done > 0:
            self.message_user(request, f"{done} دوره تسویه و بسته شد.")
        else:
            self.message_user(request, "دوره‌ای تسویه نشد", messages.ERROR)

    def has_settle_permission(self, request):
        return request.user.has_perm("core.settle_period")
