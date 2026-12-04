from autolister.intake.grouping import check_coverage, fallback_plan, plan_from_output
from autolister.llm.schemas import GroupOutput


def out(items, excluded=(), unsure=()):
    return GroupOutput.model_validate({
        "items": [{"photos": p, "name": f"item {i}"} for i, p in enumerate(items, 1)],
        "excluded": [{"photo": p, "reason": "flou"} for p in excluded],
        "unsure": list(unsure),
    })


def test_complete_coverage_is_trusted():
    o = out([[1, 2, 3], [4, 5]], excluded=[6])
    assert check_coverage(6, o).ok
    plan = plan_from_output(6, o)
    assert plan.trusted and plan.groups == [("item 1", [0, 1, 2]), ("item 2", [3, 4])]
    assert plan.excluded == [(5, "flou")] and plan.leftovers == [] and plan.reasons == []


def test_missing_duplicated_and_unknown_numbers():
    o = out([[1, 2], [2, 3], [9]])
    cov = check_coverage(5, o)
    assert cov.missing == [4, 5] and cov.duplicated == [2] and cov.out_of_range == [9]
    plan = plan_from_output(5, o)
    assert not plan.trusted
    assert plan.groups == [("item 1", [0]), ("item 2", [2])]  # photo 2 removed from both, 9 dropped
    assert plan.leftovers == [1, 3, 4] and "oubliées" in plan.reasons[0]


def test_excluded_twice_counts_as_duplicate():
    assert check_coverage(2, out([[1]], excluded=[2, 2])).duplicated == [2]


def test_unsure_pairs_flag_only_the_two_items_concerned():
    plan = plan_from_output(5, out([[1], [2], [3, 4, 5]], unsure=[(1, 2)]))
    assert plan.trusted and plan.reasons == []
    assert sorted(plan.doubtful) == [0, 1] and "item 2" in plan.doubtful[0] and "item 1" in plan.doubtful[1]


def test_fallback_puts_everything_aside():
    plan = fallback_plan(4, "aucune clé")
    assert plan.leftovers == [0, 1, 2, 3] and not plan.trusted
