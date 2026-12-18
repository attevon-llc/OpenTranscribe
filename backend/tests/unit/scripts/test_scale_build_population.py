"""Population determinism and shape (plan 7.6 "population determinism"; section 6 distributions)."""

from __future__ import annotations

import statistics

import pytest

from app.scripts.scale_dataset.population import Population
from app.scripts.scale_dataset.population import geometric
from app.scripts.scale_dataset.population import plan_totals
from app.scripts.scale_dataset.population import poisson
from app.scripts.scale_dataset.population import rng

POP = Population.load()


def test_same_dataset_id_gives_identical_users_and_files() -> None:
    a = [POP.plan_user("alpha", n) for n in range(1, 40)]
    b = [POP.plan_user("alpha", n) for n in range(1, 40)]
    assert a == b
    assert POP.plan_file("alpha", 7, 3) == POP.plan_file("alpha", 7, 3)


def test_a_user_does_not_depend_on_which_other_users_were_drawn() -> None:
    alone = POP.plan_user("alpha", 25)
    after_many = [POP.plan_user("alpha", n) for n in range(1, 60)][24]
    assert alone == after_many


def test_different_dataset_ids_give_different_libraries() -> None:
    a = [POP.plan_user("alpha", n).files for n in range(1, 60)]
    b = [POP.plan_user("bravo", n).files for n in range(1, 60)]
    assert a != b


def test_files_per_user_follow_the_plan_median_mean_and_cap() -> None:
    files = [POP.plan_user("dist", n).files for n in range(1, 4001)]
    assert min(files) >= 1
    assert max(files) <= POP.files_cap
    assert 6 <= statistics.median(files) <= 10  # plan: median 8
    assert 15 <= statistics.fmean(files) <= 26  # plan: mean about 20


def test_comments_edits_and_tag_shares_match_the_plan() -> None:
    plans = [POP.plan_file("dist", 1 + i // 50, 1 + i % 50) for i in range(4000)]
    none_comments = sum(p.comments == 0 for p in plans) / len(plans)
    none_edits = sum(p.edits == 0 for p in plans) / len(plans)
    assert 0.55 <= none_comments <= 0.68  # plan: 60 % have none
    assert 0.65 <= none_edits <= 0.76  # plan: 70 % have none
    assert all(len(p.tags) <= POP.tags_max for p in plans)
    assert all(len(set(p.tags)) == len(p.tags) for p in plans)
    assert max(p.tags[0] for p in plans if p.tags) < len(POP.vocabulary)


def test_tag_vocabulary_is_zipf_skewed() -> None:
    counts: dict[int, int] = {}
    for i in range(3000):
        for t in POP.plan_file("zipf", 1 + i // 30, 1 + i % 30).tags:
            counts[t] = counts.get(t, 0) + 1
    assert counts[0] > 3 * counts.get(len(POP.vocabulary) - 1, 1)


def test_plan_totals_equal_the_sum_of_the_per_entity_plans() -> None:
    totals = plan_totals(POP, "sum", 25)
    users = [POP.plan_user("sum", n) for n in range(1, 26)]
    assert totals["users"] == 25
    assert totals["files"] == sum(u.files for u in users)
    assert totals["collections"] == sum(u.collections for u in users)
    assert totals["comments"] == sum(
        POP.plan_file("sum", u.index, k).comments for u in users for k in range(1, u.files + 1)
    )


def test_tiers_are_the_plans_tiers() -> None:
    assert [(t.name, t.users, t.active_bots) for t in POP.tiers.values()] == [
        ("S", 10, 5),
        ("T1", 100, 50),
        ("T2", 1000, 250),
        ("T3", 10000, 1000),
    ]
    with pytest.raises(KeyError, match="known"):
        POP.tier("T9")


def test_rng_is_keyed_by_every_part() -> None:
    assert rng("d", "a", 1).random() == rng("d", "a", 1).random()
    assert rng("d", "a", 1).random() != rng("d", "a", 2).random()
    assert rng("d", "a", 1).random() != rng("e", "a", 1).random()


def test_poisson_and_geometric_means() -> None:
    r = rng("means")
    assert 3.7 <= statistics.fmean(poisson(r, 4) for _ in range(4000)) <= 4.3
    assert 5.4 <= statistics.fmean(geometric(r, 6) for _ in range(4000)) <= 6.6
