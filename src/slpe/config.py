"""Typed configuration loaded from YAML + environment.

Design goals:
    * One source of truth for areas, temporal windows, hyperparameters, seeds, paths.
    * Secrets (API key) come ONLY from the environment, never from YAML/source.
    * Immutable dataclasses so config can't be mutated accidentally mid-run.

The temporal protocol validator enforces the project's leakage constraints
(eq. 3) so misconfigured cuts fail fast rather than silently leaking test data.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def load_dotenv_if_present(path: str | Path = ".env") -> dict[str, str]:
    """Load a ``.env`` file into ``os.environ`` (without overriding set vars).

    Uses ``python-dotenv`` when available; otherwise falls back to a minimal
    parser. Values already present in the environment win, so explicit exports are
    never clobbered. Returns the keys that were loaded (names only, never values).
    """
    p = Path(path)
    if not p.exists():
        return {}
    loaded: dict[str, str] = {}
    try:
        from dotenv import dotenv_values

        values = dotenv_values(p)
    except ImportError:
        values = {}
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            values[key.strip()] = val.strip().strip('"').strip("'")
    for key, val in values.items():
        if val is not None and key not in os.environ:
            os.environ[key] = val
            loaded[key] = "<loaded>"
    return loaded

# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OpenAlexConfig:
    base_url: str
    mailto: str | None = field(repr=False)
    api_key: str | None = field(repr=False)
    per_page: int
    max_retries: int
    backoff_initial_seconds: float
    backoff_max_seconds: float
    timeout_seconds: float
    cache_dir: Path
    cache_enabled: bool
    min_interval_seconds: float
    cache_max_age_days: float | None = None  # None -> cache never expires
    budget_policy: dict[str, Any] = field(default_factory=dict, repr=False)
    refresh_cache: bool = False              # True -> bypass reads, refetch + overwrite


@dataclass(frozen=True)
class Paths:
    data_raw: Path
    data_interim: Path
    data_processed: Path
    results: Path
    logs: Path

    def ensure(self) -> None:
        for p in (self.data_raw, self.data_interim, self.data_processed, self.results, self.logs):
            p.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class CorpusConfig:
    types: tuple[str, ...]
    sensitivity_types: tuple[str, ...]
    require_english_abstract: bool

    @staticmethod
    def types_filter(types: tuple[str, ...]) -> str:
        """OpenAlex ``type:`` filter value for a set of types (OR-joined)."""
        return "|".join(types)


@dataclass(frozen=True)
class Eligibility:
    # Subfield COUNT is intentionally absent as a gate (see default.yaml).
    min_semantic_eligible_per_cut: int
    min_english_abstract_fraction: float
    min_with_references_fraction: float


@dataclass(frozen=True)
class CharacterizationConfig:
    year_min: int
    year_max: int
    candidate_field_ids: tuple[int, ...]
    eligibility: Eligibility


@dataclass(frozen=True)
class TemporalCut:
    name: str
    history_start: int
    cut: int            # T
    emergence_year: int  # first year of (T, T+Delta_e]


@dataclass(frozen=True)
class TemporalConfig:
    history_window_years: int   # L
    emergence_horizon_years: int  # Delta_e
    disruption_horizon_years: int  # Delta_d
    cuts: tuple[TemporalCut, ...]
    full_history_start: int = 2000  # earliest observed year for novelty checks

    def novelty_range(self, cut: TemporalCut) -> tuple[int, int]:
        """[full_history_start, T] — all observed history for the novelty check."""
        return (self.full_history_start, cut.cut)

    def feature_range(self, cut: TemporalCut) -> tuple[int, int]:
        """[history_start, T] — the recent L-window used to build features."""
        return (cut.history_start, cut.cut)

    def emergence_range(self, cut: TemporalCut) -> tuple[int, int]:
        """(T, T+Delta_e] — the future window where emergence is observed."""
        return (cut.cut + 1, cut.cut + self.emergence_horizon_years)


@dataclass(frozen=True)
class PdfConfig:
    dir: Path
    timeout_seconds: float
    max_retries: int
    max_bytes_per_file: int
    per_host_delay_seconds: float
    min_text_chars: int
    allow_content_api: bool
    grobid_url: str | None
    max_pdfs: int | None
    max_total_bytes: int | None


@dataclass(frozen=True)
class Config:
    seed: int
    openalex: OpenAlexConfig
    paths: Paths
    corpus: CorpusConfig
    characterization: CharacterizationConfig
    temporal: TemporalConfig
    pdf: PdfConfig
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

DEFAULT_CONFIG_PATH = Path("config/default.yaml")


def _resolve_path(base: Path, value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (base / p)


def load_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
    *,
    project_root: Path | None = None,
    env: dict[str, str] | None = None,
) -> Config:
    """Load configuration from a YAML file, overlaying environment secrets.

    Args:
        path: YAML config path (absolute, or relative to ``project_root``).
        project_root: base for resolving relative paths; defaults to the current
            working directory. Relative data/cache paths resolve against it.
        env: environment mapping (defaults to ``os.environ``); injected for tests.

    Returns:
        A frozen :class:`Config`.
    """
    root = Path(project_root) if project_root is not None else Path.cwd()
    # Load .env into the process environment before reading secrets, unless the
    # caller injected an explicit env mapping (tests) — then do not touch os.environ.
    if env is None:
        load_dotenv_if_present(root / ".env")
        env = dict(os.environ)
    else:
        env = dict(env)
    cfg_path = _resolve_path(root, str(path)) if not Path(path).is_absolute() else Path(path)

    with open(cfg_path, encoding="utf-8") as fh:
        data: dict[str, Any] = yaml.safe_load(fh) or {}

    oa = data.get("openalex", {})
    mailto = env.get("OPENALEX_MAILTO") or oa.get("mailto")
    api_key = env.get("OPENALEX_API_KEY") or None  # never read key from YAML

    openalex = OpenAlexConfig(
        base_url=str(oa.get("base_url", "https://api.openalex.org")).rstrip("/"),
        mailto=mailto,
        api_key=api_key,
        per_page=int(oa.get("per_page", 100)),
        max_retries=int(oa.get("max_retries", 5)),
        backoff_initial_seconds=float(oa.get("backoff_initial_seconds", 1.0)),
        backoff_max_seconds=float(oa.get("backoff_max_seconds", 60.0)),
        timeout_seconds=float(oa.get("timeout_seconds", 30.0)),
        cache_dir=_resolve_path(root, str(oa.get("cache_dir", "data/openalex_cache"))),
        cache_enabled=bool(oa.get("cache_enabled", True)),
        min_interval_seconds=float(oa.get("min_interval_seconds", 0.11)),
        cache_max_age_days=(
            float(oa["cache_max_age_days"]) if oa.get("cache_max_age_days") is not None else None
        ),
        refresh_cache=bool(oa.get("refresh_cache", False)),
        budget_policy=dict(oa.get("budget") or {}),
    )

    p = data.get("paths", {})
    paths = Paths(
        data_raw=_resolve_path(root, str(p.get("data_raw", "data/raw"))),
        data_interim=_resolve_path(root, str(p.get("data_interim", "data/interim"))),
        data_processed=_resolve_path(root, str(p.get("data_processed", "data/processed"))),
        results=_resolve_path(root, str(p.get("results", "results"))),
        logs=_resolve_path(root, str(p.get("logs", "logs"))),
    )

    co = data.get("corpus", {})
    corpus = CorpusConfig(
        types=tuple(str(x) for x in co.get("types", ["article"])),
        sensitivity_types=tuple(str(x) for x in co.get("sensitivity_types", ["article", "conference-paper"])),
        require_english_abstract=bool(co.get("require_english_abstract", True)),
    )

    ch = data.get("characterization", {})
    el = ch.get("eligibility", {})
    characterization = CharacterizationConfig(
        year_min=int(ch.get("year_min", 2013)),
        year_max=int(ch.get("year_max", 2022)),
        candidate_field_ids=tuple(int(x) for x in ch.get("candidate_field_ids", [])),
        eligibility=Eligibility(
            min_semantic_eligible_per_cut=int(el.get("min_semantic_eligible_per_cut", 20000)),
            min_english_abstract_fraction=float(el.get("min_english_abstract_fraction", 0.5)),
            min_with_references_fraction=float(el.get("min_with_references_fraction", 0.5)),
        ),
    )

    t = data.get("temporal", {})
    cuts = tuple(
        TemporalCut(
            name=str(c["name"]),
            history_start=int(c["history_start"]),
            cut=int(c["cut"]),
            emergence_year=int(c["emergence_year"]),
        )
        for c in t.get("cuts", [])
    )
    temporal = TemporalConfig(
        history_window_years=int(t.get("history_window_years", 5)),
        emergence_horizon_years=int(t.get("emergence_horizon_years", 1)),
        disruption_horizon_years=int(t.get("disruption_horizon_years", 3)),
        cuts=cuts,
        full_history_start=int(t.get("full_history_start", 2000)),
    )

    pd_ = data.get("pdf", {})
    pdf = PdfConfig(
        dir=_resolve_path(root, str(pd_.get("dir", "data/pdfs"))),
        timeout_seconds=float(pd_.get("timeout_seconds", 30.0)),
        max_retries=int(pd_.get("max_retries", 2)),
        max_bytes_per_file=int(pd_.get("max_bytes_per_file", 52428800)),
        per_host_delay_seconds=float(pd_.get("per_host_delay_seconds", 1.0)),
        min_text_chars=int(pd_.get("min_text_chars", 500)),
        allow_content_api=bool(pd_.get("allow_content_api", False)),
        grobid_url=(str(pd_["grobid_url"]) if pd_.get("grobid_url") else None),
        max_pdfs=(int(pd_["max_pdfs"]) if pd_.get("max_pdfs") is not None else None),
        max_total_bytes=(int(pd_["max_total_bytes"]) if pd_.get("max_total_bytes") is not None else None),
    )

    cfg = Config(
        seed=int(data.get("seed", 0)),
        openalex=openalex,
        paths=paths,
        corpus=corpus,
        characterization=characterization,
        temporal=temporal,
        pdf=pdf,
        raw=data,
    )
    problems = validate_config(cfg)
    if problems:
        raise ValueError("invalid configuration: " + "; ".join(problems))
    return cfg


def validate_config(cfg: Config) -> list[str]:
    """Validate value ranges and internal consistency. Returns problem strings."""
    p: list[str] = []
    oa = cfg.openalex
    if not (1 <= oa.per_page <= 200):
        p.append(f"openalex.per_page {oa.per_page} outside [1, 200]")
    if oa.max_retries < 1:
        p.append("openalex.max_retries must be >= 1")
    if (not 0 < oa.timeout_seconds < float("inf")
            or not 0 <= oa.backoff_initial_seconds <= oa.backoff_max_seconds < float("inf")):
        p.append("openalex timeout and backoff must be finite and ordered")
    if not 0 <= oa.min_interval_seconds < float("inf"):
        p.append("openalex.min_interval_seconds must be >= 0")
    ch = cfg.characterization
    if ch.year_min > ch.year_max:
        p.append(f"year_min {ch.year_min} > year_max {ch.year_max}")
    for frac_name in ("min_english_abstract_fraction", "min_with_references_fraction"):
        val = getattr(ch.eligibility, frac_name)
        if not (0.0 <= val <= 1.0):
            p.append(f"eligibility.{frac_name} {val} outside [0, 1]")
    if not cfg.corpus.types:
        p.append("corpus.types must list at least one OpenAlex work type")
    # Novelty history must begin at or before the earliest feature window, and
    # should not claim coverage before what is actually collected.
    if cfg.temporal.cuts:
        earliest_feature = min(c.history_start for c in cfg.temporal.cuts)
        if cfg.temporal.full_history_start > earliest_feature:
            p.append(
                f"temporal.full_history_start {cfg.temporal.full_history_start} is after "
                f"the earliest feature window start {earliest_feature}"
            )
    return p


def validate_temporal_protocol(temporal: TemporalConfig) -> list[str]:
    """Check the project's leakage constraints for train/val/test triples (eq. 3).

    Interprets consecutive configured cuts as (train, val, test) and verifies
    ``T_tr + Δe + Δd <= T_val`` and ``T_val + Δe + Δd <= T_te``. Returns a list of
    human-readable violations (empty when the configuration is sound).

    This is advisory for the *preliminary* retrospective cuts (which are repeated
    evaluations, not independent splits); it becomes binding when cuts are used as
    a train/val/test triple for the disruption-regression stage.
    """
    violations: list[str] = []
    de, dd = temporal.emergence_horizon_years, temporal.disruption_horizon_years
    cuts = temporal.cuts
    if len(cuts) >= 3:
        tr, val, te = cuts[0].cut, cuts[1].cut, cuts[2].cut
        if tr + de + dd > val:
            violations.append(
                f"T_tr({tr})+Δe({de})+Δd({dd})={tr + de + dd} > T_val({val})"
            )
        if val + de + dd > te:
            violations.append(
                f"T_val({val})+Δe({de})+Δd({dd})={val + de + dd} > T_te({te})"
            )
    for c in cuts:
        window = c.cut - c.history_start + 1
        if window <= 0:
            violations.append(f"cut {c.name}: non-positive history window")
        elif window != temporal.history_window_years:
            violations.append(
                f"cut {c.name}: history window {window} != L={temporal.history_window_years} "
                f"(history_start={c.history_start}, cut={c.cut})"
            )
        if c.emergence_year <= c.cut:
            violations.append(f"cut {c.name}: emergence_year must be > cut")
        elif c.emergence_year != c.cut + 1:
            # Δe=1 means the emergence window is the single year T+1.
            expected = c.cut + 1
            if temporal.emergence_horizon_years == 1 and c.emergence_year != expected:
                violations.append(
                    f"cut {c.name}: emergence_year {c.emergence_year} != cut+Δe {expected}"
                )
    return violations
