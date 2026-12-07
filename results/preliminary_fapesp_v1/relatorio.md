# Resultados preliminares para a proposta de doutorado (v1)

Gerado em 2026-12-07. Saídas em `results/preliminary_fapesp_v1/`. Os resultados anteriores (`results/preliminary_experiments/`, 154 arquivos) foram conferidos por SHA-256 e não mudaram.

Este relatório **não valida a hipótese central** do projeto. Nenhum modelo explicável foi avaliado e a disrupção não foi prevista.

## Dois avisos antes de usar qualquer número

1. **Os números preliminares anteriores não devem ser citados.** Cada corte avaliou só de 3 a 26 positivos (`insufficient_positives` nos manifestos). Os "lifts" de dezenas ou centenas vinham dessa amostra. A avaliação atual usa o universo inteiro de candidatos.
2. **O corpus principal não é representativo.** A coleta ordenou por data de publicação e parou na cota de 3.400 artigos por área e ano. Entre os artigos usados, 100% (31 e 26) e 99% (28) têm data 1º de janeiro, contra 6% a 35% na amostra aleatória local. Por isso há uma checagem na amostra aleatória (550 a 830 artigos por área e ano), que também é muito menor: composição e tamanho ficam confundidos.

## Protocolo

- Conceitos: YAKE, título e resumo, até 10 por artigo, n-gramas até 3 (índices existentes, sem nova extração nem consulta no corpus principal).
- Rede preditora: coocorrência nos 5 anos até o corte. Novidade: ausência de coocorrência desde 2013. Emergência: ano seguinte.
- Elegíveis: conceitos com pelo menos 3 documentos desde 2013. Todos os pares inéditos entre eles são avaliados.
- Empates: valor esperado dentro do grupo empatado. Referência aleatória: valor esperado analítico (AP ≈ prevalência).
- Mesmos parâmetros nas três áreas. Universo e positivos coincidem exatamente com a execução anterior nos 9 cortes.

Domínios planejados e justificativa: [`docs/decisao-dominios.md`](../../docs/decisao-dominios.md).

## Redes do corpus principal

| Área | Corte | Nós | Arestas | Grau médio | Componente gigante | Modularidade | Elegíveis | Pares candidatos | Emergentes | Prevalência (%) | Emergentes com vizinho comum |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Física e Astronomia | 2017→2018 | 121.727 | 715.019 | 11,7 | 0,912 | 0,73 | 6.659 | 22.121.951 | 4.597 | 0,0208 | 50% |
| Física e Astronomia | 2019→2020 | 122.044 | 715.120 | 11,7 | 0,908 | 0,73 | 9.584 | 45.845.118 | 5.834 | 0,0127 | 44% |
| Física e Astronomia | 2021→2022 | 122.385 | 714.761 | 11,7 | 0,902 | 0,73 | 12.404 | 76.813.890 | 6.337 | 0,0082 | 38% |
| Matemática | 2017→2018 | 106.205 | 684.390 | 12,9 | 0,948 | 0,63 | 7.688 | 29.470.088 | 8.470 | 0,0287 | 65% |
| Matemática | 2019→2020 | 108.146 | 690.107 | 12,8 | 0,946 | 0,64 | 10.978 | 60.127.272 | 9.326 | 0,0155 | 56% |
| Matemática | 2021→2022 | 108.978 | 691.853 | 12,7 | 0,947 | 0,64 | 14.069 | 98.787.370 | 11.006 | 0,0111 | 53% |
| Neurociência | 2017→2018 | 108.486 | 704.990 | 13,0 | 0,934 | 0,62 | 6.480 | 20.915.077 | 9.078 | 0,0434 | 74% |
| Neurociência | 2019→2020 | 107.917 | 702.056 | 13,0 | 0,931 | 0,62 | 9.163 | 41.853.935 | 10.331 | 0,0247 | 67% |
| Neurociência | 2021→2022 | 107.751 | 700.808 | 13,0 | 0,933 | 0,63 | 11.712 | 68.411.570 | 10.786 | 0,0158 | 62% |

## Comparação de métodos, corpus principal (todos os métodos e cortes)

### AP dividida pela prevalência

| Método | 31 2017 | 31 2019 | 31 2021 | 26 2017 | 26 2019 | 26 2021 | 28 2017 | 28 2019 | 28 2021 |
|---|---|---|---|---|---|---|---|---|---|
| Vizinhos comuns | 28,7 | 33,1 | 39,2 | 32,9 | 40,4 | 59,2 | 31,5 | 42,5 | 33,8 |
| Jaccard | 6,9 | 6,4 | 8,7 | 5,2 | 5,0 | 6,1 | 3,4 | 3,4 | 3,6 |
| Adamic-Adar | 34,7 | 39,2 | 48,0 | 38,9 | 48,0 | 69,8 | 36,3 | 49,2 | 40,5 |
| Alocação de recursos | 23,9 | 24,7 | 26,1 | 27,1 | 28,4 | 36,9 | 25,6 | 33,1 | 26,5 |
| Ligação preferencial | 12,2 | 13,7 | 16,5 | 17,6 | 22,3 | 30,5 | 21,8 | 34,7 | 28,3 |
| Popularidade | 10,8 | 12,3 | 15,1 | 16,0 | 20,8 | 29,0 | 19,7 | 31,9 | 26,0 |

### Average Precision

| Método | 31 2017 | 31 2019 | 31 2021 | 26 2017 | 26 2019 | 26 2021 | 28 2017 | 28 2019 | 28 2021 |
|---|---|---|---|---|---|---|---|---|---|
| Vizinhos comuns | 0,0060 | 0,0042 | 0,0032 | 0,0094 | 0,0063 | 0,0066 | 0,0137 | 0,0105 | 0,0053 |
| Jaccard | 0,0014 | 0,0008 | 0,0007 | 0,0015 | 0,0008 | 0,0007 | 0,0015 | 0,0009 | 0,0006 |
| Adamic-Adar | 0,0072 | 0,0050 | 0,0040 | 0,0112 | 0,0074 | 0,0078 | 0,0158 | 0,0122 | 0,0064 |
| Alocação de recursos | 0,0050 | 0,0031 | 0,0022 | 0,0078 | 0,0044 | 0,0041 | 0,0111 | 0,0082 | 0,0042 |
| Ligação preferencial | 0,0025 | 0,0017 | 0,0014 | 0,0051 | 0,0035 | 0,0034 | 0,0095 | 0,0086 | 0,0045 |
| Popularidade | 0,0022 | 0,0016 | 0,0012 | 0,0046 | 0,0032 | 0,0032 | 0,0086 | 0,0079 | 0,0041 |

### Precision@100

| Método | 31 2017 | 31 2019 | 31 2021 | 26 2017 | 26 2019 | 26 2021 | 28 2017 | 28 2019 | 28 2021 |
|---|---|---|---|---|---|---|---|---|---|
| Vizinhos comuns | 0,090 | 0,090 | 0,123 | 0,147 | 0,079 | 0,120 | 0,145 | 0,177 | 0,060 |
| Jaccard | 0,010 | 0,000 | 0,020 | 0,010 | 0,000 | 0,000 | 0,000 | 0,010 | 0,000 |
| Adamic-Adar | 0,080 | 0,080 | 0,140 | 0,150 | 0,070 | 0,140 | 0,130 | 0,170 | 0,050 |
| Alocação de recursos | 0,040 | 0,030 | 0,045 | 0,100 | 0,050 | 0,060 | 0,150 | 0,110 | 0,040 |
| Ligação preferencial | 0,020 | 0,020 | 0,010 | 0,090 | 0,090 | 0,040 | 0,040 | 0,120 | 0,010 |
| Popularidade | 0,010 | 0,020 | 0,010 | 0,080 | 0,066 | 0,020 | 0,030 | 0,110 | 0,010 |

### Recall@1000

| Método | 31 2017 | 31 2019 | 31 2021 | 26 2017 | 26 2019 | 26 2021 | 28 2017 | 28 2019 | 28 2021 |
|---|---|---|---|---|---|---|---|---|---|
| Vizinhos comuns | 0,0133 | 0,0087 | 0,0096 | 0,0106 | 0,0087 | 0,0080 | 0,0113 | 0,0111 | 0,0054 |
| Jaccard | 0,0013 | 0,0002 | 0,0006 | 0,0008 | 0,0002 | 0,0002 | 0,0001 | 0,0002 | 0,0000 |
| Adamic-Adar | 0,0154 | 0,0081 | 0,0098 | 0,0110 | 0,0088 | 0,0087 | 0,0126 | 0,0113 | 0,0054 |
| Alocação de recursos | 0,0102 | 0,0045 | 0,0046 | 0,0076 | 0,0054 | 0,0047 | 0,0117 | 0,0085 | 0,0045 |
| Ligação preferencial | 0,0041 | 0,0029 | 0,0016 | 0,0055 | 0,0044 | 0,0030 | 0,0069 | 0,0077 | 0,0030 |
| Popularidade | 0,0022 | 0,0026 | 0,0016 | 0,0040 | 0,0042 | 0,0028 | 0,0064 | 0,0068 | 0,0029 |

P@10, P@50, P@500, P@1000, os demais Recall@K, os empates em cada K e a razão contra popularidade e ligação preferencial estão em `tabelas/metricas_completas.csv`. A AP absoluta é baixa e o Recall@1000 fica perto de 1%.

## Sensibilidade ao corpus: AP dividida pela prevalência na amostra aleatória

| Método | 31 2017 | 31 2019 | 31 2021 | 26 2017 | 26 2019 | 26 2021 | 28 2017 | 28 2019 | 28 2021 |
|---|---|---|---|---|---|---|---|---|---|
| Vizinhos comuns | 11,0 | 8,0 | 7,5 | 10,0 | 5,1 | 16,5 | 5,0 | 7,7 | 10,1 |
| Jaccard | 2,1 | 2,0 | 2,2 | 2,5 | 2,5 | 3,2 | 1,9 | 2,4 | 2,4 |
| Adamic-Adar | 12,4 | 11,0 | 9,6 | 11,3 | 5,8 | 23,9 | 6,2 | 10,0 | 13,2 |
| Alocação de recursos | 9,4 | 7,1 | 5,7 | 7,3 | 4,6 | 15,1 | 5,0 | 7,6 | 6,8 |
| Ligação preferencial | 28,2 | 9,9 | 15,5 | 12,7 | 8,2 | 9,2 | 7,7 | 10,9 | 12,3 |
| Popularidade | 26,0 | 9,6 | 15,2 | 13,1 | 7,7 | 8,2 | 6,9 | 10,4 | 11,5 |

| Comparação por AP (cortes em que vale) | Corpus principal | Amostra aleatória |
|---|---|---|
| Método acima do acaso (método × corte) | 54/54 | 54/54 |
| Adamic-Adar > vizinhos comuns | 9/9 | 9/9 |
| Adamic-Adar > alocação de recursos | 9/9 | 9/9 |
| Jaccard é o pior método | 9/9 | 9/9 |
| **Adamic-Adar > popularidade** | **9/9** | **3/9** |

A vantagem sobre a popularidade **depende do corpus** e não pode ser afirmada.

## Distância na rede preditora

As classes separam distância 2 a 5, acima de 5, componentes distintos e conceito ausente da rede. Fração de pares à distância 2:

| Corpus | Pares que emergiram | Pares que não emergiram (amostra de 2.000 por corte) |
|---|---|---|
| principal | 38% a 74% | 2% a 17% |
| amostra aleatória | 25% a 52% | 3% a 14% |

## Figuras

Cada figura tem PDF vetorial e PNG (320 dpi) em `figuras/`.

- `rede_semantica_{31,26,28}_2017_2018`: (a) rede 2013–2017; (b) conexões de 2018, mesmo layout, calculado só com a rede histórica. Subgrafo: 40 conceitos elegíveis mais frequentes, todos rotulados; 3 arestas históricas mais pesadas por nó. "Prevista" = no top-1000 do Adamic-Adar no universo completo, método fixado antes de ver as métricas desta execução.
- `ap_relativa`, `ap_absoluta`, `precision_100`, `recall_1000`, `distancia_pares`, `sensibilidade_corpus`, `disrupcao_piloto`.

| Área | Emergentes entre os 40 nós | Também no top-1000 |
|---|---|---|
| Física e Astronomia | 9 | 3 |
| Matemática | 25 | 11 |
| Neurociência | 23 | 18 |

Os 40 conceitos mais frequentes não são representativos da rede. Os rótulos mostram ruído de extração: termos genéricos ("context", "background", "group"), variantes do mesmo termo ("alzheimer disease" e "alzheimer s disease"), fragmentos ("spectrum disorder") e erro de singularização ("higg boson"). Pares que compartilham uma palavra são 5% a 11% dos emergentes e 0% a 13% dos acertos no top-1000; isso não mede sinônimos nem termos genéricos.

## Piloto de disrupção

Corte 2017→2018, 50 conexões sorteadas por área e todas as publicações de 2018 do corpus que as materializam. Citantes de qualquer área e tipo, 2018 a 2021 (horizonte de 3 anos; 5 anos, até 2023, também calculado).

DI_l = (N_i − N_j^l) / (N_i + N_j^l + N_k); a variante noR retira N_k (chamado N_R em parte da literatura). DI1 é o índice original. N_j^l exige pelo menos l referências em comum. Definições conferidas em Bornmann et al. (arXiv:1911.08775, figura 1).

| Corpus | Conexões | Publicações | Quatro índices calculáveis* | Mais de 100 referências (só noR) | Sem referências no OpenAlex |
|---|---|---|---|---|---|
| principal | 150 | 148 | 113 | 5 | 30 |
| amostra aleatória | 150 | 123 | 102 | 6 | 15 |

\* Um índice noR fica indefinido quando não há citante classificável, mesmo com a publicação medida.

| Corpus | Índice | Publicações com valor | Conexões com rótulo válido | Mediana | Valores > 0 |
|---|---|---|---|---|---|
| principal | DI1 (original) | 113/148 | 115/150 | -0,0008 | 17% |
| principal | DI5 | 113/148 | 115/150 | 0,0000 | 35% |
| principal | DI1noR | 106/148 | 108/150 | -0,7303 | 18% |
| principal | DI5noR | 95/148 | 97/150 | -0,2727 | 42% |
| amostra aleatória | DI1 (original) | 102/123 | 123/150 | -0,0008 | 11% |
| amostra aleatória | DI5 | 102/123 | 123/150 | 0,0000 | 30% |
| amostra aleatória | DI1noR | 89/123 | 105/150 | -0,7500 | 12% |
| amostra aleatória | DI5noR | 83/123 | 98/150 | -0,5000 | 37% |

- Rótulo de conexão: mediana das publicações que a materializam, exigindo todas. Quase todas as conexões têm uma única publicação, então o rótulo é, na prática, o índice de um artigo.
- Recuperação incompleta, referências desconhecidas ou N_k não contável ficam vazios, nunca zero.
- N_k é a contagem de citantes da união das referências, menos o próprio artigo focal e os citantes comuns. Em 6 casos conferidos referência a referência, N_k e N_j coincidiram (`disrupcao/auditoria_nk.csv`).
- Cerca de metade das publicações medidas tem menos de 5 citantes. Nelas os índices noR se concentram em −1 e 1.
- DI1 se concentra perto de zero porque N_k domina. A correlação de postos entre DI1 e DI1noR ou DI5 é de 0,50 a 0,65; entre 3 e 5 anos, cerca de 0,9.
- Custo: cerca de 1.300 requisições de listagem, aproximadamente US$ 0,07 da franquia diária gratuita, mais a auditoria. Cache persistente: uma nova execução reaproveita as respostas.

## O que é defensável na seção de resultados preliminares

### Validado (verificado computacionalmente, dentro do escopo declarado)

- O pipeline temporal funciona de ponta a ponta em três áreas e três cortes, com avaliação exata de 21 a 99 milhões de pares por corte em um computador de 8 GB.
- Pares que emergem estão mais frequentemente à distância 2 que pares que não emergem, nos 9 cortes e nos dois corpora.
- Os seis métodos ficam acima do acaso nos dois corpora; Jaccard é o pior; Adamic-Adar supera vizinhos comuns e alocação de recursos conforme a tabela acima.
- A mensuração de disrupção é viável na franquia gratuita, com cobertura e casos não mensuráveis registrados.

Redação sugerida: "Em amostras exploratórias de três áreas, índices topológicos simples ordenaram pares de conceitos futuros acima do acaso, com precisão absoluta baixa; a vantagem sobre a popularidade dos conceitos variou com a composição do corpus. Um piloto indicou a viabilidade de obter rótulos de disrupção para a maior parte das publicações amostradas."

### Exploratório (apresentar só com ressalva)

- Magnitudes de AP, P@K e lift, e a comparação entre áreas (prevalência e composição diferem).
- Vantagem do Adamic-Adar sobre a popularidade.
- Características das redes (dependem da extração de conceitos e da amostra).
- Distribuições de DI1, DI5, DI1noR e DI5noR e diferenças entre áreas.
- Figuras de subgrafo, como ilustração do método e não como evidência.

### Limitações

- Corpus principal concentrado em 1º de janeiro; amostra aleatória pequena. "Inédito" significa inédito no corpus amostrado, não na literatura.
- Metadados, resumos e classificação de área são os atuais do OpenAlex, não os da época do corte.
- Conceitos sem validação humana nem unificação de variantes.
- Uma única amostra por corpus; não há intervalos de confiança nem testes de significância. Os cortes não são independentes.
- Listas de referências do OpenAlex podem estar incompletas; publicações sem referências ficam sem medida e podem não ser aleatórias entre áreas.
- As pontuações individuais exportadas cobrem todos os emergentes, uma amostra uniforme de 2.000 não emergentes (probabilidade de inclusão registrada) e o top-100 de cada método, não o universo inteiro.

### Não executado

- Coleta de um corpus representativo de 100 mil artigos (amostragem aleatória por área e ano). É o passo que mais fortaleceria a proposta.
- Regressão logística, node2vec, redes neurais em grafos e qualquer análise de explicabilidade.
- Previsão da disrupção; disrupção nos cortes 2019 e 2021.
- Incerteza (reamostragem), validação de conceitos e sensibilidade à janela histórica.
- Experimentos no domínio de desenvolvimento (17) nesta etapa.
- Aprovação formal dos domínios.

## Correções de código

- Distâncias: caminhos acima do limite, componentes distintos e conceito ausente agora são classes separadas; antes, a distância 5 e "acima do limite" eram somadas em "5+" (`slpe.pairs.candidates.distance_class`).
- Amostragem alternativa (`sample_candidate_pairs`): mesmo conjunto elegível e limite de distância da enumeração, positivos mantidos com probabilidade 1, negativos estratificados por distância e comunidade, com estrato e probabilidade de inclusão. Ela percorre o universo em Python e não foi usada nesta execução, que é exaustiva.
- `config/default.yaml` ainda traz a amostragem uniforme de 50.000 pares da execução antiga (`link_prediction.evaluation`). Não use essa configuração para novos resultados.

## Reprodução

```powershell
.venv\Scripts\python.exe -m slpe.cli.fapesp_linkpred
.venv\Scripts\python.exe -m slpe.cli.fapesp_sample_index
.venv\Scripts\python.exe -m slpe.cli.fapesp_linkpred --source results/preliminary_fapesp_v1/amostra_aleatoria/indices --output results/preliminary_fapesp_v1/amostra_aleatoria
.venv\Scripts\python.exe -m slpe.cli.fapesp_disruption
.venv\Scripts\python.exe -m slpe.cli.fapesp_disruption --source results/preliminary_fapesp_v1/amostra_aleatoria --database results/field-study-2013-2022-v2/api-samples.sqlite
.venv\Scripts\python.exe -m slpe.cli.fapesp_figures
```

Cortes já concluídos são pulados (`--overwrite` refaz). As tabelas `sobreposicao_lexical.csv` e `disrupcao/auditoria_nk.csv` vêm de verificações pontuais feitas fora desses comandos.

Por corte, em `linkpred/<área>/<ano>/`: `rede.graphml.gz`, `rede_nos.csv.gz`, `rede_arestas.csv.gz`, `conexoes_emergentes.csv.gz`, `pontuacoes_individuais.csv.gz`, `ranking_topo.csv`, `metricas.csv`, `manifest.json`.

Testes: 214 aprovados e 1 falha em `tests/test_documents_definitive.py::test_source_policy_and_dedup_do_not_use_secrets_or_bulk_arxiv` (política de fontes de documentos, código não alterado nesta etapa).
