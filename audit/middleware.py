from . import context


class CurrentUserMiddleware:
    """کاربر و نشانی IP درخواست جاری را برای گزارش حسابرسی نگه می‌دارد."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        ip = forwarded.split(",")[0].strip() or request.META.get("REMOTE_ADDR")
        tokens = context.set_context(getattr(request, "user", None), ip)
        try:
            return self.get_response(request)
        finally:
            context.reset_context(tokens)
