from datetime import timedelta
from decimal import Decimal
import secrets

from django.apps import apps
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from .models import Cart, CartItem, Order, OrderItem, OrderStatus
from .permissions import CANTEEN_SCOPED_ROLES, CUSTOMER_ROLES, OPERATOR_ROLES


VALID_STATUS_TRANSITIONS = {
    OrderStatus.PENDING_PAYMENT: {OrderStatus.CANCELLED},
    OrderStatus.PLACED: {OrderStatus.ACCEPTED, OrderStatus.CANCELLED},
    OrderStatus.ACCEPTED: {OrderStatus.PREPARING, OrderStatus.CANCELLED},
    OrderStatus.PREPARING: {OrderStatus.READY},
}


def _get_canteen_model():
    return apps.get_model("canteens", "Canteen")


def _get_menu_item_model():
    return apps.get_model("menu", "MenuItem")


def _get_option_choice_model():
    return apps.get_model("menu", "ItemOptionChoice")


def _resolve_tenant(request, user):
    """Resolve active tenant from request.tenant (or user.tenant) and enforce consistency."""
    request_tenant = getattr(request, "tenant", None) if request is not None else None
    user_tenant = getattr(user, "tenant", None)

    if request_tenant is not None and user_tenant is not None:
        if str(request_tenant.id) != str(user_tenant.id):
            raise PermissionDenied("User does not belong to the active tenant.")

    tenant = request_tenant or user_tenant
    if tenant is None:
        raise ValidationError("Tenant context is required.")
    return tenant


def _assert_customer_eligible(user):
    """Verify user is an active, non-suspended campus customer."""
    if not user or not getattr(user, "is_authenticated", True) or not getattr(user, "is_active", False):
        raise PermissionDenied("User account is inactive.")
    if getattr(user, "role", None) not in CUSTOMER_ROLES:
        raise PermissionDenied("Only campus customers (STUDENT/TEACHER) can use cart and checkout.")
    suspended_until = getattr(user, "suspended_until", None)
    if suspended_until and suspended_until > timezone.now():
        raise PermissionDenied(
            f"Account is suspended until {suspended_until.isoformat()} due to no-show strikes."
        )


def _assert_operator_authorized(actor, canteen):
    """Verify operator role and tenant/canteen ownership for kitchen and pickup actions."""
    if not actor or not getattr(actor, "is_active", False):
        raise PermissionDenied("Operator account is inactive.")
    role = getattr(actor, "role", None)
    if role not in OPERATOR_ROLES:
        raise PermissionDenied("Only canteen operators can perform this action.")
    actor_tenant_id = getattr(actor, "tenant_id", None)
    if actor_tenant_id is None or str(actor_tenant_id) != str(canteen.tenant_id):
        raise PermissionDenied("Operator does not belong to this canteen's tenant.")
    if role in CANTEEN_SCOPED_ROLES:
        actor_canteen_id = getattr(actor, "canteen_id", None)
        if actor_canteen_id is None or str(actor_canteen_id) != str(canteen.id):
            raise PermissionDenied("Operator is not assigned to this canteen.")


def _extract_choice_ids(raw_choices) -> list[str]:
    """Extract normalized choice ID strings from either ID lists or snapshot dict lists."""
    ids = []
    for entry in raw_choices or []:
        if isinstance(entry, dict):
            choice_id = entry.get("id")
        else:
            choice_id = entry
        if choice_id is not None:
            ids.append(str(choice_id))
    return sorted(set(ids))


def _validate_choices_for_item(menu_item, choice_ids, tenant):
    """Load and validate ItemOptionChoice instances for a menu item and tenant."""
    normalized_ids = _extract_choice_ids(choice_ids)
    if not normalized_ids:
        return []

    OptionChoice = _get_option_choice_model()
    choices = list(
        OptionChoice.objects.select_related("group").filter(id__in=normalized_ids)
    )
    if len(choices) != len(normalized_ids):
        raise ValidationError("One or more selected option choices do not exist.")

    for choice in choices:
        if not choice.is_available:
            raise ValidationError(f"Option choice '{choice.label}' is not available.")

        group = getattr(choice, "group", None)
        group_menu_item_id = getattr(group, "menu_item_id", None)
        if group_menu_item_id is None:
            group_menu_item_id = getattr(group, "item_id", None)

        if group_menu_item_id is not None:
            if str(group_menu_item_id) != str(menu_item.id):
                raise ValidationError(
                    f"Option choice '{choice.label}' does not belong to '{menu_item.name}'."
                )
        elif getattr(group, "canteen_id", None) is not None:
            if str(group.canteen_id) != str(menu_item.canteen_id):
                raise ValidationError(
                    f"Option choice '{choice.label}' does not belong to this canteen."
                )
        elif getattr(group, "tenant_id", None) is not None:
            if str(group.tenant_id) != str(tenant.id):
                raise ValidationError(
                    f"Option choice '{choice.label}' does not belong to this tenant."
                )

    choices.sort(key=lambda c: str(c.id))
    return choices


def _serialize_choice_snapshot(choices) -> list[dict]:
    return [
        {
            "id": str(choice.id),
            "label": choice.label,
            "extra_price": f"{Decimal(str(choice.extra_price)):.2f}",
        }
        for choice in choices
    ]


def _generate_order_number() -> str:
    date_part = timezone.now().strftime("%y%m%d")
    for _ in range(10):
        candidate = f"ST-{date_part}-{secrets.token_hex(4).upper()}"
        if not Order.objects.filter(order_number=candidate).exists():
            return candidate
    raise RuntimeError("Unable to generate unique order number.")


def _generate_pickup_token() -> str:
    for _ in range(10):
        candidate = secrets.token_hex(16)
        if not Order.objects.filter(pickup_token=candidate).exists():
            return candidate
    raise RuntimeError("Unable to generate unique pickup token.")


def get_or_clear_cart(*, user, clear=False) -> Cart:
    """Retrieve the user's cart, optionally clearing all items and canteen binding."""
    _assert_customer_eligible(user)
    with transaction.atomic():
        cart, _ = Cart.objects.select_for_update().get_or_create(user=user)
        if clear:
            cart.items.all().delete()
            if cart.canteen_id is not None:
                cart.canteen = None
                cart.save(update_fields=["canteen", "updated_at"])
        return Cart.objects.select_related("canteen").prefetch_related("items__menu_item").get(
            pk=cart.pk
        )


def add_item_to_cart(*, request, user, menu_item_id, quantity=1, choice_ids=None) -> Cart:
    """Add an item and validated option choices to the user's single-canteen cart."""
    _assert_customer_eligible(user)

    if quantity is None or int(quantity) < 1:
        raise ValidationError("Quantity must be at least 1.")
    quantity = int(quantity)

    tenant = _resolve_tenant(request, user)
    MenuItem = _get_menu_item_model()

    with transaction.atomic():
        menu_item = (
            MenuItem.objects.select_related("canteen", "canteen__tenant")
            .filter(id=menu_item_id)
            .first()
        )
        if menu_item is None:
            raise ValidationError("Menu item not found.")

        if str(menu_item.canteen.tenant_id) != str(tenant.id):
            raise ValidationError("Menu item does not belong to your campus tenant.")

        if not menu_item.canteen.is_active:
            raise ValidationError("This canteen is currently inactive.")

        if not menu_item.is_active or not menu_item.is_available:
            raise ValidationError(f"'{menu_item.name}' is currently unavailable.")

        choices = _validate_choices_for_item(menu_item, choice_ids, tenant)
        choice_snapshot = _serialize_choice_snapshot(choices)
        normalized_choice_ids = [item["id"] for item in choice_snapshot]

        cart, _ = Cart.objects.select_for_update().get_or_create(user=user)
        existing_items = list(cart.items.select_related("menu_item"))

        if existing_items:
            if cart.canteen_id and str(cart.canteen_id) != str(menu_item.canteen_id):
                raise ValidationError(
                    "Your cart already contains items from a different canteen. "
                    "Clear your cart before adding items from another canteen."
                )
            for existing in existing_items:
                if str(existing.menu_item.canteen_id) != str(menu_item.canteen_id):
                    raise ValidationError(
                        "Your cart already contains items from a different canteen."
                    )

        if cart.canteen_id != menu_item.canteen_id:
            cart.canteen = menu_item.canteen
            cart.save(update_fields=["canteen", "updated_at"])

        matching_item = None
        for existing in existing_items:
            if (
                str(existing.menu_item_id) == str(menu_item.id)
                and _extract_choice_ids(existing.selected_choices) == normalized_choice_ids
            ):
                matching_item = existing
                break

        existing_item_qty = sum(
            item.quantity for item in existing_items if str(item.menu_item_id) == str(menu_item.id)
        )
        new_total_for_item = existing_item_qty + quantity
        if (
            menu_item.daily_stock_limit is not None
            and new_total_for_item > menu_item.daily_stock_limit
        ):
            raise ValidationError(
                f"Requested quantity exceeds available stock for '{menu_item.name}' "
                f"(available: {menu_item.daily_stock_limit})."
            )

        if matching_item is not None:
            matching_item.quantity += quantity
            matching_item.selected_choices = choice_snapshot
            matching_item.save(update_fields=["quantity", "selected_choices"])
        else:
            CartItem.objects.create(
                cart=cart,
                menu_item=menu_item,
                quantity=quantity,
                selected_choices=choice_snapshot,
            )

        return Cart.objects.select_related("canteen").prefetch_related("items__menu_item").get(
            pk=cart.pk
        )


def checkout_cart_to_order(
    *, request, user, pickup_slot=None, special_instructions=""
) -> Order:
    """Convert the user's cart into a PENDING_PAYMENT order with locked stock decrement."""
    _assert_customer_eligible(user)
    tenant = _resolve_tenant(request, user)

    Canteen = _get_canteen_model()
    MenuItem = _get_menu_item_model()

    with transaction.atomic():
        cart = Cart.objects.select_for_update().filter(user=user).first()
        if cart is None:
            raise ValidationError("Your cart is empty.")

        cart_items = list(
            cart.items.select_related("menu_item").order_by("id")
        )
        if not cart_items:
            raise ValidationError("Your cart is empty.")

        canteen_ids = {ci.menu_item.canteen_id for ci in cart_items}
        if len(canteen_ids) != 1:
            raise ValidationError("Cart items must belong to a single canteen.")

        canteen_id = next(iter(canteen_ids))
        canteen = Canteen.objects.select_for_update().filter(id=canteen_id).first()
        if canteen is None:
            raise ValidationError("Canteen not found.")

        if str(canteen.tenant_id) != str(tenant.id):
            raise ValidationError("Canteen does not belong to the active tenant.")

        if not canteen.is_active or not canteen.is_open:
            raise ValidationError("Canteen is currently closed or inactive.")

        if pickup_slot is not None and pickup_slot < timezone.now():
            raise ValidationError("Pickup slot cannot be in the past.")

        # Lock menu items in deterministic order to avoid deadlocks under concurrency.
        menu_item_ids = sorted({ci.menu_item_id for ci in cart_items}, key=str)
        locked_items = {
            mi.id: mi
            for mi in MenuItem.objects.select_for_update()
            .filter(id__in=menu_item_ids)
            .order_by("id")
        }

        qty_by_item: dict = {}
        for ci in cart_items:
            qty_by_item[ci.menu_item_id] = qty_by_item.get(ci.menu_item_id, 0) + ci.quantity

        for mi_id, requested_qty in qty_by_item.items():
            mi = locked_items.get(mi_id)
            if mi is None or not mi.is_active or not mi.is_available:
                item_label = mi.name if mi else str(mi_id)
                raise ValidationError(f"'{item_label}' is currently unavailable.")
            if mi.daily_stock_limit is not None:
                if requested_qty > mi.daily_stock_limit:
                    raise ValidationError(
                        f"Insufficient daily stock for '{mi.name}'. "
                        f"Remaining: {mi.daily_stock_limit}."
                    )
                mi.daily_stock_limit -= requested_qty
                mi.save(update_fields=["daily_stock_limit"])

        subtotal_amount = Decimal("0.00")
        order_items_to_create = []

        for ci in cart_items:
            mi = locked_items[ci.menu_item_id]
            choices = _validate_choices_for_item(mi, ci.selected_choices, tenant)
            options_snapshot = _serialize_choice_snapshot(choices)
            options_extra = sum(
                (Decimal(str(choice.extra_price)) for choice in choices),
                Decimal("0.00"),
            )
            unit_price = (Decimal(str(mi.price)) + options_extra).quantize(Decimal("0.01"))
            line_total = (unit_price * ci.quantity).quantize(Decimal("0.01"))
            subtotal_amount += line_total

            order_items_to_create.append(
                OrderItem(
                    menu_item=mi,
                    item_name_snapshot=mi.name,
                    unit_price_snapshot=unit_price,
                    quantity=ci.quantity,
                    selected_options_snapshot=options_snapshot,
                    line_total=line_total,
                )
            )

        order = Order.objects.create(
            order_number=_generate_order_number(),
            tenant=tenant,
            canteen=canteen,
            user=user,
            status=OrderStatus.PENDING_PAYMENT,
            subtotal_amount=subtotal_amount,
            total_amount=subtotal_amount,
            pickup_slot=pickup_slot,
            pickup_token=_generate_pickup_token(),
            is_paid=False,
            special_instructions=special_instructions or "",
        )

        for order_item in order_items_to_create:
            order_item.order = order
        OrderItem.objects.bulk_create(order_items_to_create)

        cart.items.all().delete()
        cart.canteen = None
        cart.save(update_fields=["canteen", "updated_at"])

        return (
            Order.objects.select_related("canteen", "tenant", "user")
            .prefetch_related("items")
            .get(pk=order.pk)
        )


def advance_order_status(*, actor, order_id, new_status) -> Order:
    """Advance an order along the kitchen lifecycle with role and transition validation."""
    if new_status not in OrderStatus.values:
        raise ValidationError(f"Invalid order status: '{new_status}'.")

    with transaction.atomic():
        order = (
            Order.objects.select_for_update()
            .select_related("canteen", "tenant", "user")
            .filter(id=order_id)
            .first()
        )
        if order is None:
            raise NotFound("Order not found.")

        _assert_operator_authorized(actor, order.canteen)

        allowed_next = VALID_STATUS_TRANSITIONS.get(order.status, set())
        if new_status not in allowed_next:
            raise ValidationError(
                f"Cannot transition order from '{order.status}' to '{new_status}'."
            )

        order.status = new_status
        order.save(update_fields=["status", "updated_at"])
        return (
            Order.objects.select_related("canteen", "tenant", "user")
            .prefetch_related("items")
            .get(pk=order.pk)
        )


def verify_qr_pickup_token(*, actor, canteen_id, pickup_token) -> Order:
    """Verify a QR pickup token for a READY & paid order and mark it COMPLETED."""
    Canteen = _get_canteen_model()

    with transaction.atomic():
        canteen = Canteen.objects.filter(id=canteen_id).first()
        if canteen is None:
            raise NotFound("Canteen not found.")

        _assert_operator_authorized(actor, canteen)

        token = (pickup_token or "").strip()
        if not token:
            raise ValidationError("Pickup token is required.")

        order = (
            Order.objects.select_for_update()
            .select_related("canteen", "tenant", "user")
            .filter(pickup_token=token)
            .first()
        )
        if order is None:
            raise ValidationError("Invalid pickup token.")

        if str(order.canteen_id) != str(canteen.id):
            raise ValidationError("Pickup token does not belong to this canteen.")

        if not order.is_paid:
            raise ValidationError("Order payment has not been completed.")

        if order.status == OrderStatus.COMPLETED:
            raise ValidationError("Order has already been completed.")

        if order.status != OrderStatus.READY:
            raise ValidationError(
                f"Order is not ready for pickup (current status: '{order.status}')."
            )

        order.status = OrderStatus.COMPLETED
        order.save(update_fields=["status", "updated_at"])
        return (
            Order.objects.select_related("canteen", "tenant", "user")
            .prefetch_related("items")
            .get(pk=order.pk)
        )


def mark_order_no_show(*, actor, order_id) -> Order:
    """Mark a READY order as NO_SHOW, increment strikes, and suspend for 7 days at 3+ strikes."""
    with transaction.atomic():
        order = (
            Order.objects.select_for_update()
            .select_related("canteen", "tenant", "user")
            .filter(id=order_id)
            .first()
        )
        if order is None:
            raise NotFound("Order not found.")

        _assert_operator_authorized(actor, order.canteen)

        if order.status != OrderStatus.READY:
            raise ValidationError(
                f"Only READY orders can be marked as NO_SHOW (current status: '{order.status}')."
            )

        order.status = OrderStatus.NO_SHOW
        order.save(update_fields=["status", "updated_at"])

        User = order.user.__class__
        customer = User.objects.select_for_update().get(pk=order.user_id)
        customer.strike_count = (customer.strike_count or 0) + 1
        update_fields = ["strike_count"]

        if customer.strike_count >= 3:
            customer.suspended_until = timezone.now() + timedelta(days=7)
            update_fields.append("suspended_until")

        customer.save(update_fields=update_fields)

        return (
            Order.objects.select_related("canteen", "tenant", "user")
            .prefetch_related("items")
            .get(pk=order.pk)
        )
