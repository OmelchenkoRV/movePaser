"""
Unit tests for `_split_statements` in
alembic/versions/012_consolidated_baseline.py.

asyncpg's prepared-statement protocol rejects multi-statement SQL, so
the consolidated baseline migration has to split each schema block
into individual statements. The splitter must respect $$ function
bodies (semicolons inside a function body must NOT split the statement)
- the previous mistake was passing the whole block as one prepared
statement, which CI rejected with PostgresSyntaxError.

These tests pin the splitter's behaviour so it can't silently regress.
"""
import importlib.util
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]


# Load the migration module by file path - alembic/versions is not a
# package (no __init__.py), so we can't `from alembic.versions.012... import`.
def _load_migration():
    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "012_consolidated_baseline.py"
    spec = importlib.util.spec_from_file_location("alembic_012", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestSplitStatements:
    def setup_method(self):
        self.split = _load_migration()._split_statements

    def test_single_statement(self):
        assert self.split("CREATE TABLE foo (id int);") == [
            "CREATE TABLE foo (id int);"
        ]

    def test_two_statements_split(self):
        sql = "CREATE TABLE a (id int);\nCREATE TABLE b (id int);"
        assert self.split(sql) == [
            "CREATE TABLE a (id int);",
            "CREATE TABLE b (id int);",
        ]

    def test_blank_lines_ignored(self):
        sql = "\n\nCREATE TABLE a (id int);\n\n\nCREATE TABLE b (id int);\n"
        out = self.split(sql)
        assert len(out) == 2
        assert out[0] == "CREATE TABLE a (id int);"

    def test_inline_comment_preserved(self):
        sql = "-- a comment\nCREATE TABLE a (id int);"
        assert self.split(sql) == ["-- a comment\nCREATE TABLE a (id int);"]

    def test_multiline_statement_kept_together(self):
        sql = (
            "CREATE TABLE a (\n"
            "    id int,\n"
            "    name text\n"
            ");"
        )
        assert self.split(sql) == [
            "CREATE TABLE a (\n    id int,\n    name text\n);"
        ]

    def test_dollar_quoted_function_body_not_split_on_inner_semicolons(self):
        """The whole CREATE FUNCTION block must stay as ONE statement -
        the semicolons inside $$ ... $$ must NOT trigger a split."""
        sql = (
            "CREATE OR REPLACE FUNCTION foo()\n"
            "RETURNS TRIGGER AS $$\n"
            "BEGIN\n"
            "    NEW.updated_at = now();\n"
            "    RETURN NEW;\n"
            "END;\n"
            "$$ LANGUAGE plpgsql;"
        )
        out = self.split(sql)
        assert len(out) == 1
        assert "BEGIN" in out[0]
        assert "END;" in out[0]
        assert "$$ LANGUAGE plpgsql;" in out[0]

    def test_function_followed_by_trigger(self):
        """Function body + a subsequent DROP/CREATE TRIGGER must split
        into THREE separate statements (function, drop trigger, create)."""
        sql = (
            "CREATE OR REPLACE FUNCTION foo()\n"
            "RETURNS TRIGGER AS $$\n"
            "BEGIN\n"
            "    RETURN NEW;\n"
            "END;\n"
            "$$ LANGUAGE plpgsql;\n"
            "\n"
            "DROP TRIGGER IF EXISTS trg ON tbl;\n"
            "CREATE TRIGGER trg BEFORE UPDATE ON tbl\n"
            "FOR EACH ROW EXECUTE FUNCTION foo();"
        )
        out = self.split(sql)
        assert len(out) == 3
        assert "CREATE OR REPLACE FUNCTION foo()" in out[0]
        assert out[1].startswith("DROP TRIGGER IF EXISTS")
        assert out[2].startswith("CREATE TRIGGER trg")

    def test_consolidated_baseline_blocks_split_into_many_statements(self):
        """Sanity check: each of the 6 schema blocks in 012 splits into
        a non-trivial number of statements. If a refactor accidentally
        collapses a block into a single string, this catches it."""
        module = _load_migration()
        blocks = {
            'core': module._CORE_SCHEMA,
            'scrape_state': module._SCRAPE_STATE_SCHEMA,
            'users_and_notifications': module._USERS_AND_NOTIFICATIONS_SCHEMA,
            'tasks_and_scheduler': module._TASKS_AND_SCHEDULER_SCHEMA,
            'functions_and_triggers': module._FUNCTIONS_AND_TRIGGERS,
            'scheduled_tasks_seed': module._SCHEDULED_TASKS_SEED,
        }
        for name, sql in blocks.items():
            out = self.split(sql)
            assert len(out) >= 2, (
                f"Block '{name}' split into {len(out)} statement(s); "
                "expected at least 2 - did the block content shrink?"
            )
            # No statement should contain unmatched $$ - that would mean
            # we split inside a function body.
            for i, stmt in enumerate(out):
                assert stmt.count('$$') % 2 == 0, (
                    f"Block '{name}' statement {i} has unmatched $$:\n{stmt}"
                )
