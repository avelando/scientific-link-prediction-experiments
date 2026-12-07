import json
import sqlite3
from contextlib import closing

import pytest

from slpe.cli import fapesp_v2_linkpred
from slpe.cli.fapesp_v2_ablation import categories, containing, document_rows
from slpe.cli.fapesp_v2_index import ABLATIONS, CONFIGURATIONS, decisions, terms_of, write_index
from slpe.concepts import cleanup, normalize_v2
from slpe.sqlite_publish import DatabaseInUse, content_digest, publish_database, temporary_database


def example(text, phrases):
    return phrases, {}, normalize_v2.only_inside_longer(text, phrases)


@pytest.mark.parametrize("nested,outer", [
    ("special relativity", "special relativity theory"),
    ("chemical potential", "baryon chemical potential"),
    ("random variable", "independent random variable"),
    ("hamiltonian", "effective hamiltonian"),
    ("rna interference", "rna interference screen"),
    ("myotonic dystrophy", "myotonic dystrophy type"),
    ("tyrosine kinase", "receptor tyrosine kinase"),
])
def test_nested_terms_survive_only_in_the_conservative_configurations(nested, outer):
    phrases, acronyms, inside = example(f"We use {outer} here.", [outer, nested])
    assert inside == [nested]
    assert nested not in terms_of("corrigida", phrases, acronyms, inside)
    for configuration in ABLATIONS:
        assert nested in terms_of(configuration, phrases, acronyms, inside)


def test_ablation_differs_from_corrected_only_by_containment():
    phrases = ["Higgs bosons", "background", "algorithm based", "dark matter halos", "dark matter"]
    inside = ["dark matter"]
    corrected = decisions("corrigida", phrases, {}, inside)
    conservative = decisions("conservadora", phrases, {}, inside)
    assert conservative == decisions("corrigida", phrases, {}, [])
    assert [c for c, d in zip(corrected, conservative) if c != d] == [
        ("dark matter", None, "fragment")]


def test_previous_configurations_are_unchanged():
    assert CONFIGURATIONS == ("corrigida", "original")
    phrases = ["leqslant", "paper we determine", "endolymphatic hydrops"]
    assert terms_of("corrigida", phrases, {}, []) == [
        "endolymphatic hydrop", "leqslant", "paper we determine"]
    assert terms_of("conservadora", phrases, {}, []) == terms_of("corrigida", phrases, {}, [])
    with pytest.raises(ValueError):
        terms_of("outra", phrases, {}, [])


@pytest.mark.parametrize("phrase,expected,rule", [
    ("leqslant", None, "latex_residue"),
    ("overline", None, "latex_residue"),
    ("mathbb R", None, "latex_residue"),
    ("paper we determine", None, "discourse"),
    ("properties are investigated", None, "discourse"),
    ("endolymphatic hydrops", "endolymphatic hydrops", "head_not_singularized"),
    ("AIDS", "aids", "head_not_singularized"),
    ("human pancreas", "human pancreas", "head_not_singularized"),
])
def test_cleanup_rules(phrase, expected, rule):
    assert decisions("conservadora_limpa", [phrase], {}, []) == [(phrase, expected, rule)]


@pytest.mark.parametrize("phrase,expected", [
    ("lambda calculus", "lambda calculus"),
    ("Hamiltonian", "hamiltonian"),
    ("infinite groups", "infinite group"),
    ("alpha particles", "alpha particle"),
    ("overlapping lines", "overlapping line"),
    ("Banach spaces", "banach space"),
    ("determinant", "determinant"),
    ("WIRELESS SENSOR NETWORKS", "wireless sensor network"),
    ("WSNs", "wsn"),
    ("US population", "us population"),
])
def test_cleanup_preserves_legitimate_terms(phrase, expected):
    assert terms_of("conservadora_limpa", [phrase], {}, []) == [expected]


def test_contextual_rows_name_the_longer_expression():
    phrases, acronyms, inside = example("A special relativity theory.",
                                        ["special relativity theory", "special relativity"])
    rows = list(document_rows("W1", 2015, phrases, acronyms, inside))
    removed = rows[1]
    assert removed["longer_expressions"] == "special relativity theory"
    assert removed["reason_corrigida"] == "fragment"
    assert list(categories(removed)) == ["removed_by_containment"]
    assert containing("matter", ["antimatter physics", "matter"]) == []
    assert cleanup.clean_decision("x", None) == (None, None)


def test_each_configuration_has_its_own_output(tmp_path):
    folders = [fapesp_v2_linkpred.destination(tmp_path, "main"),
               fapesp_v2_linkpred.destination(tmp_path, "original"),
               *(fapesp_v2_linkpred.destination(tmp_path, "ablation", c) for c in ABLATIONS)]
    assert len({folder for _, folder in folders}) == 4
    assert [name for name, _ in folders] == ["corrigida", "original", *ABLATIONS]


DOCUMENTS = [("W1", 2015, ["a", "b"])]


def rows_of(path):
    with closing(sqlite3.connect(path)) as db:
        return [(w, json.loads(c)) for w, c in db.execute("SELECT id,concepts FROM documents")]


def test_identical_rebuild_keeps_the_published_bytes_even_when_open(tmp_path):
    path = tmp_path / "conceitos.sqlite"
    assert write_index(path, DOCUMENTS) == "created"
    before = path.read_bytes()
    with closing(sqlite3.connect(path)) as reader:
        reader.execute("SELECT * FROM documents").fetchall()
        assert write_index(path, DOCUMENTS) == "unchanged"
    assert path.read_bytes() == before and list(tmp_path.glob("*.tmp")) == []


def test_changed_database_is_replaced_when_free(tmp_path):
    path = tmp_path / "conceitos.sqlite"
    write_index(path, DOCUMENTS)
    assert write_index(path, [("W2", 2016, ["c"])]) == "replaced"
    assert rows_of(path) == [("W2", ["c"])] and list(tmp_path.glob("*.tmp")) == []


def test_locked_target_is_reported_and_the_new_database_kept(tmp_path, monkeypatch):
    path = tmp_path / "conceitos.sqlite"
    write_index(path, DOCUMENTS)
    digest = content_digest(path)
    other = temporary_database(path)
    with closing(sqlite3.connect(other)) as db:
        db.execute("CREATE TABLE t (x)")
        db.commit()

    def locked(*_):
        raise PermissionError("in use")

    monkeypatch.setattr("slpe.sqlite_publish.os.replace", locked)
    with pytest.raises(DatabaseInUse, match=other.name):
        publish_database(other, path, attempts=2, wait=0)
    assert content_digest(path) == digest and other.exists()


def test_temporary_names_are_unique(tmp_path):
    target = tmp_path / "corpus.sqlite"
    assert temporary_database(target) != temporary_database(target)
