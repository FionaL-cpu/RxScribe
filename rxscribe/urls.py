from django.urls import path

from careplan import api, views

urlpatterns = [
    path("", views.new_order, name="new_order"),
    path("orders/", views.order_list, name="order_list"),
    path("orders/<int:pk>/", views.order_detail, name="order_detail"),
    path("api/llm-logs", api.llm_logs, name="llm_logs"),
    path("api/llm-costs", api.llm_costs, name="llm_costs"),
]
