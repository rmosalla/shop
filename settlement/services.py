from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from core.models import Party, Period, get_base_currency_code
from ledger.models import LedgerEntry
from purchasing.models import Purchase
from sales.models import CommissionEntry, ProfitAllocation, Sale

from .models import (
    SettledAllocation,
    SettledCommission,
    Settlement,
    SettlementLine,
)

ZERO = Decimal("0")


@dataclass
class SettlementRow:
    party: Party
    profit_base: Decimal = ZERO
    commission_base: Decimal = ZERO

    @property
    def net_base(self):
        return self.profit_base + self.commission_base


def unsettled_allocations(period):
    return ProfitAllocation.objects.filter(
        date__gte=period.start_date,
        date__lte=period.end_date,
        settlement_item__isnull=True,
    )


def unsettled_commissions(period):
    return CommissionEntry.objects.filter(
        date__gte=period.start_date,
        date__lte=period.end_date,
        settlement_item__isnull=True,
    )


def compute_settlement(period):
    """پیش‌نمایش تسویه: چیزی ذخیره نمی‌کند. خروجی: فهرست SettlementRow."""
    rows = {}
    for allocation in unsettled_allocations(period).select_related("party"):
        row = rows.setdefault(allocation.party_id, SettlementRow(allocation.party))
        row.profit_base += allocation.amount_base
    for entry in unsettled_commissions(period).select_related("seller"):
        row = rows.setdefault(entry.seller_id, SettlementRow(entry.seller))
        row.commission_base += entry.amount_base
    active = [
        row for row in rows.values() if row.profit_base != 0 or row.commission_base != 0
    ]
    return sorted(active, key=lambda row: (row.party.name, row.party.pk))


def _draft_documents(period):
    bounds = {"date__gte": period.start_date, "date__lte": period.end_date}
    sales = Sale.objects.filter(status=Sale.Status.DRAFT, **bounds).count()
    purchases = Purchase.objects.filter(status=Purchase.Status.DRAFT, **bounds).count()
    return sales, purchases


def _post_to_ledger(settlement, period, row, base_currency, user):
    """بدهی ما به شخص (یا طلب ما از او) را ثبت می‌کند. صاحب فروشگاه ردیف ندارد."""
    if row.party.is_owner or row.net_base == 0:
        return None
    entry = LedgerEntry(
        party=row.party,
        date=period.end_date,
        kind=LedgerEntry.Kind.SETTLEMENT,
        description=f"تسویه دوره {period.name}",
        amount=-row.net_base,
        currency=base_currency,
        exchange_rate=1,
        base_amount=-row.net_base,
        ref_model=Settlement._meta.label,
        ref_id=settlement.pk,
        created_by=user,
    )
    entry.full_clean()
    entry.save()
    return entry


def finalize_settlement(period, user=None, note=""):
    """دوره را تسویه و بسته می‌کند. در صورت هر خطا هیچ‌چیز ذخیره نمی‌شود."""
    with transaction.atomic():
        fresh = None
        if period.pk is not None:
            fresh = Period.objects.filter(pk=period.pk).first()
        if fresh is None or fresh.status != Period.Status.OPEN:
            raise ValidationError("فقط دوره‌ی باز و ذخیره‌شده قابل تسویه است.")
        draft_sales, draft_purchases = _draft_documents(fresh)
        if draft_sales or draft_purchases:
            raise ValidationError(
                f"در این دوره {draft_sales} فاکتور فروش و {draft_purchases} "
                "فاکتور خرید پیش‌نویس وجود دارد؛ ابتدا ثبت یا حذفشان کنید."
            )
        rows = compute_settlement(fresh)
        settlement = Settlement.objects.create(
            period=fresh,
            finalized_by=user,
            note=note,
            total_profit_base=sum((row.profit_base for row in rows), ZERO),
            total_commission_base=sum((row.commission_base for row in rows), ZERO),
        )
        base_currency = get_base_currency_code()
        for row in rows:
            entry = _post_to_ledger(settlement, fresh, row, base_currency, user)
            SettlementLine.objects.create(
                settlement=settlement,
                party=row.party,
                profit_base=row.profit_base,
                commission_base=row.commission_base,
                net_base=row.net_base,
                entry=entry,
            )
        for allocation in list(unsettled_allocations(fresh)):
            SettledAllocation.objects.create(
                settlement=settlement, allocation=allocation
            )
        for commission in list(unsettled_commissions(fresh)):
            SettledCommission.objects.create(settlement=settlement, entry=commission)
        fresh.close(user)
        return settlement
