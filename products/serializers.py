from rest_framework import serializers
from .models import Category, Product


class CategorySerializer(serializers.ModelSerializer):
    """Serialize category data for API requests and responses."""

    class Meta:
        model = Category
        fields = "__all__"
        read_only_fields = ["id", "created_at", "updated_at"]


class ProductSerializer(serializers.ModelSerializer):
    """Serialize product data and validate price and category rules."""

    # Return the actual Cloudinary image URL
    image = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = "__all__"
        read_only_fields = [
            "id",
            "image",
            "created_at",
            "updated_at",
        ]

    def get_image(self, obj) -> str | None:
        """Return the secure Cloudinary image URL."""

        if not obj.image:
            return None

        return obj.image.build_url(secure=True)

    def validate_price(self, value):
        """Ensure the product price is greater than zero."""

        if value <= 0:
            raise serializers.ValidationError(
                "Product price must be greater than zero."
            )

        return value

    def validate(self, attrs):
        """Prevent activating products in inactive categories."""

        category = attrs.get(
            "category",
            self.instance.category if self.instance else None
        )

        is_active = attrs.get(
            "is_active",
            self.instance.is_active if self.instance else True
        )

        if category and not category.is_active and is_active:
            raise serializers.ValidationError(
                "Cannot activate a product in an inactive category."
            )

        return attrs