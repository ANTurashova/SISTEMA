from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("agents/", views.agents, name="agents"),
    path("runs/", views.runs, name="runs"),
    path("usage/", views.usage, name="usage"),
    path("models/", views.models, name="models"),
    path("login/", LoginView.as_view(template_name="dashboard/login.html",
                                     authentication_form=views.OwnerLoginForm), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
]
