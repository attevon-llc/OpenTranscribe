"""The alias moves of a chunk-index migration and swap are ONE ``_aliases`` call (#1232 Lane A).

OpenSearch runs every action of one ``POST /_aliases`` request atomically: "there's no moment
when the alias points to both indexes or to neither"
(https://docs.opensearch.org/latest/api-reference/alias/aliases-api/). Split into a separate
delete and a separate alias create, a writer landing in between auto-creates a concrete
``transcript_chunks`` with a dynamic mapping, and a reader in between sees no index at all.
These tests pin the body, because the atomicity is only as good as the body that asks for it.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.services.opensearch_service import alias_swap
from app.services.search import chunk_index_topology as topo

LEGACY = "transcript_chunks"
NEW = "transcript_chunks_v6_0001"
OLD = "transcript_chunks_v6_0001"
NEXT = "transcript_chunks_v6_0002"


def _actions(body: dict) -> list[tuple[str, dict]]:
    return [next(iter(a.items())) for a in body["actions"]]


def test_migration_is_remove_index_plus_both_adds_in_one_body():
    body = alias_swap.build_aliases_body(topo.migration_actions(LEGACY, NEW))
    actions = _actions(body)
    assert actions[0] == ("remove_index", {"index": LEGACY})
    assert (
        "add",
        {"index": NEW, "alias": topo.write_alias(), "is_write_index": True},
    ) in actions
    assert ("add", {"index": NEW, "alias": topo.read_alias()}) in actions
    assert ("add", {"index": NEW, "alias": topo.all_alias()}) in actions
    assert len(actions) == 4


def test_swap_moves_read_and_write_flag_and_keeps_old_for_rewrites():
    actions = _actions(alias_swap.build_aliases_body(topo.swap_actions(OLD, NEXT)))
    assert ("add", {"index": NEXT, "alias": topo.write_alias(), "is_write_index": True}) in actions
    assert ("add", {"index": OLD, "alias": topo.write_alias(), "is_write_index": False}) in actions
    assert ("remove", {"index": OLD, "alias": topo.read_alias()}) in actions
    assert ("add", {"index": NEXT, "alias": topo.read_alias()}) in actions
    # The old index must stay in the rewrite alias: an ACL revoke or an erasure during the
    # retention window has to reach it, or a rollback resurrects what was revoked.
    assert ("remove", {"index": OLD, "alias": topo.write_alias()}) not in actions


def test_attach_building_index_never_takes_the_write_flag_and_pins_the_live_one():
    actions = _actions(alias_swap.build_aliases_body(topo.attach_building_actions(OLD, NEXT)))
    # With two members and no explicit write index the alias rejects every bulk write,
    # so the live index's flag is restated in the same call.
    assert ("add", {"index": OLD, "alias": topo.write_alias(), "is_write_index": True}) in actions
    assert ("add", {"index": NEXT, "alias": topo.write_alias(), "is_write_index": False}) in actions
    assert ("add", {"index": NEXT, "alias": topo.all_alias()}) in actions
    assert all(alias != topo.read_alias() for _, a in actions for alias in [a.get("alias")])


def test_retire_deletes_the_index_in_the_same_call():
    actions = _actions(alias_swap.build_aliases_body(topo.retire_actions(OLD)))
    assert actions == [("remove_index", {"index": OLD})]


def test_two_write_indices_for_one_alias_are_refused():
    with pytest.raises(ValueError, match="one write index"):
        alias_swap.build_aliases_body(
            [
                alias_swap.AliasAction.add("a", "w", is_write_index=True),
                alias_swap.AliasAction.add("b", "w", is_write_index=True),
            ]
        )


def test_an_empty_action_list_is_refused():
    with pytest.raises(ValueError):
        alias_swap.build_aliases_body([])


def test_apply_makes_exactly_one_update_aliases_call():
    client = MagicMock()
    alias_swap.apply_alias_actions(client, topo.migration_actions(LEGACY, NEW))
    assert client.indices.update_aliases.call_count == 1
    body = client.indices.update_aliases.call_args.kwargs["body"]
    assert len(body["actions"]) == 4
