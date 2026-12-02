"""Explained ranking of UC-3 (R-3.3, R-3.4): RankingService on its own, then through SearchService.

RankingService is pure, so the first half needs no database; the second half runs on Postgres
and SQLite like the other service tests.
"""

import datetime as dt
import uuid

import pytest
from pydantic import ValidationError
from test_services import account, client, group, join, listing  # noqa: F401  (client is a fixture)

from roomly.dto.search import RankingPreferencesRequest, SavedSearchRequest
from roomly.entity import Listing
from roomly.service.ranking_service import (
    DEFAULT_WEIGHTS,
    MemberPreferences,
    RankingService,
    effective_weights,
    split_preferences,
)

NOW = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)


def make(**values) -> Listing:
    fields = {
        "id": uuid.uuid4(), "status": "searchable", "merged_into_id": None, "title": None, "address_line": "1 A St",
        "unit": None, "borough": "brooklyn", "postal_code": None, "latitude": None, "longitude": None,
        "advertised_rent_cents": 300_000, "net_effective_rent_cents": None, "lease_term_months": 12,
        "broker_fee_cents": None, "monthly_fees_cents": None, "bedrooms": 2, "bathrooms": None, "area_sqft": 600,
        "move_in_date": dt.date(2027, 1, 1), "min_lease_days": None, "amenities": [], "availability": "available",
        "conflicts": {}, "is_synthetic": True, "created_at": NOW, "updated_at": NOW,
    }
    return Listing(**(fields | values))


def factor(ranking, name):
    return next(f for f in ranking.factors if f.factor == name)


# --- RankingService -----------------------------------------------------------------------


def test_rank_is_factor_value_times_weight_with_a_full_breakdown():
    cheap = make(advertised_rent_cents=200_000, area_sqft=500)
    dear = make(advertised_rent_cents=400_000, area_sqft=900)
    ranked = RankingService().rank([dear, cheap], {"rent": 3, "size": 1})
    assert [x.id for x, _ in ranked] == [cheap.id, dear.id]
    best = ranked[0][1]
    assert [(f.factor, f.value, f.weight, f.contribution) for f in best.factors] == [
        ("rent", 1.0, 3.0, 3.0), ("size", 0.0, 1.0, 0.0)]
    assert (best.total, best.max_total, best.score, best.missing) == (3.0, 4.0, 0.75, [])
    assert "$2,000/mo" in factor(best, "rent").detail
    worst = ranked[1][1]
    assert (worst.total, worst.max_total) == (1.0, 4.0)


def test_unknown_factors_contribute_zero_but_keep_their_weight():
    known = make(area_sqft=500, broker_fee_cents=0)
    unknown = make(area_sqft=None, broker_fee_cents=None)
    explained = RankingService().explain([known, unknown], {"size": 2, "no_broker_fee": 1})
    r = explained[unknown.id]
    assert [(f.factor, f.value, f.contribution) for f in r.factors] == [("size", None, 0.0), ("no_broker_fee", None, 0.0)]
    assert r.missing == ["size", "no_broker_fee"]
    assert (r.total, r.max_total, r.score) == (0.0, 3.0, 0.0)   # the weights still count in the maximum
    assert factor(r, "size").detail == "Area Unknown"
    # the only known area is the best one; the Unknown never counts as a match, so it ranks below
    assert explained[known.id].total == 3.0
    assert [x.id for x, _ in RankingService().rank([unknown, known], {"size": 2, "no_broker_fee": 1})] == [
        known.id, unknown.id]


def test_a_broker_fee_scores_zero_and_unknown_is_not_no_fee():
    explained = RankingService().explain(
        [make(broker_fee_cents=0), make(broker_fee_cents=250_000), make(broker_fee_cents=None)], {"no_broker_fee": 1})
    assert [r.factors[0].value for r in explained.values()] == [1.0, 0.0, None]


def test_targets_from_preferences_score_against_the_target():
    service = RankingService()
    _, targets = split_preferences({"rent": "3000", "move_in": "2027-01-01", "borough": "queens",
                                    "amenities": "dishwasher,elevator"})
    weights = {"rent": 1, "move_in": 1, "borough": 1, "amenities": 1}
    within = make(advertised_rent_cents=280_000, move_in_date=dt.date(2026, 12, 15), borough="queens",
                  amenities=["dishwasher", "elevator", "gym"])
    over = make(advertised_rent_cents=330_000, move_in_date=dt.date(2027, 1, 16), borough="brooklyn",
                amenities=["dishwasher"])
    way_over = make(advertised_rent_cents=500_000, move_in_date=None, borough=None, amenities=[])
    explained = service.explain([within, over, way_over], weights, targets)
    # breakdown order: rent, move_in, amenities, borough
    assert [f.value for f in explained[within.id].factors] == [1.0, 1.0, 1.0, 1.0]
    assert [f.value for f in explained[over.id].factors] == [0.6, 0.5, 0.5, 0.0]   # 10 % over, 15 days late
    assert "10% over the $3,000 budget" in factor(explained[over.id], "rent").detail
    assert [f.value for f in explained[way_over.id].factors] == [0.0, None, 0.0, None]
    assert explained[way_over.id].missing == ["move_in", "borough"]


def test_a_borough_weight_without_a_target_is_a_missing_input():
    r = RankingService().explain([make()], {"borough": 2})
    only = next(iter(r.values()))
    assert (only.factors[0].value, only.factors[0].detail, only.max_total) == (None, "No preferred borough stated", 2.0)


def test_commute_is_unknown_without_estimates_and_ranked_with_them():
    a, b = make(), make()
    service = RankingService()
    assert service.explain([a], {"commute": 2})[a.id].missing == ["commute"]
    ranked = service.rank([a, b], {"commute": 2}, commute_minutes={a.id: 40.0, b.id: 20.0})
    assert [x.id for x, _ in ranked] == [b.id, a.id]


def test_equal_values_all_score_one_and_ties_keep_the_given_order():
    a, b = make(), make()
    ranked = RankingService().rank([a, b], {"rent": 1, "size": 1})
    assert [x.id for x, _ in ranked] == [a.id, b.id]
    assert ranked[0][1].total == ranked[1][1].total == 2.0


def test_weights_layer_defaults_then_preferences_then_the_search():
    assert effective_weights({}) == DEFAULT_WEIGHTS
    stated = {"rent": 5.0, "size": 0.0, "borough": "queens", "bogus": 3, "move_in": "not a date"}
    assert split_preferences(stated) == ({"rent": 5.0, "size": 0.0}, {"borough": "queens"})
    weights = effective_weights(stated, {"rent": 1.0, "commute": 2.0})
    assert weights["rent"] == 1.0          # the search's weight wins
    assert "size" not in weights           # a zero weight drops the factor
    assert weights["borough"] == 1.0       # a stated target with no weight counts with weight 1
    assert weights["commute"] == 2.0


def test_fit_matrix_ranks_by_each_members_own_preferences():
    cheap = make(advertised_rent_cents=200_000, area_sqft=400)
    big = make(advertised_rent_cents=400_000, area_sqft=1_000)
    ana, ben, cal = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    matrix = RankingService().fit_matrix([cheap, big], [
        MemberPreferences(ana, "Ana", {"rent": 10.0, "size": 0.0, "move_in": 0.0, "no_broker_fee": 0.0,
                                       "amenities": 0.0}),
        MemberPreferences(ben, "Ben", {"rent": 0.0, "size": 10.0, "move_in": 0.0, "no_broker_fee": 0.0,
                                       "amenities": 0.0}),
        MemberPreferences(cal, "Cal", {}),
    ])
    assert [(f.display_name, f.ranking.score) for f in matrix[cheap.id]][:2] == [("Ana", 1.0), ("Ben", 0.0)]
    assert [(f.display_name, f.ranking.score) for f in matrix[big.id]][:2] == [("Ana", 0.0), ("Ben", 1.0)]
    assert [f.stated for f in matrix[cheap.id]] == [True, True, False]
    assert {f.factor for f in matrix[cheap.id][2].ranking.factors} == set(DEFAULT_WEIGHTS)


def test_weights_and_preferences_are_validated():
    with pytest.raises(ValidationError):
        SavedSearchRequest.model_validate({"name": "x", "weights": {"view": 1}})
    with pytest.raises(ValidationError):
        SavedSearchRequest.model_validate({"name": "x", "weights": {"rent": 11}})
    assert SavedSearchRequest.model_validate({"name": "x", "weights": {"rent": 3}}).weights == {"rent": 3.0}
    with pytest.raises(ValidationError, match="takes a weight"):
        RankingPreferencesRequest.model_validate({"preferences": {"size": "big"}})
    with pytest.raises(ValidationError, match="borough target"):
        RankingPreferencesRequest.model_validate({"preferences": {"borough": "jersey"}})
    ok = RankingPreferencesRequest.model_validate({"preferences": {"rent": "3200", "size": 2}})
    assert ok.preferences == {"rent": "3200", "size": 2.0}


# --- through SearchService and the API ------------------------------------------------------



@pytest.mark.integration
def test_search_results_carry_the_ranking_and_honour_request_weights(client):  # noqa: F811
    headers, _ = account(client, "ranker@example.com")
    cheap = listing(client, headers, advertised_rent_cents=200_000, area_sqft=500)
    big = listing(client, headers, address_line="2 Big Street", advertised_rent_cents=400_000, area_sqft=1_200)

    found = client.get("/search").json()   # guest, default sort is the ranking, default weights
    assert found["total"] == 2
    top = found["items"][0]
    assert top["id"] == cheap["id"]        # rent (weight 2) outweighs size (weight 1)
    ranking = top["ranking"]
    assert {f["factor"] for f in ranking["factors"]} == set(DEFAULT_WEIGHTS)
    assert ranking["max_total"] == sum(DEFAULT_WEIGHTS.values())
    assert "no_broker_fee" in ranking["missing"]   # manual listings leave the broker fee Unknown
    fee = next(f for f in ranking["factors"] if f["factor"] == "no_broker_fee")
    assert (fee["value"], fee["contribution"], fee["weight"]) == (None, 0.0, 1.0)

    by_size = client.get("/search", params={"weight": ["size:5", "rent:1"]}).json()
    assert [x["id"] for x in by_size["items"]] == [big["id"], cheap["id"]]
    assert client.get("/search", params={"weight": "view:1"}).status_code == 422
    assert client.get("/search", params={"weight": "rent:lots"}).status_code == 422

    newest = client.get("/search", params={"sort": "newest", "weight": "size:5"}).json()
    assert [x["id"] for x in newest["items"]] == [big["id"], cheap["id"]]
    assert all(x["ranking"] for x in newest["items"])   # every sort still explains each result

    paged = client.get("/search", params={"weight": "rent:5", "limit": 1, "offset": 1}).json()
    assert (paged["total"], [x["id"] for x in paged["items"]]) == (2, [big["id"]])
    assert client.get("/search", headers={"Authorization": "Bearer nope"}).status_code == 401


@pytest.mark.integration
def test_stated_preferences_rank_a_signed_in_search_and_saved_weights_rerun(client):  # noqa: F811
    headers, _ = account(client, "prefs@example.com")
    brooklyn = listing(client, headers, advertised_rent_cents=200_000)
    queens = listing(client, headers, address_line="9 Q Street", borough="queens", advertised_rent_cents=350_000)

    assert client.get("/me/ranking-preferences", headers=headers).json()["preferences"] == {}
    bad = client.put("/me/ranking-preferences", json={"preferences": {"borough": "jersey"}}, headers=headers)
    assert bad.status_code == 422
    put = client.put("/me/ranking-preferences", json={"preferences": {"borough": "queens", "rent": 0.5}},
                     headers=headers)
    assert put.status_code == 200, put.text
    assert put.json()["preferences"] == {"borough": "queens", "rent": 0.5}
    assert {a["name"] for a in put.json()["attributes"]} >= {"rent", "borough", "commute"}

    assert client.get("/search").json()["items"][0]["id"] == brooklyn["id"]                   # guest: defaults
    mine = client.get("/search", headers=headers).json()["items"]
    assert mine[0]["id"] == queens["id"]                                                       # preferences
    borough = next(f for f in mine[0]["ranking"]["factors"] if f["factor"] == "borough")
    assert (borough["value"], borough["weight"]) == (1.0, 1.0)

    saved = client.post("/saved-searches", json={"name": "Cheap", "weights": {"rent": 10}}, headers=headers)
    assert saved.status_code == 201 and saved.json()["weights"] == {"rent": 10.0}
    rerun = client.get(f"/saved-searches/{saved.json()['id']}/results", headers=headers).json()
    assert rerun["items"][0]["id"] == brooklyn["id"]                                           # saved weights win
    assert next(f for f in rerun["items"][0]["ranking"]["factors"] if f["factor"] == "rent")["weight"] == 10.0
    assert client.post("/saved-searches", json={"name": "Bad", "weights": {"view": 1}},
                       headers=headers).status_code == 422


@pytest.mark.integration
def test_a_selected_group_gets_the_per_member_fit_matrix(client):  # noqa: F811
    owner, owner_dto = account(client, "owner@example.com")
    member, member_dto = account(client, "member@example.com")
    outsider, _ = account(client, "outside@example.com")
    crew = group(client, owner)
    join(client, crew, owner, member, "member@example.com")
    cheap = listing(client, owner, advertised_rent_cents=200_000, area_sqft=400)
    big = listing(client, owner, address_line="5 Wide Street", advertised_rent_cents=400_000, area_sqft=1_000)
    zero = {"move_in": 0, "no_broker_fee": 0, "amenities": 0}
    client.put("/me/ranking-preferences", json={"preferences": {"rent": 10, "size": 0, **zero}}, headers=owner)
    client.put("/me/ranking-preferences", json={"preferences": {"rent": 0, "size": 10, **zero}}, headers=member)

    result = client.get("/search", params={"group_id": crew["id"]}, headers=member).json()
    assert result["total"] == 2
    rows = {item["id"]: item for item in result["items"]}
    assert all(item["ranking"] is None for item in result["items"])   # no single combined score
    assert [(f["user_id"], f["ranking"]["score"]) for f in rows[cheap["id"]]["fit"]] == [
        (owner_dto["id"], 1.0), (member_dto["id"], 0.0)]
    assert [(f["user_id"], f["ranking"]["score"]) for f in rows[big["id"]]["fit"]] == [
        (owner_dto["id"], 0.0), (member_dto["id"], 1.0)]
    assert all(f["stated"] for f in rows[big["id"]]["fit"])

    assert client.get("/search", params={"group_id": crew["id"]}).status_code == 401
    assert client.get("/search", params={"group_id": crew["id"]}, headers=outsider).status_code == 403
    assert client.get("/search", params={"group_id": str(uuid.uuid4())}, headers=owner).status_code == 404
