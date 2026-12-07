# scientific-link-prediction-experiments

Infrastructure for **Explainable Prediction of Emerging Scientific Connections and Estimation of Bibliometric Disruption**, a PhD project by A. R. de Sousa at ICMC/USP.

The workflow acquires OpenAlex metadata into an incremental bibliography, builds a separate semantic index, and evaluates link predictions at configured historical cuts. The [technical report](docs/tarefa1_infraestrutura.md) describes the scientific protocol, storage, audit findings and validation. The [Tarefa 1.1 report](docs/tarefa1_1_infraestrutura.md) documents the current CLI, finance policy and resource limits.

## Install and test on Windows

```powershell
Set-Location 'C:\Users\avela\Desktop\scientific-link-prediction-experiments'
py -m venv .venv
$Python = '.\.venv\Scripts\python.exe'
& $Python -m pip install -e '.[dev]'
& $Python -m pytest
```

Use an existing virtual environment if available. Install `.[dev,embed]` if you configure the optional `node2vec` method. For cursor collection, make `OPENALEX_API_KEY` available in the environment. The collector also reads the existing `.env`.

## Bibliography

Set the selected fields, years and eligibility rules in the example YAML files before collecting. The examples use field 17 as an illustration. The target example specifies a quota for each field and year. The database and budget settings are independent of historical artifacts.

```powershell
& $Python -m slpe.cli.collect validate --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.collect validate --config config/acquisition-target.yaml
& $Python -m slpe.cli.collect run --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.collect run --config config/acquisition-target.yaml
& $Python -m slpe.cli.collect run --config config/acquisition-semantic.yaml
& $Python -m slpe.cli.collect budget --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.collect status --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.collect status --config config/acquisition-exhaustive.yaml --inconsistent
& $Python -m slpe.cli.collect recover --config config/acquisition-exhaustive.yaml --stratum 17:2020
& $Python -m slpe.cli.collect resume --config config/acquisition-exhaustive.yaml
```

`status` reads the SQLite file offline. It reports valid unique works, semantic eligibility, per-stratum pages and coverage, decisions, the latest acquisition status, and cumulative estimated API use. Each acquisition invocation writes a manifest under `results/`. To expand an exhaustive period, edit its year bounds and use `extend` with the same file and other acquisition criteria. Subsequent interruptions can use `resume` with the extended settings.

The shared free-only policy verifies live account limits, prepaid balance and endpoint prices before each metered attempt, including retries. Documented free singleton requests and the quota lookup can proceed independently. A missing or ambiguous quota suspends collection. Request ceilings count the quota lookups as well. Metered requests from project commands are serialized through a local per-user budget ledger. [OpenAlex authentication and limits](https://help.openalex.org/api/authentication/), [cursor paging](https://help.openalex.org/api/paging/).

For a probability sample, draw uniformly from the reconciled exhaustive database. Use `--by-field-year` for separate samples in each field–year. The JSONL records the inclusion probability for every selected work.

```powershell
& $Python -m slpe.cli.collect draw --config config/acquisition-exhaustive.yaml --size 1000 --seed 2026 --by-field-year --output bibliography-sample.jsonl
```

## Definitive OpenAlex field characterization

The default plan uses the frozen OpenAlex taxonomy and direct, descriptive field–year samples. The aggregate workflow measures production, semantics, references, open access, and temporal coverage. A reconciled local bibliography remains available for design-based estimates or a census.

```powershell
$Config = 'config/default.yaml'
$Study = 'results/field-study-2013-2022-v2'
& $Python -m slpe.cli.field_study validate --config $Config
# v2 already reuses the previous taxonomy and holds the annual frame counts.
& $Python -m slpe.cli.field_study counts --config $Config --run $Study
& $Python -m slpe.cli.field_study plan --config $Config --run $Study --quote
& $Python -m slpe.cli.field_study acquire --config $Config --run $Study
& $Python -m slpe.cli.field_study status --config $Config --run $Study
& $Python -m slpe.cli.field_study inconsistencies --config $Config --run $Study
& $Python -m slpe.cli.field_study sample --config $Config --run $Study
& $Python -m slpe.cli.field_study process --config $Config --run $Study
& $Python -m slpe.cli.field_study figures --config $Config --run $Study
& $Python -m slpe.cli.field_study verify --config $Config --run $Study
```

Remote records supply descriptive indicators with unidentified inclusion probabilities. For local population inference, select `sample` or `census` and pass a compatible reconciled SQLite bibliography to `process --bibliography`. Use `recover` for inconsistent aggregate queries and `resume` after an aggregate interruption. The [Task 2.1 technical report](docs/tarefa2_1_caracterizacao.md) documents the measured plan, methods and complete PowerShell workflow.

## Temporal evaluation

Set the history, predictor window, emergence horizon, method list and evaluation options in `config/default.yaml`. The requested field needs collected coverage from the configured history start through the latest emergence window. All methods for a cut use the same candidate IDs and labels.

```powershell
& $Python -m slpe.cli.run_linkpred --validate --config config/default.yaml --field 17
& $Python -m slpe.cli.run_linkpred --plan --config config/default.yaml --bibliography data/raw/bibliography.sqlite --field 17
& $Python -m slpe.cli.run_linkpred --config config/default.yaml --bibliography data/raw/bibliography.sqlite --field 17
$Run = Get-ChildItem 'results/linkpred' -Directory | Where-Object {
  $Manifest = Get-Content (Join-Path $_.FullName 'manifest.json') -Raw | ConvertFrom-Json
  $Manifest.run_name -eq 'link_prediction' -and $Manifest.status -eq 'completed'
} | Sort-Object LastWriteTime -Descending | Select-Object -First 1
& $Python -m slpe.cli.consolidate $Run.FullName --output results/linkpred-comparison.csv --plot-dir results/linkpred-figures
```

For an operational candidate ranking without future labels, add `--operational CUT` with a configured cut name. The `concepts` section controls extraction. The `training`, `evaluation` and `operational` policies in `link_prediction` control separate candidate draws.

Each evaluation run writes `rankings.jsonl`, compressed candidate tables and a manifest to its own directory. Consolidation verifies provenance and file integrity before generating the comparison table. The evaluation reports Average Precision, top-K metrics, prevalence, lift and method coverage. For probability samples, the inverse-inclusion estimates and sample top-K metrics have separate fields.

Historical field-characterization, PDF viability and Parquet workflows remain available for their existing artifacts. New bibliographic acquisition and evaluation use the commands above. A future PDF workflow can use the preserved licenses, document versions and OpenAlex-supplied locations.

## Tarefa 3: validação e seleção científica de domínios

A seleção local usa a caracterização auditada e avalia alternativas para dois, três e quatro domínios. O [guia da Tarefa 3](docs/tarefa3_selecao.md) contém os comandos PowerShell, os critérios configuráveis e os resultados científicos.

## Tarefa 4 — Aquisição bibliográfica definitiva

O [guia da aquisição definitiva](docs/tarefa4_aquisicao_definitiva.md) reúne a validação da seleção congelada, o planejamento offline e os comandos PowerShell para a coleta gratuita e retomável.

## Tarefa 5 — Textos completos

O [guia documental](docs/tarefa5_textos_completos.md) reúne as políticas por fonte, o plano offline e os comandos PowerShell da aquisição, extração e verificação.

## Experimento preliminar nas áreas 31, 26 e 28

A delimitação usa a área do tópico primário. Os conceitos vêm de títulos e resumos por YAKE. O banco de caracterização é uma amostra descritiva com probabilidades de inclusão documental desconhecidas. A seleção de Física e Astronomia, Matemática e Neurociência continua proposta. A aprovação da aquisição definitiva segue o protocolo da Tarefa 4.

No PowerShell, a partir da raiz do repositório, use o ambiente existente ou crie um ambiente com a versão de Python indicada em `.venv/pyvenv.cfg`.

```powershell
py -3.13 -m venv .venv
$Python = '.\.venv\Scripts\python.exe'
& $Python -m pip install -r requirements.lock.txt
& $Python -m pip install --no-deps -e .
& $Python -m pytest
```

A execução local pode começar imediatamente com o banco amostral existente. O primeiro comando reproduz a escala de 3.000 artigos. O segundo usa até 1.000 artigos por área e ano. Para o mesmo banco, semente e regras, o conjunto menor é um prefixo do maior em cada estrato.

```powershell
$Python = '.\.venv\Scripts\python.exe'
$Sample = 'results/field-study-2013-2022-v2/api-samples.sqlite'
& $Python -m slpe.cli.preliminary_experiments --database $Sample --per-year 100
& $Python -m slpe.cli.preliminary_experiments --database $Sample --scale development
$Scale = 'results/preliminary_experiments/development-100'
& $Python -m slpe.cli.preliminary_figures $Scale
& $Python -m slpe.cli.preliminary_history $Scale --database $Sample
```

As tabelas `*.metrics.csv` distinguem o ranking de uma amostra probabilística do censo de pares no corpus observado. A AP usa grupos de pontuação empatados. As métricas em K calculam os acertos esperados no empate de fronteira. Para os exemplos, o desempate é lexicográfico. O CSV de auditoria histórica indica qual publicação anterior invalida cada associação positiva avaliada. O estudo mantém os denominadores e métricas originais.

Para a aquisição exploratória, configure a chave pessoal em `.env`, conforme `.env.example`, ou use a variável de ambiente na sessão. O código lê a chave sem incluí-la nos arquivos YAML. O trecho abaixo permite digitá-la sem eco no terminal.

```powershell
$secret = Read-Host 'Chave OpenAlex' -AsSecureString
$env:OPENALEX_API_KEY = [System.Net.NetworkCredential]::new('', $secret).Password
$Config = 'config/preliminary-acquisition.yaml'
& $Python -m slpe.cli.collect validate --config $Config
& $Python -m slpe.cli.collect budget --config $Config
& $Python -m slpe.cli.collect run --config $Config
& $Python -m slpe.cli.collect status --config $Config
& $Python -m slpe.cli.collect resume --config $Config
```

O coletor verifica a conta antes de cada listagem, reserva seu custo no livro compartilhado e persiste cada página com seu cursor. A configuração exploratória limita o consumo agregado a US$ 0,80 equivalentes por dia UTC e exige saldo pré-pago zero. O comando de retomada usa o mesmo arquivo após a renovação da franquia. O manifesto de cada execução registra tentativas, reservas e créditos informados pelo provedor. A configuração consulta artigos por área primária e ano, com páginas de 100 registros.

Para acompanhar a escala maior conforme a bibliografia cresce, escolha um diretório de saída por instantâneo da base. O modo `main` seleciona até 10.000 artigos por área e ano, e `full` usa todos os elegíveis no banco fornecido. Ambos exigem ao menos um elegível em cada estrato da área avaliada. O total efetivo está em `publications.csv`.

```powershell
$Pages = 'results/preliminary_bibliography/works.sqlite'
$Corpus = 'results/preliminary_bibliography/analysis.sqlite'
& $Python -m slpe.cli.preliminary_reconcile $Pages $Sample --output $Corpus
& $Python -m slpe.cli.preliminary_history $Scale --database $Corpus
& $Python -m slpe.cli.preliminary_experiments --database $Corpus --scale main --output results/preliminary-expanded
& $Python -m slpe.cli.preliminary_figures results/preliminary-expanded/main-10000
& $Python -m slpe.cli.preliminary_experiments --database $Corpus --scale full --output results/preliminary-full
```

O piloto documental sorteia até 100 publicações bibliográficas por área e ano, incluindo aquelas sem resumo ou localização autorizada. A execução medida usou duas por estrato. `status.json` apresenta os denominadores, os estados por área e ano, as tentativas, os formatos e o número de trabalhos com texto elegível. O inventário utiliza uma fila limitada por lote. O comando `run` preenche e processa lotes sucessivos. Repeti-lo permite retomar o processamento.

```powershell
& $Python -m slpe.cli.preliminary_documents inventory --database $Sample
& $Python -m slpe.cli.preliminary_documents run --database $Sample --per-year 2
& $Python -m slpe.cli.preliminary_documents status --database $Sample --per-year 2
& $Python -m slpe.cli.preliminary_documents run --database $Sample
# Após avaliar o piloto, aquisição progressiva sobre o banco indicado
& $Python -m slpe.cli.preliminary_documents run --database $Corpus --scale all
```

A política ativa está em `config/document_sources.yaml`. O comando documental exige evidência de licença por item. As datas de publicação bibliográfica e de disponibilidade verificável de cada versão têm significados distintos para a recuperação de evidências históricas.

Para um teste de uma página seguido da retomada, acrescente `--max-requests 3` aos comandos bibliográficos `run` e `resume`. O código de saída 2 com a mensagem `Configured request limit reached` indica a interrupção prevista após preservar o cursor. O banco reconciliado dá preferência à primeira fonte em caso de duplicata. A tabela `provenance` conserva os conflitos e o identificador canônico. Esse banco tem finalidade analítica e nunca substitui o checkpoint da coleta.
