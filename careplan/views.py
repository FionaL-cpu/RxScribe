from django.shortcuts import get_object_or_404, redirect, render

from .forms import OrderForm
from .llm import generate_care_plan
from .models import Order


def new_order(request):
    if request.method == "POST":
        form = OrderForm(request.POST)
        if form.is_valid():
            order = form.save()
            result = generate_care_plan(order)
            order.care_plan = result.care_plan
            order.generation_status = result.status
            order.attempts = result.attempts
            order.model_used = result.model
            order.prompt_version = result.prompt_version
            order.evidence = result.evidence
            order.save()
            return redirect("order_detail", pk=order.pk)
    else:
        form = OrderForm()
    return render(request, "careplan/form.html", {"form": form})


def order_detail(request, pk):
    order = get_object_or_404(Order, pk=pk)
    return render(request, "careplan/result.html", {"order": order})


def order_list(request):
    return render(request, "careplan/list.html", {"orders": Order.objects.all()})
