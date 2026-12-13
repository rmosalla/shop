from django.core.exceptions import ValidationError
from django.db import transaction

from catalog.models import Product
from core.models import Period, round_to_base
from ledger.models import LedgerEntry
from purchasing.models import Purchase, PurchaseLine

from .models import StockMovement, Unit, UnitOwnership

PURCHASE_REF = Purchase._meta.label
LINE_REF = PurchaseLine._meta.label
STOCK_EVENTS_AFTER_PURCHASE = (
    StockMovement.Kind.SALE,
    StockMovement.Kind.SALE_RETURN,
    StockMovement.Kind.ADJUSTMENT,
)


def _title(purchase):
    return purchase.invoice_no or f"#{purchase.pk}"


def _record_purchase_debt(purchase, user):
    """بدهی تأمین‌کننده را در دفتر کل ثبت می‌کند (فاکتور صفر ردیفی نمی‌سازد)."""
    total = purchase.total
    if total == 0:
        return None
    entry = LedgerEntry(
        party=purchase.supplier,
        date=purchase.date,
        kind=LedgerEntry.Kind.PURCHASE,
        description=f"فاکتور خرید {_title(purchase)}",
        amount=-total,
        currency=purchase.currency,
        exchange_rate=purchase.exchange_rate,
        base_amount=-purchase.total_base,
        ref_model=PURCHASE_REF,
        ref_id=purchase.pk,
        created_by=user,
    )
    entry.full_clean()
    entry.save()
    return entry


def _reverse_purchase_debt(purchase, user):
    """ردیف بدهی فاکتور را با یک ردیف معکوس خنثی می‌کند (اگر ردیفی باشد)."""
    original = LedgerEntry.objects.filter(
        ref_model=PURCHASE_REF,
        ref_id=purchase.pk,
        kind=LedgerEntry.Kind.PURCHASE,
    ).first()
    if original is None:
        return None
    entry = LedgerEntry(
        party=original.party,
        date=original.date,
        kind=LedgerEntry.Kind.REVERSAL,
        description=f"ابطال فاکتور خرید {_title(purchase)}",
        amount=-original.amount,
        currency=original.currency,
        exchange_rate=original.exchange_rate,
        base_amount=-original.base_amount,
        ref_model=PURCHASE_REF,
        ref_id=purchase.pk,
        reverses=original,
        created_by=user,
    )
    entry.save()
    return entry


def _is_quantity(line):
    return line.variant.product.tracking_type == Product.Tracking.QUANTITY


def _stock_in(line, purchase, user):
    movement = StockMovement(
        variant=line.variant,
        kind=StockMovement.Kind.PURCHASE,
        date=purchase.date,
        qty=line.qty,
        total_cost_base=line.total_base,
        ref_model=LINE_REF,
        ref_id=line.pk,
        created_by=user,
    )
    movement.full_clean()
    movement.save()
    return movement


def _stock_out(movement, user):
    reversal = StockMovement(
        variant=movement.variant,
        kind=StockMovement.Kind.PURCHASE_CANCEL,
        date=movement.date,
        qty=-movement.qty,
        total_cost_base=-movement.total_cost_base,
        ref_model=movement.ref_model,
        ref_id=movement.ref_id,
        reverses=movement,
        created_by=user,
    )
    reversal.full_clean()
    reversal.save()
    return reversal


def _purchase_movements(purchase):
    return list(
        StockMovement.objects.filter(
            ref_model=LINE_REF,
            ref_id__in=purchase.lines.values("pk"),
            kind=StockMovement.Kind.PURCHASE,
            reversed_by__isnull=True,
        ).select_related("variant")
    )


def _has_later_stock_events(movement):
    return StockMovement.objects.filter(
        variant_id=movement.variant_id,
        pk__gt=movement.pk,
        kind__in=STOCK_EVENTS_AFTER_PURCHASE,
    ).exists()


def confirm_purchase(purchase, user=None):
    """فاکتور پیش‌نویس را ثبت می‌کند.

    کالای سریال‌دار دستگاه می‌سازد، کالای تعدادی حرکت موجودی؛
    و بدهی تأمین‌کننده ثبت می‌شود. خروجی: دستگاه‌های ساخته‌شده.
    """
    with transaction.atomic():
        if purchase.pk is None or not purchase.is_draft:
            raise ValidationError("فقط فاکتور پیش‌نویس قابل ثبت است")
        purchase.full_clean()
        lines = list(purchase.lines.select_related("variant__product"))
        if not lines:
            raise ValidationError("فاکتور بدون ردیف قابل ثبت نیست")
        units = []
        for line in lines:
            line.full_clean()
            if _is_quantity(line):
                if line.ownerships.exists():
                    raise ValidationError(
                        "برای کالای تعدادی، سهم ردیف پشتیبانی نمی‌شود؛ "
                        "سهم از «سهم پیش‌فرض کانفیگ» خوانده می‌شود."
                    )
                _stock_in(line, purchase, user)
                continue
            shares = line.resolve_ownership()
            for _ in range(line.qty):
                unit = Unit(
                    variant=line.variant,
                    purchase_line=line,
                    cost_amount=line.unit_price,
                    cost_currency=purchase.currency,
                    cost_rate=purchase.exchange_rate,
                    cost_base=round_to_base(line.unit_price * purchase.exchange_rate),
                    in_stock_since=purchase.date,
                )
                unit.full_clean()
                unit.save()
                for party, percent in shares:
                    UnitOwnership.objects.create(
                        unit=unit, party=party, share_percent=percent
                    )
                units.append(unit)
        _record_purchase_debt(purchase, user)
        purchase.status = Purchase.Status.CONFIRMED
        purchase.save()
        return units


def cancel_purchase(purchase, user=None):
    """فاکتور ثبت‌شده را باطل می‌کند: دستگاه‌ها خارج، موجودی کم و بدهی خنثی می‌شود."""
    with transaction.atomic():
        is_confirmed = Purchase.objects.filter(
            pk=purchase.pk, status=Purchase.Status.CONFIRMED
        ).exists()
        if not is_confirmed:
            raise ValidationError("فقط فاکتور ثبت‌شده قابل ابطال است")
        Period.assert_date_open(purchase.date)
        units = list(Unit.objects.filter(purchase_line__purchase=purchase))
        blocked = [unit for unit in units if unit.status != Unit.Status.IN_STOCK]
        if blocked:
            codes = "، ".join(unit.uid for unit in blocked)
            raise ValidationError(
                f"دستگاه‌های زیر دیگر موجود نیستند و فاکتور قابل ابطال نیست: {codes}"
            )
        movements = _purchase_movements(purchase)
        stuck = [m.variant.sku for m in movements if _has_later_stock_events(m)]
        if stuck:
            raise ValidationError(
                "بعد از این خرید، فروش یا اصلاح موجودی این کانفیگ‌ها ثبت شده "
                "و ابطال ممکن نیست: " + "، ".join(stuck)
            )
        for unit in units:
            unit.status = Unit.Status.WRITTEN_OFF
            unit.save()
        for movement in movements:
            _stock_out(movement, user)
        _reverse_purchase_debt(purchase, user)
        purchase.status = Purchase.Status.CANCELLED
        purchase.save()
        return units
