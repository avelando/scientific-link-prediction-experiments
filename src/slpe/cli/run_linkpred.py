"""Evaluate link prediction on a locally acquired OpenAlex bibliography."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import logging
import random
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict
from datetime import date
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from slpe.collection.acquire import Bibliography
from slpe.concepts.history import ConceptHistory
from slpe.config import load_config
from slpe.eval.ranking_store import RankingStore
from slpe.linkpred.embeddings import node2vec_available, node2vec_embeddings, score_node2vec
from slpe.linkpred.features import pair_feature_matrix
from slpe.linkpred.methods import METHODS, score_pairs
from slpe.linkpred.planning import (
    concepts_options,
    determine_sample,
    resources,
    sample_capacity,
    sampling_options,
    select_design,
)
from slpe.linkpred.supervised import score_logreg, train_logreg
from slpe.logging_utils import configure_logging
from slpe.manifest import RunManifest
from slpe.networks.semantic import network_stats
from slpe.pairs.candidates import CandidateUniverse, distance_class

log = logging.getLogger("slpe.cli")
METHOD_NAMES = (*METHODS, "random", "node2vec", "logistic_regression")


def coverage_for_cut(progress, field, start, end):
    years = {
        row["year"]: row for row in progress["strata"]
        if row["field"] == field and start <= row["year"] <= end
    }
    missing = [
        year for year in range(start, end + 1)
        if year not in years or (years[year]["status"] not in {"exhausted", "target_met"})
        or not years[year]["pages"]
    ]
    if missing:
        raise ValueError(f"Field {field}: acquisition has not reached usable coverage in {missing}")
    inconsistent = [row["year"] for row in years.values() if row["status"] == "exhausted"
                    and ((row["expected"] is not None and row["expected"] != row["received"])
                         or (row["last_expected"] is not None
                             and row["last_expected"] != row["received"])
                         or row["duplicate_ids"])]
    inconsistent.extend(
        row["year"] for row in years.values()
        if row.get("reconciliation") not in {None, "target_met", "reconciled"}
        and row["year"] not in inconsistent
    )
    if inconsistent:
        raise ValueError(f"Field {field}: reconcile incomplete source coverage in {inconsistent}")
    if end >= date.today().year:
        raise ValueError(f"Emergence window ends in {end}; it needs a completed calendar year")
    return list(years.values())


def training_ready(train_cut, prediction_cut, temporal, *, include_disruption=False):
    horizon = temporal.emergence_horizon_years
    if include_disruption:
        horizon += temporal.disruption_horizon_years
    return train_cut + horizon <= prediction_cut


def strata(pair, cutoff=None):
    distance = distance_class(pair.distance, cutoff)
    relation = {True: "same", False: "different", None: "undefined"}
    return (pair.active_endpoints, pair.isolated_endpoints, distance,
            relation[pair.same_community], relation[pair.same_component])


def previous_prevalence(observations, cut, temporal):
    eligible = [(p, n) for year, p, n in observations
                if year < cut and training_ready(year, cut, temporal)]
    total = sum(n for _, n in eligible)
    return sum(p for p, _ in eligible) / total if total else None


def train_from_sample(graph, sample, seed, weighting):
    labels = [pair.label for pair in sample]
    if len(set(labels)) < 2:
        return None
    weights = [1 / p.inclusion_prob for p in sample] if weighting == "ipw" else None
    return train_logreg(pair_feature_matrix(graph, sample), labels, seed=seed,
                        balance=weighting == "balanced", weights=weights)


def train_cut(cfg, options, graph, universe, positives, estimate, past):
    strategy = options["training"]
    design = select_design(strategy["design"], estimate, "training")
    retained = len(positives) if design == "retrospective" else 0
    total_cap = min(sample_capacity(estimate, options, design), strategy["max_size"] or universe.size)
    plan = determine_sample(universe.size - retained, strategy,
                            max(0, total_cap - retained),
                            past_prevalence=past, design=design)
    sample = universe.sample(positives, plan["size"], seed=cfg.seed, design=design) if (
        plan["size"] or (retained and retained <= total_cap and
                         retained == universe.size)
    ) else []
    n_pos = sum(p.label for p in sample)
    model = train_from_sample(graph, sample, cfg.seed, strategy["weighting"])
    weights = strategy["weighting"]
    if model is None:
        weighted_classes = None
    elif weights == "ipw":
        weighted_classes = {str(y): sum(1 / p.inclusion_prob for p in sample if p.label == y)
                            for y in (0, 1)}
    elif weights == "balanced":
        weighted_classes = {str(y): len(sample) / 2 for y in (0, 1)}
    else:
        weighted_classes = {"0": len(sample) - n_pos, "1": n_pos}
    return model, {"design": design, "planning": plan, "weighting": weights,
                   "population": {"positive": len(positives),
                                  "negative": universe.size - len(positives)},
                   "draw": {"positive": n_pos, "negative": len(sample) - n_pos},
                   "weighted_class_totals": weighted_classes,
                   "state": "trained" if model is not None else "not_trainable"}


def prepare_history_cut(cfg, options, cut, history):
    start, end = cfg.temporal.novelty_range(cut)
    feature_start, _ = cfg.temporal.feature_range(cut)
    dimensions = history.dimensions(start, feature_start, end, options["min_concept_docs"])
    return start, end, feature_start, dimensions


def evaluate_cut(cfg, options, cut, history, manifest, trained, out, observations,
                 *, operational=False, train_only=False, plan_only=False, deadline=None):
    start, end, feature_start, dimensions = prepare_history_cut(cfg, options, cut, history)
    _, future_end = cfg.temporal.emergence_range(cut)
    purpose = "operational" if operational else "evaluation"
    strategy = options[purpose]
    methods = options["methods"]
    max_passes = sum(len(options["seeds"]) if m in {"random", "node2vec"} else 1 for m in methods)
    estimate = resources(dimensions, options, max_passes, out, purpose)
    past = previous_prevalence(observations, end, cfg.temporal)
    try:
        design = select_design(strategy["design"], estimate, purpose) if not train_only else None
    except ValueError as exc:
        manifest.stats.setdefault("resource_limits", []).append({
            "cut": cut.name, "estimate": estimate, "reason": str(exc),
        })
        if plan_only:
            return [], {"cut": cut.name, "estimate": estimate, "state": "infeasible",
                        "reason": str(exc)}
        raise
    if plan_only:
        train_estimate = resources(dimensions, options, 1, out, "training")
        return [], {"cut": cut.name, "estimate": estimate, "training_estimate": train_estimate,
                    "selected_design": design,
                    "sampling_plan": determine_sample(dimensions["universe"], strategy,
                                                      sample_capacity(estimate, options, design),
                                                      past_prevalence=past, design=design)}
    if not estimate["base_memory_feasible"]:
        raise ValueError("Indexed graph exceeds the declared memory allowance")
    before = time.monotonic()
    graph = history.network(feature_start, end)
    ledger = history.ledger(start, end)
    eligible = {term for term, count in ledger.counts.items()
                if count >= options["min_concept_docs"]}
    for a, b in graph.edges:
        if not ledger.has_cooccurred(a, b):
            raise ValueError("Predictor edge missing from the historical cooccurrence index")
    if dimensions["universe"] < 0:
        raise ValueError("Invalid candidate frame in history index")
    positive_capacity = max(0, (estimate["estimated_memory_budget_bytes"] -
                                estimate["estimated_base_memory_bytes"]) // 256)
    positives = history.positives(
        start, end, future_end, eligible, limit=positive_capacity
    ) if not operational else set()
    universe = CandidateUniverse(ledger, graph, eligible, distance_cutoff=options["distance_cutoff"])
    if universe.size != dimensions["universe"]:
        raise ValueError("Indexed and generated universe sizes disagree")
    if train_only:
        model, training = train_cut(
            cfg, options, graph, universe, positives, resources(dimensions, options, 1, out, "training"),
            past,
        )
        if model is not None:
            trained.append((end, model))
        observations.append((end, len(positives), universe.size))
        return [], {"cut": cut.name, "training": training, "estimates": estimate}
    model = next((m for t, m in reversed(trained) if training_ready(t, end, cfg.temporal)), None)
    randoms = {}
    embeddings = {}
    for seed in options["seeds"]:
        if "random" in methods:
            randoms[seed] = random.Random(seed)
        if "node2vec" in methods and node2vec_available():
            embeddings[seed] = node2vec_embeddings(
                graph, dimensions=32, walk_length=20, num_walks=10, seed=seed
            )
    topological = [method for method in methods if method in METHODS]
    supervised = model is not None and "logistic_regression" in methods
    retained = len(positives) if design == "retrospective" else 0
    total_cap = min(sample_capacity(estimate, options, design), strategy["max_size"] or universe.size)
    if retained > total_cap:
        raise ValueError("Retained positives exceed the configured sample/resource ceiling")
    capacity = max(0, total_cap - retained - ((len(positives) + 2) // 3))
    if design == "retrospective":
        capacity = max(0, min(capacity, universe.size - retained))
    plan = determine_sample(universe.size - retained, strategy, capacity,
                            past_prevalence=past, design=design)
    if design == "exhaustive":
        candidates = universe.enumerate(positives)
    elif not universe.size:
        candidates = iter(())
    elif not plan["size"] and retained != universe.size:
        raise ValueError("No feasible probability draw under configured resources")
    else:
        candidates = iter(universe.sample(positives, plan["size"], seed=cfg.seed, design=design))
    candidate_path = out / f"{cut.name}.candidates.csv.gz"
    partial = candidate_path.with_name(candidate_path.name + ".partial")
    top = {}
    n, n_pos = 0, 0
    with TemporaryDirectory(dir=out) as temp, closing(
        RankingStore(Path(temp) / "scores.sqlite")
    ) as ranking, gzip.open(partial, "wt", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        metadata = ["inclusion_prob", "activity", "isolated", "distance", "community", "component"]
        writer.writerow(["a", "b", *metadata] if operational else ["a", "b", "label", *metadata])

        def record(method, seed, batch, values, covered, groups):
            if operational:
                import heapq

                scores = top.setdefault((method, seed), [])
                for pair, score, applies in zip(batch, values, covered, strict=True):
                    if applies:
                        candidate = (float(score), pair.a, pair.b)
                        if len(scores) < max(options["ks"]):
                            heapq.heappush(scores, candidate)
                        elif candidate > scores[0]:
                            heapq.heapreplace(scores, candidate)
            else:
                ranking.add(method, seed, batch, values, covered, groups)
        while batch := list(islice(candidates, options["batch_size"])):
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("Configured link prediction time limit reached")
            pairs = [(p.a, p.b) for p in batch]
            groups = [strata(p, options["distance_cutoff"]) for p in batch]
            for p, group in zip(batch, groups, strict=True):
                writer.writerow([p.a, p.b, p.inclusion_prob, *group] if operational else
                                [p.a, p.b, p.label, p.inclusion_prob, *group])
                n += 1
                n_pos += p.label
            everyone = [True] * len(batch)
            active = [p.active_endpoints == 2 for p in batch]
            for method in topological:
                record(method, 0, batch, score_pairs(graph, pairs, method), active, groups)
            for seed, generator in randoms.items():
                record("random", seed, batch,
                            [generator.random() for _ in batch], everyone, groups)
            for seed, emb in embeddings.items():
                scores, _ = score_node2vec(emb, pairs)
                covered = [a in emb and b in emb for a, b in pairs]
                record("node2vec", seed, batch, scores, covered, groups)
            if supervised:
                values = score_logreg(model, pair_feature_matrix(graph, batch))
                record("logistic_regression", cfg.seed, batch, values, everyone, groups)
        # Sampling with census inclusion probabilities has the same complete rank.
        effective_design = "exhaustive" if n == universe.size else design
        config_hash = manifest.to_dict()["config_sha256"]
        results = [
            {"cut": cut.name, "cut_year": end, "field": options["field"],
             "run_id": manifest.run_id, "corpus_sha256": manifest.identifiers["bibliography"],
             "config_sha256": config_hash,
             "outcome_conditioned_selection": design == "retrospective",
             "statistical_status": ("insufficient_positives" if row["n_positives"] <
                                    (strategy["min_positives"] or 1) else "observed_threshold_met"),
             **row}
            for row in ranking.report(options["ks"], universe_size=universe.size,
                                      sample_size=n, population_positives=len(positives),
                                      design=effective_design)
        ]
    if operational:
        ranking_path = out / f"{cut.name}.operational.jsonl"
        with ranking_path.open("w", encoding="utf-8") as stream:
            for (method, seed), scores in sorted(top.items()):
                for rank, (score, a, b) in enumerate(sorted(scores, reverse=True), start=1):
                    stream.write(json.dumps({"method": method, "seed": seed, "rank": rank,
                                             "score": score, "a": a, "b": b}) + "\n")
        manifest.hash_artifacts({ranking_path.name: ranking_path})
    if design == "exhaustive" and (n != universe.size or n_pos != len(positives)):
        raise ValueError("Candidate census conflicts with historical index or positive labels")
    training = None
    if not operational:
        observations.append((end, len(positives), universe.size))
        if "logistic_regression" in methods:
            next_model, training = train_cut(
                cfg, options, graph, universe, positives,
                resources(dimensions, options, 1, out, "training"), past,
            )
            if next_model is not None:
                trained.append((end, next_model))
    partial.replace(candidate_path)
    manifest.hash_artifacts({candidate_path.name: candidate_path})
    diagnostics = {
        "cut": cut.name, "novelty": [start, end], "predictor": [feature_start, end],
        "emergence": [end + 1, future_end], "universe": universe.size, "sample": n,
        "sample_positives": None if operational else n_pos,
        "sample_negatives": None if operational else n - n_pos,
        "universe_positives": None if operational else len(positives),
        "sampling_fraction": n / universe.size if universe.size else None,
        "sample_prevalence": n_pos / n if n and not operational else None,
        "evaluation_state": ("operational" if operational else
                             "undefined_no_candidates" if not n else
                             "undefined_no_positives" if not n_pos else
                             "insufficient_positives" if n_pos < (strategy["min_positives"] or 1)
                             else "observed_threshold_met"),
        "expected_positives_in_draw": (n * plan["prevalence_assumption"]
                                       if plan["prevalence_assumption"] is not None
                                       and design != "retrospective" else None),
        "sampling_plan": plan, "resource_estimates": estimate,
        "outcome_conditioned_selection": design == "retrospective",
        "purpose": purpose, "training": training,
        "selected_design": design, "metric_design": effective_design,
        "n_eligible_concepts": len(eligible),
        "history_documents_by_year": history.counts(start, end),
        "emergence_documents_by_year": {} if operational else history.counts(end + 1, future_end),
        "empty_scores": not results,
        "node2vec_available": bool(embeddings), "supervised_scored": supervised,
        "network": network_stats(graph),
        "seconds_measured": round(time.monotonic() - before, 3),
        "method_states": {
            method: ("not_trainable" if method == "logistic_regression" and not supervised else
                     "evaluated" if any(r["method"] == method and r["coverage"] for r in results) else
                     "not_applicable" if not operational else
                     "ranked" if any(key[0] == method and top[key] for key in top) else "not_applicable")
            for method in methods
        },
    }
    log.info("cut %s: %d candidates evaluated out of %d (%s)", cut.name, n,
             universe.size, effective_design)
    return results, diagnostics


def validated_options(cfg, args):
    defaults = {
        "design": "auto", "sample_size": 20_000, "work_budget": 15_000_000,
        "batch_size": 5_000, "training_size": 20_000, "min_concept_docs": 3,
        "distance_cutoff": 5, "ks": [10, 50, 100],
        "maximum_memory_mb": 1024, "minimum_free_disk_mb": 256, "time_limit_seconds": None,
        "seeds": [cfg.seed], "methods": [*METHODS, "random", "logistic_regression"],
    }
    supplied = dict(cfg.raw.get("link_prediction") or {})
    extraction = concepts_options(cfg.raw.get("concepts"), supplied)
    policy = {}
    for purpose in ("evaluation", "training", "operational"):
        selected = supplied.pop(purpose, None)
        policy[purpose] = sampling_options(selected, {
            "design": ("retrospective" if purpose == "training" else
                       "auto" if purpose == "operational" else supplied.get("design", "auto")),
            "size": supplied.get("training_size" if purpose == "training" else "sample_size"),
            "max_size": None, "min_positives": 25, "prevalence": None,
            "prevalence_error": None, "confidence": 0.95,
            **({"weighting": "balanced"} if purpose == "training" else {}),
        }, training=purpose == "training", operational=purpose == "operational")
    if extra := supplied.keys() - defaults.keys():
        raise ValueError(f"Unknown link_prediction options: {sorted(extra)}")
    options = defaults | supplied | {"field": args.field}
    if options["design"] not in {"auto", "uniform", "exhaustive", "retrospective",
                                  "distance", "community", "distance_community"}:
        raise ValueError("Invalid link_prediction candidate design")
    for key, value in options.items():
        if key in {"design", "ks", "seeds", "methods"} or (
            key in {"distance_cutoff", "time_limit_seconds"} and value is None
        ):
            continue
        if key == "distance_cutoff" and (type(value) is not int or value < 4):
            raise ValueError("distance_cutoff must be at least 4 or null")
        if type(value) is not int or value <= 0:
            raise ValueError(f"{key} must be a positive integer")
    if (not options["methods"] or set(options["methods"]) - set(METHOD_NAMES)
            or len(set(options["methods"])) != len(options["methods"])):
        raise ValueError("Specify distinct supported link prediction methods")
    if (not options["ks"] or any(type(k) is not int or k < 1 for k in options["ks"])
            or not options["seeds"] or any(type(seed) is not int for seed in options["seeds"])
            or len(set(options["seeds"])) != len(options["seeds"])):
        raise ValueError("Specify positive metric ks and distinct integer seeds")
    temporal = cfg.temporal
    if (not temporal.cuts or min(temporal.history_window_years, temporal.emergence_horizon_years,
                                temporal.disruption_horizon_years) < 1):
        raise ValueError("Specify temporal cuts and positive horizons")
    if any(
        not cut.name or Path(cut.name).name != cut.name or cut.name in {".", ".."}
        or not all(c.isalnum() or c in "_-" for c in cut.name)
        or cut.cut - cut.history_start + 1 != temporal.history_window_years
        or cut.emergence_year != cut.cut + 1 for cut in temporal.cuts
    ) or len({cut.name for cut in temporal.cuts}) != len(temporal.cuts) or len(
        {cut.cut for cut in temporal.cuts}
    ) != len(temporal.cuts):
        raise ValueError("Each cut needs a unique name, year, valid predictor window and next-year emergence")
    return options | policy | {"concepts": extraction}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/default.yaml")
    parser.add_argument("--bibliography", type=Path)
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--plan", action="store_true", help="Build/reuse local index and estimate resources")
    parser.add_argument("--operational", metavar="CUT", help="Rank using only information up to CUT")
    parser.add_argument("--field", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, env={})
        options = validated_options(cfg, args)
    except (TypeError, ValueError, OSError, AttributeError) as exc:
        parser.error(str(exc))
    if "node2vec" in options["methods"] and not node2vec_available():
        parser.error("Install [embed] or omit node2vec from link_prediction.methods")
    if args.validate:
        print(json.dumps({"link_prediction": options, "temporal": asdict(cfg.temporal)}, indent=2))
        return 0
    if args.bibliography is None or not args.bibliography.is_file():
        parser.error("Bibliography not found; run slpe-collect first")
    cfg.paths.ensure()
    configure_logging(cfg.paths.logs / "run_linkpred.log")
    cuts = sorted(cfg.temporal.cuts, key=lambda c: c.cut)
    operation = next((cut for cut in cuts if cut.name == args.operational), None)
    if args.operational and operation is None:
        parser.error("Unknown operational cut")
    effective = {"link_prediction": options, "temporal": asdict(cfg.temporal),
                 "execution": "plan" if args.plan else "operational" if operation else "evaluation",
                 "operational_cut": args.operational,
                 "seed": cfg.seed, "bibliography": str(args.bibliography.resolve())}
    manifest = RunManifest("link_prediction", config=effective, params={
        "limitations": [
            "Novelty applies to the observed corpus. OpenAlex metadata are retrospective.",
            "Current abstracts and topics may postdate historical cuts.",
            "Top-K for a sample describes its ranking. IPW AP is a plug-in population estimate.",
            "Retrospective candidate selection conditions on the emergence labels.",
            "Topological zero scores are a fallback for absent endpoints; coverage is reported.",
        ]
    })
    out = cfg.paths.results / "linkpred" / manifest.run_id
    out.mkdir(parents=True)
    history_start = cfg.temporal.full_history_start
    history_end = (operation.cut if operation else cuts[-1].cut if args.plan else
                   cuts[-1].cut + cfg.temporal.emergence_horizon_years)
    deadline = (time.monotonic() + options["time_limit_seconds"]
                if options["time_limit_seconds"] else None)
    if args.plan or operation:
        manifest.run_name = "link_prediction_plan" if args.plan else "link_prediction_operational"
    try:
        with closing(Bibliography(args.bibliography)) as corpus:
            corpus.db.execute("BEGIN")
            progress = corpus.progress()
            manifest.stats["acquisition_coverage"] = coverage_for_cut(
                progress, args.field, history_start, history_end
            )
            manifest.identifiers["bibliography"] = corpus.corpus_sha256(
                args.field, start=history_start, end=history_end
            )
            source = corpus.db.execute(
                "SELECT value FROM settings WHERE key='generation'"
            ).fetchone()[0]
            source_key = f"{source}:{args.field}"
            signature = ConceptHistory.identity(source_key, **options["concepts"])
            index = cfg.paths.data_interim / f"concepts-{signature}.sqlite"
            with closing(ConceptHistory(index, source_key, **options["concepts"])) as history:
                history.update(
                    corpus.iter_publications(args.field, semantic=True,
                                             start=history_start, end=history_end),
                    batch_size=options["batch_size"], deadline=deadline,
                )
                history.db.execute("BEGIN")
                manifest.identifiers["concepts"] = history.sha256(history_start, history_end)
                manifest.identifiers["concept_pipeline"] = history.signature
                trained, observations = [], []
                manifest.stats["cuts"] = []
                manifest.stats["resource_estimate_kind"] = "heuristic"
                result_path = out / "rankings.jsonl"
                with result_path.open("w", encoding="utf-8") as stream:
                    for cut in cuts:
                        train_only = operation is not None and cut != operation
                        if train_only and (args.plan or "logistic_regression" not in options["methods"]
                                           or cut.cut >= operation.cut
                                           or not training_ready(cut.cut, operation.cut, cfg.temporal)):
                            continue
                        results, diagnostics = evaluate_cut(
                            cfg, options, cut, history, manifest, trained, out, observations,
                            operational=operation is not None and cut == operation,
                            train_only=train_only, plan_only=args.plan, deadline=deadline,
                        )
                        manifest.stats["cuts"].append(diagnostics)
                        for row in results:
                            stream.write(json.dumps(row, allow_nan=False) + "\n")
        manifest.hash_artifacts({result_path.name: result_path})
        if args.plan:
            for diagnostic in manifest.stats["cuts"]:
                print(json.dumps(diagnostic, ensure_ascii=False))
    except (KeyboardInterrupt, OSError, ValueError, sqlite3.Error) as exc:
        manifest.status = "interrupted" if isinstance(exc, (KeyboardInterrupt, TimeoutError)) else "incomplete"
        manifest.errors.append(str(exc) or "Interrupted by user")
        log.error("%s", manifest.errors[-1])
    finally:
        manifest.write(out / "manifest.json")
    print(out)
    return 0 if manifest.status == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
