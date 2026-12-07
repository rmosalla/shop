from decimal import Decimal

from django.db.models import Q

from core.models import round_to_base

from .models import CommissionRule


def find_rule(sale, line):
    """اولین قانون منطبق برای این ردیف، یا None (بدون فروشنده هم None)."""
    if sale.seller_id is None:
        return None
    product = line.unit.variant.product
    categories = product.category.lineage_ids()
    return (
        CommissionRule.objects.filter(is_active=True)
        .filter(Q(seller__isnull=True) | Q(seller_id=sale.seller_id))
        .filter(Q(product__isnull=True) | Q(product_id=product.pk))
        .filter(Q(category__isnull=True) | Q(category_id__in=categories))
        .filter(Q(valid_from__isnull=True) | Q(valid_from__lte=sale.date))
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=sale.date))
        .first()
    )


def commission_amount(rule, line):
    """مبلغ پورسانت این ردیف طبق قانون (گردشده بر اساس ارز پایه)."""
    basis = rule.Basis
    if rule.basis == basis.PERCENT_OF_SALE:
        amount = line.net_price * rule.value / Decimal("100")
    elif rule.basis == basis.PERCENT_OF_PROFIT:
        profit = max(line.profit_base, Decimal("0"))
        amount = profit * rule.value / Decimal("100")
    else:
        amount = rule.value
    return round_to_base(amount)
