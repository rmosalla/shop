from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Sum

from catalog.models import Product, Variant
from core.models import Party, Period, TimeStamped, round_to_base
from purchasing.models import PurchaseLine


class Unit(TimeStamped):
    """یک دستگاه فیزیکی (فقط برای کالای سریال‌دار)."""

    class Condition(models.TextChoices):
        NEW = "new", "نو"
        OPEN_BOX = "open_box", "آکبند/اوپن‌باکس"
        USED = "used", "استوک"

    class Grade(models.TextChoices):
        A = "A", "A"
        B = "B", "B"
        C = "C", "C"

    class Status(models.TextChoices):
        IN_STOCK = "in_stock", "موجود"
        RESERVED = "reserved", "رزرو"
        SOLD = "sold", "فروخته‌شده"
        WRITTEN_OFF = "written_off", "خارج‌شده"

    uid = models.CharField(
        max_length=20,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        verbose_name="کد دستگاه",
    )
    variant = models.ForeignKey(
        Variant,
        on_delete=models.PROTECT,
        related_name="units",
        verbose_name="کانفیگ",
    )
    purchase_line = models.ForeignKey(
        PurchaseLine,
        on_delete=models.PROTECT,
        related_name="units",
        verbose_name="ردیف فاکتور خرید",
    )
    serial_number = models.CharField(
        max_length=100,
        blank=True,
        db_index=True,
        verbose_name="سریال",
    )
    condition = models.CharField(
        max_length=10,
        choices=Condition.choices,
        default=Condition.NEW,
        verbose_name="وضعیت ظاهری",
    )
    grade = models.CharField(
        max_length=1,
        choices=Grade.choices,
        blank=True,
        verbose_name="گرید",
    )
    battery_health = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(100)],
        verbose_name="سلامت باتری (٪)",
    )
    note = models.TextField(blank=True, verbose_name="یادداشت")
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.IN_STOCK,
        db_index=True,
        verbose_name="وضعیت",
    )
    cost_amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="بهای خرید (ارز فاکتور)",
    )
    cost_currency = models.CharField(max_length=5, verbose_name="ارز بهای خرید")
    cost_rate = models.DecimalField(
        max_digits=18,
        decimal_places=4,
        default=1,
        validators=[MinValueValidator(Decimal("0.0001"))],
        verbose_name="نرخ ارز هنگام خرید",
    )
    cost_base = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="بهای خرید (ارز پایه)",
    )
    asking_price_base = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="قیمت فروش اختصاصی",
        help_text="اگر خالی باشد، قیمت فروش کانفیگ استفاده می‌شود.",
    )
    in_stock_since = models.DateField(verbose_name="تاریخ ورود به انبار")

    class Meta:
        ordering = ("-in_stock_since", "-id")
        verbose_name = "دستگاه"
        verbose_name_plural = "دستگاه‌ها"
        permissions = (("view_unit_cost", "دیدن بهای خرید دستگاه"),)

    def __str__(self):
        return self.uid or "دستگاه جدید"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            self.uid = (
                Unit.objects.filter(pk=self.pk).values_list("uid", flat=True).first()
            )
            super().save(*args, **kwargs)
            return
        with transaction.atomic():
            super().save(*args, **kwargs)
            self.uid = f"U{self.pk:06d}"
            Unit.objects.filter(pk=self.pk).update(uid=self.uid)

    def clean(self):
        if self.variant_id is not None:
            tracking = self.variant.product.tracking_type
            if tracking != Product.Tracking.SERIALIZED:
                raise ValidationError(
                    {"variant": "فقط کالای سریال‌دار دستگاه جداگانه می‌گیرد."}
                )
            if (
                self.purchase_line_id is not None
                and self.variant_id != self.purchase_line.variant_id
            ):
                raise ValidationError(
                    {"variant": "کانفیگ دستگاه با ردیف فاکتور خرید هم‌خوان نیست."}
                )
        super().clean()

    @property
    def effective_price_base(self):
        """قیمت فروش جاری: اختصاصی اگر بود، وگرنه قیمت کانفیگ."""
        if self.asking_price_base is not None:
            return self.asking_price_base
        return self.variant.default_price_base

    @property
    def ownership_total(self):
        """مجموع سهم‌های ثبت‌شده برای این دستگاه (باید ۱۰۰ باشد)."""
        return sum((row.share_percent for row in self.ownerships.all()), Decimal("0"))


class UnitOwnership(TimeStamped):
    """سهم یک شخص از یک دستگاه مشخص."""

    unit = models.ForeignKey(
        Unit,
        on_delete=models.CASCADE,
        related_name="ownerships",
        verbose_name="دستگاه",
    )
    party = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="unit_ownerships",
        verbose_name="شخص",
    )
    share_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(100)],
        verbose_name="سهم (٪)",
    )

    class Meta:
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(
                fields=("unit", "party"), name="uniq_unit_ownership_party"
            ),
        )
        verbose_name = "سهم دستگاه"
        verbose_name_plural = "سهم‌های دستگاه"

    def __str__(self):
        return f"{self.party.name}: {self.share_percent}%"

    def clean(self):
        if self.party_id is not None and not self.party.can_own:
            raise ValidationError(
                {"party": "فقط صاحب فروشگاه یا شریک می‌تواند سهم داشته باشد."}
            )
        super().clean()


class StockMovement(TimeStamped):
    """دفتر حرکت موجودی کالای تعدادی. بعد از ثبت قابل ویرایش و حذف نیست."""

    class Kind(models.TextChoices):
        PURCHASE = "purchase", "خرید"
        PURCHASE_CANCEL = "purchase_cancel", "ابطال خرید"
        SALE = "sale", "فروش"
        SALE_RETURN = "sale_return", "برگشت از فروش"
        ADJUSTMENT = "adjustment", "اصلاح موجودی"

    IN_KINDS = (Kind.PURCHASE, Kind.SALE_RETURN)
    OUT_KINDS = (Kind.PURCHASE_CANCEL, Kind.SALE)

    variant = models.ForeignKey(
        Variant,
        on_delete=models.PROTECT,
        related_name="movements",
        verbose_name="کانفیگ",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices, verbose_name="نوع")
    date = models.DateField(verbose_name="تاریخ")
    qty = models.IntegerField(verbose_name="تعداد", help_text="ورود مثبت و خروج منفی.")
    total_cost_base = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        verbose_name="بهای کل (ارز پایه)",
        help_text="هم‌علامت با تعداد.",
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
    note = models.CharField(max_length=300, blank=True, verbose_name="یادداشت")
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
        verbose_name = "حرکت موجودی"
        verbose_name_plural = "حرکت‌های موجودی"

    def __str__(self):
        return f"{self.variant.sku}: {self.qty:+d}"

    @property
    def unit_cost(self):
        if not self.qty:
            return None
        return round_to_base(abs(self.total_cost_base) / abs(self.qty))

    def _check(self):
        if self.pk is None and self.date is not None:
            Period.assert_date_open(self.date)
        if self.qty is None or self.total_cost_base is None:
            return
        if self.qty == 0:
            raise ValidationError({"qty": "تعداد نمی‌تواند صفر باشد."})
        if self.kind in self.IN_KINDS and self.qty < 0:
            raise ValidationError({"qty": "برای این نوع حرکت، تعداد باید مثبت باشد."})
        if self.kind in self.OUT_KINDS and self.qty > 0:
            raise ValidationError({"qty": "برای این نوع حرکت، تعداد باید منفی باشد."})
        if (self.qty > 0 and self.total_cost_base < 0) or (
            self.qty < 0 and self.total_cost_base > 0
        ):
            raise ValidationError(
                {"total_cost_base": "علامت بها باید با علامت تعداد یکی باشد."}
            )
        if round_to_base(self.total_cost_base) != self.total_cost_base:
            raise ValidationError(
                {"total_cost_base": "بها بیش از اعشار مجاز ارز پایه دارد."}
            )
        self._check_variant()
        self._check_reversal()
        self._check_stock()

    def _check_variant(self):
        if self.variant_id is None:
            return
        if self.variant.product.tracking_type != Product.Tracking.QUANTITY:
            raise ValidationError({"variant": "فقط کالای تعدادی حرکت موجودی دارد."})

    def _check_reversal(self):
        if self.kind == self.Kind.PURCHASE_CANCEL and self.reverses_id is None:
            raise ValidationError(
                {"reverses": "ابطال خرید باید به حرکت خرید اصلی اشاره کند."}
            )
        if self.reverses_id is None:
            return
        original = self.reverses
        matches = (
            self.kind == self.Kind.PURCHASE_CANCEL
            and original.kind == self.Kind.PURCHASE
            and original.variant_id == self.variant_id
            and original.qty == -self.qty
            and original.total_cost_base == -self.total_cost_base
        )
        if not matches:
            raise ValidationError(
                {"reverses": "ابطال باید دقیقاً معکوس یک حرکت خرید باشد."}
            )

    def _check_stock(self):
        if self.pk is not None or self.qty > 0 or self.variant_id is None:
            return
        on_hand = (
            StockMovement.objects.filter(variant_id=self.variant_id).aggregate(
                total=Sum("qty")
            )["total"]
            or 0
        )
        if on_hand + self.qty < 0:
            raise ValidationError({"qty": f"موجودی کافی نیست (موجودی: {on_hand})."})

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("حرکت موجودی قابل ویرایش نیست.")
        self._check()
        super().save(*args, **kwargs)

    def clean(self):
        self._check()
        super().clean()

    def delete(self, *args, **kwargs):
        raise ValidationError("حرکت موجودی قابل حذف نیست.")


class VariantDefaultOwnership(TimeStamped):
    """سهم پیش‌فرض شرکا از سود کالای تعدادی (لوازم جانبی)."""

    variant = models.ForeignKey(
        Variant,
        on_delete=models.CASCADE,
        related_name="default_owners",
        verbose_name="کانفیگ",
    )
    party = models.ForeignKey(
        Party,
        on_delete=models.PROTECT,
        related_name="variant_default_ownerships",
        verbose_name="شخص",
    )
    share_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(100)],
        verbose_name="سهم (٪)",
    )

    class Meta:
        ordering = ("id",)
        constraints = (
            models.UniqueConstraint(
                fields=("variant", "party"), name="uniq_variant_default_owner"
            ),
        )
        verbose_name = "سهم پیش‌فرض کانفیگ"
        verbose_name_plural = "سهم‌های پیش‌فرض کانفیگ"

    def __str__(self):
        return f"{self.party.name}: {self.share_percent}%"

    def clean(self):
        if self.party_id is not None and not self.party.can_own:
            raise ValidationError(
                {"party": "فقط صاحب فروشگاه یا شریک می‌تواند سهم داشته باشد."}
            )
        if (
            self.variant_id is not None
            and self.variant.product.tracking_type != Product.Tracking.QUANTITY
        ):
            raise ValidationError({"variant": "سهم پیش‌فرض فقط برای کالای تعدادی است."})
        super().clean()
