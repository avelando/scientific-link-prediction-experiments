# Caracterização científica e seleção de domínios

OpenAlex de 2013 a 2022, execução field-study-2013-2022-v2. Data de referência dos indicadores de maturação: 2026-11-28.

## Integridade e aquisição individual

O diário congelado registra **273.102 planejados**, **273.102 recebidos**, **273.042 válidos** e **138.345 semanticamente elegíveis** (50,7% dos válidos). Foram rejeitados 38 registros e removidas 22 duplicatas. As 2.850 páginas cobriram 260 estratos concluídos de 260 previstos. Houve perdas em 39 estratos, com aproveitamento global de 99,978%. O menor aproveitamento observado em um estrato foi 99,246% e a mediana foi 100,000%.

As áreas com menor aproveitamento foram Agricultural and Biological Sciences (99,878%), Psychology (99,915%), Computer Science (99,962%). A concentração de perdas deve ser lida pelo diário e pela distribuição anual. Metadados ausentes após aceitação bibliográfica são contabilizados no denominador de cada indicador.

A auditoria verificou 1314 consultas, seus parâmetros no diário, hashes dos artefatos, a configuração e a taxonomia congelada, com 0 verificações impeditivas. O orçamento anterior difere do desenho empregado em 1 estratos. Para descrever a execução, prevalecem os tamanhos registrados no SQLite. Hashes históricos de bancos refletiam o estado de cada etapa e os bancos atuais foram comparados aos manifestos mais recentes.

As ressalvas e diferenças observadas foram registradas na [auditoria detalhada](characterization_audit.csv).

O manifesto de caracterização registra 8.218 chamadas e 4.108 créditos informados nas execuções registradas. Essa contabilidade inclui a caracterização já realizada. A auditoria e a seleção foram locais.

- prior_quote_vs_frozen_draw · 1 divergências; prevalece o diário congelado
- classification_counts_differ · 206 ocorrências; consulte indicator_coverage.csv
- remote_inclusion_unknown · 1 ocorrências; consulte indicator_coverage.csv
- sample_loss_or_population_change · 39 ocorrências; consulte indicator_coverage.csv
- unknown_taxonomy_bucket · 10 ocorrências; consulte indicator_coverage.csv

Entre os motivos de aceitação ou inelegibilidade semântica na amostra estão `eligible` (138.345), `abstract_missing_or_empty` (88.894), `language_not_target` (37.819), `abstract_short` (7.977), `language_unknown` (7). A regra adotada usa títulos válidos, reconstrução do resumo, idiomas definidos e um mínimo de 20 tokens.

## Produção e viabilidade das 26 áreas

As populações agregadas das 26 áreas primárias contêm **91.752.703 trabalhos** de todos os tipos e **54.134.111 registros** no quadro bibliográfico usado para a seleção. Os percentuais de participação na tabela usam o segundo denominador. O volume anual do quadro passou de 5.275.203 em 2013 para 5.195.277 em 2022. A taxa composta da tabela usa a série de todos os tipos para mostrar crescimento mais amplo.

| Área (ID) | Quadro de artigos | Participação | Crescimento anual composto | Proxy semântico mínimo | Semântica amostral mínima | Referências mínimas | URL potencial na amostra | Triagem |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Agricultural and Biological Sciences (11) | 2.945.655 | 5,4% | 4,6% | 48,2% | 44,2% | 53,1% | 39,8% | eligible |
| Arts and Humanities (12) | 4.651.812 | 8,6% | -2,5% | 22,8% | 20,2% | 22,3% | 32,1% | excluded |
| Biochemistry, Genetics and Molecular Biology (13) | 1.840.499 | 3,4% | 11,2% | 59,2% | 57,5% | 71,2% | 47,5% | eligible |
| Business, Management and Accounting (14) | 2.453.765 | 4,5% | 0,1% | 31,4% | 29,5% | 30,5% | 31,7% | excluded |
| Chemical Engineering (15) | 275.952 | 0,5% | 1,4% | 44,6% | 43,6% | 70,0% | 25,2% | eligible |
| Chemistry (16) | 1.041.602 | 1,9% | -2,2% | 58,5% | 57,9% | 76,7% | 25,0% | eligible |
| Computer Science (17) | 1.927.130 | 3,6% | 1,8% | 49,2% | 47,7% | 56,4% | 35,3% | eligible |
| Decision Sciences (18) | 479.945 | 0,9% | 0,8% | 46,6% | 45,3% | 55,3% | 34,3% | eligible |
| Earth and Planetary Sciences (19) | 903.599 | 1,7% | 0,6% | 46,9% | 46,0% | 62,4% | 35,1% | eligible |
| Economics, Econometrics and Finance (20) | 1.486.561 | 2,7% | -2,0% | 34,3% | 33,9% | 36,2% | 31,8% | excluded |
| Energy (21) | 667.825 | 1,2% | 2,9% | 41,0% | 39,8% | 60,8% | 26,2% | eligible |
| Engineering (22) | 5.110.715 | 9,4% | 0,2% | 45,5% | 44,3% | 55,8% | 27,5% | eligible |
| Environmental Science (23) | 2.065.331 | 3,8% | 4,8% | 43,1% | 42,2% | 57,3% | 35,3% | eligible |
| Immunology and Microbiology (24) | 581.257 | 1,1% | -0,0% | 54,1% | 52,5% | 66,6% | 43,5% | eligible |
| Materials Science (25) | 1.751.873 | 3,2% | 0,2% | 52,4% | 50,9% | 75,7% | 26,7% | eligible |
| Mathematics (26) | 815.157 | 1,5% | 1,5% | 55,2% | 55,1% | 76,7% | 50,9% | eligible |
| Medicine (27) | 10.071.438 | 18,6% | 1,7% | 48,9% | 46,7% | 56,4% | 38,5% | eligible |
| Neuroscience (28) | 625.043 | 1,2% | -0,1% | 54,8% | 53,6% | 68,5% | 42,3% | eligible |
| Nursing (29) | 378.604 | 0,7% | 0,1% | 41,9% | 39,4% | 48,1% | 35,8% | excluded |
| Pharmacology, Toxicology and Pharmaceutics (30) | 278.778 | 0,5% | 3,4% | 53,7% | 54,0% | 66,4% | 37,6% | eligible |
| Physics and Astronomy (31) | 1.325.725 | 2,4% | -2,0% | 65,3% | 64,7% | 75,1% | 50,4% | eligible |
| Psychology (32) | 1.558.537 | 2,9% | 1,3% | 38,4% | 37,2% | 47,0% | 35,1% | excluded |
| Social Sciences (33) | 9.679.318 | 17,9% | -0,5% | 26,3% | 24,9% | 27,7% | 33,3% | excluded |
| Veterinary (34) | 86.693 | 0,2% | 0,0% | 45,3% | 44,2% | 55,7% | 34,6% | excluded |
| Dentistry (35) | 426.151 | 0,8% | 2,8% | 50,1% | 49,8% | 58,1% | 40,1% | eligible |
| Health Professions (36) | 705.146 | 1,3% | 1,5% | 40,4% | 39,8% | 41,7% | 34,4% | excluded |

Os três mínimos de cobertura usam as janelas preditoras. O proxy semântico e as referências agregadas têm como denominador o quadro de artigos. O texto validado usa publicações válidas da amostra. A porcentagem de URL usa casos com localização avaliável. As séries completas, as contagens por tipo, idiomas e distribuições documentais constam das [tabelas anuais](field_annual_selection.csv), [tipos](field_distributions.csv), [metadados](document_metadata_categories.csv), [idiomas declarados](sample_declared_languages.csv), [comprimento dos resumos](sample_abstract_tokens_distribution.csv), [referências](sample_reference_count_distribution.csv) e [citações acumuladas](sample_citations_current_distribution.csv).

Em Ciência da Computação, o filtro agregado `article` retornou 1.927.130 registros. A união com tipos explicitamente identificados como conferência retornou 3.298.868, uma diferença de 1.371.738 (71,2%). O eixo distinto de fonte de conferência identificou 1.041.658 registros. A classificação de fontes pode cruzar a de tipos. A comparação de cobertura e o planejamento só são sustentados para o escopo amostrado. [Vocabulário atualizado do OpenAlex](https://help.openalex.org/data/work-types/) e [documentação histórica sobre proceedings](https://github.com/ourresearch/openalex-docs/blob/main/api-entities/works/work-object/README.md).

Entre os maiores valores observados de URL potencial estão Mathematics (50,9%), Physics and Astronomy (50,4%), Biochemistry, Genetics and Molecular Biology (47,5%). O estado de acesso aberto, a presença de URL, a licença explícita e o sinalizador de hospedagem OpenAlex são indicadores distintos. As permissões de automação e reutilização permanecem sem verificação. A disponibilidade prevista será conferida em etapa posterior.

A maior cobertura mínima de referências ocorre em Mathematics (76,7%), Chemistry (76,7%), Materials Science (75,7%). A maturação por calendário, combinada com referências, identifica candidatos à construção de redes e à análise futura de disrupção. A mensurabilidade requer recuperar citantes da publicação focal e das suas referências, preservando o horizonte. As citações acumuladas do catálogo são descrições na data de recuperação.

## Delimitação disciplinar, cobertura temporal e inferência

Brito, Silva e Amancio mapearam subáreas do Microsoft Academic Graph para áreas superiores, resolveram múltiplas filiações com pesos e agregaram as publicações por autor. Aqui a unidade é a publicação. A área primária da taxonomia congelada do OpenAlex define os corpora operacionais. Os métodos uniforme e ponderado pelos scores redistribuem a contribuição de cada publicação entre áreas. Os scores são valores do classificador. Jaccard e transferência de pesos descrevem coatribuição no conjunto observado. [Brito et al. (2023)](https://link.springer.com/article/10.1007/s11192-023-04669-7).

A tabela de seleção informa concordância dominante, peso externo médio, proporções acima de 0,10, 0,20 e 0,30, entropia, concentração, número efetivo e cobertura de subáreas e tópicos nas tabelas de diversidade. Uma área pode apresentar maior diversidade interna e menor coatribuição externa. Para interpretar complementaridade, a seleção usa a coatribuição como um indício temático descritivo.

A amostra por área e ano foi dimensionada para confiança nominal de 95% e margem nominal de três pontos percentuais, com correção finita no planejamento. As probabilidades individuais de inclusão permanecem desconhecidas. As tabelas remotas registram observações descritivas e denominadores reais. A seleção usa os indicadores agregados da população de referência e preserva a identidade dos indicadores remotos. As amostras aproximadamente balanceadas não reproduzem a distribuição global da produção.

Foram mantidos os três cortes em 2017–2018, 2019–2020 e 2021–2022. A série contém histórico desde 2013, janela preditora móvel de cinco anos e emergência no ano seguinte. A [tabela por área e corte](field_temporal_selection.csv) inclui volumes, cobertura semântica validada, referências, URLs e maturação. Uma conexão ausente desde 2013 é nova dentro do período observado. Uma extensão retroativa preservando a taxonomia permitiria medir a sensibilidade à truncagem do histórico.

A [auditoria cronológica dos rótulos](disruption_label_timing.csv) usa o encerramento do ano de emergência mais o horizonte como limite conservador. No corte final, o seguimento integral de cinco anos chega a dezembro de 2027. Para os cortes adjacentes, o rótulo de disrupção de três ou cinco anos do primeiro corte ainda não estaria disponível no corte seguinte. Para treinar modelos de disrupção, será necessário antecipar coortes de treinamento com rótulos maduros, separar as janelas por horizonte e reservar uma coorte futura com desfechos totalmente observáveis e citantes efetivamente recuperados.

## Protocolo e sensibilidade

A meta inicial de 100 mil publicações elegíveis foi usada para triagem e planejamento. O volume bibliográfico precisa comportar a meta e os cortes precisam de cobertura. Os limiares de 20 mil registros semânticos potenciais na janela preditora e de 50% de referências seguem pontos de partida do projeto. O requisito de referências no quadro usa todos os artigos. A base testa separadamente a cobertura entre documentos semanticamente válidos na amostra, preservando o denominador histórico como confirmação descritiva. A cobertura de resumos em inglês de 50% entra como preferência. As condições operacionais de armazenamento e execução em múltiplos dias aguardam aprovação de uma capacidade concreta.

Entre as áreas que passam pela triagem, a fronteira usa cobertura semântica e de referências na janela preditora mais fraca, URL externa potencial de PDF e número efetivo de áreas pela atribuição ponderada. Dominância requer comparação possível em todas as dimensões e vantagem estrita em pelo menos uma. A fronteira resume alternativas de compromisso e os cenários contam estabilidade descritiva. Os critérios foram definidos após a caracterização e devem ser congelados antes dos experimentos definitivos. AP, AUPRC, Precision@K, Recall@K e resultados exploratórios de previsão foram excluídos da seleção.

A triagem base resultou em 18 elegível, 8 excluída. Foram avaliados 17 cenários. As razões de exclusão e pendência constam da [tabela de elegibilidade](field_eligibility.csv).

| Alternativa na fronteira (base) | Cenários elegível | Cenários na fronteira |
| --- | --- | --- |
| Biochemistry, Genetics and Molecular Biology | 16 | 14 |
| Chemical Engineering | 13 | 10 |
| Chemistry | 14 | 13 |
| Decision Sciences | 14 | 11 |
| Immunology and Microbiology | 16 | 13 |
| Materials Science | 15 | 11 |
| Mathematics | 16 | 16 |
| Neuroscience | 16 | 14 |
| Pharmacology, Toxicology and Pharmaceutics | 15 | 13 |
| Physics and Astronomy | 17 | 17 |

A triagem variou de 1 áreas elegíveis no cenário `prior_semantic_high` a 20 em `refs_low`. A fronteira teve de 1 a 11 alternativas ao longo dos cenários. As frequências de participação nos conjuntos de dois, três e quatro domínios estão na tabela de elegibilidade.

- Computer Science passou pela mesma análise, com resultado `dominated` na base, por Biochemistry, Genetics and Molecular Biology, Immunology and Microbiology, Neuroscience, Pharmacology, Toxicology and Pharmaceutics, elegibilidade em 14 cenários e presença na fronteira em 0.

- Medicine passou pela mesma análise, com resultado `dominated` na base, por Biochemistry, Genetics and Molecular Biology, Immunology and Microbiology, Mathematics, Neuroscience, Physics and Astronomy, elegibilidade em 14 cenários e presença na fronteira em 0.

- Physics and Astronomy passou pela mesma análise, com resultado `non_dominated` na base, elegibilidade em 17 cenários e presença na fronteira em 17.

## Recomendação e logística

A configuração sugerida para discussão inclui **Physics and Astronomy, Mathematics, Neuroscience**. A decisão ainda requer aprovação do usuário e do orientador. Entre combinações na fronteira base, a regra prioriza a maior estabilidade mínima entre membros, seguida do menor maior Jaccard do conjunto, do menor Jaccard médio, do menor volume bibliográfico e dos IDs para desempate determinístico. A área principal é a mais estável no conjunto, com desempate pela cobertura mínima semântica e de referências.

- **Physics and Astronomy (31, principal)**. Fronteira em 17 cenários, cobertura semântica mínima de 65,3%, referências em 75,1% e URLs potenciais em 50,4% dos casos avaliáveis. Número efetivo temático de 1,17, peso externo médio de 5,5%. Integrou a combinação preferida de três domínios em 16 cenários. Os metadados das localizações apontam licenças (unknown) (59,6%), cc-by (31,7%), versões publishedVersion (62,3%), submittedVersion (34,8%) e tipos de fonte journal (61,7%), repository (38,1%). Hospedagens mais frequentes: arXiv (29,0%), The Astrophysical Journal (4,5%).

- **Mathematics (26, complementar)**. Fronteira em 16 cenários, cobertura semântica mínima de 55,2%, referências em 76,7% e URLs potenciais em 50,9% dos casos avaliáveis. Número efetivo temático de 1,15, peso externo médio de 4,7%. Integrou a combinação preferida de três domínios em 16 cenários. Os metadados das localizações apontam licenças (unknown) (59,7%), cc-by (27,5%), versões publishedVersion (63,9%), submittedVersion (34,3%) e tipos de fonte journal (61,7%), repository (38,2%). Hospedagens mais frequentes: arXiv (28,7%), Journal of Mathematical Analysis and Applications (1,2%).

- **Neuroscience (28, complementar)**. Fronteira em 14 cenários, cobertura semântica mínima de 54,8%, referências em 68,5% e URLs potenciais em 42,3% dos casos avaliáveis. Número efetivo temático de 1,28, peso externo médio de 8,7%. Integrou a combinação preferida de três domínios em 14 cenários. Os metadados das localizações apontam licenças cc-by (47,0%), (unknown) (28,8%), versões publishedVersion (86,9%), submittedVersion (9,9%) e tipos de fonte journal (80,6%), repository (19,2%). Hospedagens mais frequentes: PubMed Central (6,7%), PLoS ONE (3,9%).

A próxima combinação pelo mesmo protocolo é Biochemistry, Genetics and Molecular Biology, Mathematics, Physics and Astronomy, com estabilidade mínima de 14 cenários e Jaccard máximo de 0,05. Outras alternativas e seus valores estão em [combinações](domain_combinations.csv).

| Domínios | Combinação | Quadro | Chamadas | Consumo da franquia | Dias | GB de metadados |
| --- | --- | --- | --- | --- | --- | --- |
| 2 | Physics and Astronomy, Mathematics | 2.140.882 | 42.840 | US$ 2,14 | 3 | 17,38 |
| 3 | Physics and Astronomy, Mathematics, Neuroscience | 2.765.925 | 55.352 | US$ 2,77 | 3 | 22,45 |
| 4 | Physics and Astronomy, Mathematics, Biochemistry, Genetics and Molecular Biology, Neuroscience | 4.606.424 | 92.172 | US$ 4,61 | 5 | 37,39 |

| Área | Cenário | Semânticos condicionais | Registros para meta | URLs potenciais |
| --- | --- | --- | --- | --- |
| Mathematics | conservador | 387.623 | 210.297 | 334.496 |
| Mathematics | intermediario | 484.529 | 168.238 | 418.120 |
| Mathematics | favoravel | 581.434 | 140.198 | 501.744 |
| Neuroscience | conservador | 292.299 | 213.838 | 210.249 |
| Neuroscience | intermediario | 365.373 | 171.070 | 262.811 |
| Neuroscience | favoravel | 438.448 | 142.559 | 315.373 |
| Physics and Astronomy | conservador | 724.136 | 183.077 | 532.963 |
| Physics and Astronomy | intermediario | 905.170 | 146.462 | 666.204 |
| Physics and Astronomy | favoravel | 1.086.204 | 122.052 | 799.445 |

O cenário intermediário aplica as proporções descritivas por área e ano ao volume agregado correspondente. Os cenários conservador e favorável multiplicam essas taxas por 0,8 e 1,2 e limitam a cobertura ao total do quadro. Os resultados são condicionais à representatividade aproximada da cobertura observada. A projeção de URLs parte dos casos com localização avaliável, sendo sensível a ausências. A faixa de aproveitamento de PDFs é hipotética. A meta de 100 mil orienta a disponibilidade mínima e o escopo planejado permanece exaustivo no quadro aprovado. A amostra poderá apoiar o reaproveitamento por ID ou DOI, com revalidação de filtro, data e proveniência. Os checkpoints e totais para a aquisição definitiva deverão refletir a varredura do quadro.

A tabela financeira considera 100 registros por página, uma verificação da franquia por tentativa e a tarifa local datada no plano anterior. Os dias supõem franquia diária integral e ausência de concorrência ou retentativas. A aquisição usa a política financeira compartilhada em modo gratuito. Os valores indicam consumo da franquia. O armazenamento foi extrapolado pelo tamanho do SQLite dividido pelos registros bibliograficamente válidos. Comprimento dos resumos, localizações, referências, índices e arquivos de trabalho podem alterar a necessidade de disco. Os custos de extração de conceitos, de construção das redes e de textometria não foram mensurados.

O corpus bibliográfico, o corpus semanticamente elegível e o futuro corpus de PDFs têm denominadores próprios. A ordem de investigação para a etapa documental é verificar a melhor localização OA e, depois, verificar alternativas fornecidas pelo OpenAlex, registrando licença, versão e hospedagem. Os indicadores de URL e licenciamento orientam essa investigação. A validação dos textos e das hipóteses de previsão de conexões e disrupção dependerá de experimentos posteriores.

## Artefatos e figuras

- [Auditoria e comparabilidade](characterization_audit.csv) · [cobertura por estrato](sample_coverage_by_stratum.csv) · [planejamento bibliográfico](acquisition_scenarios.csv) · [planejamento documental](pdf_availability_scenarios.csv).

- [Cobertura](figures/01_cobertura.pdf) · [elegibilidade](figures/02_elegibilidade.pdf) · [estabilidade temporal](figures/03_estabilidade_temporal.pdf) · [sensibilidade](figures/04_sensibilidade.pdf) · [fronteira](figures/05_pareto.pdf). As figuras também estão disponíveis em PNG a 320 dpi.

- [Recomendação estruturada](recommended_domains.json) · [manifesto de seleção](selection.manifest.json).
