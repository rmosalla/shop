from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from catalog.models import Category, Product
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
        permissions = (
            ("confirm_sale", "ثبت فاکتور فروش"),
            ("cancel_sale", "ابطال فاکتور فروش"),
            ("view_all_sales", "دیدن همه‌ی فروش‌ها"),
        )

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
    profit_base = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
        editable=False,
        verbose_name="سود ردیف",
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
        permissions = (("return_saleline", "برگشت از فروش"),)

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


class ProfitAllocation(TimeStamped):
    """سهم یک مالک از سود (یا زیان) یک ردیف فروش. ویرایش و حذف ندارد."""

    class Kind(models.TextChoices):
        SALE = "sale", "فروش"
        REVERSAL = "reversal", "ابطال"

    sale_line = models.ForeignKey(
        SaleLine,
        on_delete=models.PROTECT,
        related_name="allocations",
        verbose_name="ردیف فروش",
    )
    party = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="profit_allocations",
        verbose_name="شخص",
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, verbose_name="نوع")
    date = models.DateField(verbose_name="تاریخ")
    share_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(100)],
        verbose_name="سهم (٪)",
    )
    amount_base = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        verbose_name="مبلغ سهم",
        help_text="برای زیان منفی است.",
    )
    reverses = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversed_by",
        verbose_name="ابطال‌کننده‌ی",
    )

    class Meta:
        ordering = ("date", "id")
        verbose_name = "سهم سود"
        verbose_name_plural = "سهم‌های سود"
        permissions = (("view_all_profit", "دیدن سود همه‌ی افراد"),)

    def __str__(self):
        return f"{self.party.name}: {self.amount_base}"

    def _check(self):
        if self.amount_base is not None and self.amount_base == 0:
            raise ValidationError({"amount_base": "مبلغ سهم نمی‌تواند صفر باشد."})

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("سهم سود قابل ویرایش نیست.")
        self._check()
        super().save(*args, **kwargs)

    def clean(self):
        self._check()
        super().clean()

    def delete(self, *args, **kwargs):
        raise ValidationError("سهم سود قابل حذف نیست.")


class CommissionRule(TimeStamped):
    """قانون پورسانت فروشنده. برای هر ردیف فروش اولین قانون منطبق اعمال می‌شود."""

    class Basis(models.TextChoices):
        PERCENT_OF_SALE = "pct_sale", "درصد از فروش"
        PERCENT_OF_PROFIT = "pct_profit", "درصد از سود"
        FIXED_PER_ITEM = "fixed", "مبلغ ثابت برای هر دستگاه"

    name = models.CharField(max_length=100, verbose_name="نام قانون")
    seller = models.ForeignKey(
        Party,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        limit_choices_to={"is_seller": True},
        related_name="commission_rules",
        verbose_name="فروشنده",
        help_text="خالی یعنی همه‌ی فروشنده‌ها.",
    )
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="commission_rules",
        verbose_name="دسته‌بندی",
        help_text="خالی یعنی همه‌ی دسته‌ها؛ زیردسته‌ها هم شامل می‌شوند.",
    )
    product = models.ForeignKey(
        Product,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="commission_rules",
        verbose_name="کالا",
        help_text="خالی یعنی همه‌ی کالاها.",
    )
    basis = models.CharField(
        max_length=12, choices=Basis.choices, verbose_name="مبنای محاسبه"
    )
    value = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        verbose_name="مقدار",
        help_text="درصد، یا مبلغ ثابت به ارز پایه.",
    )
    priority = models.PositiveSmallIntegerField(
        default=100,
        verbose_name="اولویت",
        help_text="عدد کوچک‌تر یعنی مهم‌تر.",
    )
    valid_from = models.DateField(null=True, blank=True, verbose_name="از تاریخ")
    valid_to = models.DateField(null=True, blank=True, verbose_name="تا تاریخ")
    is_active = models.BooleanField(default=True, verbose_name="فعال")

    class Meta:
        ordering = ("priority", "id")
        verbose_name = "قانون پورسانت"
        verbose_name_plural = "قوانین پورسانت"

    def __str__(self):
        return self.name

    def clean(self):
        percent_bases = (self.Basis.PERCENT_OF_SALE, self.Basis.PERCENT_OF_PROFIT)
        if self.value is not None:
            if self.basis in percent_bases and self.value > 100:
                raise ValidationError({"value": "درصد نمی‌تواند بیشتر از ۱۰۰ باشد."})
            if (
                self.basis == self.Basis.FIXED_PER_ITEM
                and round_to_base(self.value) != self.value
            ):
                raise ValidationError(
                    {"value": "مبلغ بیش از اعشار مجاز ارز پایه دارد."}
                )
        if self.valid_from and self.valid_to and self.valid_from > self.valid_to:
            raise ValidationError(
                {"valid_to": "تاریخ پایان نمی‌تواند قبل از تاریخ شروع باشد."}
            )
        super().clean()


class CommissionEntry(TimeStamped):
    """پورسانت یک ردیف فروش. ویرایش و حذف ندارد."""

    class Kind(models.TextChoices):
        SALE = "sale", "فروش"
        REVERSAL = "reversal", "ابطال"

    sale_line = models.ForeignKey(
        SaleLine,
        on_delete=models.PROTECT,
        related_name="commissions",
        verbose_name="ردیف فروش",
    )
    seller = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="commissions",
        verbose_name="فروشنده",
    )
    rule = models.ForeignKey(
        CommissionRule,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="entries",
        verbose_name="قانون",
    )
    rule_name = models.CharField(max_length=100, verbose_name="نام قانون")
    basis = models.CharField(
        max_length=12, choices=CommissionRule.Basis.choices, verbose_name="مبنا"
    )
    rule_value = models.DecimalField(
        max_digits=18, decimal_places=2, verbose_name="مقدار قانون"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, verbose_name="نوع")
    date = models.DateField(verbose_name="تاریخ")
    amount_base = models.DecimalField(
        max_digits=18, decimal_places=2, verbose_name="مبلغ پورسانت"
    )
    reverses = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversed_by",
        verbose_name="ابطال‌کننده‌ی",
    )

    class Meta:
        ordering = ("date", "id")
        verbose_name = "پورسانت"
        verbose_name_plural = "پورسانت‌ها"
        permissions = (("view_all_commissions", "دیدن پورسانت همه‌ی افراد"),)

    def __str__(self):
        return f"{self.seller.name}: {self.amount_base}"

    def _check(self):
        if self.amount_base is not None and self.amount_base == 0:
            raise ValidationError({"amount_base": "مبلغ پورسانت نمی‌تواند صفر باشد."})

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("پورسانت قابل ویرایش نیست.")
        self._check()
        super().save(*args, **kwargs)

    def clean(self):
        self._check()
        super().clean()

    def delete(self, *args, **kwargs):
        raise ValidationError("پورسانت قابل حذف نیست.")


class SaleReturn(TimeStamped):
    """برگشت یک دستگاه از فاکتور فروش ثبت‌شده. ویرایش و حذف ندارد."""

    sale_line = models.OneToOneField(
        SaleLine,
        on_delete=models.PROTECT,
        related_name="sale_return",
        verbose_name="ردیف فروش",
    )
    date = models.DateField(verbose_name="تاریخ برگشت")
    amount_base = models.DecimalField(
        max_digits=18, decimal_places=2, verbose_name="مبلغ برگشت"
    )
    reason = models.CharField(max_length=300, blank=True, verbose_name="دلیل")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="ثبت‌کننده",
    )

    class Meta:
        ordering = ("-date", "-id")
        verbose_name = "برگشت از فروش"
        verbose_name_plural = "برگشت‌های فروش"

    def __str__(self):
        return f"برگشت {self.sale_line.unit.uid}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("برگشت از فروش قابل ویرایش نیست.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("برگشت از فروش قابل حذف نیست.")
