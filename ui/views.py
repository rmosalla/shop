from decimal import Decimal

import jdatetime
from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.utils import timezone

from core.access import rows_for_user
from core.models import Party
from inventory.models import StockMovement, Unit
from purchasing.models import Purchase
from sales.models import Sale, SaleLine

PAGE_SIZE = 25

PARTY_ROLES = (
    ("", "همه"),
    ("supplier", "تأمین‌کننده"),
    ("customer", "مشتری"),
    ("partner", "شریک"),
    ("seller", "فروشنده"),
    ("owner", "صاحب فروشگاه"),
)


def _paginate(request, queryset):
    return Paginator(queryset, PAGE_SIZE).get_page(request.GET.get("page"))


def _total(queryset, field):
    return queryset.aggregate(total=Sum(field))["total"] or Decimal("0")


def _jalali_month_start(today):
    j = jdatetime.date.fromgregorian(date=today)
    return jdatetime.date(j.year, j.month, 1).togregorian()


@login_required
def dashboard(request):
    user = request.user
    today = timezone.localdate()
    cards = {
        "units_in_stock": None,
        "stock_value": None,
        "draft_purchases": None,
        "sales_total": None,
        "sales_count": None,
    }
    in_stock = Unit.objects.filter(status=Unit.Status.IN_STOCK)
    if user.has_perm("inventory.view_unit"):
        cards["units_in_stock"] = in_stock.count()
    if user.has_perm("inventory.view_unit_cost"):
        cards["stock_value"] = _total(in_stock, "cost_base") + _total(
            StockMovement.objects.all(), "total_cost_base"
        )
    if user.has_perm("purchasing.view_purchase"):
        cards["draft_purchases"] = Purchase.objects.filter(
            status=Purchase.Status.DRAFT
        ).count()
    if user.has_perm("sales.view_sale"):
        lines = SaleLine.objects.filter(
            sale__status=Sale.Status.CONFIRMED,
            sale__date__gte=_jalali_month_start(today),
            sale__date__lte=today,
            sale_return__isnull=True,
        )
        lines = rows_for_user(lines, user, "sale__seller", "sales.view_all_sales")
        cards["sales_count"] = lines.count()
        cards["sales_total"] = lines.aggregate(total=Sum(F("price") - F("discount")))[
            "total"
        ] or Decimal("0")
    cards["has_cards"] = any(value is not None for value in cards.values())
    return render(request, "ui/dashboard.html", cards)


@login_required
@permission_required("inventory.view_unit", raise_exception=True)
def units(request):
    queryset = Unit.objects.select_related("variant__product")
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    condition = request.GET.get("condition", "")
    if q:
        queryset = queryset.filter(
            Q(uid__icontains=q)
            | Q(serial_number__icontains=q)
            | Q(variant__sku__icontains=q)
            | Q(variant__product__brand__icontains=q)
            | Q(variant__product__model_name__icontains=q)
        )
    if status in Unit.Status.values:
        queryset = queryset.filter(status=status)
    if condition in Unit.Condition.values:
        queryset = queryset.filter(condition=condition)
    context = {
        "page": _paginate(request, queryset),
        "q": q,
        "status": status,
        "condition": condition,
        "statuses": Unit.Status.choices,
        "conditions": Unit.Condition.choices,
        "can_see_cost": request.user.has_perm("inventory.view_unit_cost"),
    }
    return render(request, "ui/units.html", context)


@login_required
@permission_required("core.view_party", raise_exception=True)
def parties(request):
    show_balance = request.user.has_perm("ledger.view_all_ledger")
    queryset = Party.objects.all()
    if show_balance:
        queryset = queryset.annotate(
            balance=Coalesce(
                Sum("ledger_entries__base_amount"),
                Value(Decimal("0")),
                output_field=DecimalField(max_digits=18, decimal_places=2),
            )
        )
    queryset = queryset.order_by("name", "pk")
    q = request.GET.get("q", "").strip()
    role = request.GET.get("role", "")
    if q:
        queryset = queryset.filter(Q(name__icontains=q) | Q(phone__icontains=q))
    if role in {key for key, _label in PARTY_ROLES if key}:
        queryset = queryset.filter(**{f"is_{role}": True})
    context = {
        "page": _paginate(request, queryset),
        "q": q,
        "role": role,
        "roles": PARTY_ROLES,
        "show_balance": show_balance,
    }
    return render(request, "ui/parties.html", context)
