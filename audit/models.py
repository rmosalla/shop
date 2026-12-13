from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class AuditEntry(models.Model):
    class Action(models.TextChoices):
        CREATE = "create", "ایجاد"
        UPDATE = "update", "ویرایش"
        DELETE = "delete", "حذف"
        LOGIN = "login", "ورود"
        LOGOUT = "logout", "خروج"
        LOGIN_FAILED = "login_failed", "ورود ناموفق"

    at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="زمان")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="کاربر",
    )
    username = models.CharField(max_length=150, blank=True, verbose_name="نام کاربری")
    ip = models.GenericIPAddressField(null=True, blank=True, verbose_name="IP")
    action = models.CharField(
        max_length=15, choices=Action.choices, verbose_name="عملیات"
    )
    model = models.CharField(
        max_length=100, blank=True, db_index=True, verbose_name="مدل"
    )
    object_id = models.CharField(
        max_length=50, blank=True, db_index=True, verbose_name="شناسه"
    )
    object_repr = models.CharField(max_length=300, blank=True, verbose_name="شرح رکورد")
    changes = models.JSONField(default=dict, blank=True, verbose_name="تغییرات")

    class Meta:
        ordering = ("-at", "-id")
        verbose_name = "رویداد حسابرسی"
        verbose_name_plural = "گزارش حسابرسی"

    def __str__(self):
        return f"{self.get_action_display()} {self.model} {self.object_id}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("رویداد حسابرسی قابل ویرایش نیست.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("رویداد حسابرسی قابل حذف نیست.")
