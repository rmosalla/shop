from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Sum

from core.models import (
    Currency,
    Party,
    Period,
    TimeStamped,
    get_base_currency_code,
    round_to_base,
)


class LedgerEntry(TimeStamped):
    """یک ردیف دفتر کل. بعد از ثبت قابل ویرایش و حذف نیست."""

    class Kind(models.TextChoices):
        PURCHASE = "purchase", "خرید"
        SALE = "sale", "فروش"
        PAYMENT_OUT = "payment_out", "پرداخت وجه"
        PAYMENT_IN = "payment_in", "دریافت وجه"
        REVERSAL = "reversal", "ابطال"
        ADJUSTMENT = "adjustment", "اصلاحی"
        SETTLEMENT = "settlement", "تسویه دوره"
        RETURN = "return", "برگشت از فروش"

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
        permissions = (("view_all_ledger", "دیدن دفتر کل همه‌ی افراد"),)

    def __str__(self):
        return f"{self.party.name}: {self.amount} {self.currency}"

    def _check_integrity(self):
        if self.pk is None and self.date is not None:
            Period.assert_date_open(self.date)
        if self.amount is None or self.base_amount is None:
            return
        if self.amount == 0:
            raise ValidationError({"amount": "مبلغ نمی‌تواند صفر باشد."})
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


class Payment(TimeStamped):
    """پرداخت به شخص یا دریافت از شخص. هر پرداخت یک ردیف دفتر کل می‌سازد."""

    class Direction(models.TextChoices):
        OUT = "out", "پرداخت به شخص"
        IN = "in", "دریافت از شخص"

    class Method(models.TextChoices):
        CASH = "cash", "نقد"
        CARD = "card", "کارت‌خوان / کارت به کارت"
        TRANSFER = "transfer", "حواله / واریز بانکی"
        OTHER = "other", "سایر"

    class Status(models.TextChoices):
        POSTED = "posted", "ثبت‌شده"
        VOIDED = "voided", "باطل"

    party = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="payments",
        verbose_name="شخص",
    )
    direction = models.CharField(
        max_length=3, choices=Direction.choices, verbose_name="نوع"
    )
    method = models.CharField(
        max_length=10,
        choices=Method.choices,
        default=Method.CASH,
        verbose_name="روش",
    )
    date = models.DateField(verbose_name="تاریخ")
    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        verbose_name="مبلغ",
        help_text="به ارزِ بدهی/طلب، همیشه مثبت.",
    )
    currency = models.CharField(max_length=5, verbose_name="ارز")
    exchange_rate = models.DecimalField(
        max_digits=18,
        decimal_places=4,
        default=1,
        validators=[MinValueValidator(Decimal("0.0001"))],
        verbose_name="نرخ ارز",
        help_text="نرخ روزِ پرداخت: هر یک واحد ارز چند واحد ارز پایه است؟",
    )
    description = models.CharField(max_length=300, blank=True, verbose_name="شرح")
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.POSTED,
        editable=False,
        verbose_name="وضعیت",
    )
    entry = models.OneToOneField(
        LedgerEntry,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="payment",
        verbose_name="ردیف دفتر کل",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="ثبت‌کننده",
    )

    _allow_update = False

    class Meta:
        ordering = ("-date", "-id")
        verbose_name = "پرداخت"
        verbose_name_plural = "پرداخت‌ها"
        permissions = (("void_payment", "ابطال پرداخت"),)

    def __str__(self):
        return f"{self.party.name}: {self.amount} {self.currency}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            if not self._allow_update:
                raise ValidationError("پرداخت قابل ویرایش نیست؛ آن را باطل کنید.")
            super().save(*args, **kwargs)
            return
        self._normalize_currency()
        self._check_payment()
        with transaction.atomic():
            super().save(*args, **kwargs)
            entry = self._build_entry()
            entry.full_clean()
            entry.save()
            self.entry = entry
            self._allow_update = True
            try:
                super().save(update_fields=["entry"])
            finally:
                self._allow_update = False

    def clean(self):
        if self.pk is None:
            self._normalize_currency()
            self._ensure_currency_is_available()
            self._check_payment()
        super().clean()

    def delete(self, *args, **kwargs):
        raise ValidationError("پرداخت قابل حذف نیست؛ آن را باطل کنید.")

    def void(self, user=None):
        """پرداخت را باطل می‌کند: یک ردیف معکوس در دفتر کل می‌سازد."""
        with transaction.atomic():
            is_posted = Payment.objects.filter(
                pk=self.pk, status=self.Status.POSTED
            ).exists()
            if not is_posted:
                raise ValidationError("فقط پرداخت ثبت‌شده قابل ابطال است.")
            original = self.entry
            if original is None:
                raise ValidationError("ردیف دفتر کل این پرداخت پیدا نشد.")
            reversal = LedgerEntry(
                party=original.party,
                date=original.date,
                kind=LedgerEntry.Kind.REVERSAL,
                description=f"ابطال پرداخت #{self.pk}",
                amount=-original.amount,
                currency=original.currency,
                exchange_rate=original.exchange_rate,
                base_amount=-original.base_amount,
                ref_model=Payment._meta.label,
                ref_id=self.pk,
                reverses=original,
                created_by=user,
            )
            reversal.save()
            self.status = self.Status.VOIDED
            self._allow_update = True
            try:
                self.save(update_fields=["status", "updated_at"])
            finally:
                self._allow_update = False

    def _normalize_currency(self):
        self.currency = (self.currency or "").strip().upper()

    def _ensure_currency_is_available(self):
        if not Currency.objects.filter(code=self.currency, is_active=True).exists():
            raise ValidationError({"currency": "این ارز تعریف نشده یا غیرفعال است."})

    def _check_payment(self):
        if self.direction not in self.Direction.values:
            raise ValidationError({"direction": "نوع پرداخت معتبر نیست."})
        if self.pk is None and self.date is not None:
            Period.assert_date_open(self.date)
        if self.amount is None:
            return
        if self.amount <= 0:
            raise ValidationError({"amount": "مبلغ باید بیشتر از صفر باشد."})
        currency = Currency.objects.filter(code=self.currency).first()
        if currency is not None and currency.round(self.amount) != self.amount:
            raise ValidationError(
                {
                    "amount": f"ارز {currency.code} حداکثر "
                    f"{currency.decimal_places} رقم اعشار دارد."
                }
            )
        if self.exchange_rate is None:
            return
        if self.currency == get_base_currency_code() and self.exchange_rate != 1:
            raise ValidationError(
                {"exchange_rate": "برای ارز پایه‌ی فروشگاه، نرخ ارز باید ۱ باشد."}
            )
        if round_to_base(self.amount * self.exchange_rate) == 0:
            raise ValidationError(
                {"amount": "مبلغ آن‌قدر کوچک است که معادل پایه‌اش صفر می‌شود."}
            )

    def _build_entry(self):
        is_out = self.direction == self.Direction.OUT
        sign = 1 if is_out else -1
        kind = LedgerEntry.Kind.PAYMENT_OUT if is_out else LedgerEntry.Kind.PAYMENT_IN
        label = "پرداخت به" if is_out else "دریافت از"
        return LedgerEntry(
            party=self.party,
            date=self.date,
            kind=kind,
            description=self.description or f"{label} {self.party.name}",
            amount=sign * self.amount,
            currency=self.currency,
            exchange_rate=self.exchange_rate,
            base_amount=sign * round_to_base(self.amount * self.exchange_rate),
            ref_model=Payment._meta.label,
            ref_id=self.pk,
            created_by=self.created_by,
        )
