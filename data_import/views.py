from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render

from .services import ImportFailed, build_template, import_workbook

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _require_permission(request):
    if not request.user.has_perm("catalog.add_product"):
        raise PermissionDenied


@staff_member_required
def import_page(request):
    _require_permission(request)
    context = {"errors": [], "result": None}
    if request.method == "POST":
        upload = request.FILES.get("file")
        if upload is None:
            context["errors"] = ["فایلی انتخاب نشده است."]
        elif upload.size > MAX_UPLOAD_BYTES:
            context["errors"] = ["حجم فایل بیش از حد مجاز است."]
        else:
            try:
                context["result"] = import_workbook(upload)
            except ImportFailed as failure:
                context["errors"] = failure.errors
    return render(request, "data_import/import.html", context)


@staff_member_required
def download_template(request):
    _require_permission(request)
    response = HttpResponse(build_template(), content_type=XLSX_TYPE)
    response["Content-Disposition"] = 'attachment; filename="products-template.xlsx"'
    return response
