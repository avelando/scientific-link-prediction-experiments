import json
import sqlite3
from datetime import date
from itertools import permutations

import pytest

from slpe.cli import fapesp_v2_disruption as disruption_v2
from slpe.cli.fapesp_linkpred import load_cut
from slpe.cli.fapesp_v2_corpus import cell_filter, choose, make_cell
from slpe.cli.fapesp_v2_index import terms_of, write_index
from slpe.cli.fapesp_v2_linkpred import keep
from slpe.concepts import normalize_v2
from slpe.config import load_config
from slpe.linkpred.exact import expected_random_ap


def test_sample_cells_are_random_filters_without_ordering():
    text = cell_filter(31, 2015)
    assert "from_publication_date:2015-01-01" in text and "has_abstract:true" in text
    assert "sort" not in text and "cited_by" not in text
    first, again = make_cell(31, 2015, 90000, 3800, 1), make_cell(31, 2015, 90000, 3800, 1)
    assert first == again and first["pages_estimate"] == 38
    assert make_cell(31, 2015, 90000, 3800, 2)["seed"] != first["seed"]
    assert make_cell(31, 2015, 250, 3800, 1)["planned"] == 250


def test_selection_is_independent_of_retrieval_order():
    works = [f"W{i}" for i in range(200)]
    assert choose(works, 31, 2015, size=50) == choose(works[::-1], 31, 2015, size=50)
    assert choose(works, 31, 2015, size=50) != works[:50]


@pytest.mark.parametrize("raw,expected", [
    ("Alzheimer's disease", "alzheimer disease"),
    ("Alzheimer’s disease", "alzheimer disease"),
    ("Alzheimer disease", "alzheimer disease"),
    ("Higgs bosons", "higgs boson"),
    ("finite groups", "finite group"),
    ("group theory", "group theory"),
    ("classes", "class"),
    ("matrices", "matrix"),
    ("background", None),
    ("group", None),
    ("case study", None),
    ("algorithm based", None),
])
def test_normalization_rules(raw, expected):
    assert normalize_v2.normalize(raw) == expected


def test_acronyms_need_a_definition_in_the_same_document():
    text = "Wireless sensor networks (WSNs) and quality of service (QoS) in a model (see)."
    found = normalize_v2.acronym_definitions(text)
    assert found == {"wsn": "wireless sensor network", "qos": "quality of service"}
    assert normalize_v2.normalize("WSNs", found) == "wireless sensor network"
    assert normalize_v2.normalize("WSN") == "wsn"
    assert normalize_v2.acronym_definitions("the results (ABC) differ") == {}


def test_fragments_are_removed_but_shared_words_do_not_merge():
    text = "Dark matter halos grow. Matter density differs from dark matter halos. Matter decays."
    phrases = ["dark matter halos", "dark matter", "matter", "matter density"]
    assert normalize_v2.only_inside_longer(text, phrases) == ["dark matter"]
    terms = terms_of("corrigida", ["dark matter", "dark energy"], {}, [])
    assert terms == ["dark energy", "dark matter"]


def test_original_configuration_is_unchanged():
    phrases = ["Higgs boson", "Alzheimer's disease", "background"]
    assert terms_of("original", phrases, {}, []) == [
        "alzheimer s disease", "background", "higg boson"]
    assert terms_of("corrigida", phrases, {}, []) == ["alzheimer disease", "higgs boson"]


def test_index_feeds_the_exact_loader(tmp_path):
    documents = [(f"W{i}", year, ["a", "b"] if year < 2018 else ["a", "c"])
                 for i, year in enumerate((2013, 2014, 2015, 2016, 2017, 2018))]
    documents += [(f"X{year}", year, ["b", "c"]) for year in (2013, 2014, 2015)]
    documents = [(w, y, t) for w, y, t in documents]
    path = tmp_path / "indice.sqlite"
    write_index(path, documents)
    with sqlite3.connect(path) as db:
        data = load_cut(db, 2017)
        stored = json.loads(db.execute("SELECT concepts FROM documents WHERE id='W0'").fetchone()[0])
    assert stored == ["a", "b"] and data["eligible"] == ["a", "b", "c"]
    assert data["positives"] == [(0, 2)]


@pytest.mark.parametrize("universe,positives", [(4, 1), (5, 2), (6, 3), (6, 6)])
def test_expected_random_ap_matches_enumeration(universe, positives):
    labels = [1] * positives + [0] * (universe - positives)
    scores = []
    for order in set(permutations(labels)):
        hits = total = 0
        for rank, label in enumerate(order, 1):
            if label:
                hits += 1
                total += hits / rank
        scores.append(total / positives)
    assert expected_random_ap(universe, positives) == pytest.approx(sum(scores) / len(scores))


def test_subsets_are_seeded_and_close_to_the_fraction():
    works = [f"W{i}" for i in range(4000)]
    chosen = [w for w in works if keep(11, 31, 2015, w, 0.25)]
    assert chosen == [w for w in works if keep(11, 31, 2015, w, 0.25)]
    assert 900 < len(chosen) < 1100
    assert set(chosen) != {w for w in works if keep(12, 31, 2015, w, 0.25)}


class FakeCitations:
    """Answers the filter shapes of the pilot from a small explicit citation graph."""

    def __init__(self, works, *, hidden=()):
        self.works, self.hidden = works, set(hidden)

    def get(self, _path, params):
        clauses = dict(c.split(":", 1) for c in params["filter"].split(","))
        found = [w for w in self.works if w not in self.hidden]
        if "openalex_id" in clauses:
            wanted = set(clauses["openalex_id"].split("|"))
            found = [w for w in found if w in wanted]
        if "cites" in clauses:
            targets = set(clauses["cites"].split("|"))
            start = date.fromisoformat(clauses["from_publication_date"])
            end = date.fromisoformat(clauses["to_publication_date"])
            found = [w for w in found if targets & set(self.works[w][1])
                     and start <= date.fromisoformat(self.works[w][0]) <= end]
        rows = [{"id": w, "publication_date": self.works[w][0], "referenced_works": self.works[w][1]}
                for w in found]
        return {"meta": {"count": len(rows), "next_cursor": None}, "results": rows}


GRAPH = {
    "F": ("2018-06-15", ["R1", "R2"]),
    "R1": ("2010-01-01", []), "R2": ("2011-01-01", []),
    "A": ("2019-01-01", ["F"]),
    "B": ("2021-06-15", ["F", "R1"]),   # last day of the three-year window
    "C": ("2021-06-16", ["F"]),         # one day later: only in the five-year window
    "D": ("2020-01-01", ["R2"]),
    "E": ("2018-06-14", ["R1"]),        # before the focal publication
}


def test_horizons_are_counted_from_the_publication_date():
    record = disruption_v2.measure(FakeCitations(GRAPH), "F", "2018-06-15", ["R1", "R2"], 2)
    assert record["quality"] == "complete" and record["status"] == "measured"
    assert (record["n_citers_h3"], record["n_citers_h5"]) == (2, 3)
    assert record["focal_in_union_h3"] == 1 and record["n_r_h3"] == 1
    assert record["di1_h3"] == pytest.approx((1 - 1) / 3)
    assert record["di1_h5"] == pytest.approx((2 - 1) / 4)


def test_focal_absent_from_the_union_is_not_subtracted():
    assert disruption_v2.n_r_from(5, False, 1) == 4
    assert disruption_v2.n_r_from(5, True, 1) == 3
    assert disruption_v2.n_r_from(1, True, 1) is None
    assert disruption_v2.n_r_from(None, None, 0) is None


def test_insufficient_references_are_never_zero():
    quality = disruption_v2.record_quality
    assert quality(0, 0, 0) == ("not_measurable", "no_references")
    assert quality(3, 0, 0) == ("not_measurable", "references_unknown")
    assert quality(5, 3, 3)[0] == "not_measurable"
    assert quality(10, 10, 8)[0] == "not_measurable"
    assert quality(10, 10, 9)[0] == "incomplete"
    assert quality(10, 10, 10) == ("complete", "measured")
    record = disruption_v2.measure(FakeCitations(GRAPH), "F", "2018-06-15", [], 0)
    assert record["quality"] == "not_measurable" and "di1_h3" not in record


def test_independent_recount_agrees():
    client = FakeCitations(GRAPH)
    record = disruption_v2.measure(client, "F", "2018-06-15", ["R1", "R2"], 2) | {"field": 31}
    result = disruption_v2.audit_n_r(client, record, ["R1", "R2"])
    assert result["agrees"] == 1 and result["focal_in_union_listed"] == 1


def test_connection_label_uses_measurable_publications():
    summary = disruption_v2.aggregate([0.2, None, 0.6])
    assert summary["median"] == pytest.approx(0.4) and summary["all_required"] is None
    assert summary["n_valid"] == 2 and summary["share_valid"] == pytest.approx(2 / 3)
    assert disruption_v2.aggregate([None])["median"] is None
    assert disruption_v2.aggregate([0.0])["median"] == 0.0


def test_default_configuration_no_longer_samples_the_evaluation():
    raw = load_config("config/default.yaml", env={}).raw["link_prediction"]["evaluation"]
    assert raw["design"] == "exhaustive" and "max_size" not in raw
