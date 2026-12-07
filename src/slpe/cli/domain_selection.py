"""Local CLI for auditing characterization and proposing definitive domains."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import yaml

from slpe.characterization.selection import (
    acquisition_audit,
    domain_evidence,
    label_timing,
    plans_for_all,
    select_domains,
)
from slpe.characterization.selection_audit import contained, read_json, read_table, validate_inputs
from slpe.characterization.selection_output import (
    json_write,
    make_figures,
    recommendation,
    table,
    write_audit,
)
from slpe.manifest import RunManifest, file_sha256, stable_sha256

MANIFEST = "selection.manifest.json"


def input_config(path):
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    names = [scenario["name"] for scenario in config["scenarios"]]
    if names.count("base") != 1 or len(names) != len(set(names)):
        raise ValueError("Os cenários devem ser distintos e incluir base")
    if len(config["cuts"]) != len(set(config["cuts"])) or len(config["cuts"]) < 2:
        raise ValueError("É necessário especificar cortes temporais distintos")
    if not config["acquisition"]["free_only"]:
        raise ValueError("O planejamento desta tarefa requer o modo gratuito")
    if (
        config["goal"] <= 0
        or not 1 <= config["acquisition"]["page_size"] <= 100
        or config["acquisition"]["retries_per_request"] < 0
        or any(x <= 0 for x in config["projection_factors"].values())
        or any(not 0 <= x <= 1 for x in config["pdf_yield_sensitivity"])
    ):
        raise ValueError("Parâmetros de planejamento fora do intervalo permitido")
    allowed_criteria = {
        "integrity",
        "bibliographic_total",
        "weakest_predictor_semantic",
        "temporal_coverage",
        "operational_feasibility",
        "weakest_emergence_semantic",
        "semantic_proxy_total",
        "projected_semantic",
        "weakest_semantic_proxy_share",
        "weakest_reference_share",
        "weakest_semantic_reference_share",
        "weakest_remote_semantic_share",
        "pdf_share",
    }
    allowed_dimensions = {
        "weakest_semantic_proxy_share",
        "weakest_reference_share",
        "pdf_share",
        "thematic_effective",
    }
    if set(config["criteria"]) - allowed_criteria or set(config["dimensions"]) - allowed_dimensions:
        raise ValueError("Há critérios sem indicadores implementados")
    for item in config["criteria"].values():
        if item["class"] not in {"mandatory", "confirmation", "preference", "descriptive"}:
            raise ValueError("Classe de critério desconhecida")
    for scenario in config["scenarios"]:
        if (set(scenario.get("overrides", {})) | set(scenario.get("preference_gate", []))) - config[
            "criteria"
        ].keys() or set(scenario.get("drop", [])) - set(config["dimensions"]):
            raise ValueError("Há parâmetros de sensibilidade fora do protocolo")
    return config


def manifest_outputs(out, manifest):
    manifest.hash_artifacts(
        {
            file.relative_to(out).as_posix(): file
            for file in sorted(out.rglob("*"))
            if file.is_file() and file.name != MANIFEST and file.name != "approved_domains.json"
        }
    )
    manifest.write(out / MANIFEST)


def verify(root, out, config):
    manifest = read_json(out / MANIFEST)
    if stable_sha256(config) != manifest["config_sha256"]:
        raise ValueError("Configuração difere do protocolo avaliado")
    for kind, location, hashes in (
        ("origem", root, manifest["identifiers"]["input_hashes"]),
        ("resultado", out, manifest["artifact_hashes"]),
    ):
        mismatch = [
            k for k, expected in hashes.items() if file_sha256(contained(location, k)) != expected
        ]
        if mismatch:
            raise ValueError(f"Hashes da {kind}: {', '.join(mismatch)}")
    approval = out / "approved_domains.json"
    if approval.is_file():
        frozen = read_json(approval)
        if (
            frozen["selection_manifest_sha256"] != file_sha256(out / MANIFEST)
            or frozen["criteria_sha256"] != manifest["config_sha256"]
        ):
            raise ValueError("A decisão congelada não corresponde ao manifesto verificado")
    return manifest


def freeze(out, manifest, ids, approval):
    decision = read_json(out / "recommended_domains.json")
    matching = next(
        (
            row
            for row in decision["portfolios"]
            if {item["id"] for item in row["domains"]} == set(ids)
        ),
        None,
    )
    if not matching or not approval.strip() or len(ids) != len(set(ids)) or decision["approved"]:
        raise ValueError("Escolha uma combinação recomendada e informe a referência da aprovação")
    target = out / "approved_domains.json"
    if target.exists():
        raise ValueError("Já existe uma decisão congelada neste diretório")
    scope = {**decision["bibliographic_scope"], "primary_topic_field_ids": sorted(ids)}
    json_write(
        target,
        {
            "approved": True,
            "approval_reference": approval,
            "approved_portfolio": matching,
            "characterization": decision["characterization"],
            "selection_manifest_sha256": file_sha256(out / MANIFEST),
            "taxonomy_version": manifest["identifiers"]["taxonomy"],
            "period": decision["period"],
            "cuts": decision["cuts"],
            "bibliographic_scope": scope,
            "semantic_scope": decision["semantic_scope"],
            "criteria_sha256": manifest["config_sha256"],
        },
    )


def run(root, out, config, *, audit_only=False):
    results, hashes, checks = validate_inputs(root, config["characterization_run"])
    evidence = acquisition_audit(root, config, results, checks)
    out.mkdir(parents=True, exist_ok=True)
    manifest = RunManifest(
        "scientific_domain_selection",
        config=config,
        params={"selection_config": config, "api_requests": 0},
        identifiers={
            "characterization_path": str(root),
            "characterization_run": config["characterization_run"],
            "characterization_run_id": results["run_id"],
            "input_hashes": hashes,
            "taxonomy": results["identifiers"]["taxonomy"],
        },
    )
    if not audit_only:
        fields, annual, temporal, extra = domain_evidence(root, evidence, config)
        evidence["checklist"] = pd.concat(
            [evidence["checklist"], pd.DataFrame(extra)], ignore_index=True
        )
    snapshot = write_audit(out, root, evidence)
    blocked = evidence["checklist"]["state"].eq("blocking").any()
    manifest.stats["audit"] = snapshot
    manifest.status = "incomplete" if blocked else "completed_with_qualifications"
    if not audit_only:
        association = read_table(root, "association_matrix")
        gates, status, sensitivity, front, portfolios = select_domains(
            fields, config, association, blocked
        )
        acquisitions, pdf = plans_for_all(root, config, evidence, annual, fields)
        for name, data in {
            "field_selection_indicators": fields.reset_index(),
            "field_annual_selection": annual,
            "field_temporal_selection": temporal,
            "field_eligibility_criteria": gates,
            "field_eligibility": status.reset_index(),
            "selection_sensitivity": sensitivity,
            "pareto_frontier": front,
            "domain_combinations": portfolios,
            "acquisition_scenarios": acquisitions,
            "pdf_availability_scenarios": pdf,
            "disruption_label_timing": label_timing(config, evidence["as_of"]),
        }.items():
            table(out, name, data)
        decision = recommendation(
            out, root, config, evidence, fields, status, portfolios, snapshot, blocked
        )
        manifest.stats["recommendation"] = decision
        make_figures(out)
        from slpe.characterization.selection_report import make_report

        make_report(out)
    manifest_outputs(out, manifest)
    return manifest.status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("validate", "audit", "run", "verify", "figures", "report", "freeze")
    )
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path("config/domain_selection.yaml"))
    parser.add_argument("--ids", type=int, nargs="+")
    parser.add_argument("--approval-reference")
    args = parser.parse_args(argv)
    root, out = args.source.resolve(), args.out.resolve()
    try:
        config = input_config(args.config)
        if out.is_relative_to(root) or root.is_relative_to(out):
            raise ValueError("A saída precisa estar separada da caracterização original")
        if args.command == "validate":
            _, _, checks = validate_inputs(root, config["characterization_run"])
            print(f"Validação da origem concluída ({len(checks)} verificações).")
        elif args.command in {"run", "audit"}:
            if out.exists() and any(out.iterdir()):
                raise ValueError(
                    "Use um diretório de saída vazio para preservar artefatos auditados"
                )
            out.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".selection-", dir=out.parent) as temporary:
                staged = Path(temporary) / "results"
                status = run(root, staged, config, audit_only=args.command == "audit")
                if out.exists():
                    out.rmdir()
                staged.rename(out)
            print(f"{status}: {out}")
            return 2 if status == "incomplete" else 0
        else:
            manifest = verify(root, out, config)
            if args.command == "verify":
                print(f"Origem e resultados verificados: {out}")
            elif args.command == "freeze":
                if not args.ids or not args.approval_reference:
                    raise ValueError(
                        "Informe --ids e --approval-reference de uma decisão já aprovada"
                    )
                freeze(out, manifest, args.ids, args.approval_reference)
            else:
                if not (out / "recommended_domains.json").is_file():
                    raise ValueError("Execute run antes de gerar figuras ou relatório")
                if (out / "approved_domains.json").is_file():
                    raise ValueError(
                        "A decisão congelada requer preservar seu manifesto. Use outro diretório."
                    )
                revision = RunManifest(
                    manifest["run_name"],
                    config=config,
                    params=manifest["params"],
                    stats=manifest["stats"],
                    identifiers=manifest["identifiers"],
                    status=manifest["status"],
                )
                if args.command == "figures":
                    make_figures(out)
                else:
                    from slpe.characterization.selection_report import make_report

                    make_report(out)
                manifest_outputs(out, revision)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Seleção: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
