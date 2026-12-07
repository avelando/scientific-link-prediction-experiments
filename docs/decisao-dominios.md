# Delimitação planejada dos domínios

Registrada em 2026-12-07 por solicitação do doutorando.

| Papel | Área (ID OpenAlex) |
|---|---|
| Domínio principal | Física e Astronomia (31) |
| Domínio principal | Matemática (26) |
| Domínio principal | Neurociência (28) |
| Domínio de desenvolvimento | Ciência da Computação (17) |

## Justificativa

A justificativa usa apenas indicadores de caracterização (`results/field-selection-2013-2022-v1/field_selection_indicators.csv`, caracterização `field-study-2013-2022-v2`, 26 áreas). Nenhum desempenho preditivo entra na decisão. A recomendação de seleção com essas três áreas (`recommended_domains.json`, 2026-11-28) apresenta cada uma como não dominada em 17 (31), 16 (26) e 14 (28) cenários de sensibilidade.

| Indicador (posição entre 26 áreas) | 31 | 26 | 28 | 17 |
|---|---:|---:|---:|---:|
| Artigos 2013–2022 | 1.325.725 (13º) | 815.157 (16º) | 625.043 (19º) | 1.927.130 (8º) |
| Menor fração com inglês e resumo nas janelas | 0,65 (1º) | 0,55 (4º) | 0,55 (5º) | 0,49 (10º) |
| Menor fração com referências nas janelas | 0,75 (4º) | 0,77 (1º) | 0,68 (7º) | 0,56 (15º) |
| Fração amostral potencialmente elegível à disrupção (3 anos) | 0,80 (4º) | 0,81 (3º) | 0,73 (7º) | 0,64 (14º) |

As três áreas superam o volume mínimo de 100.000 publicações e têm melhor cobertura de resumo e de referências que a Ciência da Computação. Isso importa para a rede semântica e para a mensuração da disrupção. Elas não são as maiores em volume nem as mais diversas tematicamente (31 e 26 ocupam o 21º e o 24º lugar em diversidade efetiva), e essa é uma limitação da delimitação. A Ciência da Computação permanece como domínio de desenvolvimento do código.

## Ressalvas de rastreabilidade

- Este registro foi escrito depois de execuções preliminares de previsão nessas três áreas. A independência em relação ao desempenho se apoia nos critérios e na recomendação anteriores a esses resultados, e não em um pré-registro formal. O repositório também contém resultados legados de previsão para as áreas 17 e 31 (`results/linkpred_*_field17.csv` e `*_field31.csv`).
- `results/field-selection-2013-2022-v1/approved_domains.json` contém como referência de aprovação o texto ilustrativo "Referência real da aprovação". Ele não comprova aprovação por orientador ou comissão. O arquivo não foi alterado; é preciso substituí-lo por uma aprovação real antes da coleta definitiva.
- `config/default.yaml` passou a registrar `candidate_field_ids: [31, 26, 28]` e `development_field_ids: [17]`.
