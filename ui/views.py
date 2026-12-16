from decimal import Decimal

import jdatetime
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import rows_for_user
from core.models import Currency, Party, format_base
from inventory.models import StockMovement, Unit
from ledger.models import LedgerEntry, Payment, party_balance
from purchasing.models import Purchase
from sales.models import Sale, SaleLine

from .forms import PartyForm, PaymentForm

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


def _formatter():
    """تابعی که مبلغ را با اعشار ارز خودش قالب می‌زند."""
    currencies = {c.code: c for c in Currency.objects.all()}

    def fmt(code, amount):
        currency = currencies.get(code)
        if currency is None:
            return f"{amount:,.2f}"
        return currency.format_amount(amount)

    return fmt


def _account_context(party):
    """مانده و ریز حساب یک شخص (۱۰۰ ردیف آخر)."""
    fmt = _formatter()
    balance = party_balance(party)
    entries = LedgerEntry.objects.filter(party=party).order_by("-date", "-id")[:100]
    return {
        "balances": [
            {"code": code, "amount": amount, "text": fmt(code, amount)}
            for code, amount in sorted(balance["by_currency"].items())
        ],
        "base_total": balance["base"],
        "rows": [(entry, fmt(entry.currency, entry.amount)) for entry in entries],
    }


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


@login_required
@permission_required("core.add_party", raise_exception=True)
def party_create(request):
    if request.method == "POST":
        form = PartyForm(request.POST)
        if form.is_valid():
            party = form.save()
            messages.success(request, "شخص ثبت شد.")
            return redirect("ui:party_detail", pk=party.pk)
    else:
        form = PartyForm(initial={"is_active": True})
    context = {
        "form": form,
        "title": "شخص جدید",
        "cancel_url": reverse("ui:parties"),
    }
    return render(request, "ui/form.html", context)


@login_required
@permission_required("core.change_party", raise_exception=True)
def party_edit(request, pk):
    party = get_object_or_404(Party, pk=pk)
    if request.method == "POST":
        form = PartyForm(request.POST, instance=party)
        if form.is_valid():
            form.save()
            messages.success(request, "تغییرها ذخیره شد.")
            return redirect("ui:party_detail", pk=party.pk)
    else:
        form = PartyForm(instance=party)
    context = {
        "form": form,
        "title": f"ویرایش {party.name}",
        "cancel_url": reverse("ui:party_detail", args=[party.pk]),
    }
    return render(request, "ui/form.html", context)


@login_required
@permission_required("core.view_party", raise_exception=True)
def party_detail(request, pk):
    party = get_object_or_404(Party, pk=pk)
    show_account = request.user.has_perm("ledger.view_all_ledger")
    context = {"party": party, "show_account": show_account}
    if show_account:
        context.update(_account_context(party))
    return render(request, "ui/party_detail.html", context)


@login_required
@permission_required("ledger.view_ledgerentry", raise_exception=True)
def my_account(request):
    party = Party.objects.filter(user=request.user).first()
    if party is None:
        raise PermissionDenied
    context = {"party": party}
    context.update(_account_context(party))
    return render(request, "ui/account.html", context)


def _payment_initial(request):
    initial = {}
    party_id = request.GET.get("party", "")
    if party_id.isdigit() and Party.objects.filter(pk=party_id).exists():
        initial["party"] = int(party_id)
    direction = request.GET.get("direction", "")
    if direction in Payment.Direction.values:
        initial["direction"] = direction
    return initial


@login_required
@permission_required("ledger.view_payment", raise_exception=True)
def payments(request):
    queryset = rows_for_user(
        Payment.objects.select_related("party", "entry"),
        request.user,
        "party",
        "ledger.view_all_ledger",
    )
    q = request.GET.get("q", "").strip()
    direction = request.GET.get("direction", "")
    status = request.GET.get("status", "")
    if q:
        queryset = queryset.filter(
            Q(party__name__icontains=q) | Q(description__icontains=q)
        )
    if direction in Payment.Direction.values:
        queryset = queryset.filter(direction=direction)
    if status in Payment.Status.values:
        queryset = queryset.filter(status=status)
    page = _paginate(request, queryset.order_by("-date", "-id"))
    fmt = _formatter()
    rows = [
        {
            "payment": payment,
            "amount": fmt(payment.currency, payment.amount),
            "base": format_base(abs(payment.entry.base_amount))
            if payment.entry_id
            else "-",
        }
        for payment in page
    ]
    context = {
        "page": page,
        "rows": rows,
        "q": q,
        "direction": direction,
        "status": status,
        "directions": Payment.Direction.choices,
        "statuses": Payment.Status.choices,
        "can_add": request.user.has_perm("ledger.add_payment"),
        "can_void": request.user.has_perm("ledger.void_payment"),
    }
    return render(request, "ui/payments.html", context)


@login_required
@permission_required("ledger.add_payment", raise_exception=True)
def payment_create(request):
    if request.method == "POST":
        form = PaymentForm(request.POST)
        if form.is_valid():
            form.instance.created_by = request.user
            try:
                payment = form.save()
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, "پرداخت ثبت شد.")
                if request.user.has_perm("core.view_party"):
                    return redirect("ui:party_detail", pk=payment.party_id)
                return redirect("ui:payments")
    else:
        form = PaymentForm(initial=_payment_initial(request))
    context = {
        "form": form,
        "title": "ثبت پرداخت یا دریافت",
        "cancel_url": reverse("ui:payments"),
    }
    return render(request, "ui/form.html", context)


@login_required
@permission_required("ledger.void_payment", raise_exception=True)
@require_POST
def payment_void(request, pk):
    payment = get_object_or_404(Payment, pk=pk)
    try:
        payment.void(user=request.user)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    else:
        messages.success(request, "پرداخت باطل شد.")
    return redirect("ui:payments")
