from decimal import Decimal

from core.models import round_to_base


def split_profit(profit, shares):
    """سود (یا زیان) را بین مالکان تقسیم می‌کند.

    shares: فهرست (شخص، درصد). خروجی: فهرست (شخص، درصد، مبلغ).
    جمع مبلغ‌ها همیشه دقیقاً برابر سود است و سهم‌های صفر حذف می‌شوند.
    """
    amounts = [
        round_to_base(profit * percent / Decimal("100")) for _, percent in shares
    ]
    diff = profit - sum(amounts, Decimal("0"))
    if diff:
        largest = max(range(len(shares)), key=lambda i: (shares[i][1], -i))
        amounts[largest] += diff
    return [
        (party, percent, amount)
        for (party, percent), amount in zip(shares, amounts)
        if amount != 0
    ]
