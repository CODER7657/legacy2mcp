"""The texts a VB variable can hold, statement by statement."""

from __future__ import annotations

import pytest

from legacy2mcp.analysis.analyzers.vb6.values import GAP, MAX_TEXT, MAX_VALUES, Values, union


@pytest.fixture
def values():
    return Values(lambda name: name.startswith("outside") or "." in name)


def test_union_keeps_order_and_marks_what_it_drops():
    assert union(["a", "b"], ["b", "c"]) == ["a", "b", "c"]
    many = union([GAP], [str(i) for i in range(MAX_VALUES * 2)])
    assert len(many) == MAX_VALUES and many[-1] == GAP


def test_store_replaces(values):
    values.store("a", ["1"])
    values.store("a", ["2"])
    assert values.known("a") == ["2"]
    assert values.known("b") == []


def test_branches(values):
    values.store("a", ["1"])
    values.open("if")
    values.store("a", ["2"])
    values.branch(("if",), last=True)
    assert values.known("a") == ["1"]
    values.store("a", ["3"])
    values.close("if")
    assert values.known("a") == ["2", "3"]


def test_a_branch_without_else_keeps_the_old_value(values):
    values.store("a", ["1"])
    values.open("if")
    values.store("a", ["2"])
    values.store("outside", ["x"])
    values.close("if")
    assert values.known("a") == ["1", "2"]
    assert values.known("outside") == [GAP, "x"]


def test_inner_block_changes_the_outer_one(values):
    values.store("a", ["1"])
    values.open("if")
    values.open("if")
    values.store("a", ["2"])
    values.branch(("if",), last=True)
    values.store("a", ["3"])
    values.close("if")
    values.close("if")
    assert values.known("a") == ["1", "2", "3"]


def test_loop_starts_with_what_the_last_round_left(values):
    for _ in range(2):
        values.restart()
        values.store("a", ["1"])
        values.open("loop")
        first = values.known("a")
        values.store("a", ["2"])
        values.close("loop")
    assert first == ["1", "2"]


def test_unclosed_and_stray_ends(values):
    values.close("if")
    values.open("if")
    values.open("loop")
    values.store("a", ["1"])
    values.close("if")
    values.close("loop")
    assert values.known("a") == ["1"]


def test_too_many_blocks_give_up_the_order(values):
    values.store("a", ["1"])
    for _ in range(500):
        values.open("if")
    values.store("a", ["2"])
    assert values.known("a") == ["1", "2"]


def test_forget(values):
    values.forget("a")
    assert values.known("a") == []
    values.store("a", ["1"])
    values.store("cmd.sql", ["2"])
    values.forget("a")
    values.forget_object("cmd")
    assert values.known("a") == ["1", GAP]
    assert values.known("cmd.sql") == ["2", GAP]


def test_join(values):
    assert values.join([["a"], ["b", "c"], ["d"]]) == ["abd", "acd"]
    assert values.join([]) == [""]


def test_join_marks_a_text_that_was_cut(values):
    texts = values.join([["a" * MAX_TEXT], ["b"], ["c"]])
    assert GAP in texts
    assert all(len(text) <= MAX_TEXT + 1 for text in texts)


def test_add_keeps_the_other_values(values):
    values.store("a", ["1"])
    values.add("a", ["2"])
    assert values.known("a") == ["1", "2", GAP]
    values.add("b", ["1"], complete=True)
    assert values.known("b") == ["1"]


def test_names_of_one_object(values):
    values.same_object("b", "a")
    values.same_object("c", "b")
    values.store("a.sql", ["1"])
    assert "1" in values.known("c.sql")
    values.store("c.sql", ["2"])
    assert set(values.known("a.sql")) >= {"1", "2"}
    assert values.known("c.sql") == ["2"]


def test_another_object_under_the_same_name(values):
    values.store("a.sql", ["1"])
    values.replace_object("a")
    assert values.known("a.sql") == [GAP]


def test_an_object_reached_from_itself(values):
    values.store("node.sql", ["1"])
    values.same_object("next", "node.next")
    values.same_object("node", "next")
    for _ in range(100):
        values.store("node.sql", ["1"])
        values.forget_object("node")
    assert GAP in values.known("node.sql")
    assert len(values.every) < 10


def test_forgetting_is_not_reading(values):
    values.store("a", ["1"])
    values.store("b", ["2"])
    values.next_statement()
    values.known("b")
    values.forget("a")
    assert "b" not in values._sources["a"]
