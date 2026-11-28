from decimal import Decimal

from rest_framework import serializers

from .models import Cart, CartItem, Order, OrderItem, OrderStatus


class CartItemSerializer(serializers.ModelSerializer):
    menu_item_name = serializers.CharField(source="menu_item.name", read_only=True)
    unit_price = serializers.SerializerMethodField()
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = CartItem
        fields = [
            "id",
            "menu_item",
            "menu_item_name",
            "unit_price",
            "quantity",
            "selected_choices",
            "line_total",
        ]

    def _compute_unit_price(self, obj: CartItem) -> Decimal:
        base = Decimal(str(obj.menu_item.price))
        extra = sum(
            (Decimal(str(choice.get("extra_price", "0.00"))) for choice in (obj.selected_choices or []) if isinstance(choice, dict)),
            Decimal("0.00"),
        )
        return (base + extra).quantize(Decimal("0.01"))

    def get_unit_price(self, obj: CartItem) -> str:
        return f"{self._compute_unit_price(obj):.2f}"

    def get_line_total(self, obj: CartItem) -> str:
        total = (self._compute_unit_price(obj) * obj.quantity).quantize(Decimal("0.01"))
        return f"{total:.2f}"


class CartSerializer(serializers.ModelSerializer):
    canteen_name = serializers.SerializerMethodField()
    items = CartItemSerializer(many=True, read_only=True)
    subtotal = serializers.SerializerMethodField()

    class Meta:
        model = Cart
        fields = [
            "id",
            "user",
            "canteen",
            "canteen_name",
            "items",
            "subtotal",
            "updated_at",
        ]

    def get_canteen_name(self, obj: Cart):
        return obj.canteen.name if obj.canteen else None

    def get_subtotal(self, obj: Cart) -> str:
        total = Decimal("0.00")
        for item in obj.items.all():
            base = Decimal(str(item.menu_item.price))
            extra = sum(
                (Decimal(str(c.get("extra_price", "0.00"))) for c in (item.selected_choices or []) if isinstance(c, dict)),
                Decimal("0.00"),
            )
            total += (base + extra) * item.quantity
        return f"{total.quantize(Decimal('0.01')):.2f}"


class AddCartItemSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(default=1, min_value=1)
    choice_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
    )


class CheckoutSerializer(serializers.Serializer):
    pickup_slot = serializers.DateTimeField(required=False, allow_null=True, default=None)
    special_instructions = serializers.CharField(
        required=False, allow_blank=True, default=""
    )


class OrderItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderItem
        fields = [
            "id",
            "menu_item",
            "item_name_snapshot",
            "unit_price_snapshot",
            "quantity",
            "selected_options_snapshot",
            "line_total",
        ]


class OrderSerializer(serializers.ModelSerializer):
    canteen_name = serializers.CharField(source="canteen.name", read_only=True)
    user_email = serializers.CharField(source="user.email", read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "tenant",
            "canteen",
            "canteen_name",
            "user",
            "user_email",
            "status",
            "subtotal_amount",
            "total_amount",
            "pickup_slot",
            "pickup_token",
            "is_paid",
            "special_instructions",
            "items",
            "created_at",
            "updated_at",
        ]


class OrderStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.choices)


class VerifyPickupSerializer(serializers.Serializer):
    pickup_token = serializers.CharField(max_length=32)
