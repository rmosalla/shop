"""ورود کالا و فاکتور خرید پیش‌نویس از فایل اکسل."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO

import jdatetime
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from catalog.models import AttributeDefinition, Category, Product, Variant
from core.models import Party, get_base_currency_code
from purchasing.models import Purchase, PurchaseLine

SHEET_NAME = "کالاها"
GUIDE_NAME = "راهنما"
MAX_ROWS = 2000

HEADERS = {
    "category": "دسته‌بندی",
    "brand": "برند",
    "model": "مدل",
    "part_number": "پارت‌نامبر",
    "tracking": "نوع ردیابی",
    "warranty": "گارانتی (ماه)",
    "price": "قیمت فروش",
    "supplier": "تأمین‌کننده",
    "purchase_date": "تاریخ خرید",
    "invoice_no": "شماره فاکتور",
    "currency": "ارز",
    "rate": "نرخ ارز",
    "qty": "تعداد",
    "cost": "قیمت خرید واحد",
}
PURCHASE_FIELDS = (
    "supplier",
    "purchase_date",
    "invoice_no",
    "currency",
    "rate",
    "qty",
    "cost",
)
REQUIRED_HEADERS = ("category", "model")
REQUIRED_FOR_PURCHASE = ("supplier", "purchase_date", "qty", "cost")

TRACKING_SERIAL = "سریال‌دار"
TRACKING_QUANTITY = "تعدادی"

GUIDE_LINES = (
    "راهنمای پر کردن فایل",
    "هر ردیف یک کانفیگ کالاست و ردیف‌های خالی نادیده گرفته می‌شوند.",
    "دسته‌بندی باید از قبل تعریف شده باشد؛ فهرستش پایین همین برگه است.",
    "کالا یا کانفیگ تکراری دوباره ساخته نمی‌شود؛ فقط قیمت فروش به‌روز می‌شود.",
    "برای ثبت خرید، ستون‌های «تأمین‌کننده» تا «قیمت خرید واحد» را پر کنید.",
    "فاکتور خرید به‌صورت پیش‌نویس ساخته می‌شود و باید در برنامه ثبت شود.",
    "تاریخ را میلادی یا شمسی بنویسید؛ مثل 2026-10-05 یا 1405/07/13.",
    "اگر ارز خالی باشد، ارز پایه در نظر گرفته می‌شود و نرخ آن ۱ است.",
    "برای ارز دیگر، نرخ ارز (قیمت هر واحد به ارز پایه) را بنویسید.",
)

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_LETTERS = str.maketrans({"ي": "ی", "ك": "ک"})
_ATTRIBUTE_HEADER = re.compile(r"\(([a-z][a-z0-9_]*)\)\s*$")


class ImportFailed(Exception):
    """ورود فایل ناموفق بود؛ هیچ داده‌ای ذخیره نشده است."""

    def __init__(self, errors):
        super().__init__("؛ ".join(errors))
        self.errors = list(errors)


@dataclass
class ImportResult:
    products_created: int = 0
    variants_created: int = 0
    prices_updated: int = 0
    purchases_created: int = 0
    lines_created: int = 0
    purchase_ids: list = field(default_factory=list)


def _norm(text):
    """متن را برای مقایسه یکدست می‌کند (بدون فاصله و نیم‌فاصله)."""
    return re.sub(r"[\s\u200c]", "", str(text)).translate(_LETTERS).lower()


def _text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _parse_decimal(value, label):
    if _text(value) == "":
        return None
    if isinstance(value, bool):
        raise ValidationError(f"«{label}» باید عدد باشد.")
    if isinstance(value, (int, float)):
        text = str(value)
    else:
        text = re.sub(r"[,\u060c\u066c\s]", "", str(value).translate(_DIGITS))
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValidationError(f"«{label}» باید عدد باشد.") from None
    if not number.is_finite():
        raise ValidationError(f"«{label}» باید عدد باشد.")
    return number


def _parse_date(value, label):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parts = re.split(r"[-/.]", _text(value).translate(_DIGITS))
    valid = len(parts) == 3 and len(parts[0]) == 4
    if not valid or not all(part.isdigit() for part in parts):
        raise ValidationError(f"«{label}» معتبر نیست (مثل 2026-10-05 یا 1405/07/13).")
    year, month, day = (int(part) for part in parts)
    try:
        if year < 1700:
            return jdatetime.date(year, month, day).togregorian()
        return date(year, month, day)
    except ValueError:
        raise ValidationError(f"«{label}» معتبر نیست.") from None


def _parse_whole(value, label, minimum):
    number = _parse_decimal(value, label)
    if number is None or number != number.to_integral_value() or number < minimum:
        raise ValidationError(f"«{label}» باید عدد صحیح و حداقل {minimum} باشد.")
    return int(number)


_TRACKING_WORDS = {
    _norm(word): value
    for word, value in (
        (TRACKING_SERIAL, Product.Tracking.SERIALIZED),
        ("serialized", Product.Tracking.SERIALIZED),
        (TRACKING_QUANTITY, Product.Tracking.QUANTITY),
        ("quantity", Product.Tracking.QUANTITY),
    )
}


def _parse_tracking(value):
    text = _text(value)
    if not text:
        return None
    tracking = _TRACKING_WORDS.get(_norm(text))
    if tracking is None:
        raise ValidationError(
            f"«{HEADERS['tracking']}» باید «{TRACKING_SERIAL}» "
            f"یا «{TRACKING_QUANTITY}» باشد."
        )
    return tracking


def _attribute_value(definition, raw):
    if definition.value_type == AttributeDefinition.ValueType.NUMBER:
        number = _parse_decimal(raw, definition.label)
        if number == number.to_integral_value():
            return int(number)
        return float(number)
    return _text(raw)


def _collect_attributes(raw_attributes, definitions):
    attributes = {}
    for key, raw in raw_attributes.items():
        if _text(raw) == "":
            continue
        attributes[key] = _attribute_value(definitions[key], raw)
    return attributes


def _identify_column(text, fixed_by_header, definitions):
    name = fixed_by_header.get(_norm(text))
    if name is not None:
        return ("fixed", name)
    match = _ATTRIBUTE_HEADER.search(text)
    if match and match.group(1) in definitions:
        return ("attr", match.group(1))
    return None


def _read_columns(header_row, definitions):
    fixed_by_header = {_norm(label): name for name, label in HEADERS.items()}
    columns = {}
    errors = []
    seen = set()
    for index, header in enumerate(header_row):
        text = _text(header)
        if not text:
            continue
        column = _identify_column(text, fixed_by_header, definitions)
        if column is None:
            errors.append(f"ستون ناشناخته: «{text}»")
        elif column in seen:
            errors.append(f"ستون تکراری: «{text}»")
        else:
            seen.add(column)
            columns[index] = column
    for name in REQUIRED_HEADERS:
        if ("fixed", name) not in seen:
            errors.append(f"ستون «{HEADERS[name]}» در فایل نیست.")
    if errors:
        raise ImportFailed(errors)
    return columns


def _split_row(row, columns):
    data = {}
    attributes = {}
    for index, (kind, name) in columns.items():
        value = row[index] if index < len(row) else None
        if kind == "fixed":
            data[name] = value
        else:
            attributes[name] = value
    return data, attributes


def _open_sheet(file):
    try:
        workbook = load_workbook(file, data_only=True)
    except Exception as error:
        raise ImportFailed(
            ["فایل اکسل معتبر نیست (فقط فرمت xlsx پشتیبانی می‌شود)."]
        ) from error
    if SHEET_NAME not in workbook.sheetnames:
        raise ImportFailed([f"برگه‌ای به نام «{SHEET_NAME}» در فایل نیست."])
    return workbook[SHEET_NAME]


def _ensure_same_product(product, part_number, tracking, warranty):
    differences = []
    if tracking is not None and tracking != product.tracking_type:
        differences.append(HEADERS["tracking"])
    if part_number and part_number != product.part_number:
        differences.append(HEADERS["part_number"])
    if warranty is not None and warranty != product.warranty_months:
        differences.append(HEADERS["warranty"])
    if differences:
        raise ValidationError(
            "کالا از قبل با مشخصات دیگری ثبت شده است ("
            + "، ".join(differences)
            + "). برای تغییر آن، کالا را در برنامه ویرایش کنید."
        )


def _get_or_create_product(data, result):
    category_name = _text(data.get("category"))
    model_name = _text(data.get("model"))
    if not category_name:
        raise ValidationError("دسته‌بندی خالی است.")
    if not model_name:
        raise ValidationError("مدل خالی است.")
    category = Category.objects.filter(name=category_name, is_active=True).first()
    if category is None:
        raise ValidationError(f"دسته‌بندی «{category_name}» تعریف نشده یا غیرفعال است.")
    brand = _text(data.get("brand"))
    part_number = _text(data.get("part_number"))
    tracking = _parse_tracking(data.get("tracking"))
    warranty = (
        _parse_whole(data.get("warranty"), HEADERS["warranty"], 0)
        if (_text(data.get("warranty")) != "")
        else None
    )
    product = Product.objects.filter(
        category=category, brand=brand, model_name=model_name
    ).first()
    if product is None:
        product = Product(
            category=category,
            brand=brand,
            model_name=model_name,
            part_number=part_number,
            tracking_type=tracking or Product.Tracking.SERIALIZED,
            warranty_months=warranty or 0,
        )
        product.full_clean()
        product.save()
        result.products_created += 1
    _ensure_same_product(product, part_number, tracking, warranty)
    return product


def _get_or_create_variant(product, attributes, price, result):
    candidate = Variant(product=product, attributes=attributes)
    key = candidate._build_attributes_key()
    variant = Variant.objects.filter(product=product, attributes_key=key).first()
    if variant is None:
        candidate.default_price_base = price if price is not None else Decimal("0")
        candidate.full_clean()
        candidate.save()
        result.variants_created += 1
        return candidate
    if price is not None and variant.default_price_base != price:
        variant.default_price_base = price
        variant.full_clean()
        variant.save()
        result.prices_updated += 1
    return variant


def _has_purchase_data(data):
    return any(_text(data.get(name)) != "" for name in PURCHASE_FIELDS)


def _find_supplier(name):
    supplier = Party.objects.filter(name=name, is_supplier=True).first()
    if supplier is None:
        raise ValidationError(f"تأمین‌کننده‌ای با نام «{name}» پیدا نشد.")
    return supplier


def _parse_rate(value, currency, base_currency):
    rate = _parse_decimal(value, HEADERS["rate"])
    if rate is not None:
        return rate
    if currency != base_currency:
        raise ValidationError("برای ارز غیر از ارز پایه، نرخ ارز لازم است.")
    return Decimal("1")


def _get_or_create_purchase(result, header):
    supplier, purchase_date, invoice_no, currency, rate = header
    if result.purchase_ids:
        existing = Purchase.objects.filter(
            pk__in=result.purchase_ids,
            supplier=supplier,
            date=purchase_date,
            invoice_no=invoice_no,
            currency=currency,
            exchange_rate=rate,
        ).first()
        if existing is not None:
            return existing
    if (
        invoice_no
        and Purchase.objects.filter(supplier=supplier, invoice_no=invoice_no).exists()
    ):
        raise ValidationError(
            f"فاکتور شماره «{invoice_no}» از «{supplier.name}» قبلاً ثبت شده است."
        )
    purchase = Purchase(
        supplier=supplier,
        date=purchase_date,
        invoice_no=invoice_no,
        currency=currency,
        exchange_rate=rate,
    )
    purchase.full_clean()
    purchase.save()
    result.purchase_ids.append(purchase.pk)
    result.purchases_created += 1
    return purchase


def _add_purchase_line(data, product, variant, result, base_currency):
    missing = [
        HEADERS[name] for name in REQUIRED_FOR_PURCHASE if _text(data.get(name)) == ""
    ]
    if missing:
        raise ValidationError(
            "برای ثبت خرید، این ستون‌ها لازم‌اند: " + "، ".join(missing)
        )
    # if product.tracking_type != Product.Tracking.SERIALIZED:
    #     raise ValidationError("خرید کالای تعدادی هنوز پشتیبانی نمی‌شود.")
    supplier = _find_supplier(_text(data.get("supplier")))
    purchase_date = _parse_date(data.get("purchase_date"), HEADERS["purchase_date"])
    qty = _parse_whole(data.get("qty"), HEADERS["qty"], 1)
    unit_price = _parse_decimal(data.get("cost"), HEADERS["cost"])
    currency = _text(data.get("currency")).upper() or base_currency
    rate = _parse_rate(data.get("rate"), currency, base_currency)
    invoice_no = _text(data.get("invoice_no"))
    purchase = _get_or_create_purchase(
        result, (supplier, purchase_date, invoice_no, currency, rate)
    )
    line = PurchaseLine(
        purchase=purchase, variant=variant, qty=qty, unit_price=unit_price
    )
    line.full_clean()
    line.save()
    result.lines_created += 1


def _import_row(data, raw_attributes, definitions, result, base_currency):
    product = _get_or_create_product(data, result)
    attributes = _collect_attributes(raw_attributes, definitions)
    price = _parse_decimal(data.get("price"), HEADERS["price"])
    variant = _get_or_create_variant(product, attributes, price, result)
    if _has_purchase_data(data):
        _add_purchase_line(data, product, variant, result, base_currency)


def import_workbook(file):
    """فایل اکسل را وارد می‌کند. در صورت هر خطا هیچ‌چیز ذخیره نمی‌شود."""
    sheet = _open_sheet(file)
    definitions = {d.key: d for d in AttributeDefinition.objects.filter(is_active=True)}
    header_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if header_row is None:
        raise ImportFailed(["فایل خالی است."])
    columns = _read_columns(header_row, definitions)
    rows = [
        (number, row)
        for number, row in enumerate(
            sheet.iter_rows(min_row=2, values_only=True), start=2
        )
        if any(_text(cell) != "" for cell in row)
    ]
    if len(rows) > MAX_ROWS:
        raise ImportFailed([f"تعداد ردیف‌ها بیشتر از {MAX_ROWS} است."])
    result = ImportResult()
    errors = []
    base_currency = get_base_currency_code()
    with transaction.atomic():
        for number, row in rows:
            data, raw_attributes = _split_row(row, columns)
            try:
                with transaction.atomic():
                    _import_row(
                        data, raw_attributes, definitions, result, base_currency
                    )
            except ValidationError as error:
                errors.append(f"ردیف {number}: {' '.join(error.messages)}")
            except IntegrityError:
                errors.append(f"ردیف {number}: ذخیره‌سازی ناموفق بود.")
        if errors:
            raise ImportFailed(errors)
    return result


def _fill_guide(sheet, definitions):
    sheet.sheet_view.rightToLeft = True
    sheet.column_dimensions["A"].width = 40
    for line in GUIDE_LINES:
        sheet.append([line])
    sheet["A1"].font = Font(bold=True)
    sheet.append([])
    sheet.append(["دسته‌بندی‌های موجود"])
    sheet.cell(row=sheet.max_row, column=1).font = Font(bold=True)
    for category in Category.objects.filter(is_active=True).order_by("name"):
        sheet.append([category.name])
    sheet.append([])
    sheet.append(["مشخصه‌های موجود"])
    sheet.cell(row=sheet.max_row, column=1).font = Font(bold=True)
    sheet.append(["ستون", "نوع", "واحد", "گزینه‌های مجاز"])
    for definition in definitions:
        sheet.append(
            [
                f"{definition.label} ({definition.key})",
                definition.get_value_type_display(),
                definition.unit,
                "، ".join(str(choice) for choice in (definition.choices or [])),
            ]
        )


def build_template():
    """فایل نمونه‌ی اکسل را از روی مشخصه‌های فعال می‌سازد (خروجی: bytes)."""
    definitions = list(
        AttributeDefinition.objects.filter(is_active=True).order_by("label")
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SHEET_NAME
    sheet.sheet_view.rightToLeft = True
    headers = list(HEADERS.values())
    headers += [f"{d.label} ({d.key})" for d in definitions]
    sheet.append(headers)
    for index, cell in enumerate(sheet[1], start=1):
        cell.font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(index)].width = 18
    sheet.freeze_panes = "A2"
    column = get_column_letter(list(HEADERS).index("tracking") + 1)
    validation = DataValidation(
        type="list",
        formula1=f'"{TRACKING_SERIAL},{TRACKING_QUANTITY}"',
        allow_blank=True,
    )
    sheet.add_data_validation(validation)
    validation.add(f"{column}2:{column}{MAX_ROWS + 1}")
    _fill_guide(workbook.create_sheet(GUIDE_NAME), definitions)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
