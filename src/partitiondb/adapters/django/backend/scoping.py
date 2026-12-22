"""Fail closed when results opened in one tenant scope are consumed in another."""

from django.core.exceptions import ImproperlyConfigured

from partitiondb.tenancy.identity import current_tenant


def scoped_rows(rows, opened):
    """Yield rows only while the tenant that opened them is still the active one.

    The check is per row because Django buffers rows and builds instances lazily.
    Results opened outside a tenant scope are shared data and pass through.
    """
    if opened is None:
        yield from rows
        return
    for row in rows:
        if current_tenant(required=False) != opened:
            raise ImproperlyConfigured("Tenant results were consumed outside the scope that opened them")
        yield row
