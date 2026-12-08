from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from core.models import Period, get_base_currency_code
from inventory.models import Unit
from ledger.models import LedgerEntry

from .commission import commission_amount, find_rule
from .models import CommissionEntry, ProfitAllocation, Sale, SaleLine, SaleReturn
from .profit import split_profit

SALE_REF = Sale._meta.label


def _title(sale):
    return sale.invoice_no or f"#{sale.pk}"


def _record_sale_receivable(sale, total, user):
    """طلب ما از مشتری را در دفتر کل ثبت می‌کند (فروش رایگان ردیف نمی‌سازد)."""
    if total == 0:
        return None
    entry = LedgerEntry(
        party=sale.customer,
        date=sale.date,
        kind=LedgerEntry.Kind.SALE,
        description=f"فاکتور فروش {_title(sale)}",
        amount=total,
        currency=get_base_currency_code(),
        exchange_rate=1,
        base_amount=total,
        ref_model=SALE_REF,
        ref_id=sale.pk,
        created_by=user,
    )
    entry.full_clean()
    entry.save()
    return entry


def _reverse_sale_receivable(sale, user):
    original = LedgerEntry.objects.filter(
        ref_model=SALE_REF, ref_id=sale.pk, kind=LedgerEntry.Kind.SALE
    ).first()
    if original is None:
        return None
    entry = LedgerEntry(
        party=original.party,
        date=original.date,
        kind=LedgerEntry.Kind.REVERSAL,
        description=f"ابطال فاکتور فروش {_title(sale)}",
        amount=-original.amount,
        currency=original.currency,
        exchange_rate=original.exchange_rate,
        base_amount=-original.base_amount,
        ref_model=SALE_REF,
        ref_id=sale.pk,
        reverses=original,
        created_by=user,
    )
    entry.save()
    return entry


def _unit_shares(unit):
    """سهم‌های ثبت‌شده‌ی دستگاه؛ باید جمعاً ۱۰۰ باشد."""
    rows = list(unit.ownerships.select_related("party").order_by("id"))
    total = sum((row.share_percent for row in rows), Decimal("0"))
    if total != Decimal("100"):
        raise ValidationError(
            f"سهم‌های دستگاه {unit.uid} باید جمعاً ۱۰۰ باشد (الان {total} است)."
        )
    return [(row.party, row.share_percent) for row in rows]


def _allocate_profit(sale, line, shares):
    for party, percent, amount in split_profit(line.profit_base, shares):
        ProfitAllocation.objects.create(
            sale_line=line,
            party=party,
            kind=ProfitAllocation.Kind.SALE,
            date=sale.date,
            share_percent=percent,
            amount_base=amount,
        )


def _reverse_allocations(sale):
    originals = ProfitAllocation.objects.filter(
        sale_line__sale=sale,
        kind=ProfitAllocation.Kind.SALE,
        reversed_by__isnull=True,
    )
    for original in originals:
        ProfitAllocation.objects.create(
            sale_line=original.sale_line,
            party=original.party,
            kind=ProfitAllocation.Kind.REVERSAL,
            date=original.date,
            share_percent=original.share_percent,
            amount_base=-original.amount_base,
            reverses=original,
        )


def _record_commission(sale, line):
    rule = find_rule(sale, line)
    if rule is None:
        return None
    amount = commission_amount(rule, line)
    if amount == 0:
        return None
    return CommissionEntry.objects.create(
        sale_line=line,
        seller=sale.seller,
        rule=rule,
        rule_name=rule.name,
        basis=rule.basis,
        rule_value=rule.value,
        kind=CommissionEntry.Kind.SALE,
        date=sale.date,
        amount_base=amount,
    )


def _reverse_commissions(sale):
    originals = CommissionEntry.objects.filter(
        sale_line__sale=sale,
        kind=CommissionEntry.Kind.SALE,
        reversed_by__isnull=True,
    )
    for original in originals:
        CommissionEntry.objects.create(
            sale_line=original.sale_line,
            seller=original.seller,
            rule=original.rule,
            rule_name=original.rule_name,
            basis=original.basis,
            rule_value=original.rule_value,
            kind=CommissionEntry.Kind.REVERSAL,
            date=original.date,
            amount_base=-original.amount_base,
            reverses=original,
        )


def confirm_sale(sale, user=None):
    """فاکتور فروش پیش‌نویس را ثبت می‌کند.

    دستگاه‌ها فروخته می‌شوند، سود هر ردیف بین مالکان تقسیم می‌شود
    و طلب مشتری در دفتر کل ثبت می‌شود.
    """
    with transaction.atomic():
        if sale.pk is None or not sale.is_draft:
            raise ValidationError("فقط فاکتور فروش پیش‌نویس قابل ثبت است.")
        sale.full_clean()
        lines = list(sale.lines.select_related("unit"))
        if not lines:
            raise ValidationError("فاکتور بدون ردیف قابل ثبت نیست.")
        total = Decimal("0")
        for line in lines:
            line.full_clean()
            unit = Unit.objects.select_for_update().get(pk=line.unit_id)
            if unit.status != Unit.Status.IN_STOCK:
                raise ValidationError(f"دستگاه {unit.uid} در انبار موجود نیست.")
            shares = _unit_shares(unit)
            line.cost_base = unit.cost_base
            line.profit_base = line.net_price - unit.cost_base
            line.save()
            unit.status = Unit.Status.SOLD
            unit.save()
            _allocate_profit(sale, line, shares)
            _record_commission(sale, line)
            total += line.net_price
        _record_sale_receivable(sale, total, user)
        sale.status = Sale.Status.CONFIRMED
        sale.save()
        return lines


def cancel_sale(sale, user=None):
    """فاکتور فروش ثبت‌شده را باطل می‌کند: دستگاه‌ها به انبار برمی‌گردند."""
    with transaction.atomic():
        is_confirmed = Sale.objects.filter(
            pk=sale.pk, status=Sale.Status.CONFIRMED
        ).exists()
        if not is_confirmed:
            raise ValidationError("فقط فاکتور فروش ثبت‌شده قابل ابطال است.")
        Period.assert_date_open(sale.date)
        if SaleReturn.objects.filter(sale_line__sale=sale).exists():
            raise ValidationError(
                "برای این فاکتور برگشت از فروش ثبت شده و ابطال کامل ممکن نیست."
            )
        lines = list(sale.lines.select_related("unit"))
        blocked = [line.unit for line in lines if line.unit.status != Unit.Status.SOLD]
        if blocked:
            codes = "، ".join(unit.uid for unit in blocked)
            raise ValidationError(
                f"وضعیت دستگاه‌های زیر تغییر کرده و فاکتور قابل ابطال نیست: {codes}"
            )
        for line in lines:
            line.unit.status = Unit.Status.IN_STOCK
            line.unit.save()
        _reverse_sale_receivable(sale, user)
        _reverse_allocations(sale)
        _reverse_commissions(sale)
        sale.status = Sale.Status.CANCELLED
        sale.save()
        return lines


def _reverse_line_receivable(line, return_date, amount, user):
    """طلب مشتری را برای این ردیف کم می‌کند (با تاریخ برگشت)."""
    if amount == 0:
        return None
    original = LedgerEntry.objects.filter(
        ref_model=SALE_REF, ref_id=line.sale_id, kind=LedgerEntry.Kind.SALE
    ).first()
    if original is None:
        return None
    entry = LedgerEntry(
        party=original.party,
        date=return_date,
        kind=LedgerEntry.Kind.RETURN,
        description=f"برگشت دستگاه {line.unit.uid} از فاکتور فروش {_title(line.sale)}",
        amount=-amount,
        currency=original.currency,
        exchange_rate=original.exchange_rate,
        base_amount=-amount,
        ref_model=SaleReturn._meta.label,
        ref_id=line.pk,
        created_by=user,
    )
    entry.full_clean()
    entry.save()
    return entry


def _reverse_line_profit(line, return_date):
    originals = ProfitAllocation.objects.filter(
        sale_line=line,
        kind=ProfitAllocation.Kind.SALE,
        reversed_by__isnull=True,
    )
    for original in originals:
        ProfitAllocation.objects.create(
            sale_line=line,
            party=original.party,
            kind=ProfitAllocation.Kind.REVERSAL,
            date=return_date,
            share_percent=original.share_percent,
            amount_base=-original.amount_base,
            reverses=original,
        )


def _reverse_line_commissions(line, return_date):
    originals = CommissionEntry.objects.filter(
        sale_line=line,
        kind=CommissionEntry.Kind.SALE,
        reversed_by__isnull=True,
    )
    for original in originals:
        CommissionEntry.objects.create(
            sale_line=line,
            seller=original.seller,
            rule=original.rule,
            rule_name=original.rule_name,
            basis=original.basis,
            rule_value=original.rule_value,
            kind=CommissionEntry.Kind.REVERSAL,
            date=return_date,
            amount_base=-original.amount_base,
            reverses=original,
        )


def return_sale_line(line, return_date, reason="", user=None):
    """یک دستگاه فروخته‌شده را برمی‌گرداند و آثار مالی آن را در تاریخ برگشت ثبت می‌کند."""
    with transaction.atomic():
        line = (
            SaleLine.objects.select_related("sale", "unit").filter(pk=line.pk).first()
        )
        if line is None or line.sale.status != Sale.Status.CONFIRMED:
            raise ValidationError("فقط ردیف فاکتور فروش ثبت‌شده قابل برگشت است.")
        if SaleReturn.objects.filter(sale_line=line).exists():
            raise ValidationError("این دستگاه قبلاً برگشت خورده است.")
        if return_date < line.sale.date:
            raise ValidationError("تاریخ برگشت نمی‌تواند قبل از تاریخ فروش باشد.")
        Period.assert_date_open(return_date)
        unit = Unit.objects.select_for_update().get(pk=line.unit_id)
        if unit.status != Unit.Status.SOLD:
            raise ValidationError(f"دستگاه {unit.uid} در وضعیت فروخته‌شده نیست.")
        amount = line.net_price
        unit.status = Unit.Status.IN_STOCK
        unit.save()
        sale_return = SaleReturn.objects.create(
            sale_line=line,
            date=return_date,
            amount_base=amount,
            reason=reason,
            created_by=user,
        )
        _reverse_line_receivable(line, return_date, amount, user)
        _reverse_line_profit(line, return_date)
        _reverse_line_commissions(line, return_date)
        return sale_return
