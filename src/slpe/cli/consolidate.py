"""Build a comparison CSV from verified structured link-prediction runs."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

from slpe.manifest import RunManifest, file_sha256


def consolidate(directories, output, *, plot_dir=None):
    inputs = {}
    samples = defaultdict(list)
    seen_runs = set()
    seen_rows = set()
    for directory in directories:
        directory = Path(directory)
        manifest_path = directory / "manifest.json"
        result_path = directory / "rankings.jsonl"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        run_id = manifest["run_id"]
        if run_id in seen_runs:
            raise ValueError(f"Repeated run {run_id}")
        seen_runs.add(run_id)
        if (manifest["run_name"] != "link_prediction" or manifest["status"] != "completed"
                or not result_path.is_file()
                or file_sha256(result_path) != manifest["artifact_hashes"].get(result_path.name)):
            raise ValueError(f"Missing, incomplete or modified result in {directory}")
        inputs[run_id] = {"manifest_sha256": file_sha256(manifest_path),
                          "rankings_sha256": file_sha256(result_path)}
        with result_path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if (row["run_id"] != run_id or row["config_sha256"] != manifest["config_sha256"]
                        or row["corpus_sha256"] != manifest["identifiers"]["bibliography"]):
                    raise ValueError(f"Inconsistent provenance in {result_path}")
                key = (run_id, row["field"], row["cut"], row["method"], row["stratum"],
                       row["group"], row["design"])
                signature = (*key, row["seed"])
                if signature in seen_rows:
                    raise ValueError(f"Repeated method and seed in {result_path}")
                seen_rows.add(signature)
                samples[key].append(row)
    keys = ["run_id", "field", "cut", "method", "stratum", "group", "design"]
    rows = []
    for key, sample in sorted(samples.items(), key=lambda item: repr(item[0])):
        first = sample[0]
        row = dict(zip(keys, key, strict=True))
        for col in ("rank_scope", "corpus_sha256", "config_sha256", "universe_size",
                    "sample_size", "universe_positives"):
            if any(item[col] != first[col] for item in sample):
                raise ValueError(f"Inconsistent {col} across method repetitions")
            row[col] = first[col]
        for col in ("n_candidates", "n_positives", "prevalence"):
            values = [item[col] for item in sample]
            defined = [value for value in values if value is not None]
            row[col] = values[0] if all(value == values[0] for value in values) else None
            row[f"{col}_min"] = min(defined) if defined else None
            row[f"{col}_max"] = max(defined) if defined else None
        for status in ("statistical_status", "metric_status", "outcome_conditioned_selection"):
            if status in first:
                row[status] = first[status] if all(x.get(status) == first[status] for x in sample) else "varies"
        row["repetitions"] = len(sample)
        for metric in first:
            if (metric in {"average_precision", "lift_average_precision", "coverage"}
                    or metric.startswith(("precision_at_", "recall_at_", "ipw_"))):
                values = [x[metric] for x in sample if x[metric] is not None]
                row[f"{metric}_mean"] = mean(values) if values else None
                row[f"{metric}_sd"] = stdev(values) if len(values) > 1 else None
        rows.append(row)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    columns = list(dict.fromkeys(col for row in rows for col in row)) if rows else keys
    with output.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    manifest = RunManifest("link_prediction_consolidation", params={"inputs": inputs})
    manifest.stats["rows"] = len(rows)
    artifacts = {output.name: output}
    if plot_dir is not None:
        artifacts.update(plot_average_precision(rows, Path(plot_dir)))
    manifest.hash_artifacts(artifacts)
    manifest.write(output.with_suffix(".manifest.json"))
    return len(rows)


def plot_average_precision(rows, directory):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    directory.mkdir(parents=True, exist_ok=True)
    groups = defaultdict(list)
    for row in rows:
        if row["stratum"] == "overall" and row["average_precision_mean"] is not None:
            groups[row["run_id"], row["cut"], row["design"]].append(row)
    artifacts = {}
    for (run, cut, design), group in sorted(groups.items()):
        if not all(value.isalnum() or set(value) <= set(
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
        ) for value in (run, cut, design)):
            raise ValueError("Unexpected identifier in plot filename")
        group.sort(key=lambda row: row["average_precision_mean"])
        figure = Figure(figsize=(8, max(3, 1 + 0.42 * len(group))), layout="constrained")
        FigureCanvasAgg(figure)
        ax = figure.subplots()
        ax.barh([row["method"].replace("_", " ") for row in group],
                [row["average_precision_mean"] for row in group],
                xerr=[row["average_precision_sd"] or 0 for row in group], color="#315977")
        ax.set(xlabel="Average precision", xlim=(0, 1),
               title=f"Field {group[0]['field']} · {cut} · {design}")
        baseline = group[0]["prevalence"]
        if baseline is not None:
            ax.axvline(baseline, color="#93621d", linestyle="--", label="Prevalence")
            ax.legend(loc="lower right")
        path = directory / f"ap-{run}-{cut}-{design}.png"
        figure.savefig(path, dpi=150)
        artifacts[path.name] = path
    return artifacts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+")
    parser.add_argument("--output", required=True)
    parser.add_argument("--plot-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        count = consolidate(args.runs, args.output, plot_dir=args.plot_dir)
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
    print(f"{count} rows written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
