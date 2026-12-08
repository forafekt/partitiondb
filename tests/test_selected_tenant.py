"""Explicit tenant selection on shared hosts (SelectedTenantMiddleware)."""

from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import Http404, HttpResponse
from django.test import RequestFactory, override_settings

from partitiondb import Tenant, current_tenant
from partitiondb.adapters.django.routing import middleware as boundary
from partitiondb.adapters.django.routing.middleware import SelectedTenantMiddleware
from tests.django_setup import configure

configure()

ALPHA, BETA = Tenant("alpha", "t_alpha"), Tenant("beta", "t_beta")


def select(request):
    key = request.headers.get("X-Tenant")
    if key is None:
        return None
    if key == "alpha":
        return ALPHA
    if key == "beta":
        return BETA
    raise PermissionDenied("Tenant access denied")


def config(**extra):
    return dict(
        settings.PARTITIONDB,
        SHARED_HOSTS=["platform.test"],
        SHARED_URLCONF="tests.admin_urls",
        TENANT_SELECTOR="tests.test_selected_tenant.select",
        AUTHORIZE="tests.test_selected_tenant.allow_alpha",
        **extra,
    )


def allow_alpha(request, tenant):
    return tenant.id == "alpha"


@pytest.fixture
def recorded(monkeypatch):
    seen = []

    @contextmanager
    def fake_atomic(tenant, **_):
        from partitiondb import tenant_scope

        with tenant_scope(tenant):
            seen.append(("enter", tenant.id))
            yield
            seen.append(("leave", tenant.id))

    @contextmanager
    def fake_urlconf(request, urlconf):
        yield

    monkeypatch.setattr(boundary, "atomic_tenant", fake_atomic)
    monkeypatch.setattr(boundary, "request_urlconf", fake_urlconf)
    monkeypatch.setattr(boundary, "tenant_policy", lambda tenant: Mock(urlconf="tests.admin_urls"))
    return seen


def run(host, **headers):
    seen = {}

    def view(request):
        seen["tenant"] = current_tenant(required=False)
        seen["request_tenant"] = getattr(request, "tenant", None)
        return HttpResponse("ok")

    with override_settings(ALLOWED_HOSTS=["*"], PARTITIONDB=config()):
        middleware = SelectedTenantMiddleware(view)
        request = RequestFactory().get("/api/things/", HTTP_HOST=host, **headers)
        return middleware(request), seen


def test_a_selected_member_tenant_runs_the_request_in_that_tenant(recorded):
    response, seen = run("platform.test", HTTP_X_TENANT="alpha")
    assert response.status_code == 200
    assert seen["tenant"] == ALPHA and seen["request_tenant"] == ALPHA
    assert recorded == [("enter", "alpha"), ("leave", "alpha")]
    assert current_tenant(required=False) is None


def test_selection_never_replaces_authorization(recorded):
    with pytest.raises(PermissionDenied):
        run("platform.test", HTTP_X_TENANT="beta")  # selector accepts it, AUTHORIZE refuses
    assert recorded == []
    assert current_tenant(required=False) is None


def test_the_selector_may_refuse_and_nothing_is_entered(recorded):
    with pytest.raises(PermissionDenied):
        run("platform.test", HTTP_X_TENANT="nobody")
    assert recorded == []


def test_without_a_selection_a_shared_host_stays_a_shared_request(recorded):
    response, seen = run("platform.test")
    assert response.status_code == 200
    assert seen["tenant"] is None and seen["request_tenant"] is None
    assert recorded == []


def test_a_tenant_host_ignores_the_selector(recorded):
    with override_settings(ALLOWED_HOSTS=["*"], PARTITIONDB=config(RESOLVER="tests.test_django.resolve")):
        middleware = SelectedTenantMiddleware(lambda request: HttpResponse("ok"))
        request = RequestFactory().get("/", HTTP_HOST="unknown.test", HTTP_X_TENANT="alpha")
        with pytest.raises(Http404):
            middleware(request)
    assert recorded == []


def test_the_selector_must_return_a_tenant_or_none(recorded):
    with override_settings(ALLOWED_HOSTS=["*"], PARTITIONDB=dict(config(), TENANT_SELECTOR=lambda request: "alpha")):
        middleware = SelectedTenantMiddleware(lambda request: HttpResponse("ok"))
        with pytest.raises(TypeError):
            middleware(RequestFactory().get("/", HTTP_HOST="platform.test"))


def test_selection_requires_a_selector_and_an_authorize_callback():
    with override_settings(ALLOWED_HOSTS=["*"], PARTITIONDB=dict(config(), TENANT_SELECTOR=None)):
        with pytest.raises(ImproperlyConfigured):
            SelectedTenantMiddleware(Mock())
    with override_settings(ALLOWED_HOSTS=["*"], PARTITIONDB=dict(config(), AUTHORIZE=None)):
        with pytest.raises(ImproperlyConfigured, match="AUTHORIZE"):
            SelectedTenantMiddleware(Mock())
