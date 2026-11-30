import pytest
from django.test import Client

pytestmark = pytest.mark.django_db
HOST = {"HTTP_HOST": "localhost"}
PAGES = ("/", "/agents/", "/runs/", "/usage/", "/models/")


def test_dashboard_is_only_for_owner(django_user_model):
    client = Client()
    for url in PAGES:
        response = client.get(url, **HOST)
        assert response.status_code == 302 and response.url.startswith("/login/")
    outsider = django_user_model.objects.create_user("viewer", password="test-password")
    response = client.post("/login/", {"username": "viewer", "password": "test-password"}, **HOST)
    assert "только владелец" in response.content.decode()
    client.force_login(outsider)
    assert client.get("/usage/", **HOST).status_code == 302
