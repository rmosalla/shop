from django.core.exceptions import ValidationError
from django.db import transaction

from core.models import Period, round_to_base
from ledger.models import LedgerEntry
from purchasing.models import Purchase

from .models import Unit, UnitOwnership

PURCHASE_REF = Purchase._meta.label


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


def confirm_purchase(purchase, user=None):
    """فاکتور پیش‌نویس را ثبت می‌کند: دستگاه‌ها و بدهی تأمین‌کننده را می‌سازد."""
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
    """فاکتور ثبت‌شده را باطل می‌کند، دستگاه‌ها را خارج و بدهی را خنثی می‌کند."""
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
        for unit in units:
            unit.status = Unit.Status.WRITTEN_OFF
            unit.save()
        _reverse_purchase_debt(purchase, user)
        purchase.status = Purchase.Status.CANCELLED
        purchase.save()
        return units
