"""MERGE planning (pure SQL generation)."""

import pytest

from cdc_applier.sink import MergePlanner

COLS = ["id", "name", "note", "_cdc_op", "_cdc_position"]


def test_hard_delete_plan_with_guard():
    plan = MergePlanner(["id"], [], "hard", True).plan(COLS, [])
    assert plan.predicate == 't."id" = s."id"'
    kinds = [c.kind for c in plan.clauses]
    assert kinds == ["delete", "update", "insert"]
    delete, update, insert = plan.clauses
    assert (
        "s.\"_cdc_op\" = 'd'" in delete.predicate
        and 's."_cdc_position" > t."_cdc_position"' in delete.predicate
    )
    assert "IS NULL" in update.predicate
    assert '"id"' not in update.assignments  # keys are never rewritten
    assert insert.predicate == "s.\"_cdc_op\" <> 'd'" and set(insert.assignments) == {f'"{c}"' for c in COLS}


def test_soft_delete_plan_marks_rows():
    plan = MergePlanner(["id"], [], "soft", True).plan(
        COLS + ["_deleted", "_deleted_at", "_cdc_source_ts", "_silver_processed_at", "_source"], []
    )
    tombstone, upsert, insert = plan.clauses
    assert tombstone.kind == "update" and '"_deleted"' in tombstone.assignments
    assert '"name"' not in tombstone.assignments  # business columns keep their last value
    assert insert.predicate is None  # unseen deletes are inserted as deleted rows


def test_guard_can_be_disabled():
    plan = MergePlanner(["id"], [], "hard", False).plan(COLS, [])
    assert all("_cdc_position" not in (c.predicate or "") for c in plan.clauses)


def test_composite_keys_partitions_and_quoting():
    plan = MergePlanner(["order_id", "Line No"], ["region"], "hard", True).plan(
        ["order_id", "Line No", "region", "x"], []
    )
    assert (
        plan.predicate
        == 't."order_id" = s."order_id" AND t."Line No" = s."Line No" AND t."region" = s."region"'
    )


def test_unavailable_columns_keep_target_value():
    plan = MergePlanner(["id"], [], "hard", True).plan(COLS, ["note"])
    update = plan.clauses[1]
    assert update.assignments['"note"'] == 'CASE WHEN s."__unavailable__note" THEN t."note" ELSE s."note" END'


def test_needs_a_key():
    with pytest.raises(ValueError):
        MergePlanner([], [], "hard", True).plan(COLS, [])
