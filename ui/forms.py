from django import forms
from django.utils import timezone

from core.models import Party, currency_choices, get_base_currency_code
from ledger.models import Payment

from .fields import JalaliDateField


class PartyForm(forms.ModelForm):
    class Meta:
        model = Party
        fields = [
            "name",
            "phone",
            "note",
            "is_supplier",
            "is_customer",
            "is_partner",
            "is_seller",
            "is_owner",
            "user",
            "is_active",
        ]
        labels = {
            "name": "نام",
            "phone": "تلفن",
            "note": "یادداشت",
            "is_supplier": "تأمین‌کننده",
            "is_customer": "مشتری",
            "is_partner": "شریک",
            "is_seller": "فروشنده (پورسانت‌بگیر)",
            "is_owner": "صاحب فروشگاه",
            "user": "حساب کاربری",
            "is_active": "فعال",
        }
        help_texts = {
            "user": "برای ورود شریک یا فروشنده به سیستم، کاربرش را این‌جا انتخاب کنید.",
        }
        widgets = {"note": forms.Textarea(attrs={"rows": 3})}


class PaymentForm(forms.ModelForm):
    date = JalaliDateField(label="تاریخ", initial=timezone.localdate)
    currency = forms.ChoiceField(label="ارز", choices=())

    class Meta:
        model = Payment
        fields = [
            "party",
            "direction",
            "method",
            "date",
            "amount",
            "currency",
            "exchange_rate",
            "description",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"].choices = currency_choices()
        self.fields["currency"].initial = get_base_currency_code()
        self.fields["party"].queryset = Party.objects.filter(is_active=True)
