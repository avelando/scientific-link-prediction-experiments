# Tarefa 1 — Infraestrutura científica definitiva

Registro histórico da Tarefa 1. O [relatório da Tarefa 1.1](tarefa1_1_infraestrutura.md) contém os procedimentos atuais.

## Diagnóstico inicial

O repositório já tinha reconstrução de resumos, cliente OpenAlex com cache e retomada por cursor, separação básica entre histórico acumulado e janela recente, cálculo de Average Precision por degraus e tratamento de empates em top-K. Os testes originais cobriam também redes desconectadas e a diferença entre distância longa e ausência de caminho.

A enumeração restringia V(T) por frequência no histórico, enquanto o fallback amostrava todos os conceitos conhecidos. A rejeição aleatória com número finito de tentativas podia encurtar a amostra sem corrigir a probabilidade de inclusão. A enumeração materializava pares e todas as distâncias. A CLI obtinha uma nova amostra bibliográfica por ano e carregava o corpus de conceitos em memória. O treinamento supervisionado escolhia o corte anterior pela posição na lista. Esse procedimento só respeita a disponibilidade dos desfechos quando o horizonte desse corte já terminou.

A coleta histórica escrevia tabelas Parquet em partes, atualizava o cursor depois da escrita e deduplicava posteriormente em memória. A contagem do alvo refletia registros recuperados. A sobreposição entre paginação, retomada, OpenAlex ID e DOI não era explicitada naquele contador. O cliente não tinha controle financeiro para o fluxo definitivo, e os manifestos podiam ter hash de configuração nulo. Os comandos e caminhos com prefixo `pilot` eram a entrada principal para coleta bibliográfica.

## Alterações realizadas

### Aquisição e armazenamento

`collection/acquire.py` e `cli/collect.py` implementam aquisição exaustiva e por meta em um SQLite local. Cada transação grava os trabalhos válidos, aliases de OpenAlex ID para duplicatas de DOI, motivos contabilizados e cursor. Em caso de falha durante a escrita, a retomada pede novamente a página em andamento. Páginas confirmadas são ignoradas. Um bloqueio por banco impede coletores simultâneos sobre o mesmo checkpoint.

O modo exaustivo percorre os cursores sem meta documental. Compara registros recebidos com a primeira e a última contagem da fonte quando disponíveis e sinaliza repetição de IDs ou cursor. O modo por meta aceita exatamente uma entre `target`, `target_per_field`, `target_per_year` e `target_per_field_year`. Metas por área ou período aplicam o mesmo valor a cada estrato configurado. As consultas percorrem anos e campos em ordem estável, com trabalhos em ordem de publicação crescente. Uma meta assim é operacional e determinística. O comando `draw` fornece seleção probabilística separada sobre o quadro bibliográfico exaustivo reconciliado.

São obrigatórios OpenAlex ID, título, data consistente com o ano e área primária correspondente à consulta. Tipos, idiomas, referências e resumo mínimo são configuráveis. A aceitação bibliográfica pode dispensar resumo e referências. A elegibilidade semântica, registrada separadamente, exige resumo utilizável e aplica o filtro semântico de idiomas configurado. A primeira ocorrência válida de cada DOI é mantida com sua própria data e texto. Versões e localizações identificadas pela fonte são preservadas sem fundir conteúdo de registros distintos.

O acervo armazena a classificação temática, referências direcionadas, informações e localizações de acesso aberto, licenças, versões, URLs, indicadores de conteúdo hospedado e data de recuperação. O leitor de publicações usa registros normalizados e independentes da paginação, o que permite integrar a ingestão de um snapshot depois. Respostas de listagem podem truncar a lista de localizações de obras com muitas cópias. Consulte `locations_count` para identificar esses casos. [Atributos dos trabalhos](https://help.openalex.org/data/works/attributes/), [localizações](https://help.openalex.org/data/locations/), [snapshot](https://help.openalex.org/access/snapshot/).

### OpenAlex e orçamento

O cliente usa timeout configurável, tentativas limitadas, espera exponencial com jitter e `Retry-After`. O coletor usa HTTPS no endpoint oficial e páginas de até 100 trabalhos. Falhas permanentes, interrupções recuperáveis e esgotamento de orçamento produzem estados distintos. O modo gratuito verifica o custo de listagem, o saldo diário, o limite da conta e a ausência de pré-pago. A política suspende a coleta quando a verificação falha. O modo pago exige configuração explícita de tetos diário e por execução. O modo gratuito aceita tetos locais opcionais e um teto de requisições. As reservas persistidas estimam consumo. O campo de créditos retornado pelo servidor é registrado separadamente, quando presente. [Limites e custos](https://help.openalex.org/api/authentication/), [falhas e retomada](https://help.openalex.org/api/errors/).

### Protocolo temporal e candidatos

Para cada corte T, a CLI usa documentos entre o início observado e T para verificar novidade. A janela de extensão L contém os documentos da rede preditora. O intervalo (T, T + Δe] fornece os rótulos. O vocabulário elegível usa a frequência documental acumulada até T. Extração YAKE e normalização são locais a cada documento e versionadas, sem ajuste global ao corpus futuro. A reconstrução usa o estado atual dos metadados do OpenAlex e é declarada retrospectiva. “Inédita” significa primeira coocorrência no corpus e intervalo observados.

O índice de conceitos grava frequências e presença de arestas por ano. Documentos já processados são reutilizados ao ampliar a cobertura de um banco compatível. A seleção exclui todos os pares históricos de V(T), em ordem canônica. O censo usa iteradores e ordenação externa em SQLite. O modo `auto` considera número de pares, quantidade de passes de pontuação e espaço livre em disco. O modo explícito `exhaustive` pede o censo. A amostra `uniform` usa índices de pares sem reposição. `distance`, `community` e `distance_community` usam reservatórios por estrato com tamanho limitado. `retrospective` retém todos os positivos com certeza e amostra uniformemente os negativos. As probabilidades efetivas permanecem nos arquivos comprimidos de candidatos.

A avaliação registra atividade dos dois conceitos, isolamento, distância, componente, comunidade e cobertura por método. Os métodos estruturais preservam a convenção de escore zero para ausências, com indicação de cobertura e avaliação do subconjunto aplicável. A regressão logística inclui indicadores de ausência e recebe treinamento de uma amostra de corte anterior cujo desfecho já estava disponível. O horizonte futuro de disrupção entra na checagem temporal quando aplicável, com Δe + Δd. O grau e as frequências vêm exclusivamente da rede recente. A coleta guarda arestas de citação, sem usar contagens cumulativas atuais como preditores históricos.

Average Precision é calculada por degraus. Precision@K e Recall@K usam a esperança da ordem uniforme dentro de empates. A prevalência e o lift usam a mesma base que o ranking avaliado. Para amostras, os campos IPW estimam prevalência e AP com o inverso da inclusão. O ranking top-K continua restrito ao conjunto avaliado. Para o censo, as métricas se referem ao universo do corpus observado.

### Manifestos e arquivos

Novos arquivos incluem os exemplos de aquisição, os módulos `collection/acquire.py`, `concepts/history.py`, `eval/ranking_store.py`, as CLIs `collect` e `consolidate`, e os testes em `tests/test_definitive.py`. Foram revisados `run_linkpred.py`, `config.py`, `manifest.py`, o cliente OpenAlex, o gerador de candidatos, o grafo semântico, a representação de atributos supervisionados, `pyproject.toml` e o README. O novo fluxo grava artefatos em diretórios de execução próprios.

A configuração sanitizada é registrada e tem SHA-256 canônico. Arquivos e corpus recebem hashes incrementais. Os manifestos incluem horários, identificador da execução, status, Git, hash do código Python executado, versões, opções, cobertura, erros e artefatos. A consolidação usa `rankings.jsonl` e verifica seu hash e os identificadores de origem antes de gerar a tabela e, quando solicitado, as figuras de Average Precision. As dispersões entre sementes são desvios padrão amostrais dentro de uma execução.

O fluxo Parquet histórico mantém seu formato e o comando principal de avaliação agora usa o SQLite. Os dados existentes e os relatórios exploratórios permanecem nas localizações originais. A coleta nova constitui uma base bibliográfica separada.

## Testes

A suíte original foi executada no Windows com Python 3.13 e passou com 103 testes. A suíte atual passou com 121 testes e zero falhas. Foram acrescentados cenários sintéticos para universo, inclusão sem reposição, estratos, empates, IPW, temporalidade, cache, deduplicação, preservação de acesso aberto, metas, retomada, rollback, configuração financeira, manifestos e consolidação. As simulações usam o armazenamento real e respostas locais controladas.

## Comandos PowerShell

```powershell
$Python = '.\.venv\Scripts\python.exe'
& $Python -m pip install -e '.[dev]'
& $Python -m pytest -o addopts='' -p no:cacheprovider
& $Python -m slpe.cli.collect validate --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.collect validate --config config/acquisition-target.yaml
& $Python -m slpe.cli.run_linkpred --validate --config config/default.yaml --field 17
& $Python -m slpe.cli.collect run --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.collect run --config config/acquisition-target.yaml
& $Python -m slpe.cli.collect resume --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.collect status --config config/acquisition-exhaustive.yaml
& $Python -m slpe.cli.run_linkpred --config config/default.yaml --bibliography data/raw/bibliography.sqlite --field 17
$Run = Get-ChildItem 'results/linkpred' -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
& $Python -m slpe.cli.consolidate $Run.FullName --output results/linkpred-comparison.csv --plot-dir results/linkpred-figures
```

`status` consulta a contagem de válidos, progresso e recursos sem acesso à API. Os manifestos são gerados automaticamente durante coleta, avaliação e consolidação. Os exemplos usam uma área ilustrativa e devem receber a seleção científica definitiva.

## Pendências e limites

O teste incremental usou até 2.400 registros sintéticos e comparou o pico de alocação Python com uma entrada vinte vezes menor. A capacidade de 100 mil, 500 mil e 1 milhão de trabalhos ainda precisa de medição. Nenhuma coleta real ou avaliação científica foi iniciada nesta tarefa. O volume de memória da rede NetworkX, dos pares históricos elegíveis e dos desfechos positivos depende do vocabulário e da densidade. Estratificar por distâncias ou comunidades exige percorrer o universo uma vez. A execução exaustiva pode exceder o orçamento de tempo ou disco mesmo com ordenação externa.

O OpenAlex atualiza sua base durante a coleta. A reconciliação detecta diferenças observáveis de contagem e repetições. A representação histórica exata exigiria snapshots contemporâneos aos cortes. A deduplicação entre DOIs distintos depende de identificadores de versão confiáveis e fica aberta para definição metodológica. A disponibilidade temporal de classificações e revisões de texto, a escolha das áreas, a aquisição de PDFs, a estimação de disrupção, RAG e avaliação humana pertencem às próximas etapas.
