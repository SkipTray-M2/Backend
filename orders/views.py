from django.apps import apps
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Order, OrderStatus
from .permissions import CANTEEN_SCOPED_ROLES, IsCampusCustomer, IsCanteenOrderOperator
from .serializers import (
    AddCartItemSerializer,
    CartSerializer,
    CheckoutSerializer,
    OrderSerializer,
    OrderStatusUpdateSerializer,
    VerifyPickupSerializer,
)
from .services import (
    add_item_to_cart,
    advance_order_status,
    checkout_cart_to_order,
    get_or_clear_cart,
    mark_order_no_show,
    verify_qr_pickup_token,
)


ACTIVE_QUEUE_STATUSES = [
    OrderStatus.PLACED,
    OrderStatus.ACCEPTED,
    OrderStatus.PREPARING,
    OrderStatus.READY,
]


class CartView(APIView):
    permission_classes = [IsCampusCustomer]

    def get(self, request):
        cart = get_or_clear_cart(user=request.user, clear=False)
        return Response(CartSerializer(cart).data, status=status.HTTP_200_OK)

    def delete(self, request):
        get_or_clear_cart(user=request.user, clear=True)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CartItemAddView(APIView):
    permission_classes = [IsCampusCustomer]

    def post(self, request):
        serializer = AddCartItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cart = add_item_to_cart(
            request=request,
            user=request.user,
            menu_item_id=serializer.validated_data["menu_item_id"],
            quantity=serializer.validated_data["quantity"],
            choice_ids=serializer.validated_data.get("choice_ids"),
        )
        return Response(CartSerializer(cart).data, status=status.HTTP_201_CREATED)


class CheckoutView(APIView):
    permission_classes = [IsCampusCustomer]

    def post(self, request):
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = checkout_cart_to_order(
            request=request,
            user=request.user,
            pickup_slot=serializer.validated_data.get("pickup_slot"),
            special_instructions=serializer.validated_data.get("special_instructions", ""),
        )
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)


class MyOrdersView(APIView):
    permission_classes = [IsCampusCustomer]

    def get(self, request):
        queryset = (
            Order.objects.filter(user=request.user)
            .select_related("canteen", "tenant", "user")
            .prefetch_related("items")
        )
        request_tenant = getattr(request, "tenant", None)
        if request_tenant is not None:
            queryset = queryset.filter(tenant=request_tenant)
        return Response(
            OrderSerializer(queryset[:100], many=True).data,
            status=status.HTTP_200_OK,
        )


class CanteenOrderQueueView(APIView):
    permission_classes = [IsCanteenOrderOperator]

    def get(self, request, canteen_id):
        Canteen = apps.get_model("canteens", "Canteen")
        canteen = Canteen.objects.filter(id=canteen_id).first()
        if canteen is None:
            raise NotFound("Canteen not found.")

        if str(canteen.tenant_id) != str(request.user.tenant_id):
            raise PermissionDenied("You do not have access to this canteen.")
        if (
            request.user.role in CANTEEN_SCOPED_ROLES
            and str(request.user.canteen_id) != str(canteen.id)
        ):
            raise PermissionDenied("You are not assigned to this canteen.")

        status_filter = request.query_params.get("status")
        queryset = (
            Order.objects.filter(canteen=canteen, tenant_id=request.user.tenant_id)
            .select_related("canteen", "tenant", "user")
            .prefetch_related("items")
            .order_by("created_at")
        )
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        else:
            queryset = queryset.filter(status__in=ACTIVE_QUEUE_STATUSES)

        return Response(
            OrderSerializer(queryset[:100], many=True).data,
            status=status.HTTP_200_OK,
        )


class OrderStatusUpdateView(APIView):
    permission_classes = [IsCanteenOrderOperator]

    def patch(self, request, order_id):
        serializer = OrderStatusUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = advance_order_status(
            actor=request.user,
            order_id=order_id,
            new_status=serializer.validated_data["status"],
        )
        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)


class VerifyPickupView(APIView):
    permission_classes = [IsCanteenOrderOperator]
    throttle_scope = "pickup_verify"

    def post(self, request, canteen_id):
        serializer = VerifyPickupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = verify_qr_pickup_token(
            actor=request.user,
            canteen_id=canteen_id,
            pickup_token=serializer.validated_data["pickup_token"],
        )
        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)


class MarkNoShowView(APIView):
    permission_classes = [IsCanteenOrderOperator]

    def post(self, request, order_id):
        order = mark_order_no_show(actor=request.user, order_id=order_id)
        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)
