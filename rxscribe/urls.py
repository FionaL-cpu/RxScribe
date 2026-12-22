from django.urls import path

from careplan import views

urlpatterns = [
    path("", views.new_order, name="new_order"),
    path("orders/", views.order_list, name="order_list"),
    path("orders/<int:pk>/", views.order_detail, name="order_detail"),
]
