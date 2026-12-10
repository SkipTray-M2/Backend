from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.test import override_settings

from application.payments.create_intent import (
    CreatePaymentIntentCommand,
    CreatePaymentIntentUseCase,
    PaymentIntentItemInput,
)
from application.payments.ports import GatewayAdapterError
from domain.common.exceptions import ValidationDomainException
from domain.payments.exceptions import PaymentGatewayError
from infrastructure.payments.gateways import ZohoPaymentsAdapter, ZohoSessionResult
from application.accounts.update_profile_phone import UpdateProfilePhoneUseCase
from interface.v1.exceptions import v1_exception_handler


class InMemoryPaymentIntentRepository:
    def __init__(self) -> None:
        self.intent = None
        self.profile = {"phone": "+14155550123"}
        self.canteen_id = uuid4()
        self.tenant_id = uuid4()
        self.item_id = uuid4()
        self.checkout = {
            "canteen": {
                "id": self.canteen_id,
                "tenant_id": self.tenant_id,
                "is_active": True,
            },
            "items": [
                {
                    "id": self.item_id,
                    "tenant_id": self.tenant_id,
                    "canteen_id": self.canteen_id,
                    "name": "Test meal",
                    "price": Decimal("12.50"),
                    "is_sold_out": False,
                }
            ],
            "tax_config": {
                "gst_rate_percent": Decimal("5.00"),
                "is_tax_inclusive": True,
            },
        }

    def get_by_idempotency_key(self, *, user_id, idempotency_key):
        if self.intent and self.intent["user_id"] == user_id:
            if self.intent["idempotency_key"] == idempotency_key:
                return dict(self.intent)
        return None

    def get_profile_for_checkout(self, user_id):
        return self.profile

    def get_checkout_data(self, **_kwargs):
        return self.checkout

    def create_intent(self, **values):
        self.intent = {
            **values,
            "id": values["intent_id"],
            "user_id": values["user_id"],
            "currency": "INR",
            "payment_session_id": "",
            "upi_uri": "",
            "payment_url": "",
            "status": "INITIATED",
        }
        return dict(self.intent), True

    def update_gateway_session(
        self, *, intent_id, payment_session_id, upi_uri, payment_url
    ):
        self.intent.update(
            payment_session_id=payment_session_id,
            upi_uri=upi_uri,
            payment_url=payment_url,
        )
        return dict(self.intent)


class FakeZohoGateway:
    def __init__(self) -> None:
        self.calls = []

    def create_session(self, **kwargs):
        self.calls.append(kwargs)
        return ZohoSessionResult(
            provider_order_id=kwargs["provider_order_id"],
            payment_session_id="session-1",
            upi_uri="upi://pay/example",
            payment_url="https://payments.example/session-1",
        )


class PaymentIntentCreationTests(TestCase):
    def setUp(self) -> None:
        self.repository = InMemoryPaymentIntentRepository()
        self.gateway = FakeZohoGateway()
        self.use_case = CreatePaymentIntentUseCase(self.repository, self.gateway)
        self.user_id = uuid4()
        self.now = datetime(2026, 7, 17, 10, 0, tzinfo=timezone.utc)

    def _command(self, quantities: list[int]) -> CreatePaymentIntentCommand:
        return CreatePaymentIntentCommand(
            tenant_id=self.repository.tenant_id,
            user_id=self.user_id,
            canteen_id=self.repository.canteen_id,
            pickup_slot=(self.now + timedelta(minutes=45)).isoformat(),
            idempotency_key="payment-intent-test",
            items=[
                PaymentIntentItemInput(self.repository.item_id, quantity)
                for quantity in quantities
            ],
            now_utc=self.now,
        )

    def test_six_units_across_repeated_lines_fail_before_repository_or_gateway(self) -> None:
        with self.assertRaises(ValidationDomainException) as raised:
            self.use_case.execute(self._command([3, 3]))

        self.assertEqual(raised.exception.code, "MAX_ITEMS_EXCEEDED")
        self.assertEqual(raised.exception.http_status, 400)
        self.assertIsNone(self.repository.intent)
        self.assertEqual(self.gateway.calls, [])
        response = v1_exception_handler(raised.exception, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "MAX_ITEMS_EXCEEDED")

    def test_five_units_create_zoho_session_and_replay_without_second_call(self) -> None:
        result = self.use_case.execute(self._command([2, 3]))

        self.assertEqual(result["amount_paise"], 6250)
        self.assertEqual(result["status"], "INITIATED")
        self.assertEqual(self.gateway.calls[0]["amount_paise"], 6250)
        self.assertEqual(self.gateway.calls[0]["customer_phone"], "+14155550123")
        self.assertEqual(self.repository.intent["cart_snapshot"]["items"][0]["quantity"], 5)

        replay = self.use_case.execute(self._command([5]))
        self.assertTrue(replay["is_replay"])
        self.assertEqual(len(self.gateway.calls), 1)

    def test_missing_profile_phone_blocks_gateway_session(self) -> None:
        self.repository.profile = {"phone": None}

        with self.assertRaises(ValidationDomainException) as raised:
            self.use_case.execute(self._command([1]))

        self.assertEqual(raised.exception.code, "PHONE_REQUIRED")
        self.assertEqual(self.gateway.calls, [])
        self.assertIsNone(self.repository.intent)


class _FakeResponse:
    def __init__(self, value: dict) -> None:
        self._body = json.dumps(value).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self._body


class ZohoPaymentsAdapterTests(TestCase):
    @override_settings(
        ZOHO_PAY_CLIENT_ID="client-id",
        ZOHO_PAY_CLIENT_SECRET="client-secret",
        ZOHO_PAY_REFRESH_TOKEN="refresh-token",
        ZOHO_PAY_ACCOUNT_ID="account-1",
        ZOHO_PAY_BASE_URL="https://payments.zoho.in/api/v1",
        ZOHO_PAY_OAUTH_URL="https://accounts.zoho.in/oauth/v2/token",
    )
    def test_creates_session_with_saved_customer_phone(self) -> None:
        cache.clear()
        responses = [
            _FakeResponse({"access_token": "access-token", "expires_in": 3600}),
            _FakeResponse(
                {
                    "payments_session": {
                        "payments_session_id": "session-1",
                        "reference_id": "pi_order-1",
                        "payment_url": "https://payments.example/session-1",
                    }
                }
            ),
        ]
        with patch(
            "urllib.request.urlopen",
            side_effect=responses,
        ) as urlopen:
            result = ZohoPaymentsAdapter().create_session(
                provider_order_id="pi_order-1",
                amount_paise=6250,
                currency="INR",
                customer_id=str(uuid4()),
                customer_phone="+14155550123",
            )

        self.assertEqual(result.payment_session_id, "session-1")
        self.assertEqual(urlopen.call_count, 2)
        session_request = urlopen.call_args_list[1].args[0]
        self.assertEqual(session_request.get_header("Authorization"), "Zoho-oauthtoken access-token")
        payload = json.loads(session_request.data.decode("utf-8"))
        self.assertEqual(payload["amount"], "62.50")
        self.assertIn(
            {"key": "customer_phone", "value": "+14155550123"},
            payload["meta_data"],
        )


class GatewayErrorTests(TestCase):
    def test_provider_failure_has_no_success_shaped_fallback(self) -> None:
        repository = InMemoryPaymentIntentRepository()
        repository.profile = {"phone": "+14155550123"}

        class FailingGateway:
            def create_session(self, **_kwargs):
                raise GatewayAdapterError("provider unavailable")

        use_case = CreatePaymentIntentUseCase(repository, FailingGateway())
        with self.assertRaises(PaymentGatewayError) as raised:
            use_case.execute(
                CreatePaymentIntentCommand(
                    tenant_id=repository.tenant_id,
                    user_id=uuid4(),
                    canteen_id=repository.canteen_id,
                    pickup_slot=(datetime.now(timezone.utc) + timedelta(minutes=45)).isoformat(),
                    idempotency_key="gateway-failure",
                    items=[PaymentIntentItemInput(repository.item_id, 1)],
                )
            )
        self.assertEqual(raised.exception.code, "PAYMENT_GATEWAY_ERROR")
        self.assertEqual(raised.exception.http_status, 502)


class ProfilePhoneUpdateTests(TestCase):
    def test_phone_is_trimmed_before_persistence(self) -> None:
        class ProfileRepository:
            def update_profile_phone(self, *, user_id, phone):
                return {"id": user_id, "phone": phone}

        user_id = uuid4()
        profile = UpdateProfilePhoneUseCase(ProfileRepository()).execute(
            user_id=user_id,
            phone="  +14155550123  ",
        )
        self.assertEqual(profile, {"id": user_id, "phone": "+14155550123"})

    def test_blank_phone_is_rejected(self) -> None:
        class ProfileRepository:
            def update_profile_phone(self, **_kwargs):
                self.fail("blank phone must not reach persistence")

        with self.assertRaises(ValidationDomainException) as raised:
            UpdateProfilePhoneUseCase(ProfileRepository()).execute(
                user_id=uuid4(),
                phone="  ",
            )
        self.assertEqual(raised.exception.code, "INVALID_PHONE")
