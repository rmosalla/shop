from datetime import datetime

import jdatetime
from django import template
from django.utils import timezone

from core.models import format_base

register = template.Library()


@register.filter
def money(value):
    """مبلغ به ارز پایه با جداکننده‌ی هزارگان و اعشار همان ارز."""
    if value is None or value == "":
        return "-"
    return format_base(value)


@register.filter
def jdate(value):
    """تاریخ میلادی را به شمسی (مثل 1405/07/13) تبدیل می‌کند."""
    if not value:
        return ""
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        value = value.date()
    return jdatetime.date.fromgregorian(date=value).strftime("%Y/%m/%d")
