"""Integration tests for 5-attempt OTP brute-force lockout (423) and admin reset audit."""

import pytest


@pytest.mark.skip(reason="OTP challenge and audit models are not yet present on feat/dev3-tests-docs-seed.")
@pytest.mark.django_db
def test_five_wrong_otp_attempts_lock_and_reset_creates_immutable_audit():
    """
    Placeholder for OTP lockout & reset flow:
    - 5 incorrect OTP attempts lock the challenge and return HTTP 423.
    - ResetOTPAttempts restores status=ACTIVE and attempts=0.
    - Immutable entry is written to order_security_audit_log.
    """
    raise NotImplementedError
