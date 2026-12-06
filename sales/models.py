from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from core.models import Party, Period, TimeStamped, round_to_base
from inventory.models import Unit

ALLOWED_TRANSITIONS = {
    "draft": ("confirmed",),
    "confirmed": ("cancelled",),
    "cancelled": (),
}


class Sale(TimeStamped):
    class Status(models.TextChoices):
        DRAFT = "draft", "پیش‌نویس"
        CONFIRMED = "confirmed", "ثبت‌شده"
        CANCELLED = "cancelled", "باطل"

    customer = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        limit_choices_to={"is_customer": True},
        related_name="sales_as_customer",
        verbose_name="مشتری",
    )
    seller = models.ForeignKey(
        Party,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        limit_choices_to={"is_seller": True},
        related_name="sales_as_seller",
        verbose_name="فروشنده",
    )
    date = models.DateField(verbose_name="تاریخ فروش")
    invoice_no = models.CharField(
        max_length=50, blank=True, verbose_name="شماره فاکتور"
    )
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.DRAFT,
        verbose_name="وضعیت",
    )
    note = models.TextField(blank=True, verbose_name="یادداشت")

    class Meta:
        ordering = ("-date", "-id")
        verbose_name = "فاکتور فروش"
        verbose_name_plural = "فاکتورهای فروش"

    def __str__(self):
        return f"{self.customer.name} - {self.date}"

    def save(self, *args, **kwargs):
        self._ensure_valid_transition()
        self._ensure_fields_unlocked()
        super().save(*args, **kwargs)

    def clean(self):
        self._ensure_valid_transition()
        self._ensure_fields_unlocked()
        if self.date is not None and self.is_draft:
            Period.assert_date_open(self.date)
        super().clean()

    def delete(self, *args, **kwargs):
        if not self.is_draft:
            raise ValidationError("فاکتور ثبت‌شده یا باطل قابل حذف نیست.")
        return super().delete(*args, **kwargs)

    def _stored_status(self):
        if self.pk is None:
            return None
        return Sale.objects.filter(pk=self.pk).values_list("status", flat=True).first()

    @property
    def is_draft(self):
        return self._stored_status() in (None, self.Status.DRAFT)

    def _ensure_valid_transition(self):
        stored = self._stored_status()
        if stored not in (None, self.status):
            if self.status not in ALLOWED_TRANSITIONS[stored]:
                raise ValidationError(
                    {
                        "status": f"تغییر وضعیت از «{self.Status(stored).label}» "
                        f"به «{self.Status(self.status).label}» مجاز نیست."
                    }
                )

    def _ensure_fields_unlocked(self):
        status = self._stored_status()
        if status in (None, self.Status.DRAFT):
            return
        names = ("customer_id", "seller_id", "date")
        stored_values = Sale.objects.filter(pk=self.pk).values(*names).first()
        errors = {}
        for name in names:
            if stored_values[name] != getattr(self, name):
                errors[name.removesuffix("_id")] = (
                    "این فیلد بعد از ثبت فاکتور قابل تغییر نیست."
                )
        if errors:
            raise ValidationError(errors)

    @property
    def subtotal(self):
        """جمع مبلغ ردیف‌ها بعد از تخفیف هر ردیف."""
        return sum((line.net_price for line in self.lines.all()), Decimal("0"))


class SaleLine(TimeStamped):
    sale = models.ForeignKey(
        Sale,
        on_delete=models.CASCADE,
        related_name="lines",
        verbose_name="فاکتور",
    )
    unit = models.ForeignKey(
        Unit,
        on_delete=models.PROTECT,
        related_name="sale_lines",
        verbose_name="دستگاه",
    )
    price = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="قیمت فروش",
    )
    discount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="تخفیف",
    )
    cost_base = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
        editable=False,
        verbose_name="بهای تمام‌شده‌ی دستگاه",
    )

    class Meta:
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(
                fields=("sale", "unit"), name="uniq_sale_line_unit"
            ),
        )
        verbose_name = "ردیف فاکتور فروش"
        verbose_name_plural = "ردیف‌های فاکتور فروش"

    def __str__(self):
        return f"{self.unit.uid}: {self.net_price}"

    def save(self, *args, **kwargs):
        self._ensure_sale_is_draft()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        self._ensure_sale_is_draft()
        return super().delete(*args, **kwargs)

    def clean(self):
        self._ensure_sale_is_draft()
        self._check_amounts()
        self._check_unit()
        super().clean()

    @property
    def net_price(self):
        """قیمت بعد از تخفیف، گردشده بر اساس اعشار ارز پایه."""
        return round_to_base(self.price - self.discount)

    def _stored_sale_id(self):
        if self.pk is None:
            return None
        return (
            SaleLine.objects.filter(pk=self.pk)
            .values_list("sale_id", flat=True)
            .first()
        )

    def _ensure_sale_is_draft(self):
        sale_ids = {self.sale_id, self._stored_sale_id()} - {None}
        for sale_id in sale_ids:
            status = (
                Sale.objects.filter(pk=sale_id).values_list("status", flat=True).first()
            )
            if status != Sale.Status.DRAFT:
                raise ValidationError(
                    {
                        "sale": "فقط ردیف‌های فاکتور پیش‌نویس "
                        "قابل افزودن، ویرایش یا حذف هستند."
                    }
                )

    def _check_amounts(self):
        if self.price is None or self.discount is None:
            return
        if self.discount > self.price:
            raise ValidationError({"discount": "تخفیف نمی‌تواند از قیمت بیشتر باشد."})
        if round_to_base(self.price) != self.price:
            raise ValidationError({"price": "قیمت بیش از اعشار مجاز ارز پایه دارد."})
        if round_to_base(self.discount) != self.discount:
            raise ValidationError(
                {"discount": "تخفیف بیش از اعشار مجاز ارز پایه دارد."}
            )

    def _check_unit(self):
        if self.unit_id is None:
            return
        stored_status = (
            Unit.objects.filter(pk=self.unit_id)
            .values_list("status", flat=True)
            .first()
        )
        if stored_status != Unit.Status.IN_STOCK:
            if self._stored_sale_id() is None:
                raise ValidationError({"unit": "این دستگاه در انبار موجود نیست."})
        in_other_draft = (
            SaleLine.objects.filter(
                unit_id=self.unit_id, sale__status=Sale.Status.DRAFT
            )
            .exclude(pk=self.pk)
            .exclude(sale_id=self.sale_id)
            .exists()
        )
        if in_other_draft:
            raise ValidationError(
                {"unit": "این دستگاه در فاکتور فروش پیش‌نویس دیگری است."}
            )
