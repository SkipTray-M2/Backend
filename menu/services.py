from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from accounts.models import UserRole  # pyright: ignore[reportMissingImports]
from canteens.models import Canteen  # pyright: ignore[reportMissingImports]
from menu.models import (
    FoodType,
    ItemOptionChoice,
    ItemOptionGroup,
    MenuCategory,
    MenuItem,
)
from menu.serializers import CatalogCategorySerializer


def _assert_actor_active(actor) -> None:
    if not actor or not getattr(actor, "is_authenticated", False):
        raise PermissionDenied("Authentication credentials were not provided.")
    if not getattr(actor, "is_active", False) or getattr(actor, "is_suspended", False):
        raise PermissionDenied("Active, unsuspended account is required.")


def _assert_manager_scope(actor, canteen) -> None:
    _assert_actor_active(actor)

    if actor.tenant_id is None or str(actor.tenant_id) != str(canteen.tenant_id):
        raise PermissionDenied("You do not belong to this canteen's university tenant.")

    role = getattr(actor, "role", None)
    if role == UserRole.UNI_ADMIN:
        return
    if role == UserRole.CANTEEN_ADMIN:
        if actor.canteen_id is not None and str(actor.canteen_id) == str(canteen.id):
            return
    raise PermissionDenied(
        "Only a UNI_ADMIN of the same tenant or the assigned CANTEEN_ADMIN can manage this menu."
    )


def _assert_stock_operator_scope(actor, canteen) -> None:
    _assert_actor_active(actor)

    if actor.tenant_id is None or str(actor.tenant_id) != str(canteen.tenant_id):
        raise PermissionDenied("You do not belong to this canteen's university tenant.")

    role = getattr(actor, "role", None)
    if role == UserRole.UNI_ADMIN:
        return
    if role in {UserRole.CANTEEN_ADMIN, UserRole.STAFF}:
        if actor.canteen_id is not None and str(actor.canteen_id) == str(canteen.id):
            return
    raise PermissionDenied(
        "Only a UNI_ADMIN, assigned CANTEEN_ADMIN, or assigned STAFF can update availability."
    )


def _parse_decimal(value, field_name: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({field_name: f"Invalid decimal value for {field_name}."})


def create_menu_category(*, actor, canteen_id, name, display_order=0) -> MenuCategory:
    """Create a menu category for a canteen after validating manager scope and uniqueness."""
    canteen = Canteen.objects.filter(id=canteen_id).first()
    if canteen is None:
        raise NotFound("Canteen not found.")

    _assert_manager_scope(actor, canteen)

    cleaned_name = (name or "").strip()
    if not cleaned_name:
        raise ValidationError({"name": "Category name is required."})

    if display_order is None or display_order < 0:
        raise ValidationError({"display_order": "display_order must be non-negative."})

    if MenuCategory.objects.filter(canteen=canteen, name__iexact=cleaned_name).exists():
        raise ValidationError({"name": "A category with this name already exists in this canteen."})

    try:
        return MenuCategory.objects.create(
            canteen=canteen,
            name=cleaned_name,
            display_order=display_order,
        )
    except IntegrityError:
        raise ValidationError({"name": "A category with this name already exists in this canteen."})


def update_menu_category(*, actor, category_id, **updates) -> MenuCategory:
    """Update an existing menu category within the manager's authorized canteen scope."""
    category = MenuCategory.objects.select_related("canteen").filter(id=category_id).first()
    if category is None:
        raise NotFound("Menu category not found.")

    _assert_manager_scope(actor, category.canteen)

    if "name" in updates:
        cleaned_name = (updates["name"] or "").strip()
        if not cleaned_name:
            raise ValidationError({"name": "Category name cannot be empty."})
        duplicate_exists = (
            MenuCategory.objects.filter(canteen=category.canteen, name__iexact=cleaned_name)
            .exclude(id=category.id)
            .exists()
        )
        if duplicate_exists:
            raise ValidationError({"name": "A category with this name already exists in this canteen."})
        category.name = cleaned_name

    if "display_order" in updates and updates["display_order"] is not None:
        if updates["display_order"] < 0:
            raise ValidationError({"display_order": "display_order must be non-negative."})
        category.display_order = updates["display_order"]

    if "is_active" in updates and updates["is_active"] is not None:
        category.is_active = bool(updates["is_active"])

    try:
        category.save()
    except IntegrityError:
        raise ValidationError({"name": "A category with this name already exists in this canteen."})
    return category


def create_menu_item(
    *,
    actor,
    canteen_id,
    category_id,
    name,
    price,
    food_type=FoodType.VEG,
    description="",
    prep_time_minutes=10,
    image_url="",
    daily_stock_limit=None,
) -> MenuItem:
    """Create a menu item under a canteen category after validating scope and constraints."""
    canteen = Canteen.objects.filter(id=canteen_id).first()
    if canteen is None:
        raise NotFound("Canteen not found.")

    _assert_manager_scope(actor, canteen)

    category = MenuCategory.objects.filter(id=category_id).first()
    if category is None:
        raise NotFound("Menu category not found.")

    if str(category.canteen_id) != str(canteen.id):
        raise ValidationError({"category_id": "Category does not belong to the specified canteen."})

    cleaned_name = (name or "").strip()
    if not cleaned_name:
        raise ValidationError({"name": "Item name is required."})

    if MenuItem.objects.filter(canteen=canteen, name__iexact=cleaned_name).exists():
        raise ValidationError({"name": "A menu item with this name already exists in this canteen."})

    parsed_price = _parse_decimal(price, "price")
    if parsed_price <= Decimal("0.00"):
        raise ValidationError({"price": "Price must be greater than 0."})

    if prep_time_minutes is None or prep_time_minutes < 1:
        raise ValidationError({"prep_time_minutes": "prep_time_minutes must be at least 1."})

    if food_type not in FoodType.values:
        raise ValidationError({"food_type": "Invalid food_type."})

    if daily_stock_limit is not None and daily_stock_limit < 0:
        raise ValidationError({"daily_stock_limit": "daily_stock_limit must be non-negative."})

    try:
        return MenuItem.objects.create(
            canteen=canteen,
            category=category,
            name=cleaned_name,
            description=description or "",
            price=parsed_price,
            food_type=food_type,
            prep_time_minutes=prep_time_minutes,
            image_url=image_url or "",
            daily_stock_limit=daily_stock_limit,
        )
    except IntegrityError:
        raise ValidationError({"name": "A menu item with this name already exists in this canteen."})


def update_menu_item(*, actor, item_id, **updates) -> MenuItem:
    """Update a menu item's fields after verifying manager scope and field invariants."""
    item = MenuItem.objects.select_related("canteen", "category").filter(id=item_id).first()
    if item is None:
        raise NotFound("Menu item not found.")

    _assert_manager_scope(actor, item.canteen)

    if "category_id" in updates or "category" in updates:
        raw_cat = updates.get("category_id")
        if raw_cat is None and "category" in updates:
            cat_val = updates["category"]
            raw_cat = cat_val.id if hasattr(cat_val, "id") else cat_val
        if raw_cat is not None:
            category = MenuCategory.objects.filter(id=raw_cat).first()
            if category is None:
                raise NotFound("Menu category not found.")
            if str(category.canteen_id) != str(item.canteen_id):
                raise ValidationError(
                    {"category_id": "Category does not belong to the item's canteen."}
                )
            item.category = category

    if "name" in updates:
        cleaned_name = (updates["name"] or "").strip()
        if not cleaned_name:
            raise ValidationError({"name": "Item name cannot be empty."})
        duplicate_exists = (
            MenuItem.objects.filter(canteen=item.canteen, name__iexact=cleaned_name)
            .exclude(id=item.id)
            .exists()
        )
        if duplicate_exists:
            raise ValidationError({"name": "A menu item with this name already exists in this canteen."})
        item.name = cleaned_name

    if "price" in updates and updates["price"] is not None:
        parsed_price = _parse_decimal(updates["price"], "price")
        if parsed_price <= Decimal("0.00"):
            raise ValidationError({"price": "Price must be greater than 0."})
        item.price = parsed_price

    if "prep_time_minutes" in updates and updates["prep_time_minutes"] is not None:
        if updates["prep_time_minutes"] < 1:
            raise ValidationError({"prep_time_minutes": "prep_time_minutes must be at least 1."})
        item.prep_time_minutes = updates["prep_time_minutes"]

    if "food_type" in updates and updates["food_type"] is not None:
        if updates["food_type"] not in FoodType.values:
            raise ValidationError({"food_type": "Invalid food_type."})
        item.food_type = updates["food_type"]

    if "description" in updates and updates["description"] is not None:
        item.description = updates["description"]

    if "image_url" in updates and updates["image_url"] is not None:
        item.image_url = updates["image_url"]

    if "is_available" in updates and updates["is_available"] is not None:
        item.is_available = bool(updates["is_available"])

    if "daily_stock_limit" in updates:
        stock_limit = updates["daily_stock_limit"]
        if stock_limit is not None and stock_limit < 0:
            raise ValidationError({"daily_stock_limit": "daily_stock_limit must be non-negative."})
        item.daily_stock_limit = stock_limit

    if "is_active" in updates and updates["is_active"] is not None:
        item.is_active = bool(updates["is_active"])

    try:
        item.save()
    except IntegrityError:
        raise ValidationError({"name": "A menu item with this name already exists in this canteen."})
    return item


def toggle_item_availability(*, actor, item_id, is_available, daily_stock_limit=None) -> MenuItem:
    """Toggle live item availability and optionally update daily_stock_limit."""
    item = MenuItem.objects.select_related("canteen").filter(id=item_id).first()
    if item is None:
        raise NotFound("Menu item not found.")

    _assert_stock_operator_scope(actor, item.canteen)

    update_fields = ["is_available", "updated_at"]
    item.is_available = bool(is_available)

    if daily_stock_limit is not None:
        if daily_stock_limit < 0:
            raise ValidationError({"daily_stock_limit": "daily_stock_limit must be non-negative."})
        item.daily_stock_limit = daily_stock_limit
        update_fields.append("daily_stock_limit")

    item.save(update_fields=update_fields)
    return item


@transaction.atomic
def bulk_update_category_availability(*, actor, category_id, is_available) -> dict:
    """Bulk update live availability for all active menu items inside a category."""
    category = MenuCategory.objects.select_related("canteen").filter(id=category_id).first()
    if category is None:
        raise NotFound("Menu category not found.")

    _assert_stock_operator_scope(actor, category.canteen)

    target_state = bool(is_available)
    updated_count = MenuItem.objects.filter(category=category, is_active=True).update(
        is_available=target_state
    )

    return {
        "category_id": str(category.id),
        "category_name": category.name,
        "is_available": target_state,
        "updated_items_count": updated_count,
    }


@transaction.atomic
def configure_item_option_group(
    *,
    actor,
    item_id,
    name,
    is_required=False,
    max_selections=1,
    choices=None,
) -> ItemOptionGroup:
    """Create an option group with nested choices for a menu item inside a transaction."""
    item = MenuItem.objects.select_related("canteen").filter(id=item_id).first()
    if item is None:
        raise NotFound("Menu item not found.")

    _assert_manager_scope(actor, item.canteen)

    cleaned_name = (name or "").strip()
    if not cleaned_name:
        raise ValidationError({"name": "Option group name is required."})

    if max_selections is None or max_selections < 1:
        raise ValidationError({"max_selections": "max_selections must be at least 1."})

    choice_objects = []
    for idx, choice in enumerate(choices or []):
        label = (choice.get("label") or "").strip()
        if not label:
            raise ValidationError({"choices": f"Choice at index {idx} must have a non-empty label."})
        extra_price = _parse_decimal(choice.get("extra_price", "0.00"), "extra_price")
        if extra_price < Decimal("0.00"):
            raise ValidationError({"choices": f"Choice '{label}' cannot have a negative extra_price."})
        choice_objects.append(
            {
                "label": label,
                "extra_price": extra_price,
                "is_available": bool(choice.get("is_available", True)),
            }
        )

    option_group = ItemOptionGroup.objects.create(
        item=item,
        name=cleaned_name,
        is_required=bool(is_required),
        max_selections=max_selections,
    )

    if choice_objects:
        ItemOptionChoice.objects.bulk_create(
            [
                ItemOptionChoice(
                    group=option_group,
                    label=entry["label"],
                    extra_price=entry["extra_price"],
                    is_available=entry["is_available"],
                )
                for entry in choice_objects
            ]
        )

    return ItemOptionGroup.objects.prefetch_related("choices").get(pk=option_group.pk)


def get_canteen_menu_catalog(
    *,
    request,
    canteen_id,
    search="",
    food_type="",
    available_only=False,
) -> dict:
    """Return tenant-scoped nested menu catalog with optional item filters."""
    tenant = getattr(request, "tenant", None)
    if tenant is None or not getattr(tenant, "is_active", False):
        raise ValidationError({"tenant": "Active tenant context is required."})

    user = getattr(request, "user", None)
    if user and getattr(user, "is_authenticated", False):
        if not getattr(user, "is_active", False) or getattr(user, "is_suspended", False):
            raise PermissionDenied("Active, unsuspended user account is required.")
        if getattr(user, "role", None) != UserRole.SUPER_ADMIN:
            if user.tenant_id is None or str(user.tenant_id) != str(tenant.id):
                raise PermissionDenied("You do not belong to the active university tenant.")

    canteen = Canteen.objects.filter(id=canteen_id, is_active=True).first()
    if canteen is None or str(canteen.tenant_id) != str(tenant.id):
        raise NotFound("Canteen not found in the active tenant.")

    search_clean = (search or "").strip()
    food_type_clean = (food_type or "").strip().upper()
    if food_type_clean and food_type_clean not in FoodType.values:
        raise ValidationError({"food_type": "Invalid food_type filter."})

    items_qs = (
        MenuItem.objects.filter(canteen=canteen, is_active=True)
        .prefetch_related(
            Prefetch(
                "option_groups",
                queryset=ItemOptionGroup.objects.prefetch_related("choices").order_by("name"),
            )
        )
        .order_by("name")
    )

    if search_clean:
        items_qs = items_qs.filter(
            Q(name__icontains=search_clean) | Q(description__icontains=search_clean)
        )
    if food_type_clean:
        items_qs = items_qs.filter(food_type=food_type_clean)
    if available_only:
        items_qs = items_qs.filter(is_available=True)

    categories = list(
        MenuCategory.objects.filter(canteen=canteen, is_active=True)
        .prefetch_related(Prefetch("items", queryset=items_qs, to_attr="filtered_items"))
        .order_by("display_order", "name")
    )

    has_filters = bool(search_clean or food_type_clean or available_only)
    if has_filters:
        categories = [cat for cat in categories if getattr(cat, "filtered_items", [])]

    return {
        "canteen_id": str(canteen.id),
        "canteen_name": canteen.name,
        "location_block": canteen.location_block,
        "is_open": canteen.is_open,
        "categories": CatalogCategorySerializer(categories, many=True).data,
    }
