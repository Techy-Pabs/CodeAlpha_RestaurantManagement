from django.urls import path

from .views import SalesReportView, StockAlertsView, TopItemsReportView

app_name = "reports"

urlpatterns = [
    path("reports/sales/", SalesReportView.as_view(), name="sales"),
    path("reports/top-items/", TopItemsReportView.as_view(), name="top-items"),
    path("reports/stock-alerts/", StockAlertsView.as_view(), name="stock-alerts"),
]
