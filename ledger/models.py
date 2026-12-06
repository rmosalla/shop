from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Sum

from core.models import Currency, Party, Period, TimeStamped, get_base_currency_code


class LedgerEntry(TimeStamped):
    """یک ردیف دفتر کل. بعد از ثبت قابل ویرایش و حذف نیست."""

    class Kind(models.TextChoices):
        PURCHASE = "purchase", "خرید"
        SALE = "sale", "فروش"
        PAYMENT_OUT = "payment_out", "پرداخت وجه"
        PAYMENT_IN = "payment_in", "دریافت وجه"
        REVERSAL = "reversal", "ابطال"
        ADJUSTMENT = "adjustment", "اصلاحی"

    party = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="ledger_entries",
        verbose_name="شخص",
    )
    date = models.DateField(verbose_name="تاریخ")
    kind = models.CharField(
        max_length=20,
        choices=Kind.choices,
        verbose_name="نوع",
    )
    description = models.CharField(max_length=300, blank=True, verbose_name="شرح")
    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        verbose_name="مبلغ",
    )
    currency = models.CharField(max_length=5, verbose_name="ارز")
    exchange_rate = models.DecimalField(
        max_digits=18,
        decimal_places=4,
        default=1,
        validators=[MinValueValidator(Decimal("0.0001"))],
        verbose_name="نرخ ارز",
    )
    base_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        verbose_name="مبلغ به ارز پایه",
    )
    ref_model = models.CharField(max_length=50, blank=True, verbose_name="نوع سند مرجع")
    ref_id = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="شناسه‌ی سند مرجع"
    )
    reverses = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversed_by",
        verbose_name="ابطال‌کننده‌ی",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="ثبت‌کننده",
    )

    class Meta:
        ordering = ("date", "id")
        verbose_name = "ردیف دفتر کل"
        verbose_name_plural = "ردیف‌های دفتر کل"

    def __str__(self):
        return f"{self.party.name}: {self.amount} {self.currency}"

    def _check_integrity(self):
        if self.pk is None and self.date is not None:
            Period.assert_date_open(self.date)
        if self.amount is None or self.base_amount is None:
            return
        if self.amount == 0:
            raise ValidationError({"amount": "مبلغ نمی تواند ۰ باشد"})
        if (self.amount > 0) != (self.base_amount > 0):
            raise ValidationError(
                {"base_amount": "مبلغ پایه باید هم‌علامت با مبلغ اصلی باشد."}
            )
        if self.currency == get_base_currency_code():
            if self.exchange_rate != 1:
                raise ValidationError(
                    {"exchange_rate": "برای ارز پایه‌ی فروشگاه، نرخ ارز باید ۱ باشد."}
                )
            if self.base_amount != self.amount:
                raise ValidationError(
                    {
                        "base_amount": "برای ارز پایه، "
                        "مبلغ پایه باید با مبلغ اصلی برابر باشد."
                    }
                )

    def _normalize_currency(self):
        self.currency = (self.currency or "").strip().upper()

    def _ensure_currency_is_available(self):
        if not Currency.objects.filter(code=self.currency, is_active=True).exists():
            raise ValidationError({"currency": "این ارز تعریف نشده یا غیرفعال است."})

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("ردیف دفتر کل قابل ویرایش نیست")
        self._normalize_currency()
        self._check_integrity()
        super().save(*args, **kwargs)

    def clean(self):
        self._normalize_currency()
        self._ensure_currency_is_available()
        self._check_integrity()
        super().clean()

    def delete(self, *args, **kwargs):
        raise ValidationError("ردیف دفتر کل قابل حذف نیست")


def party_balance(party, until=None):
    """مانده‌ی شخص. منفی: ما بدهکاریم. مثبت: شخص به ما بدهکار است."""
    qs = LedgerEntry.objects.filter(party=party)
    if until is not None:
        qs = qs.filter(date__lte=until)
    rows = qs.order_by().values("currency").annotate(total=Sum("amount"))
    by_currency = {row["currency"]: row["total"] for row in rows}
    base = qs.aggregate(total=Sum("base_amount"))["total"] or Decimal("0")
    return {"by_currency": by_currency, "base": base}
