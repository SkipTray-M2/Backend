"""Integration tests for concurrent PlaceOrder calls (select_for_update / inventory & slot races)."""

import pytest


@pytest.mark.skip(reason="PlaceOrder and inventory/slot models are not yet present on feat/dev3-tests-docs-seed.")
@pytest.mark.django_db(transaction=True)
def test_concurrent_place_order_last_inventory_unit():
    """
    Placeholder for parallel checkout race-condition test:
    - Fire two concurrent PlaceOrder requests when current_stock == 1 (or slot_capacity == 1).
    - Verify exactly 1 succeeds (201 Created) and 1 fails (400/409).
    - Verify inventory never becomes negative.
    """
    raise NotImplementedError
