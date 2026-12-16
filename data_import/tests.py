from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

import jdatetime
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from catalog.models import AttributeDefinition, Category, Product, Variant
from core.models import Currency, Party, Period
from inventory.models import StockMovement, Unit
from inventory.services import confirm_purchase
from inventory.stock import stock_on_hand
from ledger.models import LedgerEntry
from purchasing.models import Purchase, PurchaseLine

from .services import (
    GUIDE_NAME,
    HEADERS,
    SHEET_NAME,
    ImportFailed,
    build_template,
    import_workbook,
)

RAM_HEADER = "رم (ram)"
CPU_HEADER = "پردازنده (cpu)"
NAMES = [
    "category",
    "brand",
    "model",
    "part_number",
    "tracking",
    "warranty",
    "price",
    "ram",
    "cpu",
    "supplier",
    "purchase_date",
    "invoice_no",
    "currency",
    "rate",
    "qty",
    "cost",
]
HEADER = [
    HEADERS["category"],
    HEADERS["brand"],
    HEADERS["model"],
    HEADERS["part_number"],
    HEADERS["tracking"],
    HEADERS["warranty"],
    HEADERS["price"],
    RAM_HEADER,
    CPU_HEADER,
    HEADERS["supplier"],
    HEADERS["purchase_date"],
    HEADERS["invoice_no"],
    HEADERS["currency"],
    HEADERS["rate"],
    HEADERS["qty"],
    HEADERS["cost"],
]
PURCHASE = {
    "supplier": "Supplier A",
    "purchase_date": "2026-10-05",
    "invoice_no": "A1",
    "qty": 2,
    "cost": 1500000,
}


def row(**values):
    unknown = set(values) - set(NAMES)
    assert not unknown, unknown
    return [values.get(name) for name in NAMES]


def workbook_file(header, *rows, sheet_name=SHEET_NAME):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    sheet.append(header)
    for values in rows:
        sheet.append(values)
    buffer = BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return buffer


class ImportBase(TestCase):
    def setUp(self):
        Currency.objects.create(code="IRT", name="تومان", decimal_places=0)
        Currency.objects.create(code="USD", name="دلار")
        self.laptops = Category.objects.create(name="Laptop")
        types = AttributeDefinition.ValueType
        AttributeDefinition.objects.create(
            key="ram", label="رم", value_type=types.NUMBER, unit="GB"
        )
        AttributeDefinition.objects.create(
            key="cpu",
            label="پردازنده",
            value_type=types.CHOICE,
            choices=["i5", "i7"],
        )
        self.supplier = Party.objects.create(name="Supplier A", is_supplier=True)
        self.customer = Party.objects.create(name="Customer B", is_customer=True)
        self.owner = Party.objects.create(name="Owner", is_owner=True)

    def laptop(self, **overrides):
        values = {
            "category": "Laptop",
            "brand": "Dell",
            "model": "Latitude 5420",
            "price": 1800000,
            "ram": 16,
            "cpu": "i5",
        }
        values.update(overrides)
        return row(**values)

    def buy(self, **overrides):
        return self.laptop(**{**PURCHASE, **overrides})

    def load(self, *rows):
        return import_workbook(workbook_file(HEADER, *rows))

    def errors_of(self, *rows, header=None):
        with self.assertRaises(ImportFailed) as caught:
            import_workbook(workbook_file(header or HEADER, *rows))
        return caught.exception.errors


class CatalogImportTests(ImportBase):
    def test_creates_product_and_variant(self):
        result = self.load(self.laptop())
        self.assertEqual(result.products_created, 1)
        self.assertEqual(result.variants_created, 1)
        self.assertEqual(result.purchases_created, 0)
        product = Product.objects.get()
        self.assertEqual(product.category, self.laptops)
        self.assertEqual(product.brand, "Dell")
        self.assertEqual(product.model_name, "Latitude 5420")
        self.assertEqual(product.tracking_type, Product.Tracking.SERIALIZED)
        self.assertEqual(product.warranty_months, 0)
        variant = Variant.objects.get()
        self.assertEqual(variant.attributes, {"ram": 16, "cpu": "i5"})
        self.assertEqual(variant.default_price_base, Decimal("1800000"))
        self.assertEqual(variant.sku, "DELL-LATITUDE-5420-I5-16")

    def test_product_options_are_read(self):
        self.load(
            self.laptop(
                tracking="تعدادی",
                part_number="PN-1",
                warranty=12,
                ram=None,
                cpu=None,
            )
        )
        product = Product.objects.get()
        self.assertEqual(product.tracking_type, Product.Tracking.QUANTITY)
        self.assertEqual(product.part_number, "PN-1")
        self.assertEqual(product.warranty_months, 12)

    def test_tracking_words_are_flexible(self):
        for index, word in enumerate(["سریال‌دار", "سریالدار", "serialized"]):
            with self.subTest(word=word):
                self.load(self.laptop(model=f"M{index}", tracking=word))
                product = Product.objects.get(model_name=f"M{index}")
                self.assertEqual(product.tracking_type, Product.Tracking.SERIALIZED)

    def test_invalid_tracking_rejected(self):
        errors = self.errors_of(self.laptop(tracking="bogus"))
        self.assertIn("ردیف 2", errors[0])

    def test_blank_brand_is_allowed(self):
        self.load(self.laptop(brand=None))
        self.assertEqual(Product.objects.get().brand, "")

    def test_missing_price_means_zero(self):
        self.load(self.laptop(price=None))
        self.assertEqual(Variant.objects.get().default_price_base, Decimal("0"))

    def test_price_formats(self):
        for index, text in enumerate(["1,500,000", "۱٬۵۰۰٬۰۰۰", "1500000", 1500000.0]):
            with self.subTest(text=text):
                self.load(self.laptop(model=f"M{index}", price=text))
                variant = Variant.objects.get(product__model_name=f"M{index}")
                self.assertEqual(variant.default_price_base, Decimal("1500000"))

    def test_numeric_attribute_formats(self):
        for index, value in enumerate([16, 16.0, "16", "۱۶"]):
            with self.subTest(value=value):
                self.load(self.laptop(model=f"M{index}", ram=value))
                variant = Variant.objects.get(product__model_name=f"M{index}")
                self.assertEqual(variant.attributes["ram"], 16)

    def test_fractional_attribute(self):
        self.load(self.laptop(ram=15.5))
        self.assertEqual(Variant.objects.get().attributes["ram"], 15.5)

    def test_empty_attribute_cells_are_skipped(self):
        self.load(self.laptop(ram=None, cpu="i7"))
        self.assertEqual(Variant.objects.get().attributes, {"cpu": "i7"})

    def test_one_product_with_two_configs(self):
        result = self.load(self.laptop(ram=8), self.laptop(ram=16))
        self.assertEqual(result.products_created, 1)
        self.assertEqual(result.variants_created, 2)

    def test_blank_rows_are_skipped(self):
        result = self.load(self.laptop(), row(), [""] * len(NAMES))
        self.assertEqual(result.variants_created, 1)

    def test_header_only_file_imports_nothing(self):
        result = self.load()
        self.assertEqual(result.products_created, 0)
        self.assertEqual(Product.objects.count(), 0)

    def test_reupload_does_not_duplicate(self):
        self.load(self.laptop())
        result = self.load(self.laptop())
        self.assertEqual(result.products_created, 0)
        self.assertEqual(result.variants_created, 0)
        self.assertEqual(result.prices_updated, 0)
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(Variant.objects.count(), 1)

    def test_changed_price_updates_existing_variant(self):
        self.load(self.laptop(price=1800000))
        result = self.load(self.laptop(price=1900000))
        self.assertEqual(result.prices_updated, 1)
        self.assertEqual(Variant.objects.get().default_price_base, Decimal("1900000"))

    def test_blank_price_keeps_existing_price(self):
        self.load(self.laptop(price=1800000))
        result = self.load(self.laptop(price=None))
        self.assertEqual(result.prices_updated, 0)
        self.assertEqual(Variant.objects.get().default_price_base, Decimal("1800000"))

    def test_existing_product_is_reused(self):
        Product.objects.create(
            category=self.laptops, brand="Dell", model_name="Latitude 5420"
        )
        result = self.load(self.laptop())
        self.assertEqual(result.products_created, 0)
        self.assertEqual(result.variants_created, 1)

    def test_existing_product_with_other_warranty_rejected(self):
        Product.objects.create(
            category=self.laptops,
            brand="Dell",
            model_name="Latitude 5420",
            warranty_months=12,
        )
        errors = self.errors_of(self.laptop(warranty=6))
        self.assertIn("ردیف 2", errors[0])

    def test_existing_product_with_other_tracking_rejected(self):
        Product.objects.create(
            category=self.laptops, brand="Dell", model_name="Latitude 5420"
        )
        self.errors_of(self.laptop(tracking="تعدادی"))


class CatalogImportErrorTests(ImportBase):
    def test_unknown_category(self):
        errors = self.errors_of(self.laptop(category="Phone"))
        self.assertIn("ردیف 2", errors[0])
        self.assertIn("Phone", errors[0])
        self.assertEqual(Product.objects.count(), 0)

    def test_inactive_category(self):
        Category.objects.filter(pk=self.laptops.pk).update(is_active=False)
        self.errors_of(self.laptop())

    def test_missing_model_or_category(self):
        for field in ["model", "category"]:
            with self.subTest(field=field):
                self.errors_of(self.laptop(**{field: None}))

    def test_invalid_attribute_values(self):
        for overrides in [{"cpu": "i9"}, {"ram": "abc"}, {"ram": True}]:
            with self.subTest(overrides=overrides):
                self.errors_of(self.laptop(**overrides))

    def test_negative_or_long_price_rejected(self):
        for price in [-5, "10.555", "abc"]:
            with self.subTest(price=price):
                self.errors_of(self.laptop(price=price))

    def test_all_row_errors_are_reported_together(self):
        errors = self.errors_of(
            self.laptop(cpu="i9"), self.laptop(category="Phone", model="X")
        )
        self.assertEqual(len(errors), 2)
        self.assertIn("ردیف 2", errors[0])
        self.assertIn("ردیف 3", errors[1])

    def test_good_row_is_rolled_back_when_another_row_fails(self):
        errors = self.errors_of(self.laptop(), self.laptop(model="Y", cpu="i9"))
        self.assertIn("ردیف 3", errors[0])
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(Variant.objects.count(), 0)

    def test_unknown_column(self):
        errors = self.errors_of(self.laptop(), header=[*HEADER, "ستون عجیب"])
        self.assertIn("ستون عجیب", errors[0])

    def test_unknown_attribute_column(self):
        errors = self.errors_of(header=[*HEADER, "هارد (hdd)"])
        self.assertIn("هارد (hdd)", errors[0])

    def test_inactive_attribute_column_is_unknown(self):
        AttributeDefinition.objects.filter(key="ram").update(is_active=False)
        self.errors_of(header=HEADER)

    def test_duplicate_column(self):
        errors = self.errors_of(header=[*HEADER, HEADERS["brand"]])
        self.assertIn("تکراری", errors[0])

    def test_required_columns(self):
        errors = self.errors_of(header=[HEADERS["brand"]])
        self.assertEqual(len(errors), 2)

    def test_missing_sheet(self):
        with self.assertRaises(ImportFailed):
            import_workbook(workbook_file(HEADER, sheet_name="Sheet1"))

    def test_not_an_excel_file(self):
        with self.assertRaises(ImportFailed):
            import_workbook(BytesIO(b"this is not an excel file"))

    def test_too_many_rows(self):
        with patch("data_import.services.MAX_ROWS", 1):
            self.errors_of(self.laptop(), self.laptop(ram=8))


class PurchaseImportTests(ImportBase):
    def test_creates_draft_purchase_with_line(self):
        result = self.load(self.buy())
        self.assertEqual(result.purchases_created, 1)
        self.assertEqual(result.lines_created, 1)
        purchase = Purchase.objects.get()
        self.assertEqual(purchase.supplier, self.supplier)
        self.assertEqual(purchase.date, date(2026, 10, 5))
        self.assertEqual(purchase.invoice_no, "A1")
        self.assertEqual(purchase.currency, "IRT")
        self.assertEqual(purchase.exchange_rate, Decimal("1"))
        self.assertEqual(purchase.status, Purchase.Status.DRAFT)
        line = PurchaseLine.objects.get()
        self.assertEqual(line.variant, Variant.objects.get())
        self.assertEqual(line.qty, 2)
        self.assertEqual(line.unit_price, Decimal("1500000"))

    def test_import_never_creates_units_or_ledger_entries(self):
        self.load(self.buy())
        self.assertEqual(Unit.objects.count(), 0)
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_date_formats(self):
        expected = date(2026, 10, 5)
        jalali = jdatetime.date(1405, 7, 13).togregorian()
        cases = [
            ("2026-10-05", expected),
            ("2026/10/05", expected),
            ("۲۰۲۶-۱۰-۰۵", expected),
            (datetime(2026, 10, 5), expected),
            ("1405/07/13", jalali),
            ("۱۴۰۵/۰۷/۱۳", jalali),
        ]
        for index, (value, wanted) in enumerate(cases):
            with self.subTest(value=value):
                self.load(
                    self.buy(
                        model=f"M{index}",
                        purchase_date=value,
                        invoice_no=f"INV{index}",
                    )
                )
                purchase = Purchase.objects.get(invoice_no=f"INV{index}")
                self.assertEqual(purchase.date, wanted)

    def test_invalid_dates_rejected(self):
        for value in ["yesterday", "13/13/2026", "2026-13-40", "1405/13/01"]:
            with self.subTest(value=value):
                self.errors_of(self.buy(purchase_date=value))

    def test_rows_with_same_header_share_one_purchase(self):
        result = self.load(self.buy(), self.buy(ram=8))
        self.assertEqual(result.purchases_created, 1)
        self.assertEqual(result.lines_created, 2)
        self.assertEqual(Purchase.objects.get().lines.count(), 2)

    def test_different_invoice_numbers_make_different_purchases(self):
        result = self.load(self.buy(), self.buy(ram=8, invoice_no="A2"))
        self.assertEqual(result.purchases_created, 2)

    def test_same_invoice_with_other_date_rejected(self):
        self.errors_of(self.buy(), self.buy(ram=8, purchase_date="2026-10-06"))

    def test_purchases_without_invoice_number_are_grouped_by_other_fields(self):
        result = self.load(self.buy(invoice_no=None), self.buy(ram=8, invoice_no=None))
        self.assertEqual(result.purchases_created, 1)

    def test_foreign_currency_purchase(self):
        self.load(self.buy(currency="usd", rate="275000", cost=10.5, invoice_no="U1"))
        purchase = Purchase.objects.get()
        self.assertEqual(purchase.currency, "USD")
        self.assertEqual(purchase.exchange_rate, Decimal("275000"))
        self.assertEqual(PurchaseLine.objects.get().unit_price, Decimal("10.5"))

    def test_foreign_currency_requires_rate(self):
        self.errors_of(self.buy(currency="USD", rate=None))

    def test_base_currency_with_other_rate_rejected(self):
        self.errors_of(self.buy(currency="IRT", rate=2))

    def test_unknown_currency_rejected(self):
        self.errors_of(self.buy(currency="XYZ", rate=1))

    def test_unknown_supplier(self):
        self.errors_of(self.buy(supplier="Nobody"))

    def test_party_without_supplier_role_rejected(self):
        self.errors_of(self.buy(supplier="Customer B"))

    def test_required_purchase_columns(self):
        for field in ["supplier", "purchase_date", "qty", "cost"]:
            with self.subTest(field=field):
                errors = self.errors_of(self.buy(**{field: None}))
                self.assertIn(HEADERS[field], errors[0])

    def test_invalid_quantities(self):
        for value in [0, -1, 1.5, "abc"]:
            with self.subTest(value=value):
                self.errors_of(self.buy(qty=value))

    def test_invalid_costs(self):
        for value in [-1, "10.555", "abc"]:
            with self.subTest(value=value):
                self.errors_of(self.buy(cost=value))

    def test_existing_invoice_number_rejected(self):
        Purchase.objects.create(
            supplier=self.supplier, date=date(2026, 9, 1), invoice_no="A1"
        )
        errors = self.errors_of(self.buy())
        self.assertIn("A1", errors[0])

    def test_quantity_tracked_product_can_be_bought(self):
        self.load(self.buy(tracking="تعدادی", ram=None, cpu=None))
        line = PurchaseLine.objects.get()
        self.assertEqual(line.variant.product.tracking_type, Product.Tracking.QUANTITY)
        self.assertEqual(Purchase.objects.get().status, Purchase.Status.DRAFT)
        self.assertEqual(StockMovement.objects.count(), 0)

    def test_imported_quantity_purchase_confirms_into_stock(self):
        self.load(self.buy(tracking="تعدادی", ram=None, cpu=None))
        confirm_purchase(Purchase.objects.get())
        variant = Variant.objects.get()
        self.assertEqual(stock_on_hand(variant), 2)
        self.assertEqual(Unit.objects.count(), 0)

    def test_date_in_closed_period_rejected(self):
        Period.objects.create(
            name="october",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 30),
            status=Period.Status.CLOSED,
        )
        self.errors_of(self.buy())

    def test_failed_row_rolls_back_the_purchase(self):
        self.errors_of(self.buy(), self.buy(model="Other", cost=-1))
        self.assertEqual(Purchase.objects.count(), 0)
        self.assertEqual(PurchaseLine.objects.count(), 0)
        self.assertEqual(Product.objects.count(), 0)

    def test_imported_purchase_can_be_confirmed(self):
        self.load(self.buy())
        purchase = Purchase.objects.get()
        units = confirm_purchase(purchase)
        self.assertEqual(len(units), 2)
        self.assertEqual(Unit.objects.count(), 2)
        entry = LedgerEntry.objects.get()
        self.assertEqual(entry.party, self.supplier)
        self.assertEqual(entry.amount, Decimal("-3000000"))


class TemplateTests(ImportBase):
    def open(self):
        return load_workbook(BytesIO(build_template()))

    def test_sheets(self):
        self.assertEqual(self.open().sheetnames, [SHEET_NAME, GUIDE_NAME])

    def test_headers_contain_fixed_and_attribute_columns(self):
        sheet = self.open()[SHEET_NAME]
        headers = [cell.value for cell in sheet[1]]
        fixed = list(HEADERS.values())
        self.assertEqual(headers[: len(fixed)], fixed)
        self.assertEqual(set(headers[len(fixed) :]), {RAM_HEADER, CPU_HEADER})

    def test_inactive_attributes_are_left_out(self):
        AttributeDefinition.objects.filter(key="cpu").update(is_active=False)
        sheet = self.open()[SHEET_NAME]
        headers = [cell.value for cell in sheet[1]]
        self.assertIn(RAM_HEADER, headers)
        self.assertNotIn(CPU_HEADER, headers)

    def test_data_sheet_has_no_sample_rows(self):
        sheet = self.open()[SHEET_NAME]
        self.assertEqual(sheet.max_row, 1)

    def test_tracking_column_has_a_dropdown(self):
        sheet = self.open()[SHEET_NAME]
        validations = sheet.data_validations.dataValidation
        self.assertEqual(len(validations), 1)
        self.assertIn("تعدادی", validations[0].formula1)

    def test_guide_lists_categories_and_attributes(self):
        guide = self.open()[GUIDE_NAME]
        values = {cell.value for sheet_row in guide.iter_rows() for cell in sheet_row}
        self.assertIn("Laptop", values)
        self.assertIn(RAM_HEADER, values)
        self.assertIn("i5، i7", values)

    def test_empty_template_imports_cleanly(self):
        result = import_workbook(BytesIO(build_template()))
        self.assertEqual(result.products_created, 0)


class ViewTests(ImportBase):
    def setUp(self):
        super().setUp()
        self.admin = get_user_model().objects.create_superuser(
            username="admin", password="x12345678"
        )
        self.import_url = reverse("data_import:import")
        self.template_url = reverse("data_import:template")

    def upload(self, buffer):
        upload = SimpleUploadedFile("products.xlsx", buffer.getvalue())
        return self.client.post(self.import_url, {"file": upload})

    def test_anonymous_users_are_redirected_to_login(self):
        for url in [self.import_url, self.template_url]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_users_without_permission_get_403_even_when_not_staff(self):
        get_user_model().objects.create_user(username="u", password="x12345678")
        self.client.login(username="u", password="x12345678")
        self.assertEqual(self.client.get(self.import_url).status_code, 403)

    def test_non_staff_user_with_permission_is_allowed(self):
        user = get_user_model().objects.create_user(username="n", password="x12345678")
        user.user_permissions.add(
            Permission.objects.get(
                codename="add_product", content_type__app_label="catalog"
            )
        )
        self.client.login(username="n", password="x12345678")
        self.assertEqual(self.client.get(self.import_url).status_code, 200)

    def test_import_page_shows_the_navigation_menu(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.import_url)
        labels = [item["label"] for item in response.context["menu"]]
        self.assertIn("ورود از اکسل", labels)
        active = [item["label"] for item in response.context["menu"] if item["active"]]
        self.assertEqual(active, ["ورود از اکسل"])

    def test_staff_without_permission_gets_403(self):
        get_user_model().objects.create_user(
            username="s", password="x12345678", is_staff=True
        )
        self.client.login(username="s", password="x12345678")
        self.assertEqual(self.client.get(self.import_url).status_code, 403)
        self.assertEqual(self.client.get(self.template_url).status_code, 403)

    def test_staff_with_add_product_permission_allowed(self):
        user = get_user_model().objects.create_user(
            username="s", password="x12345678", is_staff=True
        )
        user.user_permissions.add(
            Permission.objects.get(
                codename="add_product", content_type__app_label="catalog"
            )
        )
        self.client.login(username="s", password="x12345678")
        self.assertEqual(self.client.get(self.import_url).status_code, 200)

    def test_page_is_shown(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.import_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.template_url)
        self.assertEqual(response.context["errors"], [])
        self.assertIsNone(response.context["result"])

    def test_template_download(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.template_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        self.assertIn("attachment", response["Content-Disposition"])
        workbook = load_workbook(BytesIO(response.content))
        self.assertIn(SHEET_NAME, workbook.sheetnames)

    def test_valid_upload_imports(self):
        self.client.force_login(self.admin)
        response = self.upload(workbook_file(HEADER, self.laptop()))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["result"].variants_created, 1)
        self.assertEqual(response.context["errors"], [])
        self.assertEqual(Variant.objects.count(), 1)

    def test_invalid_upload_shows_errors_and_saves_nothing(self):
        self.client.force_login(self.admin)
        response = self.upload(workbook_file(HEADER, self.laptop(cpu="i9")))
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["result"])
        self.assertIn("ردیف 2", response.context["errors"][0])
        self.assertEqual(Product.objects.count(), 0)

    def test_garbage_file_shows_error(self):
        self.client.force_login(self.admin)
        upload = SimpleUploadedFile("products.xlsx", b"garbage")
        response = self.client.post(self.import_url, {"file": upload})
        self.assertTrue(response.context["errors"])

    def test_post_without_file(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.import_url, {})
        self.assertTrue(response.context["errors"])

    def test_oversized_file_rejected(self):
        self.client.force_login(self.admin)
        with patch("data_import.views.MAX_UPLOAD_BYTES", 10):
            response = self.upload(workbook_file(HEADER, self.laptop()))
        self.assertTrue(response.context["errors"])
        self.assertEqual(Product.objects.count(), 0)

    def test_product_admin_has_import_link(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:catalog_product_changelist"))
        self.assertContains(response, self.import_url)
