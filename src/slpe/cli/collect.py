"""Validate, collect, resume and inspect a bibliographic corpus."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

from tqdm import tqdm

from slpe.collection.acquire import (
    Acquisition,
    Bibliography,
    Budget,
    BudgetStop,
    corpus_lock,
)
from slpe.config import load_config
from slpe.logging_utils import configure_logging, redact
from slpe.manifest import RunManifest
from slpe.openalex.client import OpenAlexClient, OpenAlexError, OpenAlexTemporaryError


def specifications(cfg, config_path):
    values = dict(cfg.raw.get("acquisition") or {})
    budget = Budget(**(cfg.openalex.budget_policy | (values.pop("budget", {}) or {})))
    target_options(values)
    database = Path(values.pop("database", cfg.paths.data_raw / "bibliography.sqlite"))
    if not database.is_absolute():
        database = Path(config_path).resolve().parent / database
    values.setdefault("types", cfg.corpus.types)
    values.setdefault("semantic_languages", ("en",) if cfg.corpus.require_english_abstract else ())
    for name in ("fields", "types", "languages", "semantic_languages"):
        if name in values:
            values[name] = tuple(values[name])
    return Acquisition(**values), budget, database.resolve()


def completion(plan, progress):
    if plan.mode == "exhaustive":
        return "completed" if all(
            row["reconciliation"] == "reconciled" for row in progress["strata"]
        ) else "incomplete"
    goals = progress["targets"]
    if all(goal["deficit"] == 0 for goal in goals):
        return "completed"
    if all(row["status"] in {"exhausted", "target_met"}
           and row["reconciliation"] in {"target_met", "reconciled"}
           for row in progress["strata"]):
        return "exhausted"
    return "incomplete"


def target_options(values):
    declarations = values.pop("targets", {}) or {}
    for purpose, spec in declarations.items():
        if purpose not in {"bibliography", "semantic"}:
            raise ValueError(f"Unknown document purpose {purpose}")
        if spec is None:
            continue
        if type(spec) is int:
            spec = {"global": spec}
        if not isinstance(spec, dict):
            raise TypeError("A target needs an integer or a scope mapping")
        for scope, quota in spec.items():
            suffix = {"global": "target", "field": "target_per_field", "year": "target_per_year",
                      "field_year": "target_per_field_year"}.get(scope)
            if suffix is None:
                raise ValueError(f"Unknown target scope {scope}")
            key = ("semantic_" if purpose == "semantic" else "") + suffix
            if key in values and values[key] != quota:
                raise ValueError(f"Conflicting declarations of {key}")
            values[key] = quota


class CollectionProgress:
    """Live tqdm progress bar driven by after_page callbacks."""

    FIELD_NAMES = {
        11: "Agri/Bio", 12: "Arts/Hum", 13: "Biochem", 14: "Business",
        15: "ChemEng", 16: "Chemistry", 17: "CompSci", 18: "Decision",
        19: "Earth", 20: "Econ", 21: "Energy", 22: "Engin", 23: "Environ",
        24: "Immuno", 25: "Materials", 26: "Math", 27: "Medicine",
        28: "Neuro", 29: "Nursing", 30: "Pharma", 31: "Physics",
        32: "Psych", 33: "SocSci", 34: "Vet", 35: "Dentistry",
        36: "Health",
    }

    def __init__(self, store, plan):
        self.store = store
        self.plan = plan
        self.accepted = 0
        self.pages = 0
        total_strata = len(list(plan.ordered_strata()))
        targets = list(plan.objectives())
        self.target_total = None
        if targets:
            for purpose, scope, limit in targets:
                if scope == "field":
                    self.target_total = limit * len(plan.fields)
                elif scope == "global":
                    self.target_total = limit
                elif scope == "field_year":
                    self.target_total = limit * total_strata
                elif scope == "year":
                    n_years = plan.year_max - plan.year_min + 1
                    self.target_total = limit * n_years
                break
        self.bar = tqdm(
            total=self.target_total,
            desc="Collecting",
            unit=" articles",
            bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}] {postfix}",
            dynamic_ncols=True,
        )
        self._refresh_counts()

    def _refresh_counts(self):
        total = self.store.db.execute("SELECT coalesce(sum(accepted),0) FROM strata").fetchone()[0]
        sem = self.store.db.execute(
            "SELECT coalesce(sum(n),0) FROM semantic_counts"
        ).fetchone()[0] if self._table_exists("semantic_counts") else 0
        self.accepted = total
        self.semantic = sem
        self.bar.n = sem if self.target_total else total
        self.bar.refresh()

    def _table_exists(self, name):
        return self.store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone() is not None

    def after_page(self, field, year):
        self.pages += 1
        total = self.store.db.execute("SELECT coalesce(sum(accepted),0) FROM strata").fetchone()[0]
        sem = self.store.db.execute(
            "SELECT coalesce(sum(n),0) FROM semantic_counts"
        ).fetchone()[0] if self._table_exists("semantic_counts") else 0
        delta = (sem if self.target_total else total) - self.bar.n
        if delta > 0:
            self.bar.update(delta)
        self.accepted = total
        self.semantic = sem
        fname = self.FIELD_NAMES.get(field, str(field))
        self.bar.set_postfix_str(f"{fname}/{year} p{self.pages} sem={sem:,}")

    def close(self):
        self.bar.close()
        print(f"Collection summary: {self.accepted:,} accepted, "
              f"{self.semantic:,} semantic-eligible, {self.pages} pages fetched",
              file=sys.stderr)


def record_failure(manifest, exc):
    manifest.status = "interrupted" if isinstance(
        exc, (KeyboardInterrupt, BudgetStop, OpenAlexTemporaryError)
    ) else "incomplete"
    manifest.errors.append(redact(str(exc) or "Interrupted by user"))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["definitive"]:
        from slpe.cli.collect_definitive import main as definitive_main
        return definitive_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "run", "resume", "extend", "status", "draw", "budget", "recover"))
    parser.add_argument("--config", required=True)
    parser.add_argument("--max-requests", type=int, help="Per-invocation ceiling including quota checks")
    parser.add_argument("--size", type=int, help="Uniform draw size, globally or per field and year")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--by-field-year", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--stratum", action="append", default=[], metavar="FIELD:YEAR")
    parser.add_argument("--year", action="append", default=[], type=int)
    parser.add_argument("--inconsistent", action="store_true", help="Filter status to problem strata")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config, env={})
        if args.command == "budget":
            config = load_config(args.config)
            policy = config.openalex.budget_policy | ((config.raw.get("acquisition") or {}).get("budget") or {})
            with OpenAlexClient.from_config(replace(config.openalex, budget_policy=policy)) as client:
                print(json.dumps({"provider": client.budget_snapshot(), "policy": asdict(Budget(**policy))},
                                 indent=2))
            return 0
        plan, budget, path = specifications(cfg, args.config)
        if args.max_requests is not None:
            budget = replace(budget, request_limit=min(args.max_requests, budget.request_limit)
                             if budget.request_limit is not None else args.max_requests)
    except (TypeError, ValueError, OSError, AttributeError, OpenAlexError) as exc:
        parser.error(str(exc))
    effective = {"acquisition": asdict(plan), "budget": asdict(budget), "database": str(path),
                 "api": {"timeout_seconds": cfg.openalex.timeout_seconds,
                         "max_attempts": cfg.openalex.max_retries,
                         "min_interval_seconds": max(0.1, cfg.openalex.min_interval_seconds),
                         "initial_backoff": cfg.openalex.backoff_initial_seconds,
                         "max_backoff": cfg.openalex.backoff_max_seconds,
                         "concurrency": 1}}
    if cfg.openalex.base_url != "https://api.openalex.org":
        parser.error("Bibliographic acquisition requires the official HTTPS OpenAlex API")
    if args.command == "validate":
        print(json.dumps(effective, indent=2))
        return 0
    if args.command in {"status", "resume", "extend", "draw", "recover"} and not path.is_file():
        parser.error("Bibliography database does not exist; use run to initialize it")
    if args.command == "draw":
        if plan.mode != "exhaustive" or not args.size or args.size <= 0 or args.output is None:
            parser.error("draw requires an exhaustive frame, --size N and --output FILE")
        seed = cfg.seed if args.seed is None else args.seed
        draw = RunManifest("bibliographic_probability_sample", params={
            "size": args.size, "seed": seed, "by_field_year": args.by_field_year,
        }, config={**effective, "size": args.size, "seed": seed,
                   "by_field_year": args.by_field_year})
        with closing(Bibliography(path)) as store:
            store.db.execute("BEGIN")
            if completion(plan, store.progress(plan)) != "completed":
                parser.error("Complete and reconcile exhaustive acquisition before drawing")
            draw.identifiers["bibliography"] = store.corpus_sha256()
            with args.output.open("x", encoding="utf-8") as stream:
                n = 0
                for row in store.probability_sample(args.size, seed, by_field_year=args.by_field_year):
                    stream.write(json.dumps(row) + "\n")
                    n += 1
        draw.stats["sample_size"] = n
        draw.hash_artifacts({args.output.name: args.output})
        draw.write(args.output.with_name(f"{args.output.name}.manifest.json"))
        print(n)
        return 0
    if args.command == "status":
        try:
            with closing(Bibliography(path)) as store:
                store.db.execute("BEGIN")
                store.validate_checkpoint()
                progress = store.progress(plan)
        except (sqlite3.Error, ValueError) as exc:
            parser.error(str(exc))
        if args.inconsistent:
            progress["strata"] = [row for row in progress["strata"] if row["reconciliation"] in {
                "inconsistent", "recoverable_failure", "permanent_failure", "interrupted"
            }]
        print(json.dumps(progress, indent=2))
        return 0

    cfg = load_config(args.config)
    if not cfg.openalex.api_key:
        parser.error("Set OPENALEX_API_KEY in the environment for cursor pagination")
    path.parent.mkdir(parents=True, exist_ok=True)
    configure_logging(cfg.paths.logs / "collect.log")
    selected = set()
    try:
        for value in args.stratum:
            f, y = value.split(":")
            selected.add((int(f), int(y)))
    except ValueError:
        parser.error("Use --stratum FIELD:YEAR, for example 17:2020")
    if args.year:
        selected.update((f, y) for f in plan.fields for y in args.year)
    effective.update(command=args.command, selected_strata=sorted(selected))
    manifest = RunManifest("bibliographic_acquisition", params=effective, config=effective)
    output = cfg.paths.results / f"collection_{manifest.run_id}.manifest.json"
    try:
        with corpus_lock(path), closing(
            Bibliography(path, plan, extend=args.command == "extend")
        ) as store:
            store.start_run(manifest.run_id, manifest.run_utc, output)
            try:
                scope = store.recover(selected, plan) if args.command == "recover" else None
                api = replace(cfg.openalex, cache_enabled=False, budget_policy=asdict(budget),
                              min_interval_seconds=max(0.1, cfg.openalex.min_interval_seconds))
                with OpenAlexClient.from_config(api) as client:
                    client.on_reservation = lambda endpoint, cost: store.reserve_request(
                        manifest.run_id, endpoint, cost
                    )
                    progress = CollectionProgress(store, plan)
                    try:
                        if scope is None:
                            store.collect(plan, client, selected=selected or None,
                                          after_page=progress.after_page)
                        else:
                            store.collect(plan, client, selected=scope,
                                          after_page=progress.after_page)
                    finally:
                        progress.close()
                        manifest.stats["api"] = client.stats.as_dict()
                manifest.status = completion(plan, store.progress(plan))
            except (KeyboardInterrupt, OpenAlexError, sqlite3.Error, ValueError, OSError) as exc:
                record_failure(manifest, exc)
            store.finish_run(manifest.run_id, manifest.status,
                             manifest.errors[-1] if manifest.errors else None,
                             manifest.stats.get("api"))
            manifest.stats["collection"] = store.progress(plan)
            manifest.identifiers["bibliography"] = store.corpus_sha256()
    except (KeyboardInterrupt, OpenAlexError, sqlite3.Error, ValueError, OSError) as exc:
        record_failure(manifest, exc)
    manifest.write(output)
    print(json.dumps({"status": manifest.status, "manifest": str(output),
                      "errors": manifest.errors, **manifest.stats}, indent=2))
    return 0 if manifest.status == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
