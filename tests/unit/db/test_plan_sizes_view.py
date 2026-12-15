"""
v_plan_sizes (Alembic 047) holds the size rule of
db/repositories/floorplans.py as it stood when the revision was written.
When the rule changes, this fails: add a revision that runs
plan_sizes_view_sql() again, and point REVISION at it.
"""
import importlib.util
from pathlib import Path

import pytest

from db.repositories.floorplans import plan_sizes_view_sql

pytestmark = [pytest.mark.unit]

REVISION = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "047_add_plan_sizes_view.py"


def test_the_view_holds_the_size_rule_as_it_stands():
    spec = importlib.util.spec_from_file_location("revision_047", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.VIEW_SQL == plan_sizes_view_sql(), (
        "The size rule changed: add an Alembic revision that runs plan_sizes_view_sql() again")
