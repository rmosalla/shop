import re
from datetime import date, datetime

import jdatetime
from django import forms
from django.core.exceptions import ValidationError

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


class JalaliDateField(forms.DateField):
    """تاریخ را شمسی (یا میلادی) می‌پذیرد و شمسی نشان می‌دهد."""

    widget = forms.TextInput(attrs={"placeholder": "1405/07/13", "dir": "ltr"})
    default_error_messages = {"invalid": "تاریخ معتبر نیست (مثل 1405/07/13)."}

    def to_python(self, value):
        if value in self.empty_values:
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        parts = re.split(r"[-/.]", str(value).strip().translate(_DIGITS))
        valid = len(parts) == 3 and len(parts[0]) == 4
        if not valid or not all(part.isdigit() for part in parts):
            raise ValidationError(self.error_messages["invalid"], code="invalid")
        year, month, day = (int(part) for part in parts)
        try:
            if year < 1700:
                return jdatetime.date(year, month, day).togregorian()
            return date(year, month, day)
        except ValueError:
            raise ValidationError(
                self.error_messages["invalid"], code="invalid"
            ) from None

    def prepare_value(self, value):
        if isinstance(value, datetime):
            value = value.date()
        if isinstance(value, date):
            return jdatetime.date.fromgregorian(date=value).strftime("%Y/%m/%d")
        return value
