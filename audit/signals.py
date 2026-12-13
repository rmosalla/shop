from django.contrib.auth.signals import (
    user_logged_in,
    user_logged_out,
    user_login_failed,
)
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from . import recorder
from .models import AuditEntry


@receiver(pre_save, dispatch_uid="audit_pre_save")
def on_pre_save(sender, instance, raw=False, **kwargs):
    if raw or not recorder.is_audited(sender) or instance.pk is None:
        return
    recorder.remember(instance)


@receiver(post_save, dispatch_uid="audit_post_save")
def on_post_save(sender, instance, created, raw=False, **kwargs):
    if raw or not recorder.is_audited(sender):
        return
    recorder.record_save(instance, created)


@receiver(post_delete, dispatch_uid="audit_post_delete")
def on_post_delete(sender, instance, **kwargs):
    if not recorder.is_audited(sender):
        return
    recorder.record_delete(instance)


@receiver(user_logged_in, dispatch_uid="audit_login")
def on_login(sender, request, user, **kwargs):
    recorder.record_auth(AuditEntry.Action.LOGIN, user.get_username())


@receiver(user_logged_out, dispatch_uid="audit_logout")
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        recorder.record_auth(AuditEntry.Action.LOGOUT, user.get_username())


@receiver(user_login_failed, dispatch_uid="audit_login_failed")
def on_login_failed(sender, credentials, request=None, **kwargs):
    recorder.record_auth(
        AuditEntry.Action.LOGIN_FAILED, str(credentials.get("username", ""))[:150]
    )
