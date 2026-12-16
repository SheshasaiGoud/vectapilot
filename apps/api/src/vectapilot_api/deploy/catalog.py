"""The business-table catalog query (ADR 0009), shared by the canary suite (tests/canary/
catalog.py) and the preflight (M10 PR 7), so both find the same tables. Moved here verbatim from
the canary suite; tests/deploy/test_catalog.py pins that the canary still uses these strings.

The business tables are found, never listed: every queryable relation outside the system schemas
with a live `business_id` column. `pg_catalog` (not `information_schema`, which hides objects the
current role has no privilege on) so nothing is missed whoever runs the query.
"""

from typing import Final

# `pg_*` schemas (catalog, toast, temporary) and information_schema are Postgres', not ours.
# relkind: r table, p partitioned table, v view, m materialized view, f foreign table.
HAS_BUSINESS_ID: Final = """
    c.relkind IN ('r', 'p', 'v', 'm', 'f')
    AND NOT starts_with(n.nspname, 'pg_') AND n.nspname <> 'information_schema'
    AND EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a
                WHERE a.attrelid = c.oid AND a.attname = 'business_id'
                  AND a.attnum > 0 AND NOT a.attisdropped)
"""

BUSINESS_RELATIONS: Final = f"""
    SELECT c.oid::regclass::text AS name, c.relkind::text AS kind,
           c.relrowsecurity, c.relforcerowsecurity,
           coalesce(c.reloptions, '{{}}')::text[] AS options
    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE {HAS_BUSINESS_ID}
    ORDER BY 1
    """  # noqa: S608 (a constant, no input)
"""Each relation with a `business_id` column: name (`oid::regclass::text`, quoted), kind, RLS
enabled, RLS forced, options."""

TABLE_KINDS: Final = frozenset({"r", "p"})
"""`pg_class.relkind` of a table that holds rows: table, partitioned table."""
