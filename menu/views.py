from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.permissions import IsCanteenMenuManager, IsCanteenStockOperator
from menu.serializers import (
    CategoryAvailabilitySerializer,
    ItemAvailabilitySerializer,
    ItemOptionGroupCreateSerializer,
    ItemOptionGroupSerializer,
    MenuCategoryCreateSerializer,
    MenuCategorySerializer,
    MenuCategoryUpdateSerializer,
    MenuItemCreateSerializer,
    MenuItemSerializer,
    MenuItemUpdateSerializer,
)
from menu.services import (
    bulk_update_category_availability,
    configure_item_option_group,
    create_menu_category,
    create_menu_item,
    get_canteen_menu_catalog,
    toggle_item_availability,
    update_menu_category,
    update_menu_item,
)


class CanteenCatalogView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, canteen_id):
        search = request.query_params.get("search", "")
        food_type = request.query_params.get("food_type", "")
        raw_available = request.query_params.get("available_only", "").strip().lower()

        if raw_available in {"true", "1", "yes"}:
            available_only = True
        elif raw_available in {"", "false", "0", "no"}:
            available_only = False
        else:
            raise ValidationError(
                {"available_only": "Must be a boolean value (true or false)."}
            )

        catalog = get_canteen_menu_catalog(
            request=request,
            canteen_id=canteen_id,
            search=search,
            food_type=food_type,
            available_only=available_only,
        )
        return Response(catalog, status=status.HTTP_200_OK)


class MenuCategoryCreateView(APIView):
    permission_classes = [IsCanteenMenuManager]

    def post(self, request, canteen_id):
        serializer = MenuCategoryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        category = create_menu_category(
            actor=request.user,
            canteen_id=canteen_id,
            **serializer.validated_data,
        )
        return Response(
            MenuCategorySerializer(category).data,
            status=status.HTTP_201_CREATED,
        )


class MenuCategoryUpdateView(APIView):
    permission_classes = [IsCanteenMenuManager]

    def patch(self, request, category_id):
        serializer = MenuCategoryUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        category = update_menu_category(
            actor=request.user,
            category_id=category_id,
            **serializer.validated_data,
        )
        return Response(
            MenuCategorySerializer(category).data,
            status=status.HTTP_200_OK,
        )


class MenuItemCreateView(APIView):
    permission_classes = [IsCanteenMenuManager]

    def post(self, request, canteen_id):
        serializer = MenuItemCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = create_menu_item(
            actor=request.user,
            canteen_id=canteen_id,
            **serializer.validated_data,
        )
        return Response(
            MenuItemSerializer(item).data,
            status=status.HTTP_201_CREATED,
        )


class MenuItemUpdateView(APIView):
    permission_classes = [IsCanteenMenuManager]

    def patch(self, request, item_id):
        serializer = MenuItemUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = update_menu_item(
            actor=request.user,
            item_id=item_id,
            **serializer.validated_data,
        )
        return Response(
            MenuItemSerializer(item).data,
            status=status.HTTP_200_OK,
        )


class ItemAvailabilityToggleView(APIView):
    permission_classes = [IsCanteenStockOperator]

    def patch(self, request, item_id):
        serializer = ItemAvailabilitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = toggle_item_availability(
            actor=request.user,
            item_id=item_id,
            is_available=serializer.validated_data["is_available"],
            daily_stock_limit=serializer.validated_data.get("daily_stock_limit"),
        )
        return Response(
            MenuItemSerializer(item).data,
            status=status.HTTP_200_OK,
        )


class CategoryAvailabilityBulkView(APIView):
    permission_classes = [IsCanteenStockOperator]

    def patch(self, request, category_id):
        serializer = CategoryAvailabilitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = bulk_update_category_availability(
            actor=request.user,
            category_id=category_id,
            is_available=serializer.validated_data["is_available"],
        )
        return Response(payload, status=status.HTTP_200_OK)


class MenuItemOptionGroupCreateView(APIView):
    permission_classes = [IsCanteenMenuManager]

    def post(self, request, item_id):
        serializer = ItemOptionGroupCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        option_group = configure_item_option_group(
            actor=request.user,
            item_id=item_id,
            **serializer.validated_data,
        )
        return Response(
            ItemOptionGroupSerializer(option_group).data,
            status=status.HTTP_201_CREATED,
        )
