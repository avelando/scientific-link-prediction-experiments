"""Scientific report of the audited characterization and domain-selection protocol."""

import pandas as pd

from slpe.characterization.selection_audit import read_json


def fmt(value, kind="count"):
    if pd.isna(value):
        return "—"
    if kind == "count":
        return f"{value:,.0f}".replace(",", ".")
    if kind == "pct":
        return f"{100 * value:.1f}%".replace(".", ",")
    return f"{value:.2f}".replace(".", ",")


def md_table(header, rows):
    return "\n".join(
        [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(["---"] * len(header)) + " |",
            *("| " + " | ".join(map(str, row)) + " |" for row in rows),
        ]
    )


def make_report(out):
    def read(name):
        return pd.read_csv(out / (name + ".csv"))

    audit = read_json(out / "audit_summary.json")
    decision = read_json(out / "recommended_domains.json")
    fields = read("field_selection_indicators").set_index("field")
    audit_rows = read("characterization_audit")
    sample = audit["acquisition"]
    totals = audit["aggregates"]
    audit_warnings = audit_rows[audit_rows["state"].isin(["warning", "localized", "blocking"])]
    coverage = read("sample_coverage_summary")
    subgroup = coverage[coverage["scope"].eq("field")].sort_values("usable")
    annual = read("field_annual_selection")
    stale_quote = read("planning_revision")
    eligibility = read("field_eligibility").set_index("field")
    choices = read("domain_combinations")
    sensitivity = read("selection_sensitivity")
    plan = read("acquisition_scenarios")
    categories = read("document_metadata_categories")
    sem_reasons = (
        read("semantic_rejections").groupby("reason")["count"].sum().sort_values(ascending=False)
    )
    first, last = decision["period"]
    failures = len(audit_rows[audit_rows["state"].eq("blocking")])
    api = audit["api_accounting_recorded"]
    count = fmt
    pct = lambda x: fmt(x, "pct")
    yield_pct = lambda x: f"{100 * x:.3f}%".replace(".", ",")

    production = [
        [
            f"{row.name} ({fid})",
            count(row.bibliographic_total),
            pct(row.article_share_characterized),
            pct(row.growth_cagr_all_works),
            pct(row.weakest_semantic_proxy_share),
            pct(row.weakest_remote_semantic_share),
            pct(row.weakest_reference_share),
            pct(row.pdf_share),
            eligibility.at[fid, "eligibility"],
        ]
        for fid, row in zip(fields.index, fields.itertuples())
    ]
    yearly = annual.groupby("year")["bibliographic_proxy"].sum(min_count=len(fields))
    diagnostic = [
        f"- {r.check.replace('coverage/', '')} · {r.detail}" for r in audit_warnings.itertuples()
    ]
    details = [
        "# Caracterização científica e seleção de domínios",
        (
            f"OpenAlex de {first} a {last}, execução {decision['characterization']}. "
            f"Data de referência dos indicadores de maturação: {audit['as_of']}."
        ),
        "## Integridade e aquisição individual",
        (
            f"O diário congelado registra **{count(sample['planned'])} planejados**, "
            f"**{count(sample['received'])} recebidos**, **{count(sample['valid'])} válidos** e "
            f"**{count(sample['semantic_eligible'])} semanticamente elegíveis** "
            f"({pct(sample['semantic_share'])} dos válidos). "
            f"Foram rejeitados {count(sample['invalid'])} registros e removidas {count(sample['duplicates'])} duplicatas. "
            f"As {count(sample['pages'])} páginas cobriram {sample['completed']} estratos concluídos de {sample['strata']} previstos. "
            f"Houve perdas em {sample['strata_with_loss']} estratos, com aproveitamento global de "
            f"{yield_pct(sample['usable'])}. O menor aproveitamento observado em um estrato foi "
            f"{yield_pct(sample['stratum_yield_p0'])} e a mediana foi {yield_pct(sample['stratum_yield_p50'])}."
        ),
        (
            f"As áreas com menor aproveitamento foram "
            f"{', '.join(fields.at[int(row.group), 'name'] + ' (' + yield_pct(row.usable) + ')' for row in subgroup.head(3).itertuples())}. "
            "A concentração de perdas deve ser lida pelo diário e pela distribuição anual. "
            "Metadados ausentes após aceitação bibliográfica são contabilizados no denominador de cada indicador."
        ),
        (
            f"A auditoria verificou {totals['queries']} consultas, seus parâmetros no diário, "
            f"hashes dos artefatos, a configuração e a taxonomia congelada, com {failures} verificações impeditivas. "
            f"O orçamento anterior difere do desenho empregado em {len(stale_quote)} estratos. "
            "Para descrever a execução, prevalecem os tamanhos registrados no SQLite. "
            "Hashes históricos de bancos refletiam o estado de cada etapa e os bancos atuais foram comparados aos manifestos mais recentes."
        ),
        "As ressalvas e diferenças observadas foram registradas na [auditoria detalhada](characterization_audit.csv).",
        (
            f"O manifesto de caracterização registra {count(api['requests'])} chamadas e "
            f"{count(api['reported_credits'])} créditos informados nas execuções registradas. "
            "Essa contabilidade inclui a caracterização já realizada. A auditoria e a seleção foram locais."
        ),
        "\n".join(diagnostic),
        "Entre os motivos de aceitação ou inelegibilidade semântica na amostra estão "
        + ", ".join(f"`{reason}` ({count(value)})" for reason, value in sem_reasons.items())
        + ". "
        + "A regra adotada usa títulos válidos, reconstrução do resumo, idiomas definidos e "
        + f"um mínimo de {audit['eligibility_metadata']['min_abstract_tokens']} tokens.",
        "## Produção e viabilidade das 26 áreas",
        (
            f"As populações agregadas das 26 áreas primárias contêm **{count(totals['all_works_scope'])} trabalhos** de todos os tipos "
            f"e **{count(totals['article_scope'])} registros** no quadro bibliográfico usado para a seleção. "
            "Os percentuais de participação na tabela usam o segundo denominador. "
            f"O volume anual do quadro passou de {count(yearly.iloc[0])} em {yearly.index[0]} "
            f"para {count(yearly.iloc[-1])} em {yearly.index[-1]}. "
            "A taxa composta da tabela usa a série de todos os tipos para mostrar crescimento mais amplo."
        ),
        md_table(
            [
                "Área (ID)",
                "Quadro de artigos",
                "Participação",
                "Crescimento anual composto",
                "Proxy semântico mínimo",
                "Semântica amostral mínima",
                "Referências mínimas",
                "URL potencial na amostra",
                "Triagem",
            ],
            production,
        ),
        (
            "Os três mínimos de cobertura usam as janelas preditoras. "
            "O proxy semântico e as referências agregadas têm como denominador o quadro de artigos. "
            "O texto validado usa publicações válidas da amostra. A porcentagem de URL usa casos com localização avaliável. "
            "As séries completas, as contagens por tipo, idiomas e distribuições documentais constam das [tabelas anuais](field_annual_selection.csv), "
            "[tipos](field_distributions.csv), [metadados](document_metadata_categories.csv), "
            "[idiomas declarados](sample_declared_languages.csv), "
            "[comprimento dos resumos](sample_abstract_tokens_distribution.csv), "
            "[referências](sample_reference_count_distribution.csv) e [citações acumuladas](sample_citations_current_distribution.csv)."
        ),
    ]
    if 17 in fields.index:
        cs = fields.loc[17]
        details.append(
            f"Em Ciência da Computação, o filtro agregado `article` retornou {count(cs.aggregate_article_type)} registros. "
            f"A união com tipos explicitamente identificados como conferência retornou {count(cs.aggregate_article_or_conference_type)}, "
            f"uma diferença de {count(cs.conference_type_increment)} ({pct(cs.conference_type_increment / cs.aggregate_article_type)}). "
            f"O eixo distinto de fonte de conferência identificou {count(cs.aggregate_conference_source)} registros. "
            "A classificação de fontes pode cruzar a de tipos. A comparação de cobertura e o planejamento só são sustentados para o escopo amostrado. "
            "[Vocabulário atualizado do OpenAlex](https://help.openalex.org/data/work-types/) e "
            "[documentação histórica sobre proceedings](https://github.com/ourresearch/openalex-docs/blob/main/api-entities/works/work-object/README.md)."
        )
    best_pdf = fields.nlargest(3, "pdf_share")
    best_refs = fields.nlargest(3, "weakest_reference_share")
    details.extend(
        [
            (
                f"Entre os maiores valores observados de URL potencial estão "
                f"{', '.join(r.name + ' (' + pct(r.pdf_share) + ')' for r in best_pdf.itertuples())}. "
                "O estado de acesso aberto, a presença de URL, a licença explícita e o sinalizador de hospedagem OpenAlex são indicadores distintos. "
                "As permissões de automação e reutilização permanecem sem verificação. A disponibilidade prevista será conferida em etapa posterior."
            ),
            (
                f"A maior cobertura mínima de referências ocorre em "
                f"{', '.join(r.name + ' (' + pct(r.weakest_reference_share) + ')' for r in best_refs.itertuples())}. "
                "A maturação por calendário, combinada com referências, identifica candidatos à construção de redes e à análise futura de disrupção. "
                "A mensurabilidade requer recuperar citantes da publicação focal e das suas referências, preservando o horizonte. "
                "As citações acumuladas do catálogo são descrições na data de recuperação."
            ),
            "## Delimitação disciplinar, cobertura temporal e inferência",
            (
                "Brito, Silva e Amancio mapearam subáreas do Microsoft Academic Graph para áreas superiores, resolveram múltiplas filiações com pesos "
                "e agregaram as publicações por autor. Aqui a unidade é a publicação. A área primária da taxonomia congelada do OpenAlex define "
                "os corpora operacionais. Os métodos uniforme e ponderado pelos scores redistribuem a contribuição de cada publicação entre áreas. "
                "Os scores são valores do classificador. Jaccard e transferência de pesos descrevem coatribuição no conjunto observado. "
                "[Brito et al. (2023)](https://link.springer.com/article/10.1007/s11192-023-04669-7)."
            ),
            (
                "A tabela de seleção informa concordância dominante, peso externo médio, proporções acima de 0,10, 0,20 e 0,30, "
                "entropia, concentração, número efetivo e cobertura de subáreas e tópicos nas tabelas de diversidade. "
                "Uma área pode apresentar maior diversidade interna e menor coatribuição externa. "
                "Para interpretar complementaridade, a seleção usa a coatribuição como um indício temático descritivo."
            ),
            (
                "A amostra por área e ano foi dimensionada para confiança nominal de 95% e margem nominal de três pontos percentuais, "
                "com correção finita no planejamento. As probabilidades individuais de inclusão permanecem desconhecidas. "
                "As tabelas remotas registram observações descritivas e denominadores reais. "
                "A seleção usa os indicadores agregados da população de referência e preserva a identidade dos indicadores remotos. "
                "As amostras aproximadamente balanceadas não reproduzem a distribuição global da produção."
            ),
            (
                "Foram mantidos os três cortes em 2017–2018, 2019–2020 e 2021–2022. "
                "A série contém histórico desde 2013, janela preditora móvel de cinco anos e emergência no ano seguinte. "
                "A [tabela por área e corte](field_temporal_selection.csv) inclui volumes, cobertura semântica validada, referências, URLs e maturação. "
                "Uma conexão ausente desde 2013 é nova dentro do período observado. Uma extensão retroativa preservando a taxonomia permitiria "
                "medir a sensibilidade à truncagem do histórico."
            ),
            (
                "A [auditoria cronológica dos rótulos](disruption_label_timing.csv) usa o encerramento do ano de emergência mais o horizonte "
                "como limite conservador. No corte final, o seguimento integral de cinco anos chega a dezembro de 2027. "
                "Para os cortes adjacentes, o rótulo de disrupção de três ou cinco anos do primeiro corte ainda não estaria disponível no corte seguinte. "
                "Para treinar modelos de disrupção, será necessário antecipar coortes de treinamento com rótulos maduros, separar as janelas por horizonte "
                "e reservar uma coorte futura com desfechos totalmente observáveis e citantes efetivamente recuperados."
            ),
            "## Protocolo e sensibilidade",
            (
                "A meta inicial de 100 mil publicações elegíveis foi usada para triagem e planejamento. "
                "O volume bibliográfico precisa comportar a meta e os cortes precisam de cobertura. "
                "Os limiares de 20 mil registros semânticos potenciais na janela preditora e de 50% de referências seguem pontos de partida do projeto. "
                "O requisito de referências no quadro usa todos os artigos. A base testa separadamente a cobertura entre documentos semanticamente válidos "
                "na amostra, preservando o denominador histórico como confirmação descritiva. A cobertura de resumos em inglês de 50% entra como preferência. "
                "As condições operacionais de armazenamento e execução em múltiplos dias aguardam aprovação de uma capacidade concreta."
            ),
            (
                "Entre as áreas que passam pela triagem, a fronteira usa cobertura semântica e de referências na janela preditora mais fraca, "
                "URL externa potencial de PDF e número efetivo de áreas pela atribuição ponderada. "
                "Dominância requer comparação possível em todas as dimensões e vantagem estrita em pelo menos uma. "
                "A fronteira resume alternativas de compromisso e os cenários contam estabilidade descritiva. "
                "Os critérios foram definidos após a caracterização e devem ser congelados antes dos experimentos definitivos. "
                "AP, AUPRC, Precision@K, Recall@K e resultados exploratórios de previsão foram excluídos da seleção."
            ),
        ]
    )
    names = {"eligible": "elegível", "pending": "pendente", "excluded": "excluída"}
    details.append(
        "A triagem base resultou em "
        + ", ".join(
            f"{value} {names[key]}" for key, value in decision["eligibility_counts"].items()
        )
        + f". Foram avaliados {len(decision['sensitivity_scenarios'])} cenários. "
        + "As razões de exclusão e pendência constam da [tabela de elegibilidade](field_eligibility.csv)."
    )
    details.append(
        md_table(
            ["Alternativa na fronteira (base)", "Cenários elegível", "Cenários na fronteira"],
            [
                [fields.at[fid, "name"], int(row.eligible_scenarios), int(row.frontier_scenarios)]
                for fid, row in zip(eligibility.index, eligibility.itertuples())
                if row.pareto == "non_dominated"
            ],
        )
    )
    counts = sensitivity.groupby("scenario", sort=False).agg(
        eligible=("eligibility", lambda states: int(states.eq("eligible").sum())),
        front=("recommended_candidate", "sum"),
    )
    fewest = counts["eligible"].idxmin()
    most = counts["eligible"].idxmax()
    details.append(
        f"A triagem variou de {counts.at[fewest, 'eligible']} áreas elegíveis no cenário "
        f"`{fewest}` a {counts.at[most, 'eligible']} em `{most}`. "
        f"A fronteira teve de {counts['front'].min()} a {counts['front'].max()} alternativas ao longo dos cenários. "
        "As frequências de participação nos conjuntos de dois, três e quatro domínios estão na tabela de elegibilidade."
    )
    for fid in (17, 27, 31):
        if fid not in fields.index:
            continue
        result = eligibility.loc[fid]
        what = result["pareto"] if pd.notna(result["pareto"]) else result["eligibility"]
        dominators = (
            ", por " + ", ".join(fields.at[int(i), "name"] for i in result["dominators"].split(";"))
            if isinstance(result["dominators"], str) and result["dominators"]
            else ""
        )
        details.append(
            f"- {fields.at[fid, 'name']} passou pela mesma análise, com resultado `{what}` na base"
            f"{dominators}, elegibilidade em {result['eligible_scenarios']} cenários e presença na fronteira "
            f"em {result['frontier_scenarios']}."
        )
    details.append("## Recomendação e logística")
    proposal = decision["proposed"]
    if proposal:
        details.append(
            "A configuração sugerida para discussão inclui **"
            + ", ".join(item["name"] for item in proposal["domains"])
            + "**. "
            "A decisão ainda requer aprovação do usuário e do orientador. "
            "Entre combinações na fronteira base, a regra prioriza a maior estabilidade mínima entre membros, "
            "seguida do menor maior Jaccard do conjunto, do menor Jaccard médio, do menor volume bibliográfico e dos IDs "
            "para desempate determinístico. A área principal é a mais estável no conjunto, com desempate pela cobertura mínima "
            "semântica e de referências."
        )
        for item in proposal["domains"]:
            fid = item["id"]
            stats = fields.loc[fid]
            cats = categories[categories["field"].eq(fid)]
            top = {}
            for family in ("pdf_license", "pdf_version", "pdf_host_type", "pdf_host"):
                sample_rows = cats[cats.family.eq(family)].nlargest(2, "count")
                top[family] = ", ".join(
                    f"{r.category} ({pct(r.share)})" for r in sample_rows.itertuples()
                )
            complement = choices[
                choices["size"].eq(proposal["size"]) & ~choices["recommended"]
            ].head(1)
            details.append(
                f"- **{item['name']} ({fid}, {item['role']})**. "
                f"Fronteira em {item['non_dominated_scenarios']} cenários, cobertura semântica mínima "
                f"de {pct(item['minimum_semantic_proxy_share'])}, referências em {pct(item['minimum_reference_share'])} "
                f"e URLs potenciais em {pct(item['pdf_url_share_known_descriptive'])} dos casos avaliáveis. "
                f"Número efetivo temático de {fmt(item['weighted_effective_fields_descriptive'], 'decimal')}, "
                f"peso externo médio de {pct(stats.thematic_external_weight)}. "
                f"Integrou a combinação preferida de três domínios em "
                f"{stats_selection(eligibility, fid, 3)} cenários. "
                f"Os metadados das localizações apontam licenças {top['pdf_license']}, versões {top['pdf_version']} "
                f"e tipos de fonte {top['pdf_host_type']}. Hospedagens mais frequentes: {top['pdf_host']}."
            )
        if not complement.empty:
            alt = complement.iloc[0]
            details.append(
                "A próxima combinação pelo mesmo protocolo é "
                + ", ".join(fields.at[int(fid), "name"] for fid in alt["fields"].split(";"))
                + f", com estabilidade mínima de {alt['minimum_frontier_scenarios']} cenários e "
                + f"Jaccard máximo de {fmt(alt['maximum_weighted_jaccard'], 'decimal')}. "
                + "Outras alternativas e seus valores estão em [combinações](domain_combinations.csv)."
            )
    else:
        details.append(
            "A execução não encontrou evidência suficiente para recomendar uma combinação comparável. "
            "As pendências e os motivos impeditivos estão na auditoria e nas tabelas de elegibilidade."
        )
    by_size = {p["size"]: p for p in decision["portfolios"]}
    details.append(
        md_table(
            [
                "Domínios",
                "Combinação",
                "Quadro",
                "Chamadas",
                "Consumo da franquia",
                "Dias",
                "GB de metadados",
            ],
            [
                [
                    n,
                    ", ".join(i["name"] for i in p["domains"]),
                    count(p["bibliographic_volume"]),
                    count(p["estimated_requests"]),
                    f"US$ {fmt(p['quota_metered_usd'], 'decimal')}",
                    p["quota_days_full_allowance"],
                    fmt(p["metadata_gb_conditional"], "decimal"),
                ]
                if (p := by_size.get(n))
                else [n, "Sem combinação comparável", "—", "—", "—", "—", "—"]
                for n in (2, 3, 4)
            ],
        )
    )
    if proposal:
        ids = [d["id"] for d in proposal["domains"]]
        details.append(
            md_table(
                [
                    "Área",
                    "Cenário",
                    "Semânticos condicionais",
                    "Registros para meta",
                    "URLs potenciais",
                ],
                [
                    [
                        r.name,
                        r.scenario,
                        count(r.semantic_conditional),
                        count(r.raw_records_for_goal),
                        count(r.potential_urls_conditional),
                    ]
                    for r in plan.loc[plan["field"].isin(ids)].itertuples()
                ],
            )
        )
    details.extend(
        [
            (
                "O cenário intermediário aplica as proporções descritivas por área e ano ao volume agregado correspondente. "
                "Os cenários conservador e favorável multiplicam essas taxas por 0,8 e 1,2 e limitam a cobertura ao total do quadro. "
                "Os resultados são condicionais à representatividade aproximada da cobertura observada. "
                "A projeção de URLs parte dos casos com localização avaliável, sendo sensível a ausências. A faixa de aproveitamento de PDFs é hipotética. "
                "A meta de 100 mil orienta a disponibilidade mínima e o escopo planejado permanece exaustivo no quadro aprovado. "
                "A amostra poderá apoiar o reaproveitamento por ID ou DOI, com revalidação de filtro, data e proveniência. "
                "Os checkpoints e totais para a aquisição definitiva deverão refletir a varredura do quadro."
            ),
            (
                "A tabela financeira considera 100 registros por página, uma verificação da franquia por tentativa e a tarifa local datada "
                "no plano anterior. Os dias supõem franquia diária integral e ausência de concorrência ou retentativas. "
                "A aquisição usa a política financeira compartilhada em modo gratuito. Os valores indicam consumo da franquia. "
                "O armazenamento foi extrapolado pelo tamanho do SQLite dividido pelos registros bibliograficamente válidos. "
                "Comprimento dos resumos, localizações, referências, índices e arquivos de trabalho podem alterar a necessidade de disco. "
                "Os custos de extração de conceitos, de construção das redes e de textometria não foram mensurados."
            ),
            (
                "O corpus bibliográfico, o corpus semanticamente elegível e o futuro corpus de PDFs têm denominadores próprios. "
                "A ordem de investigação para a etapa documental é verificar a melhor localização OA e, depois, verificar alternativas fornecidas "
                "pelo OpenAlex, registrando licença, versão e hospedagem. Os indicadores de URL e licenciamento orientam essa investigação. "
                "A validação dos textos e das hipóteses de previsão de conexões e disrupção dependerá de experimentos posteriores."
            ),
            "## Artefatos e figuras",
            (
                "- [Auditoria e comparabilidade](characterization_audit.csv) · [cobertura por estrato](sample_coverage_by_stratum.csv) · "
                "[planejamento bibliográfico](acquisition_scenarios.csv) · [planejamento documental](pdf_availability_scenarios.csv)."
            ),
            (
                "- [Cobertura](figures/01_cobertura.pdf) · [elegibilidade](figures/02_elegibilidade.pdf) · "
                "[estabilidade temporal](figures/03_estabilidade_temporal.pdf) · [sensibilidade](figures/04_sensibilidade.pdf) · "
                "[fronteira](figures/05_pareto.pdf). As figuras também estão disponíveis em PNG a 320 dpi."
            ),
            "- [Recomendação estruturada](recommended_domains.json) · [manifesto de seleção](selection.manifest.json).",
        ]
    )
    (out / "relatorio_caracterizacao_e_selecao.md").write_text(
        "\n\n".join(details) + "\n", encoding="utf-8"
    )


def stats_selection(eligibility, field, size):
    return int(eligibility.at[field, f"selected_in_{size}_domain_portfolio"])
