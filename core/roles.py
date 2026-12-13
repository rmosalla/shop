"""نقش‌های کاربری و دسترسی‌های هر نقش (منبع واحد برای دستور setup_roles)."""

ROLE_MANAGER = "مدیر"
ROLE_ACCOUNTANT = "حسابدار"
ROLE_SELLER = "فروشنده"
ROLE_PARTNER = "شریک"

PROJECT_APPS = (
    "accounts",
    "auth",
    "core",
    "catalog",
    "inventory",
    "purchasing",
    "sales",
    "ledger",
    "settlement",
    "audit",
)

READ = ("view",)
EDIT = ("view", "add", "change")
FULL = ("view", "add", "change", "delete")

ROLES = {
    ROLE_MANAGER: {"all_apps": PROJECT_APPS},
    ROLE_ACCOUNTANT: {
        "models": {
            "core.party": EDIT,
            "core.period": EDIT,
            "core.storesettings": READ,
            "core.currency": READ,
            "catalog.category": EDIT,
            "catalog.product": EDIT,
            "catalog.variant": EDIT,
            "catalog.attributedefinition": READ,
            "inventory.unit": ("view", "change"),
            "inventory.unitownership": READ,
            "purchasing.purchase": FULL,
            "purchasing.purchaseline": FULL,
            "purchasing.purchaselineownership": FULL,
            "sales.sale": FULL,
            "sales.saleline": FULL,
            "sales.salereturn": READ,
            "sales.commissionrule": EDIT,
            "sales.commissionentry": READ,
            "sales.profitallocation": READ,
            "ledger.ledgerentry": READ,
            "ledger.payment": ("view", "add"),
            "settlement.settlement": READ,
            "settlement.settlementline": READ,
            "inventory.stockmovement": READ,
            "inventory.variantdefaultownership": EDIT,
        },
        "extra": (
            "core.settle_period",
            "inventory.view_unit_cost",
            "purchasing.confirm_purchase",
            "purchasing.cancel_purchase",
            "sales.confirm_sale",
            "sales.cancel_sale",
            "sales.return_saleline",
            "sales.view_all_sales",
            "sales.view_all_profit",
            "sales.view_all_commissions",
            "ledger.void_payment",
            "ledger.view_all_ledger",
        ),
    },
    ROLE_SELLER: {
        "models": {
            "core.party": READ,
            "catalog.category": READ,
            "catalog.product": READ,
            "catalog.variant": READ,
            "catalog.attributedefinition": READ,
            "inventory.unit": READ,
            "sales.sale": FULL,
            "sales.saleline": FULL,
            "sales.commissionentry": READ,
        },
        "extra": ("sales.confirm_sale",),
    },
    ROLE_PARTNER: {
        "models": {
            "sales.profitallocation": READ,
            "ledger.ledgerentry": READ,
            "ledger.payment": READ,
        },
    },
}


def spec_permissions(spec):
    """فهرست (app_label, codename) دسترسی‌های صریح یک نقش."""
    for key, actions in spec.get("models", {}).items():
        app, model = key.split(".")
        for action in actions:
            yield app, f"{action}_{model}"
    for key in spec.get("extra", ()):
        app, codename = key.split(".")
        yield app, codename
