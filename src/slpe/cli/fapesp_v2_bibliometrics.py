"""Consolidate the disruption pilot already measured. Local files only, no request.

Criteria for accepting a publication:
``principal``   every reference identifier resolves to a record
``flexivel``    also records with at least 90% of identifiers resolved
``restritivo``  principal, and at least 90% of printed reference lines linked

Every table carries its own denominators. ``disponivel`` uses whatever each variant
has; ``comum`` restricts to observations holding all four variants (and, in the
``comum_3_e_5`` set, at both horizons), so variants are compared on the same cases.
"""

from __future__ import annotations

import argparse
from itertools import combinations
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from slpe.cli.fapesp_figures import FIELDS, save
from slpe.cli.fapesp_v2_disruption import HORIZONS, INDICES, MIN_LINKED_LINES, outcome
from slpe.cli.fapesp_v2_figures import ALL, ROOT, finish, folders
from slpe.manifest import file_sha256
from slpe.verify_runs import run_problems

NAMES = {"di1": "DI1", "di5": "DI5", "di1_nor": "DI1noR", "di5_nor": "DI5noR"}
CRITERIA = {"principal": "rotulos_conexoes",
            "flexivel": "rotulos_conexoes_com_incompletos",
            "restritivo": "rotulos_conexoes_bibliografia_vinculada"}
COLORS = {31: "#0072B2", 26: "#D55E00", 28: "#009E73"}
CHANGE = 0.05  # absolute difference reported as a material change


def accept(pubs, criterion):
    if criterion == "flexivel":
        return pubs[pubs.quality.isin(["complete", "incomplete"])]
    complete = pubs[pubs.quality == "complete"]
    if criterion == "principal":
        return complete
    return complete[complete.linked_line_share >= MIN_LINKED_LINES]


def columns(horizon):
    return [f"{index}_h{horizon}" for index in INDICES]


def by_field(table):
    yield "todas", table
    for field in FIELDS:
        yield field, table[table.field == field]


def common_sets(table, horizon):
    """The three observation sets for one horizon."""
    yield "disponivel", table
    yield "comum", table.dropna(subset=columns(horizon))
    yield "comum_3_e_5", table.dropna(subset=columns(3) + columns(5))


def describe(values):
    values = values.dropna()
    n = len(values)
    if not n:
        return {"n": 0}
    return {"n": n, "median": values.median(), "q1": values.quantile(0.25),
            "q3": values.quantile(0.75), "min": values.min(), "max": values.max(),
            "share_zero": (values == 0).mean(), "share_positive": (values > 0).mean(),
            "share_negative": (values < 0).mean(), "share_extreme": (values.abs() >= 1 - 1e-12).mean()}


def spearman(a, b):
    """``None`` below three paired observations or without variation."""
    pair = pd.concat([a, b], axis=1).dropna()
    if len(pair) < 3 or pair.iloc[:, 0].nunique() < 2 or pair.iloc[:, 1].nunique() < 2:
        return len(pair), None
    return len(pair), pair.iloc[:, 0].rank().corr(pair.iloc[:, 1].rank())


def change(a, b):
    pair = pd.concat([a, b], axis=1).dropna()
    n, rho = spearman(a, b)
    if not n:
        return {"n": 0}
    first, second = pair.iloc[:, 0], pair.iloc[:, 1]
    difference = (second - first).abs()
    return {"n": n, "spearman": rho, "median_abs_change": difference.median(),
            "share_change_over_0_05": (difference > CHANGE).mean(),
            "share_same_sign": ((first > 0).astype(int) - (first < 0).astype(int)
                                == (second > 0).astype(int) - (second < 0).astype(int)).mean()}


def coverage(pubs, links):
    rows = []
    for criterion, table in links.items():
        accepted = accept(pubs, criterion)
        for field, part in by_field(accepted):
            total = pubs if field == "todas" else pubs[pubs.field == field]
            connections = table if field == "todas" else table[table.field == field]
            for horizon in HORIZONS:
                names = columns(horizon)
                strict = [f"{c}_all_publications" for c in names]
                variants = [(NAMES[i], [c], [s]) for i, c, s in zip(INDICES, names, strict)]
                variants.append(("todas as quatro", names, strict))
                for variant, wanted, required in variants:
                    rows.append({
                        "criterion": criterion, "field": field, "horizon": horizon, "variant": variant,
                        "publications": len(total),
                        "publications_measurable": int(part[wanted].notna().all(axis=1).sum()),
                        "connections": len(connections),
                        "connections_labelled": int(connections[wanted].notna().all(axis=1).sum()),
                        "connections_labelled_all_publications": int(
                            connections[required].notna().all(axis=1).sum()),
                    })
    return pd.DataFrame(rows)


def distributions(levels):
    rows = []
    for (level, criterion), table in levels.items():
        for field, part in by_field(table):
            for horizon in HORIZONS:
                for subset, data in common_sets(part, horizon):
                    for index in INDICES:
                        rows.append({"level": level, "criterion": criterion, "field": field,
                                     "horizon": horizon, "set": subset, "variant": NAMES[index],
                                     **describe(data[f"{index}_h{horizon}"])})
    return pd.DataFrame(rows)


def correlations(levels):
    rows = []
    for (level, criterion), table in levels.items():
        for field, part in by_field(table):
            for horizon in HORIZONS:
                for subset, data in common_sets(part, horizon):
                    for a, b in combinations(INDICES, 2):
                        n, rho = spearman(data[f"{a}_h{horizon}"], data[f"{b}_h{horizon}"])
                        rows.append({"level": level, "criterion": criterion, "field": field,
                                     "horizon": horizon, "set": subset, "variant_a": NAMES[a],
                                     "variant_b": NAMES[b], "n": n, "spearman": rho})
    return pd.DataFrame(rows)


def horizons(levels):
    rows = []
    for (level, criterion), table in levels.items():
        for field, part in by_field(table):
            for subset, data in (("disponivel", part),
                                 ("comum_3_e_5", part.dropna(subset=columns(3) + columns(5)))):
                for index in INDICES:
                    rows.append({"level": level, "criterion": criterion, "field": field, "set": subset,
                                 "variant": NAMES[index],
                                 **change(data[f"{index}_h3"], data[f"{index}_h5"])})
    return pd.DataFrame(rows)


def dates(pubs):
    """Sensitivity to imprecise dates: late window of 1 January, and exclusions."""
    primary = accept(pubs, "principal")
    rows = []
    for horizon in HORIZONS:
        for index in INDICES:
            name = f"{index}_h{horizon}"
            first = primary[primary.date_january_first == 1]
            late = first.get(f"{name}_late", pd.Series(float("nan"), index=first.index))
            rows.append({
                "analysis": "1 janeiro: janela na última data possível", "horizon": horizon,
                "variant": NAMES[index], "publications_january_first": len(first),
                **change(first[name], late),
            })
            for label, data in (("todas", primary),
                                ("sem 1 de janeiro", primary[primary.date_january_first != 1]),
                                ("sem dia 1 de qualquer mês", primary[primary.date_first_of_month != 1])):
                summary = describe(data[name])
                rows.append({"analysis": f"mediana: {label}", "horizon": horizon,
                             "variant": NAMES[index], "n": summary["n"],
                             "median": summary.get("median")})
    return pd.DataFrame(rows)


def stability(pubs, links):
    """Do the indices move with citers, references or materializing publications?"""
    primary = accept(pubs, "principal")
    groups = [
        ("referências", primary, pd.cut(primary.references_ids, [0, 10, 30, 60, 100, 10**9],
                                        labels=["1-10", "11-30", "31-60", "61-100", "101+"])),
        ("citantes diretos (3 anos)", primary,
         pd.cut(primary.n_citers_h3, [-1, 0, 4, 19, 10**9], labels=["0", "1-4", "5-19", "20+"])),
        ("publicações materializadoras", links, links.n_publications.astype(str)),
    ]
    rows = []
    for factor, table, labels in groups:
        for level, part in table.groupby(labels, observed=True):
            row = {"factor": factor, "level": level, "observations": len(part)}
            for index in INDICES:
                summary = describe(part[f"{index}_h3"])
                moved = change(part[f"{index}_h3"], part[f"{index}_h5"])
                row |= {f"n_{index}_h3": summary["n"], f"median_{index}_h3": summary.get("median"),
                        f"share_extreme_{index}_h3": summary.get("share_extreme"),
                        f"n_pairs_{index}_h3_h5": moved["n"],
                        f"share_change_{index}_h3_h5": moved.get("share_change_over_0_05")}
            rows.append(row)
    return pd.DataFrame(rows)


def status_table(pubs):
    outcomes = [outcome(row) for row in pubs[["status", "quality"]].to_dict("records")]
    return (pubs.assign(outcome=outcomes).groupby(["field", "outcome", "quality", "status"])
            .size().rename("publications").reset_index())


def figure(pubs, links, cover, folder, data_folder):
    figure_, axes = plt.subplots(2, 2, figsize=(11, 7.6))
    variants = list(NAMES.values())
    publications = cover[(cover.criterion == "principal") & (cover.horizon == 3)
                         & cover.variant.isin(variants)]
    for offset, (field, name) in enumerate(FIELDS.items()):
        part = publications[publications.field == field].set_index("variant").loc[variants]
        axes[0][0].bar([i + (offset - 1) * 0.27 for i in range(4)],
                       part.publications_measurable / part.publications, width=0.27,
                       color=COLORS[field], label=f"{name} (n={int(part.publications.iloc[0])})")
    axes[0][0].set_title("(a) Publicações focais mensuráveis, 3 anos")
    axes[0][0].set_ylabel("proporção das publicações")

    total = cover[(cover.field == "todas") & (cover.horizon == 3) & cover.variant.isin(variants)]
    styles = (("principal", "connections_labelled", "#0072B2", "principal"),
              ("flexivel", "connections_labelled", "#56B4E9", "flexível"),
              ("restritivo", "connections_labelled", "#CC79A7", "restritivo"),
              ("principal", "connections_labelled_all_publications", "#999999",
               "principal, todas as publicações"))
    for offset, (criterion, column, color, title) in enumerate(styles):
        part = total[total.criterion == criterion].set_index("variant").loc[variants]
        axes[0][1].bar([i + (offset - 1.5) * 0.2 for i in range(4)], part[column] / part.connections,
                       width=0.2, color=color, label=title)
    axes[0][1].set_title(f"(b) Conexões com rótulo, 3 anos (n={int(total.connections.iloc[0])})")
    axes[0][1].set_ylabel("proporção das conexões")
    for axis in axes[0]:
        axis.set_xticks(range(4), variants)
        axis.set_ylim(0, 1.25)
        axis.set_yticks([0, 0.25, 0.5, 0.75, 1])
        axis.legend(frameon=False, fontsize=8, ncol=2, loc="upper center")

    primary = accept(pubs, "principal")
    for axis, horizon, letter in zip(axes[1], HORIZONS, "cd"):
        values = [primary[name].dropna() for name in columns(horizon)]
        axis.boxplot(values, positions=range(4), widths=0.55, showfliers=True,
                     flierprops={"markersize": 2, "alpha": 0.4})
        axis.set_xticks(range(4), [f"{v}\n(n={len(x)})" for v, x in zip(variants, values)])
        axis.set_yscale("symlog", linthresh=0.01)  # DI1 and DI5 sit very close to zero
        axis.set_ylim(-1.5, 1.5)
        axis.set_yticks([-1, -0.1, -0.01, 0, 0.01, 0.1, 1],
                        ["-1", "-0,1", "-0,01", "0", "0,01", "0,1", "1"])
        axis.axhline(0, color="#777777", lw=0.7, ls=":")
        axis.set_title(f"({letter}) Distribuição por publicação, {horizon} anos")
        axis.set_ylabel("valor do índice (escala symlog)")
    figure_.text(0.5, 0.005, (
        "Cada variante tem o próprio denominador: disponibilidade de uma não implica a das outras. "
        "Critério principal em (a), (c) e (d)."), ha="center", fontsize=9)
    figure_.tight_layout(rect=(0, 0.03, 1, 1))
    save(figure_, folder / "disrupcao_cobertura_distribuicoes")
    cover.to_csv(data_folder / "figura_dados_cobertura.csv", index=False)
    primary[["field", "work", *columns(3), *columns(5)]].to_csv(
        data_folder / "figura_dados_distribuicoes.csv", index=False)


def pilot_folder(root, configuration):
    """Latest run of a configuration; the first corrected pilot when there is none."""
    folder = root / "disrupcao" / configuration
    if (folder / "publicacoes_focais.csv").exists():
        return folder
    if configuration == "corrigida":
        return root / "disrupcao"
    return None


def consolidate(root, configuration):
    source = pilot_folder(root, configuration)
    if source is None:
        return None
    problems = run_problems(source / "manifest.json", require=("publicacoes_focais.csv",))
    if problems:
        raise SystemExit(f"{source}: {'; '.join(problems)}")
    base = root / "consolidado" / "disrupcao" / configuration
    figures, tables = folders(base)
    pubs = pd.read_csv(source / "publicacoes_focais.csv")
    for name in columns(3) + columns(5) + ["linked_line_share", "date_january_first",
                                           "date_first_of_month", "references_ids", "n_citers_h3"]:
        pubs[name] = pd.to_numeric(pubs.get(name), errors="coerce")
    links = {c: pd.read_csv(source / f"{name}.csv", keep_default_na=False, na_values=[""])
             for c, name in CRITERIA.items()}
    levels = {}
    for criterion in CRITERIA:
        levels["publicacao", criterion] = accept(pubs, criterion)
        levels["conexao", criterion] = links[criterion]
    cover = coverage(pubs, links)
    cover.to_csv(tables / "cobertura.csv", index=False)
    distributions(levels).to_csv(tables / "distribuicoes.csv", index=False)
    correlations(levels).to_csv(tables / "correlacoes_spearman.csv", index=False)
    horizons(levels).to_csv(tables / "estabilidade_horizontes.csv", index=False)
    dates(pubs).to_csv(tables / "sensibilidade_datas.csv", index=False)
    stability(pubs, links["principal"]).to_csv(tables / "estabilidade_por_fator.csv", index=False)
    status_table(pubs).to_csv(tables / "situacao_publicacoes.csv", index=False)
    (links["principal"].groupby(["field", "n_publications"]).size().rename("connections")
     .reset_index().to_csv(tables / "publicacoes_por_conexao.csv", index=False))
    figure(pubs, links["principal"], cover, figures, tables)
    identifiers = {f"{p.name}_sha256": file_sha256(p) for p in sorted(source.glob("*.csv"))}
    identifiers["citacoes_sqlite_sha256"] = file_sha256(root / "disrupcao" / "citacoes.sqlite")
    identifiers["corpus_sha256"] = file_sha256(root / "corpus" / "corpus.sqlite")
    finish(base, "fapesp_v2_bibliometrics", {
        "configuration": configuration, "source": source.relative_to(root).as_posix(),
        "criteria": list(CRITERIA), "material_change": CHANGE}, identifiers)
    return base


def proposal_table(root):
    """One compact line per area, corrected normalization (the pre-specified one)."""
    metrics = pd.read_csv(root / "consolidado" / "corrigida" / "tabelas" / "metricas_completas.csv")
    networks = pd.read_csv(root / "consolidado" / "corrigida" / "tabelas" / "redes.csv")
    cover = pd.read_csv(root / "consolidado" / "disrupcao" / "corrigida" / "tabelas" / "cobertura.csv",
                        dtype={"field": str})
    cover = cover[(cover.criterion == "principal") & (cover.horizon == 3)]

    def number(value, digits=1):
        return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")

    rows = []
    for field, name in FIELDS.items():
        net = networks[networks.field == field]
        aa = metrics[(metrics.field == field) & (metrics.method == "adamic_adar")]
        part = cover[cover.field == str(field)].set_index("variant")
        ratio = aa.ap_over_expected_random
        rows.append({
            "Área": name,
            "Candidatos por corte (milhões)": f"{number(net.universe.min() / 1e6)}–"
                                              f"{number(net.universe.max() / 1e6)}",
            "Conexões emergentes por corte": f"{net.positives.min()}–{net.positives.max()}",
            "Prevalência (%)": number(100 * net.prevalence.mean(), 3),
            "AP Adamic-Adar": number(aa.average_precision.mean(), 4),
            "AP / aleatória esperada": f"{number(ratio.mean())} ({number(ratio.min())}–"
                                       f"{number(ratio.max())})",
            "AP / popularidade": number(aa.ap_over_popularity.mean(), 2),
            "Precision@100 (%)": number(100 * aa.precision_at_100.mean()),
            "Conexões com DI1 (de 100)": int(part.connections_labelled["DI1"]),
            "Conexões com as 4 variantes (de 100)": int(part.connections_labelled["todas as quatro"]),
        })
    folder = root / "consolidado" / "proposta"
    folder.mkdir(parents=True, exist_ok=True)
    table = pd.DataFrame(rows)
    table.to_csv(folder / "tabela_resultados_preliminares.csv", index=False, encoding="utf-8-sig")
    lines = ["| " + " | ".join(table.columns) + " |", "|" + "---|" * len(table.columns)]
    lines += ["| " + " | ".join(map(str, row)) + " |" for row in table.itertuples(index=False)]
    note = ("\nNormalização corrigida; médias (e intervalo) dos cortes 2017→2018, 2019→2020 e "
            "2021→2022, que não são independentes. Disrupção: corte 2017, 3 anos, critério "
            "principal. Demonstração de viabilidade, não validação da hipótese.\n")
    (folder / "tabela_resultados_preliminares.md").write_text("\n".join(lines) + "\n" + note,
                                                              encoding="utf-8")
    finish(folder, "fapesp_v2_proposal_table", {"configuration": "corrigida"}, {
        "metrics_sha256": file_sha256(
            root / "consolidado" / "corrigida" / "tabelas" / "metricas_completas.csv"),
        "coverage_sha256": file_sha256(
            root / "consolidado" / "disrupcao" / "corrigida" / "tabelas" / "cobertura.csv")})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--configuration", action="append", choices=ALL,
                        help="Repeat to select several; every configuration with a pilot when omitted")
    args = parser.parse_args(argv)
    for configuration in args.configuration or ALL:
        base = consolidate(args.root, configuration)
        print(configuration, "consolidated" if base else "has no pilot", flush=True)
    if (args.root / "consolidado" / "disrupcao" / "corrigida").exists():
        proposal_table(args.root)


if __name__ == "__main__":
    main()
