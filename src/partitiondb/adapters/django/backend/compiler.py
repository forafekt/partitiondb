"""PostgreSQL compilers whose row iteration stays inside its tenant scope."""

from django.db.backends.postgresql.compiler import (
    SQLAggregateCompiler,
    SQLDeleteCompiler,
    SQLInsertCompiler,
    SQLUpdateCompiler,
)
from django.db.backends.postgresql.compiler import SQLCompiler as PostgreSQLCompiler

from partitiondb.adapters.django.backend.scoping import scoped_rows
from partitiondb.tenancy.identity import current_tenant

__all__ = ["SQLAggregateCompiler", "SQLCompiler", "SQLDeleteCompiler", "SQLInsertCompiler", "SQLUpdateCompiler"]


class SQLCompiler(PostgreSQLCompiler):
    def results_iter(self, *args, **kwargs):
        # Called in the same step that executed the query, so this is its scope.
        rows = super().results_iter(*args, **kwargs)
        return scoped_rows(rows, current_tenant(required=False))
