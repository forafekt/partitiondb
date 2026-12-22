"""Detect accidental model-instance reuse across tenant boundaries."""

from functools import wraps

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Model
from django.db.models.signals import post_init, pre_delete, pre_save

from partitiondb.adapters.django.routing.router import app_sets
from partitiondb.tenancy.identity import current_tenant


def capture_scope(sender, instance, **kwargs):
    if sender._meta.app_label in app_sets()[1]:
        instance._partitiondb_tenant = current_tenant(required=False)


def verify_scope(sender, instance, using, **kwargs):
    if sender._meta.app_label in app_sets()[1]:
        tenant = current_tenant()
        if getattr(instance, "_partitiondb_tenant", None) != tenant or using != tenant.database:
            raise ImproperlyConfigured("Tenant model instance crossed its routing boundary")


def guard_refresh():
    """using= and from_queryset= skip the router, so check refresh_from_db itself."""
    original = Model.refresh_from_db
    if getattr(original, "_partitiondb_guard", False):
        return

    @wraps(original)
    def refresh_from_db(self, *args, **kwargs):
        origin = getattr(self, "_partitiondb_tenant", None)
        if origin is not None and origin != current_tenant(required=False):
            raise ImproperlyConfigured("Tenant model instance crossed its routing boundary")
        return original(self, *args, **kwargs)

    refresh_from_db._partitiondb_guard = True
    Model.refresh_from_db = refresh_from_db


def connect():
    guard_refresh()
    post_init.connect(capture_scope, weak=False, dispatch_uid="partitiondb.capture_scope")
    pre_save.connect(verify_scope, weak=False, dispatch_uid="partitiondb.verify_scope")
    pre_delete.connect(verify_scope, weak=False, dispatch_uid="partitiondb.verify_delete_scope")
