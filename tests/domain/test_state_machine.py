"""Unit tests for forward-only order state machine and salted HMAC-SHA256 OTP verification."""

import pytest


@pytest.mark.skip(reason="Order state machine and OTP modules are not yet present on feat/dev3-tests-docs-seed.")
def test_order_state_machine_and_otp_hmac():
    """
    Placeholder for order state machine & OTP crypto verification:
    - PLACED -> ACCEPTED -> PREPARING -> READY -> COLLECTED
    - Reject skipped and backward transitions
    - Salted HMAC-SHA256 OTP verification using constant-time comparison
    """
    raise NotImplementedError
