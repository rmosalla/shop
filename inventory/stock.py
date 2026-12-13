from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum

from catalog.models import Product
from core.models import Party, round_to_base

from .models import StockMovement, Unit

ZERO = Decimal("0")


def stock_on_hand(variant, until=None):
    queryset = StockMovement.objects.filter(variant=variant)
    if until is not None:
        queryset = queryset.filter(date__lte=until)
    return queryset.aggregate(total=Sum("qty"))["total"] or 0


def stock_value(variant):
    total = StockMovement.objects.filter(variant=variant).aggregate(
        total=Sum("total_cost_base")
    )["total"]
    return total or ZERO


def average_cost(variant):
    """میانگین موزون بهای هر واحد، یا None اگر موجودی نیست."""
    on_hand = stock_on_hand(variant)
    if on_hand <= 0:
        return None
    return round_to_base(stock_value(variant) / on_hand)


def issue_cost(variant, qty):
    """بهای کل خروج qty واحد با میانگین موزون (عدد مثبت)."""
    if qty <= 0:
        raise ValidationError("تعداد باید بیشتر از صفر باشد.")
    on_hand = stock_on_hand(variant)
    if qty > on_hand:
        raise ValidationError(f"موجودی کافی نیست (موجودی: {on_hand}).")
    value = stock_value(variant)
    if qty == on_hand:
        return value
    return round_to_base(value * qty / on_hand)


def available_qty(variant):
    """تعداد قابل فروش: برای سریال‌دار دستگاه‌های موجود، برای تعدادی موجودی."""
    if variant.product.tracking_type == Product.Tracking.QUANTITY:
        return stock_on_hand(variant)
    return Unit.objects.filter(variant=variant, status=Unit.Status.IN_STOCK).count()


def default_shares(variant):
    """سهم مالکان کالای تعدادی: فهرست (شخص، درصد). پیش‌فرض ۱۰۰٪ صاحب فروشگاه."""
    rows = list(variant.default_owners.select_related("party").order_by("id"))
    if rows:
        total = sum((row.share_percent for row in rows), ZERO)
        if total != Decimal("100"):
            raise ValidationError(
                f"سهم‌های پیش‌فرض کانفیگ {variant.sku} باید جمعاً ۱۰۰ باشد "
                f"(الان {total} است)."
            )
        return [(row.party, row.share_percent) for row in rows]
    owners = list(Party.objects.filter(is_owner=True)[:2])
    if len(owners) != 1:
        raise ValidationError(
            "برای سهم پیش‌فرض باید دقیقاً یک نفر به‌عنوان صاحب فروشگاه تعریف شده باشد."
        )
    return [(owners[0], Decimal("100"))]
