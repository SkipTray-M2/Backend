from django.urls import path

from pickups.views import (
    CanteenPickupQueueView,
    IssuePickupTokenView,
    StudentPickupTokenView,
    VerifyPickupTokenView,
)

app_name = "pickups"

urlpatterns = [
    path("issue/<uuid:order_id>/", IssuePickupTokenView.as_view(), name="issue-token"),
    path("my-token/<uuid:order_id>/", StudentPickupTokenView.as_view(), name="my-token"),
    path("verify/", VerifyPickupTokenView.as_view(), name="verify-token"),
    path("canteen/<uuid:canteen_id>/queue/", CanteenPickupQueueView.as_view(), name="canteen-queue"),
]