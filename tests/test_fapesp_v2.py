import json
import sqlite3
from datetime import date
from itertools import permutations

import pytest

from slpe.citations.store import EARLIEST, CitationStore
from slpe.cli import fapesp_v2_disruption as disruption_v2
from slpe.cli.fapesp_linkpred import load_cut
from slpe.cli.fapesp_v2_corpus import (
    cell_filter,
    choose,
    make_cell,
    require_definitive,
    strata_status,
)
from slpe.cli.fapesp_v2_index import terms_of, write_index
from slpe.cli.fapesp_v2_linkpred import keep
from slpe.concepts import normalize_v2
from slpe.config import load_config
from slpe.linkpred.exact import expected_random_ap
from slpe.openalex.budget import BudgetStop, operation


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

    def __init__(self, works, *, page_size=100, stop_after=None, bibliography=None):
        self.works, self.page_size, self.stop_after = works, page_size, stop_after
        self.bibliography, self.calls = bibliography or {}, []

    def get(self, path, params):
        self.calls.append((path, dict(params)))
        if self.stop_after is not None and len(self.calls) > self.stop_after:
            raise BudgetStop("exhausted")
        if path.endswith("/references"):
            return {"references": self.bibliography.get(path.split("/")[1], [])}
        clauses = dict(c.split(":", 1) for c in params["filter"].split(","))
        found = sorted(self.works)
        if "openalex_id" in clauses:
            wanted = set(clauses["openalex_id"].split("|"))
            found = [w for w in found if w in wanted]
        if "cites" in clauses:
            targets = set(clauses["cites"].split("|"))
            start = date.fromisoformat(clauses["from_publication_date"])
            end = date.fromisoformat(clauses["to_publication_date"])
            found = [w for w in found if targets & set(self.works[w][1])
                     and start <= date.fromisoformat(self.works[w][0]) <= end]
        offset = 0 if params.get("cursor", "*") == "*" else int(params["cursor"])
        size = min(self.page_size, params["per_page"])
        rows = [{"id": w, "publication_date": self.works[w][0], "referenced_works": self.works[w][1]}
                for w in found[offset:offset + size]]
        following = str(offset + size) if offset + size < len(found) else None
        return {"meta": {"count": len(found), "next_cursor": following}, "results": rows}


GRAPH = {
    "F": ("2018-06-15", ["R1", "R2"]),
    "R1": ("2010-01-01", []), "R2": ("2011-01-01", []),
    "A": ("2019-01-01", ["F"]),
    "B": ("2021-06-15", ["F", "R1"]),   # last day of the three-year window
    "C": ("2021-06-16", ["F"]),         # one day later: only in the five-year window
    "D": ("2020-01-01", ["R2"]),
    "E": ("2018-06-14", ["R1"]),        # before the focal publication
}


@pytest.fixture
def store(tmp_path):
    with CitationStore(tmp_path / "citacoes.sqlite") as opened:
        yield opened


def measure(store, client, work="F", day="2018-06-15", references=("R1", "R2"), **options):
    return disruption_v2.measure(store, client, work, day, list(references), len(references), **options)


def test_horizons_are_counted_from_the_publication_date(store):
    record = measure(store, FakeCitations(GRAPH))
    assert record["quality"] == "complete" and record["status"] == "measured"
    assert (record["n_citers_h3"], record["n_citers_h5"]) == (2, 3)
    assert record["focal_in_union_h3"] == 1 and record["n_r_h3"] == 1
    assert record["di1_h3"] == pytest.approx((1 - 1) / 3)
    assert record["di1_h5"] == pytest.approx((2 - 1) / 4)


def test_late_date_window_moves_both_ends():
    spans = disruption_v2.windows(date(2018, 1, 1))
    assert spans["h3"] == (date(2018, 1, 1), date(2021, 1, 1))
    assert spans["h3_late"] == (date(2018, 12, 31), date(2021, 12, 31))
    assert spans["h5_late"] == (date(2018, 12, 31), date(2023, 12, 31))
    assert set(disruption_v2.windows(date(2018, 6, 15))) == {"h3", "h5"}


def test_listed_union_equals_the_aggregated_count_without_double_counting(store):
    # 150 references force batches; every citer of a reference cites one in each batch.
    references = [f"R{i:03d}" for i in range(150)]
    graph = {r: ("2000-01-01", []) for r in references}
    graph["F"] = ("2018-06-15", references)
    graph["A"] = ("2019-01-01", ["F", "R000", "R149"])
    graph["D"] = ("2019-02-01", ["R001", "R148"])
    graph["E"] = ("2019-03-01", ["R002"])
    client = FakeCitations(graph)
    pending = measure(store, client, references=references)
    assert pending["status"] == "n_r_pending_large_bibliography" and pending["di1_h3"] is None
    assert pending["n_r_estimated_pages"] == 2 and pending["di1_nor_h3"] is not None
    record = measure(store, client, references=references, list_large=True)
    assert record["union_count_h3"] == 4          # F, A, D, E once each
    assert record["focal_in_union_h3"] == 1 and record["n_r_h3"] == 2
    assert record["status"] == "measured"


def test_listing_resumes_without_page_limit(tmp_path):
    graph = {"T": ("2000-01-01", [])}
    graph |= {f"C{i:02d}": ("2019-01-01", ["T"]) for i in range(70)}
    with CitationStore(tmp_path / "s.sqlite") as first:
        with pytest.raises(BudgetStop):
            first.citers(FakeCitations(graph, page_size=2, stop_after=5), ["T"], EARLIEST, "2020-12-31")
        assert first.listing_state(["T"], EARLIEST, "2020-12-31")["state"] == "pending"
        assert first.citations_until("T", 2020) is None      # unknown, not zero
    with CitationStore(tmp_path / "s.sqlite") as second:
        client = FakeCitations(graph, page_size=2)
        assert len(second.citers(client, ["T"], EARLIEST, "2020-12-31")) == 70
        assert len(client.calls) == 30                       # only the 30 pages left
        assert second.citers(client, ["T"], EARLIEST, "2020-12-31") and len(client.calls) == 30


def test_historical_citations_ignore_later_citing_works(store):
    graph = {"T": ("2000-01-01", []), "A": ("2016-05-01", ["T"]), "B": ("2019-05-01", ["T"])}
    assert store.citations_until("T", 2017) is None
    store.citers(FakeCitations(graph), ["T"], EARLIEST, "2021-12-31")
    assert store.citations_until("T", 2017) == 1
    assert store.citations_until("T", 2021) == 2
    assert store.citations_until("T", 2022) is None          # window not retrieved


def test_reference_lines_report_unlinked_entries(store):
    client = FakeCitations(GRAPH, bibliography={"F": [
        {"work_id": "https://openalex.org/R1"}, {"work_id": "https://openalex.org/R2"},
        {"work_id": None, "raw_reference_string": "unmatched"}, {"work_id": None}]})
    record = measure(store, client)
    assert (record["reference_lines"], record["reference_lines_unlinked"]) == (4, 2)
    assert record["linked_line_share"] == 0.5 and record["quality"] == "complete"
    assert not disruption_v2.accepted_linked_bibliography(record)


def test_focal_absent_from_the_union_is_not_subtracted():
    assert disruption_v2.n_r_from(5, False, 1) == 4
    assert disruption_v2.n_r_from(5, True, 1) == 3
    assert disruption_v2.n_r_from(1, True, 1) is None
    assert disruption_v2.n_r_from(None, None, 0) is None


def test_insufficient_references_are_never_zero(store):
    quality = disruption_v2.record_quality
    assert quality(0, 0, 0) == ("not_measurable", "no_references")
    assert quality(3, 0, 0) == ("not_measurable", "references_unknown")
    assert quality(5, 3, 3)[0] == "not_measurable"
    assert quality(10, 10, 8)[0] == "not_measurable"
    assert quality(10, 10, 9)[0] == "incomplete"
    assert quality(10, 10, 10) == ("complete", "measured")
    record = measure(store, FakeCitations(GRAPH), references=())
    assert record["quality"] == "not_measurable" and "di1_h3" not in record


def test_independent_recount_agrees(store):
    client = FakeCitations(GRAPH)
    record = measure(store, client) | {"field": 31}
    result = disruption_v2.audit_n_r(store, client, record, ["R1", "R2"])
    assert result["agrees"] == 1 and result["focal_in_union_listed"] == 1


def test_references_endpoint_is_priced_as_a_list_request():
    assert operation("works/W123/references", {}) == "list"
    with pytest.raises(BudgetStop):
        operation("works/W123/references", {"select": "id"})


def test_incomplete_strata_are_not_definitive(tmp_path):
    cells = [{"field": f, "year": y, "deficit": 0} for f in (31, 26, 28) for y in range(2013, 2023)]
    assert strata_status(cells, [31, 26, 28])["definitive"]
    assert not strata_status(cells[:-1], [31, 26, 28])["definitive"]
    cells[0]["deficit"] = 5
    assert not strata_status(cells, [31, 26, 28])["definitive"]
    with pytest.raises(SystemExit):
        require_definitive(tmp_path)


def test_connection_label_uses_measurable_publications():
    summary = disruption_v2.aggregate([0.2, None, 0.6])
    assert summary["median"] == pytest.approx(0.4) and summary["all_required"] is None
    assert summary["n_valid"] == 2 and summary["share_valid"] == pytest.approx(2 / 3)
    assert disruption_v2.aggregate([None])["median"] is None
    assert disruption_v2.aggregate([0.0])["median"] == 0.0


def test_default_configuration_no_longer_samples_the_evaluation():
    raw = load_config("config/default.yaml", env={}).raw["link_prediction"]["evaluation"]
    assert raw["design"] == "exhaustive" and "max_size" not in raw
