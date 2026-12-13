from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from core.admin_mixins import OwnRowsAdminMixin
from core.models import currency_choices, get_base_currency_code

from .models import LedgerEntry, Payment


@admin.register(LedgerEntry)
class LedgerEntryAdmin(OwnRowsAdminMixin, admin.ModelAdmin):
    own_rows_field = "party"
    view_all_permission = "ledger.view_all_ledger"
    list_display = ("date", "party", "kind", "amount", "currency", "base_amount")
    list_filter = ("kind", "currency")
    search_fields = ("party__name", "description")
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PaymentAdminForm(forms.ModelForm):
    currency = forms.ChoiceField(label="ارز", choices=())

    class Meta:
        model = Payment
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "currency" in self.fields:
            self.fields["currency"].choices = currency_choices()
            self.fields["currency"].initial = get_base_currency_code()


@admin.register(Payment)
class PaymentAdmin(OwnRowsAdminMixin, admin.ModelAdmin):
    own_rows_field = "party"
    view_all_permission = "ledger.view_all_ledger"
    form = PaymentAdminForm
    list_display = (
        "date",
        "party",
        "direction",
        "method",
        "amount",
        "currency",
        "status",
    )
    list_filter = ("direction", "method", "status", "currency")
    search_fields = ("party__name", "description")
    date_hierarchy = "date"
    readonly_fields = ("status", "entry", "created_by")
    actions = ("void_selected",)

    def save_model(self, request, obj, form, change):
        obj.created_by = request.user
        super().save_model(request, obj, form, change)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_void_permission(self, request):
        return request.user.has_perm("ledger.void_payment")

    @admin.action(description="ابطال پرداخت‌های انتخاب‌شده", permissions=["void"])
    def void_selected(self, request, queryset):
        done = 0
        for payment in queryset:
            try:
                payment.void(user=request.user)
            except ValidationError as error:
                reason = " ".join(error.messages)
                self.message_user(
                    request,
                    f"پرداخت {payment} ({payment.date}): {reason}",
                    messages.ERROR,
                )
            else:
                done += 1
        if done > 0:
            self.message_user(request, f"{done} پرداخت باطل شد.")
        else:
            self.message_user(request, "پرداختی باطل نشد", messages.ERROR)
