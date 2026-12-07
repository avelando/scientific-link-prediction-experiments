"""Controlled tests of the definitive document workflow. No test opens a network connection."""

import gzip
import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pymupdf
import pytest

from slpe.cli.collect_documents import main
from slpe.collection.acquire import Acquisition
from slpe.collection.definitive_store import DefinitiveBibliography
from slpe.pdf.document_content import extract_representation, identity, inspect_document
from slpe.pdf.document_outputs import consolidation, export, retain, summary, verify
from slpe.pdf.document_pipeline import extract_pending, retrieve_item, target_state
from slpe.pdf.document_policy import SourcePolicy, documented_candidates, safe_url
from slpe.pdf.document_scope import (
    BibliographicSource,
    Configuration,
    StorageStop,
    ensure_space,
    load_document_config,
)
from slpe.pdf.document_store import Documents
from slpe.pdf.document_transfer import (
    DocumentFailure,
    Transfer,
    public_endpoint,
    retrieve,
    retry_delay,
)

TITLE = "A Reliable Model for Scientific Evidence"
ORDER = ["publishedVersion", "acceptedVersion", "submittedVersion", "unknown"]
DEFAULT = Path(__file__).resolve().parents[1] / "config" / "document_acquisition.yaml"
SOURCE_POLICY = Path(__file__).resolve().parents[1] / "config" / "document_sources.yaml"


def fixture_config(tmp):
    defaults = load_document_config(DEFAULT)
    paths = defaults.paths | {
        "database": tmp / "documents.sqlite",
        "pdf_root": tmp / "pdf",
        "text_root": tmp / "text",
        "temporary": tmp / "scratch",
        "output": tmp / "output",
    }
    return Configuration(
        paths, defaults.options | {"min_free_gb": 0.000001, "max_queue": 2}, defaults.policy
    )


def location(url, license_="cc-by", version="publishedVersion"):
    return {
        "pdf_url": url,
        "is_oa": True,
        "license": license_,
        "version": version,
        "source": {"type": "repository"},
    }


def record(work="W1", title=TITLE, locations=None):
    items = (
        locations
        if locations is not None
        else [location("https://zenodo.org/records/123/files/article.pdf")]
    )
    return {
        "publication": {
            "work_id": work,
            "title": title,
            "doi": "10.1234/identity",
            "publication_date": "2021-02-06",
            "publication_year": 2021,
            "type": "article",
            "language": "en",
        },
        "locations": items,
        "best_oa_location": items[0] if items else None,
        "open_access": {"is_oa": True},
        "references": ["W10"],
    }


def pdf(path, *, encryption=None, scanned=False):
    with pymupdf.open() as original:
        original.set_metadata({"title": TITLE})
        page = original.new_page()
        page.insert_text((50, 55), TITLE, fontsize=13)
        page.insert_text((50, 78), "DOI: 10.1234/identity")
        page.insert_text((50, 110), "1. Introduction")
        for i in range(14):
            page.insert_text(
                (50, 140 + i * 16), f"Paragraph {i}: This study examines mathematical methods."
            )
        if scanned:
            with pymupdf.open() as scan:
                scan.set_metadata({"title": TITLE})
                raster = scan.new_page()
                raster.insert_image(raster.rect, stream=page.get_pixmap().tobytes("png"))
                scan.save(path)
        elif encryption:
            original.save(
                path, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="document"
            )
        else:
            original.save(path)


def entry(conf):
    result, _ = documented_candidates(record(), conf.policy, ORDER, True)
    return result[0].__dict__


def test_source_policy_and_dedup_do_not_use_secrets_or_bulk_arxiv():
    policy = SourcePolicy.load(SOURCE_POLICY)
    choices, repeats = documented_candidates(
        record(
            locations=[
                location("https://arxiv.org/pdf/2012.01234v2"),
                location("https://zenodo.org/records/123/files/a.pdf?token=secret"),
                location("https://zenodo.org/records/123/files/okay.pdf"),
                location("https://repository.example/a.pdf"),
                location("https://zenodo.org/records/123/files/a.pdf", license_="cc-by-nc"),
            ]
        )
        | {
            "ids": {"pmcid": "PMC5221"},
            "content_urls": {"pdf": "https://content.openalex.org/anything"},
        },
        policy,
        ORDER,
        True,
    )
    assert repeats == 1
    assert choices[0].mechanism == "pmc_oai_jats"
    assert [
        c.source for c in choices
        if c.decision == "allowed"
    ] == ["pmc", "europe_pmc", "zenodo"]
    assert any(c.source == "unknown" and c.decision == "pending" for c in choices)
    assert any(c.source == "arxiv" and c.repository_id == "2012.01234v2" for c in choices)
    assert not any("secret" in (c.url or "") for c in choices)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/a",
        "https://localhost/a",
        "https://127.0.0.1/x",
        "https://u:p@example.org/a",
        "https://example.org:444/a",
        "https://example.org/a%5cb",
        "https://example.org/a/%2e%2e/b",
        "https://example.org/a#fragment",
    ],
)
def test_invalid_urls(url):
    assert safe_url(url) is None


def addresses(*values):
    return lambda *args, **kwargs: [(0, 0, 0, "", (v, 443)) for v in values]


def test_dns_blocks_private_and_pins_a_public_address():
    with pytest.raises(DocumentFailure, match="non_public_dns_address"):
        public_endpoint("zenodo.org", addresses("93.184.216.34", "127.0.0.1"))
    assert public_endpoint("zenodo.org", addresses("93.184.216.34")).is_global


def test_stream_checks_status_mime_redirect_rate_and_size(tmp_path):
    conf = fixture_config(tmp_path)
    target = tmp_path / "test.pdf"
    item = entry(conf)
    calls = []
    resolve = addresses("93.184.216.34")

    def mock(request):
        assert str(request.url.host) == "93.184.216.34"
        assert request.headers["Host"] == "zenodo.org"
        assert request.extensions["sni_hostname"] == "zenodo.org"
        return httpx.Response(
            200, content=b"PDF-placeholder", headers={"Content-Type": "application/pdf"}
        )

    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        result = retrieve(
            client,
            conf.policy,
            item,
            target,
            max_bytes=40,
            before_request=calls.append,
            check_space=lambda n: None,
            resolve=resolve,
        )
    assert result.bytes_received == 15 and calls == ["zenodo"]
    expected = [
        (302, {"Location": "https://127.0.0.1/redirect"}, "redirect_destination_not_authorized"),
        (403, {}, "http_403"),
        (429, {"Retry-After": "120"}, "http_429"),
        (200, {"Content-Type": "text/html"}, "unexpected_content_type"),
        (200, {"Content-Length": "500"}, "response_too_large"),
    ]
    for code, headers, reason in expected:
        with (
            httpx.Client(
                transport=httpx.MockTransport(
                    lambda _, s=code, h=headers: httpx.Response(s, headers=h)
                )
            ) as client,
            pytest.raises(DocumentFailure, match=reason) as exc,
        ):
            retrieve(
                client,
                conf.policy,
                item,
                tmp_path / "rejected.pdf",
                max_bytes=40,
                before_request=lambda x: None,
                check_space=lambda n: None,
                resolve=resolve,
            )
        assert not (tmp_path / "rejected.pdf").exists()
        if code == 429:
            assert exc.value.retry_after == 120 and exc.value.defer_source
    assert retry_delay("Sun, 06 Nov 1994 08:49:37 GMT", now=784111776) == 1


def test_pdf_structural_validation_scan_text_and_identity(tmp_path):
    options = fixture_config(tmp_path).options
    listed = {
        "mechanism": "zenodo_file",
        "license": "cc-by",
        "version": "publishedVersion",
        "repository_id": None,
    }
    path = tmp_path / "good.pdf"
    pdf(path)
    pub = record()["publication"]
    payload, found = inspect_document(path, listed, pub, options)
    assert found["state"] == "confirmed" and found["temporal_availability"].startswith(
        "retrospective"
    )
    output = tmp_path / "text.jsonl.gz"
    contents = extract_representation(path, output, payload, options, {"work": "W1"})
    assert contents["quality"] == "usable" and contents["units"] == 1
    with gzip.open(output, "rt", encoding="utf-8") as f:
        header, page = [json.loads(line) for line in f]
    assert header["work"] == "W1" and page["page"] == 1 and len(page["blocks"][0]["bbox"]) == 4
    assert (
        identity(pub, {"titles": [TITLE], "title_evidence": "internal_metadata"}, 0.86)["state"]
        == "compatible"
    )
    assert (
        identity(pub, {"titles": [TITLE], "doi_primary": ["10.1234/different"]}, 0.86)["state"]
        == "incompatible"
    )
    for name, data, reason in [
        ("html", b"<html>error</html>", "html_not_pdf"),
        ("truncated", path.read_bytes()[:100], "pdf_missing_eof"),
        ("damaged", b"%PDF-1.7\ninvalid data\n%%EOF\n", "pdf_open_failed"),
    ]:
        bad = tmp_path / (name + ".pdf")
        bad.write_bytes(data)
        with pytest.raises(DocumentFailure, match=reason):
            inspect_document(bad, listed, pub, options)
    encrypted = tmp_path / "encrypted.pdf"
    pdf(encrypted, encryption=True)
    with pytest.raises(DocumentFailure, match="pdf_encrypted"):
        inspect_document(encrypted, listed, pub, options)
    scan = tmp_path / "scan.pdf"
    pdf(scan, scanned=True)
    payload, checked = inspect_document(scan, listed, pub, options)
    assert checked["structure"] == "valid"
    scan_text = extract_representation(scan, tmp_path / "scan.jsonl.gz", payload, options, {})
    assert scan_text["quality"] == "scanned_insufficient_text" and not scan_text["ocr_pages"]


def test_official_jats_structure_license_and_no_dtd(tmp_path):
    conf = fixture_config(tmp_path)
    c, _ = documented_candidates(
        record(locations=[]) | {"ids": {"pmcid": "PMC321"}}, conf.policy, ORDER, True
    )
    path = tmp_path / "jats.xml"
    path.write_text(
        f"""<OAI-PMH><GetRecord><record><metadata><article>
      <front><article-meta><article-id pub-id-type="pmc">321</article-id>
      <title-group><article-title>{TITLE}</article-title></title-group>
      <permissions><license href="https://creativecommons.org/licenses/by/4.0/"/></permissions></article-meta></front>
      <body><sec><title>Methods</title><p>{"scientific analysis " * 38}</p><disp-formula>x+1</disp-formula></sec></body>
      </article></metadata></record></GetRecord></OAI-PMH>""",
        encoding="utf-8",
    )
    info, validation = inspect_document(path, c[0].__dict__, record()["publication"], conf.options)
    assert validation["state"] == "confirmed" and validation["rights"] == "cc-by"
    options = conf.options
    target = tmp_path / "jats.jsonl.gz"
    text = extract_representation(path, target, info, options, {})
    with gzip.open(target, "rt", encoding="utf-8") as f:
        assert any(json.loads(line).get("tag") == "disp-formula" for line in f)
    assert text["quality"] == "usable"
    path.write_text(
        '<!DOCTYPE article [<!ENTITY x SYSTEM "file:///should-not-read">]><article>&x;</article>'
    )
    with pytest.raises(DocumentFailure, match="xml_dtd_or_entity_refused"):
        inspect_document(path, c[0].__dict__, record()["publication"], conf.options)


class Source:
    generation = "test-generation"
    rows_fixture = None
    contract = SimpleNamespace(
        acquisition_identity="scope",
        scope={"taxonomy_version": "t", "selection_approval_sha256": "s"},
        plan=Acquisition((31,), 2021, 2021, "exhaustive", ("article",)),
    )

    def __init__(self, fixture):
        self.rows_fixture = fixture
        self.proof = "proof"

    def stratum_proofs(self):
        return {(31, 2021): self.proof}

    def current(self, field, year, proof):
        return (field, year, proof) == (31, 2021, self.proof)

    def rows(self, field, year, after, size):
        return [(work, 1, obj) for work, obj in self.rows_fixture if work > after][:size]


def test_runtime_checkpoint_fallback_dedup_export_and_authorized_retention(tmp_path):
    conf = fixture_config(tmp_path)
    a = location("https://zenodo.org/records/123/files/primary.pdf")
    b = location("https://zenodo.org/records/123/files/alternate.pdf", version="acceptedVersion")
    src = Source(
        [
            ("W1", record(locations=[a, b])),
            ("W2", record(work="W2", title="A different scientific article")),
        ]
    )
    pair = {(31, 2021)}
    fixture = tmp_path / "valid.pdf"
    pdf(fixture)
    with closing(Documents(conf)) as store:
        store.bind(src)
        assert store.enqueue(src, src.stratum_proofs())["queued"] == 2
        first = store.next_work(pair)
        assert first["work"] == "W1"
        token = store.begin_attempt(first)
        store.reopen_interrupted()
        assert (
            store.db.execute("SELECT state FROM attempts WHERE id=?", (token,)).fetchone()[0]
            == "interrupted"
        )

        def fail(*args, **kwargs):
            raise DocumentFailure("http_500", temporary=True, http_status=500, retry_after=60)

        retrieve_item(store, src, store.next_work(pair), None, fetch=fail)
        alternate = store.next_work(pair)
        assert json.loads(alternate["details"])["version"] == "acceptedVersion"

        def retrieve_fixture(client, policy, detail, path, **kwargs):
            path.write_bytes(fixture.read_bytes())
            return Transfer(detail["url"], 200, path.stat().st_size, "application/pdf")

        retrieve_item(store, src, alternate, None, fetch=retrieve_fixture)
        assert extract_pending(store, src, pair) == 1
        assert summary(store, pair)["works_with_eligible_text"] == 1
        assert export(store, pair, tmp_path / "temporal.jsonl", cutoff=2017)["representations"] == 0
        assert export(store, pair, tmp_path / "retrospective.jsonl")["representations"] == 1
        assert consolidation(store, src, pair) == "incomplete"
        assert verify(store, revalidate=True)["errors"] == {}
        with pytest.raises(ValueError, match="Removal needs"):
            retain(store, confirm=True)
        store.config = replace(conf, options=conf.options | {"retention": "processed_only"})
        assert retain(store, confirm=True) == 1
        assert verify(store)["errors"] == {}
        assert not any(conf.paths["pdf_root"].glob("*/*.pdf"))
        # The canonical document hash can reappear, but it may not silently cover a second publication.
        retrieve_item(store, src, store.next_work(pair), None, fetch=retrieve_fixture)
        extract_pending(store, src, pair)
        assert summary(store, pair)["works_with_eligible_text"] == 0
        assert export(store, pair, tmp_path / "shared.jsonl")["representations"] == 0
        src.proof = "new-proof"
        store.sync_strata(src.stratum_proofs())
        assert summary(store, pair)["publications_analyzed"] == 0


def test_operational_rate_queue_targets_and_disk_limits(tmp_path):
    conf = fixture_config(tmp_path)
    src = Source([(f"W{i}", record(work=f"W{i}")) for i in range(1, 5)])
    with closing(Documents(conf)) as store, closing(Documents(conf, read_only=True)) as read:
        store.bind(src)
        assert store.enqueue(src, src.stratum_proofs())["queued"] == 2
        assert read.db.execute("SELECT count(*) FROM documents").fetchone()[0] == 2
        times = iter([100.0, 100.0, 101.0, 103.0])
        waited = []
        store.rate_gate("zenodo", now=lambda: next(times), nap=waited.append)
        store.rate_gate("zenodo", now=lambda: next(times), nap=waited.append)
        assert waited == [2.0]
        store.suspend_source("zenodo", 1000, "http_429")
        with pytest.raises(DocumentFailure, match="source_suspended"):
            store.rate_gate("zenodo", now=lambda: 200, nap=waited.append)
        store.config = replace(
            conf,
            options=conf.options
            | {
                "mode": "target",
                "target": {"scope": "field_year", "count": 2, "requires_text": True},
            },
        )
        assert target_state(store, {(31, 2021)}) == ({(31, 2021): 0}, [])
        with pytest.raises(StorageStop, match="temporary_storage_limit"):
            ensure_space(conf, 0, 10**10)


def test_only_reconciled_definitive_strata_get_bibliographic_proofs(tmp_path):
    path = tmp_path / "bibliography.sqlite"
    plan = Acquisition((31,), 2021, 2022, "exhaustive", ("article",), definitive_metadata=True)
    contract = SimpleNamespace(
        authorized=True,
        database=path,
        acquisition_identity="frozen",
        plan=plan,
        approval={"fixture": True},
        extensions=(),
    )
    with closing(DefinitiveBibliography(path, plan)) as store:
        store.bind(contract)
        store.commit_page(
            plan, 31, 2021, "*", None, {"meta": {"next_cursor": None, "count": 0}, "results": []}
        )
        store.commit_page(
            plan, 31, 2022, "*", None, {"meta": {"next_cursor": None, "count": 1}, "results": []}
        )
        source = BibliographicSource(contract)
        proofs = source.stratum_proofs()
        assert list(proofs) == [(31, 2021)]
        assert source.current(31, 2021, proofs[(31, 2021)])
        assert not source.current(31, 2022, proofs[(31, 2021)])
        with store.db:
            store.db.execute("UPDATE strata SET status='pending', cursor='*' WHERE year=2021")
        assert not source.current(31, 2021, proofs[(31, 2021)])


def test_cli_rejects_ignored_options_instead_of_widening_a_network_run(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["run", "--work", "W123"])
    assert stopped.value.code == 2
    assert "--work is incompatible with run" in capsys.readouterr().err
