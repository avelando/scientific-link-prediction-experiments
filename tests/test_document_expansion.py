"""Controlled adapter, rights, storage and temporal evidence regressions."""

import hashlib
import json
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_documents_definitive import (
    ORDER,
    SOURCE_POLICY,
    TITLE,
    Source,
    fixture_config,
    location,
    pdf,
    record,
)

from slpe.pdf.document_adapters import (
    PMC,
    arxiv_file,
    pmc_files,
    pmc_versions,
    verify_provider_digest,
)
from slpe.pdf.document_ocr import ocr_status
from slpe.pdf.document_pipeline import extract_pending, retrieve_item
from slpe.pdf.document_policy import SourcePolicy, documented_candidates
from slpe.pdf.document_rights import permissions
from slpe.pdf.document_scope import Configuration, ensure_space
from slpe.pdf.document_store import Documents
from slpe.pdf.document_temporal import temporal_state, version_evidence
from slpe.pdf.document_transfer import DocumentFailure, StorageStop, Transfer


def test_cc_separates_acquisition_storage_and_sharing():
    policy = {"noncommercial_research": True, "private_adaptation": True}
    rights = permissions(
        "https://creativecommons.org/licenses/by-nc-nd/4.0/", "item", "pending", policy
    )
    assert rights["local_scientific_processing"] == "allowed"
    assert rights["automated_acquisition"] == "pending"
    assert (
        rights["noncommercial_only"]
        and rights["attribution_required"]
        and rights["no_public_derivatives"]
    )
    assert rights["share_adaptations_under_conditions"] == "forbidden_by_license"
    assert rights["pipeline_redistribution"] == "disabled"
    assert permissions("cc-by-nc-nd", "item", "allowed", policy)["local_storage"] == "review"
    assert (
        permissions("https://creativecommons.org/licenses/unknown/4.0", "item", "allowed", policy)[
            "identifier"
        ]
        is None
    )
    assert permissions("CC BY", "catalog", "allowed")["local_storage"] == "allowed"


def test_arxiv_catalog_preserves_exact_version_and_never_inherits_latest_license(tmp_path):
    policy = SourcePolicy.load(SOURCE_POLICY)
    p = tmp_path / "catalog.xml"
    p.write_text("""<OAI-PMH><GetRecord><record><metadata><arXivRaw><id>1706.03762</id>
      <version version="v1"><date>Mon, 12 Jun 2017 17:57:34 GMT</date></version>
      <version version="v2"><date>Fri, 1 Jan 2021 00:00:00 GMT</date></version>
      <license>https://creativecommons.org/licenses/by/4.0/</license>
      <title>A Verified arXiv Title</title></arXivRaw></metadata></record></GetRecord></OAI-PMH>""")
    assert arxiv_file(p, "1706.03762v1", policy) == []
    [found] = arxiv_file(p, "1706.03762", policy)
    assert found["repository_version"] == "1706.03762v2"
    assert found["official_version_date"] == "2021-01-01"
    assert not policy.route(
        found["url"] + "?userProject=paid-project", "arxiv_gcs", "arxiv_gcs_pdf"
    )
    with pytest.raises(DocumentFailure, match="identity_mismatch"):
        arxiv_file(p, "1706.03763", policy)


def test_pmc_catalog_checks_prefix_version_license_and_digest(tmp_path):
    policy = SourcePolicy.load(SOURCE_POLICY)
    listing = tmp_path / "list.xml"
    listing.write_text("""<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
      <IsTruncated>false</IsTruncated><CommonPrefixes><Prefix>PMC123.2/</Prefix></CommonPrefixes>
      <CommonPrefixes><Prefix>PMC1234.1/</Prefix></CommonPrefixes></ListBucketResult>""")
    assert pmc_versions(listing, "PMC123") == ["PMC123.2"]
    p = tmp_path / "object"
    p.write_bytes(b"synthetic content")
    checksum = hashlib.md5(p.read_bytes(), usedforsecurity=False).hexdigest()
    meta = tmp_path / "meta.json"
    common = {
        "pmcid": "PMC123",
        "version": 2,
        "is_retracted": False,
        "is_manuscript": False,
        "license_code": "CC BY",
        "xml_url": f"s3://pmc-oa-opendata/PMC123.2/PMC123.2.xml?md5={checksum}",
        "pdf_url": f"s3://pmc-oa-opendata/PMC123.2/PMC123.2.pdf?md5={checksum}",
    }
    meta.write_text(json.dumps(common))
    files = pmc_files(meta, "PMC123.2", policy)
    assert {f["mechanism"] for f in files} == {"pmc_cloud_pdf", "pmc_cloud_jats"}
    verify_provider_digest(p, files[0])
    p.write_bytes(b"corrupted")
    with pytest.raises(DocumentFailure, match="changed_or_corrupt"):
        verify_provider_digest(p, files[0])
    meta.write_text(json.dumps({**common, "is_retracted": True}))
    assert pmc_files(meta, "PMC123.2", policy) == []


def test_cloud_pipeline_keeps_pdf_and_xml_at_one_work_version(tmp_path):
    conf = fixture_config(tmp_path)
    value = record(locations=[]) | {"ids": {"pmcid": "PMC123"}}
    src = Source([("W1", value)])
    pair = {(31, 2021)}
    archived = tmp_path / "fixture.pdf"
    pdf(archived)
    files = {
        "pmc_cloud_pdf": archived.read_bytes(),
        "pmc_cloud_jats": (
            f"<article><front><article-meta><article-id pub-id-type='pmc'>123</article-id>"
            f"<title-group><article-title>{TITLE}</article-title></title-group>"
            f"</article-meta></front><body><p>{'scientific text ' * 50}</p></body></article>"
        ).encode(),
    }
    item = {
        "pmcid": "PMC123",
        "version": 1,
        "is_retracted": False,
        "is_manuscript": False,
        "license_code": "CC BY",
        "doi": "10.1234/identity",
        "title": TITLE,
    }
    for mechanism, extension in [("pmc_cloud_jats", "xml"), ("pmc_cloud_pdf", "pdf")]:
        checksum = hashlib.md5(files[mechanism], usedforsecurity=False).hexdigest()
        item[f"{extension}_url"] = f"https://{PMC}/PMC123.1/PMC123.1.{extension}?md5={checksum}"
    files["pmc_cloud_metadata"] = json.dumps(item).encode()
    files["pmc_cloud_index"] = (
        b"<ListBucketResult><IsTruncated>false</IsTruncated>"
        b"<CommonPrefixes><Prefix>PMC123.1/</Prefix></CommonPrefixes></ListBucketResult>"
    )

    def fetch(client, policy, location_, target, **kwargs):
        assert policy.route(location_["url"], location_["source"], location_["mechanism"])
        data = files[location_["mechanism"]]
        target.write_bytes(data)
        return Transfer(location_["url"], 200, len(data), "")

    with closing(Documents(conf)) as store:
        store.bind(src)
        store.enqueue(src, src.stratum_proofs())
        first = store.next_work(pair, selected_source="pmc_cloud")
        retrieve_item(store, src, first, None, fetch=fetch)
        for _ in range(2):
            retrieve_item(
                store, src, store.next_work(pair, selected_source="pmc_cloud"), None, fetch=fetch
            )
            extract_pending(store, src, pair)
        rows = store.db.execute(
            "SELECT format,identity,validation FROM representations ORDER BY format"
        ).fetchall()
        assert [row[0] for row in rows] == ["pdf", "xml"]
        assert all(row[1] == "confirmed" for row in rows)
        assert {json.loads(row[2])["repository_version_id"] for row in rows} == {"PMC123.1"}
        assert {json.loads(row[2])["license_permissions"]["identifier"] for row in rows} == {
            "cc-by"
        }


def test_frontiers_route_rejects_supplements_and_known_publisher_blocks_remain():
    policy = SourcePolicy.load(SOURCE_POLICY)
    choices, _ = documented_candidates(
        record(
            locations=[
                location(
                    "https://www.frontiersin.org/journals/neuroscience/articles/10.3389/fnins.2021.001/pdf"
                ),
                location("https://www.frontiersin.org/api/v4/articles/112/file/Supplement.pdf"),
                location("https://iopscience.iop.org/article/10.000/test/pdf"),
            ]
        ),
        policy,
        ORDER,
        True,
    )
    assert sum(c.decision == "allowed" for c in choices) == 1
    assert any(c.source == "iop" and c.decision == "blocked" for c in choices)


def test_temporal_states_distinguish_public_proof_from_version_date():
    e = version_evidence("v2", "arxiv", observed_on="2026-11-28", version_date="2019-02-01")
    assert temporal_state(e, 2017) == "incompatible"
    assert temporal_state(e, 2019) == "partial"
    assert temporal_state(e, 2026) == "confirmed"
    assert temporal_state(version_evidence("v1", "source"), 2021) == "unknown"
    release = version_evidence(
        "v1", "source", released_on="2017-02-01", basis="official_exact_version_public_release"
    )
    assert temporal_state(release, 2017) == "confirmed"
    assert temporal_state(release, 2016) == "incompatible"


def test_no_default_storage_ceiling_explicit_limit_and_ocr_probe(tmp_path):
    conf = fixture_config(tmp_path)
    assert conf.options["max_storage_gb"] is None
    ensure_space(conf, 50_000_000_000, 0)
    limited = Configuration(conf.paths, conf.options | {"max_storage_gb": 1}, conf.policy)
    with pytest.raises(StorageStop, match="configured_storage_limit"):
        ensure_space(limited, 1_000_000_001, 0)
    assert ocr_status({"ocr_languages": ["eng"]}, which=lambda _: None)["ready"] is False
    (tmp_path / "eng.traineddata").touch()

    def run(args, **kw):
        return SimpleNamespace(stdout="tesseract v5.5.0\n" if "--version" in args else "eng\n")

    assert ocr_status(
        {"ocr": True, "ocr_languages": ["eng"], "ocr_tessdata": str(tmp_path)},
        which=lambda _: "fixture.exe",
        run=run,
    )["ready"]
