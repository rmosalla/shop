from django.contrib import admin

from .models import AttributeDefinition, Category, Product, Variant


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "parent",
    )
    list_filter = ("is_active",)
    search_fields = ("name", "parent__name")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        "model_name",
        "category",
        "brand",
        "part_number",
        "tracking_type",
        "warranty_months",
        "is_active",
    )
    list_filter = ("tracking_type", "category", "is_active")
    search_fields = ("model_name", "category__name", "brand", "part_number")


@admin.register(Variant)
class VariantAdmin(admin.ModelAdmin):
    list_display = (
        "product",
        "sku",
        "default_price_base",
        "is_active",
    )
    search_fields = (
        "sku",
        "product__model_name",
    )
    list_filter = ("is_active",)

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.has_documents():
            return ("sku", "product", "attributes")
        return ("sku",)

    def get_list_display(self, request):
        columns = (*super().get_list_display(request), "stock_display")
        if request.user.has_perm("inventory.view_unit_cost"):
            columns = (*columns, "average_cost_display")
        return columns

    @admin.display(description="موجودی")
    def stock_display(self, obj):
        from inventory.stock import available_qty

        return available_qty(obj)

    @admin.display(description="میانگین بهای خرید")
    def average_cost_display(self, obj):
        from core.models import format_base
        from inventory.stock import average_cost

        cost = average_cost(obj)
        return "-" if cost is None else format_base(cost)


@admin.register(AttributeDefinition)
class AttributeDefinitionAdmin(admin.ModelAdmin):
    list_display = (
        "label",
        "key",
        "value_type",
        "unit",
        "is_active",
    )
    list_filter = (
        "value_type",
        "is_active",
    )
    search_fields = (
        "key",
        "label",
    )
    filter_horizontal = ("categories",)
