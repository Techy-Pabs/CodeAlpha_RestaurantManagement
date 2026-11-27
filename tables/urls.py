from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import AvailabilityView, MyReservationViewSet, ReservationViewSet

app_name = "tables"

router = SimpleRouter()
router.register("reservations", ReservationViewSet, basename="reservation")
router.register("me/reservations", MyReservationViewSet, basename="my-reservation")

urlpatterns = [
    path("tables/availability/", AvailabilityView.as_view(), name="availability"),
    *router.urls,
]
