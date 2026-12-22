"""PostgreSQL evidence that fresh cursors on reused connections follow the active tenant."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from partitiondb import current_tenant, tenant_scope
from tests.django_setup import configure

configure()
from apps.workspaces.models import Workspace
from asgiref.sync import async_to_sync, sync_to_async
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import override_settings

from partitiondb.adapters.django.routing.scope import atomic_tenant
from tests.test_django import schemas  # noqa: F401  (fixture)

pytestmark = pytest.mark.postgres


@pytest.fixture
def seeded(schemas):  # noqa: F811
    for tenant in schemas:
        call_command("migrate_tenant", tenant.schema, verbosity=0)
        with atomic_tenant(tenant):
            Workspace.objects.create(name=tenant.id)
    return schemas


def session():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid(), current_setting('search_path')")
        return cursor.fetchone()


def names():
    return list(Workspace.objects.values_list("name", flat=True))


def test_persistent_connection_is_repointed_for_every_scope(seeded):
    pid = session()[0]
    for tenant in seeded * 3:
        with tenant_scope(tenant):
            assert names() == [tenant.id]
            assert session() == (pid, f'"{tenant.schema}"')
        assert session() == (pid, '"public"')


def test_failed_statement_does_not_leave_the_previous_tenant_selected(seeded):
    first, second = seeded
    pid = session()[0]
    with tenant_scope(first), pytest.raises(DatabaseError), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")
    with tenant_scope(second):
        assert names() == [second.id]
        assert session()[0] == pid
    assert session() == (pid, '"public"')


def test_savepoint_recovery_keeps_the_tenant(seeded):
    first = seeded[0]
    with atomic_tenant(first):
        with pytest.raises(DatabaseError), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1/0")
        assert names() == [first.id]


def test_concurrent_threads_reuse_their_connection_across_tenants(seeded):
    def work(start):
        try:
            pids = set()
            for index in range(start, start + 10):
                tenant = seeded[index % 2]
                with tenant_scope(tenant):
                    assert names() == [tenant.id]
                    pids.add(session()[0])
            return len(pids) == 1 and current_tenant(required=False) is None
        finally:
            connection.close()

    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(work, range(16)))


def test_concurrent_async_callers_share_one_connection_safely(seeded):
    def read(tenant):
        with tenant_scope(tenant):
            return names(), session()[0]

    async def run():
        return await asyncio.gather(*(sync_to_async(read)(seeded[i % 2]) for i in range(20)))

    results = async_to_sync(run)()
    assert [found for found, _ in results] == [[seeded[i % 2].id] for i in range(20)]
    assert len({pid for _, pid in results}) == 1


LAZY = {
    "chunked": lambda: Workspace.objects.order_by("pk").iterator(chunk_size=1),
    "buffered": lambda: Workspace.objects.order_by("pk").iterator(chunk_size=100),
    "values": lambda: Workspace.objects.order_by("pk").values_list("name").iterator(),
    "raw": lambda: Workspace.objects.raw("SELECT * FROM workspaces_workspace ORDER BY id").iterator(),
}


@pytest.mark.parametrize("opener", LAZY.values(), ids=LAZY.keys())
@pytest.mark.parametrize("debug", [False, True], ids=["plain", "debug"])
def test_lazy_results_cannot_be_consumed_in_another_scope(seeded, opener, debug):
    first, second = seeded
    with override_settings(DEBUG=debug):
        with tenant_scope(first):
            Workspace.objects.create(name="extra")
            rows = opener()
            next(rows)
        for scope in (second, None):
            with tenant_scope(scope), pytest.raises(ImproperlyConfigured):
                next(rows)
            # A failed generator is exhausted, so reopen for the next scope.
            with tenant_scope(first):
                rows = opener()
                next(rows)
        with tenant_scope(first):
            assert next(rows) is not None


def test_stale_instance_cannot_be_refreshed_in_another_tenant(seeded):
    first, second = seeded
    with tenant_scope(first):
        item = Workspace.objects.get()
    bypasses = [{}, {"using": "default"}, {"from_queryset": Workspace.objects.all()}]
    for arguments in bypasses:
        with tenant_scope(second), pytest.raises(ImproperlyConfigured):
            item.refresh_from_db(**arguments)
    with tenant_scope(first):
        item.refresh_from_db()
        assert item.name == first.id
