"""Unit, concurrency, and API integration tests for Post-Collection Item Reviews (PRD 1B — Dev 2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
import threading
import uuid

from django.db import connection
from django.test import SimpleTestCase, override_settings
import jwt
from rest_framework import status
from rest_framework.test import APITestCase

from application.reviews.submit_review import SubmitItemReviewsUseCase
from domain.common.exceptions import (
    DuplicateReviewException,
    ForbiddenDomainException,
    NotFoundDomainException,
    ValidationDomainException,
)
from domain.reviews.entities import ItemReviewEntity, validate_review_eligibility
from infrastructure.persistence.models import (
    PublicCanteen,
    PublicItemReview,
    PublicMenuItem,
    PublicOrder,
    PublicOrderItem,
    PublicProfile,
    PublicTenant,
    PublicTenantSettings,
)
from interface.v1.tests import TEST_JWT_SECRET, _build_ddl_statements


def _make_jwt(user_id: uuid.UUID, email: str = "student@alpha.edu") -> str:
    now = datetime.now(dt_timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "aud": "authenticated",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")


class _LockingUoW:
    def __init__(self, lock: threading.Lock | None = None) -> None:
        self._lock = lock
        self.entered = 0

    def __enter__(self) -> _LockingUoW:
        if self._lock is not None:
            self._lock.acquire()
        self.entered += 1
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._lock is not None:
            self._lock.release()


class _FakeOrderRepo:
    def __init__(self, order: dict) -> None:
        self.order = order
        self.lock_calls: list[tuple[uuid.UUID, bool]] = []

    def get_order_by_id(self, order_id: uuid.UUID, *, for_update: bool = False) -> dict | None:
        self.lock_calls.append((order_id, for_update))
        if self.order["id"] == order_id:
            return self.order
        return None


class _FakeReviewRepo:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def existing_review_item_ids(self, *, order_id: uuid.UUID) -> set[uuid.UUID]:
        return {r["menu_item_id"] for r in self.rows if r["order_id"] == order_id}

    def create_reviews(
        self,
        *,
        tenant_id: uuid.UUID,
        canteen_id: uuid.UUID,
        order_id: uuid.UUID,
        user_id: uuid.UUID,
        reviews: list[dict],
    ) -> list[dict]:
        created = []
        for entry in reviews:
            row = {
                "id": uuid.uuid4(),
                "tenant_id": tenant_id,
                "canteen_id": canteen_id,
                "order_id": order_id,
                "user_id": user_id,
                **entry,
            }
            self.rows.append(row)
            created.append(row)
        return created


class ReviewDomainAndUseCaseTests(SimpleTestCase):
    def test_domain_entity_ratings_feedback_and_eligibility(self) -> None:
        item_id = uuid.uuid4()
        for valid_rating in (1, 2, 3, 4, 5):
            entity = ItemReviewEntity(
                menu_item_id=item_id,
                rating=valid_rating,
                feedback_text="  Good portion  ",
            )
            self.assertEqual(entity.rating, valid_rating)
            self.assertEqual(entity.feedback_text, "Good portion")

        self.assertEqual(ItemReviewEntity(menu_item_id=item_id, rating=5).feedback_text, "")
        self.assertEqual(
            len(ItemReviewEntity(menu_item_id=item_id, rating=4, feedback_text="a" * 1000).feedback_text),
            1000,
        )

        for bad_rating in (0, 6, -1, True, False, "5", 4.5, None):
            with self.assertRaises(ValidationDomainException) as ctx:
                ItemReviewEntity(menu_item_id=item_id, rating=bad_rating)  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, "INVALID_RATING")

        with self.assertRaises(ValidationDomainException) as fb_ctx:
            ItemReviewEntity(menu_item_id=item_id, rating=5, feedback_text="x" * 1001)
        self.assertEqual(fb_ctx.exception.code, "FEEDBACK_TOO_LONG")

        uid = uuid.uuid4()
        validate_review_eligibility(order_status="COLLECTED", order_user_id=uid, actor_user_id=uid)

        with self.assertRaises(ForbiddenDomainException):
            validate_review_eligibility(order_status="COLLECTED", order_user_id=uid, actor_user_id=uuid.uuid4())

        with self.assertRaises(ValidationDomainException) as st_ctx:
            validate_review_eligibility(order_status="READY", order_user_id=uid, actor_user_id=uid)
        self.assertEqual(st_ctx.exception.code, "ORDER_NOT_COLLECTED")

    def test_submit_review_locks_order_and_prevents_concurrent_duplicates(self) -> None:
        tenant_id = uuid.uuid4()
        canteen_id = uuid.uuid4()
        user_id = uuid.uuid4()
        order_id = uuid.uuid4()
        item_a = uuid.uuid4()
        item_b = uuid.uuid4()

        order_repo = _FakeOrderRepo(
            {
                "id": order_id,
                "tenant_id": tenant_id,
                "canteen_id": canteen_id,
                "user_id": user_id,
                "status": "COLLECTED",
                "items": [{"menu_item_id": item_a}, {"menu_item_id": item_b}],
            }
        )
        review_repo = _FakeReviewRepo()
        mutex = threading.Lock()
        uow = _LockingUoW(mutex)
        uc = SubmitItemReviewsUseCase(lambda: uow, order_repo, review_repo)

        results: list[list[dict]] = []
        errors: list[Exception] = []

        def worker() -> None:
            try:
                results.append(
                    uc.execute(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        order_id=order_id,
                        reviews=[{"menu_item_id": item_a, "rating": 5, "feedback_text": "Fresh"}],
                    )
                )
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 2)
        self.assertTrue(all(isinstance(err, DuplicateReviewException) for err in errors))
        self.assertEqual(len(review_repo.rows), 1)
        self.assertTrue(all(for_upd is True for _, for_upd in order_repo.lock_calls))

        # Use case rejects bool/string ratings even if called directly without serializer
        for bad_rating in (True, False, "5", 3.5):
            with self.assertRaises(ValidationDomainException) as r_ctx:
                uc.execute(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    order_id=order_id,
                    reviews=[{"menu_item_id": item_b, "rating": bad_rating}],
                )
            self.assertEqual(r_ctx.exception.code, "INVALID_RATING")

        # Cross-tenant order returns NotFoundDomainException
        with self.assertRaises(NotFoundDomainException):
            uc.execute(
                tenant_id=uuid.uuid4(),
                user_id=user_id,
                order_id=order_id,
                reviews=[{"menu_item_id": item_b, "rating": 4}],
            )


@override_settings(
    SUPABASE_JWT_SECRET=TEST_JWT_SECRET,
    SUPABASE_URL="",
    SECURE_SSL_REDIRECT=False,
)
class SubmitReviewsAPITests(APITestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        is_postgres = connection.vendor == "postgresql"
        with connection.cursor() as cursor:
            for stmt in _build_ddl_statements(is_postgres):
                cursor.execute(stmt)

    def setUp(self) -> None:
        self.tenant_id = uuid.uuid4()
        self.other_tenant_id = uuid.uuid4()
        self.canteen_id = uuid.uuid4()
        self.student_id = uuid.uuid4()
        self.other_student_id = uuid.uuid4()
        self.other_tenant_student_id = uuid.uuid4()
        self.admin_id = uuid.uuid4()
        self.unsetup_student_id = uuid.uuid4()

        self.tenant = PublicTenant.objects.create(
            id=self.tenant_id,
            name="Alpha University",
            slug="alpha-uni",
            is_active=True,
        )
        self.other_tenant = PublicTenant.objects.create(
            id=self.other_tenant_id,
            name="Beta University",
            slug="beta-uni",
            is_active=True,
        )
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant=self.tenant, display_name="Alpha Eats")
        PublicTenantSettings.objects.create(id=uuid.uuid4(), tenant=self.other_tenant, display_name="Beta Eats")

        PublicCanteen.objects.create(
            id=self.canteen_id,
            tenant_id=self.tenant_id,
            name="North Canteen",
            is_active=True,
        )

        PublicProfile.objects.create(
            id=self.student_id,
            name="Student One",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.other_student_id,
            name="Faculty Two",
            role="TEACHER",
            tenant_id=self.tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.other_tenant_student_id,
            name="Beta Student",
            role="STUDENT",
            tenant_id=self.other_tenant_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.admin_id,
            name="Canteen Admin",
            role="CANTEEN_ADMIN",
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            must_change_password=False,
        )
        PublicProfile.objects.create(
            id=self.unsetup_student_id,
            name="Pending Setup",
            role="STUDENT",
            tenant_id=self.tenant_id,
            must_change_password=True,
        )

        self.item1 = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Paneer Bowl",
            price=Decimal("120.00"),
            veg_non_veg="VEG",
            category="Meals",
        )
        self.item2 = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Masala Chai",
            price=Decimal("20.00"),
            veg_non_veg="VEG",
            category="Beverages",
        )
        self.unpurchased_item = PublicMenuItem.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            name="Samosa",
            price=Decimal("25.00"),
            veg_non_veg="VEG",
            category="Snacks",
        )

        self.collected_order = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=1,
            status="COLLECTED",
            pickup_time="12:30",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=self.collected_order.id,
            menu_item_id=self.item1.id,
            quantity=1,
            unit_price=Decimal("120.00"),
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=self.collected_order.id,
            menu_item_id=self.item2.id,
            quantity=2,
            unit_price=Decimal("20.00"),
        )

        self.collected_order_single = PublicOrder.objects.create(
            id=uuid.uuid4(),
            tenant_id=self.tenant_id,
            canteen_id=self.canteen_id,
            user_id=self.student_id,
            order_number=2,
            status="COLLECTED",
            pickup_time="12:45",
        )
        PublicOrderItem.objects.create(
            id=uuid.uuid4(),
            order_id=self.collected_order_single.id,
            menu_item_id=self.item1.id,
            quantity=1,
            unit_price=Decimal("120.00"),
        )

        self.student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.student_id, 's1@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.other_student_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_student_id, 't2@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.other_tenant_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.other_tenant_student_id, 'beta@beta.edu')}",
            "HTTP_X_TENANT_SLUG": "beta-uni",
        }
        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.admin_id, 'admin@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }
        self.unsetup_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {_make_jwt(self.unsetup_student_id, 'p@alpha.edu')}",
            "HTTP_X_TENANT_SLUG": "alpha-uni",
        }

    def tearDown(self) -> None:
        for model in (
            PublicItemReview,
            PublicOrderItem,
            PublicOrder,
            PublicMenuItem,
            PublicCanteen,
            PublicProfile,
            PublicTenantSettings,
            PublicTenant,
        ):
            model.objects.all().delete()

    def test_single_and_multi_item_reviews_optional_feedback_and_duplicates(self) -> None:
        # 1. Single-item review without optional feedback_text (rating=1 boundary)
        r_single = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order_single.id),
                "reviews": [{"menu_item_id": str(self.item1.id), "rating": 1}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_single.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(r_single.data["results"]), 1)
        self.assertEqual(r_single.data["results"][0]["rating"], 1)
        self.assertEqual(r_single.data["results"][0]["feedback_text"], "")

        # Duplicate review on same (order_id, menu_item_id) -> 409 DUPLICATE_REVIEW
        r_dup = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order_single.id),
                "reviews": [{"menu_item_id": str(self.item1.id), "rating": 4}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_dup.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(r_dup.data["code"], "DUPLICATE_REVIEW")

        # 2. Multi-item review with ratings 1..5 and feedback_text
        r_multi = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order.id),
                "reviews": [
                    {"menu_item_id": str(self.item1.id), "rating": 5, "feedback_text": "Excellent food!"},
                    {"menu_item_id": str(self.item2.id), "rating": 3, "feedback_text": "Good"},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_multi.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(r_multi.data["results"]), 2)
        self.assertEqual(PublicItemReview.objects.count(), 3)

        # Canteen admin GET /api/v1/reviews/ remains functional on shared endpoint
        r_admin_get = self.client.get("/api/v1/reviews/", **self.admin_headers)
        self.assertEqual(r_admin_get.status_code, status.HTTP_200_OK)
        self.assertEqual(len(r_admin_get.data["results"]), 3)

    def test_validation_errors_ratings_feedback_uncollected_and_wrong_item(self) -> None:
        # Invalid ratings: 0, 6, -1, True, False, "5", 4.5
        for bad_rating in (0, 6, -1, True, False, "5", 4.5):
            r_bad = self.client.post(
                "/api/v1/reviews/",
                {
                    "order_id": str(self.collected_order_single.id),
                    "reviews": [{"menu_item_id": str(self.item1.id), "rating": bad_rating}],
                },
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_bad.status_code, status.HTTP_400_BAD_REQUEST, f"Expected 400 for rating={bad_rating!r}")

        # Feedback exceeding 1000 chars
        r_long_fb = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order_single.id),
                "reviews": [
                    {
                        "menu_item_id": str(self.item1.id),
                        "rating": 5,
                        "feedback_text": "x" * 1001,
                    }
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_long_fb.status_code, status.HTTP_400_BAD_REQUEST)

        # Menu item not belonging to the order
        r_wrong_item = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order_single.id),
                "reviews": [{"menu_item_id": str(self.unpurchased_item.id), "rating": 5}],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_wrong_item.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(r_wrong_item.data["code"], "ITEM_NOT_IN_ORDER")

        # Duplicate item within same payload -> 409 DUPLICATE_REVIEW
        r_dup_payload = self.client.post(
            "/api/v1/reviews/",
            {
                "order_id": str(self.collected_order_single.id),
                "reviews": [
                    {"menu_item_id": str(self.item1.id), "rating": 5},
                    {"menu_item_id": str(self.item1.id), "rating": 4},
                ],
            },
            format="json",
            **self.student_headers,
        )
        self.assertEqual(r_dup_payload.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(r_dup_payload.data["code"], "DUPLICATE_REVIEW")

        # Uncollected order statuses -> 400 ORDER_NOT_COLLECTED
        for bad_status in ("PLACED", "ACCEPTED", "PREPARING", "READY", "CANCELLED", "NO_SHOW"):
            uncollected = PublicOrder.objects.create(
                id=uuid.uuid4(),
                tenant_id=self.tenant_id,
                canteen_id=self.canteen_id,
                user_id=self.student_id,
                order_number=50,
                status=bad_status,
            )
            PublicOrderItem.objects.create(
                id=uuid.uuid4(),
                order_id=uncollected.id,
                menu_item_id=self.item1.id,
                quantity=1,
                unit_price=Decimal("120.00"),
            )
            r_uncol = self.client.post(
                "/api/v1/reviews/",
                {
                    "order_id": str(uncollected.id),
                    "reviews": [{"menu_item_id": str(self.item1.id), "rating": 5}],
                },
                format="json",
                **self.student_headers,
            )
            self.assertEqual(r_uncol.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(r_uncol.data["code"], "ORDER_NOT_COLLECTED")

    def test_auth_permissions_ownership_and_cross_tenant_isolation(self) -> None:
        payload = {
            "order_id": str(self.collected_order_single.id),
            "reviews": [{"menu_item_id": str(self.item1.id), "rating": 5}],
        }

        # Unauthenticated -> 401
        r_unauth = self.client.post("/api/v1/reviews/", payload, format="json")
        self.assertEqual(r_unauth.status_code, status.HTTP_401_UNAUTHORIZED)

        # Password setup incomplete -> 403
        r_unsetup = self.client.post("/api/v1/reviews/", payload, format="json", **self.unsetup_headers)
        self.assertEqual(r_unsetup.status_code, status.HTTP_403_FORBIDDEN)

        # Non-consumer role (CANTEEN_ADMIN) -> 403
        r_admin = self.client.post("/api/v1/reviews/", payload, format="json", **self.admin_headers)
        self.assertEqual(r_admin.status_code, status.HTTP_403_FORBIDDEN)

        # Another consumer in same tenant -> 403
        r_other_user = self.client.post("/api/v1/reviews/", payload, format="json", **self.other_student_headers)
        self.assertEqual(r_other_user.status_code, status.HTTP_403_FORBIDDEN)

        # Cross-tenant consumer -> 404 ORDER_NOT_FOUND
        r_other_tenant = self.client.post("/api/v1/reviews/", payload, format="json", **self.other_tenant_headers)
        self.assertEqual(r_other_tenant.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(r_other_tenant.data["code"], "ORDER_NOT_FOUND")

        # Tenant header mismatch -> 403
        r_header_mismatch = self.client.post(
            "/api/v1/reviews/",
            payload,
            format="json",
            HTTP_AUTHORIZATION=self.student_headers["HTTP_AUTHORIZATION"],
            HTTP_X_TENANT_SLUG="beta-uni",
        )
        self.assertEqual(r_header_mismatch.status_code, status.HTTP_403_FORBIDDEN)
