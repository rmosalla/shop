from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from core.models import Party, Period, TimeStamped
from ledger.models import LedgerEntry
from sales.models import CommissionEntry, ProfitAllocation


class ImmutableRecord(TimeStamped):
    """رکوردی که بعد از ثبت قابل ویرایش و حذف نیست."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("این رکورد قابل ویرایش نیست.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("این رکورد قابل حذف نیست.")


class Settlement(ImmutableRecord):
    """تسویه‌ی نهایی یک دوره."""

    period = models.OneToOneField(
        Period,
        on_delete=models.PROTECT,
        related_name="settlement",
        verbose_name="دوره",
    )
    finalized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="ثبت‌کننده",
    )
    total_profit_base = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, verbose_name="جمع سود"
    )
    total_commission_base = models.DecimalField(
        max_digits=18, decimal_places=2, default=0, verbose_name="جمع پورسانت"
    )
    note = models.TextField(blank=True, verbose_name="یادداشت")

    class Meta:
        ordering = ("-id",)
        verbose_name = "تسویه"
        verbose_name_plural = "تسویه‌ها"

    def __str__(self):
        return f"تسویه {self.period.name}"


class SettlementLine(ImmutableRecord):
    """نتیجه‌ی تسویه برای یک نفر."""

    settlement = models.ForeignKey(
        Settlement,
        on_delete=models.PROTECT,
        related_name="lines",
        verbose_name="تسویه",
    )
    party = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="settlement_lines",
        verbose_name="شخص",
    )
    profit_base = models.DecimalField(
        max_digits=18, decimal_places=2, verbose_name="سهم سود"
    )
    commission_base = models.DecimalField(
        max_digits=18, decimal_places=2, verbose_name="پورسانت"
    )
    net_base = models.DecimalField(max_digits=18, decimal_places=2, verbose_name="جمع")
    entry = models.OneToOneField(
        LedgerEntry,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="settlement_line",
        verbose_name="ردیف دفتر کل",
    )

    class Meta:
        ordering = ("id",)
        verbose_name = "سطر تسویه"
        verbose_name_plural = "سطرهای تسویه"

    def __str__(self):
        return f"{self.party.name}: {self.net_base}"


class SettledAllocation(ImmutableRecord):
    """علامت «تسویه‌شده» برای یک سهم سود."""

    settlement = models.ForeignKey(
        Settlement,
        on_delete=models.PROTECT,
        related_name="settled_allocations",
        verbose_name="تسویه",
    )
    allocation = models.OneToOneField(
        ProfitAllocation,
        on_delete=models.PROTECT,
        related_name="settlement_item",
        verbose_name="سهم سود",
    )

    class Meta:
        verbose_name = "سهم سود تسویه‌شده"
        verbose_name_plural = "سهم‌های سود تسویه‌شده"


class SettledCommission(ImmutableRecord):
    """علامت «تسویه‌شده» برای یک پورسانت."""

    settlement = models.ForeignKey(
        Settlement,
        on_delete=models.PROTECT,
        related_name="settled_commissions",
        verbose_name="تسویه",
    )
    entry = models.OneToOneField(
        CommissionEntry,
        on_delete=models.PROTECT,
        related_name="settlement_item",
        verbose_name="پورسانت",
    )

    class Meta:
        verbose_name = "پورسانت تسویه‌شده"
        verbose_name_plural = "پورسانت‌های تسویه‌شده"
