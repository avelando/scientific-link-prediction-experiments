# Tarefa 1.1 — Infraestrutura científica

## Diagnóstico e alterações

A Tarefa 1 já separava janelas temporais, usava o mesmo universo de pares em avaliações exaustivas e amostradas, preservava probabilidades de inclusão, escrevia resultados estruturados e retomava a aquisição por cursor. A auditoria confirmou metas contadas apenas por validade bibliográfica, treinamento derivado da amostra de avaliação, limites amostrais fixos, configuração YAKE duplicada, estratos esgotados sem mecanismo de recuperação e comandos históricos fora do controle financeiro. Também foram encontrados um caminho HTTP independente para downloads OpenAlex e contadores de orçamento reiniciados no modo por ano da amostragem de qualidade.

- **Aquisição.** `collection/acquire.py`, `collection/collector.py`, `cli/collect.py` e o novo exemplo `config/acquisition-semantic.yaml` registram e perseguem metas por finalidade. A bibliografia SQLite preserva seus identificadores e a comparação com o plano anterior. Bancos da Tarefa 1 ganham as tabelas auxiliares quando abertos por um comando de escrita compatível.
- **Previsão.** `linkpred/planning.py` e `cli/run_linkpred.py` separam os desenhos e planejam recursos. `concepts/extract.py`, `concepts/history.py`, `pairs/candidates.py`, `eval/ranking_store.py`, `linkpred/supervised.py` e `cli/consolidate.py` aplicam configurações, compactam pares, distinguem métricas indefinidas e preservam a consolidação por execução.
- **Acesso ao OpenAlex.** `openalex/budget.py` acrescenta autorização compartilhada, aplicada por `openalex/client.py` e `config.py`. Foram ajustados os limites de página nos fluxos de caracterização, ponderação, qualidade e coleta histórica. O adaptador de PDFs históricos preserva o acesso aos editores e repositórios e bloqueia destinos OpenAlex diretos ou por redirecionamento.
- **Documentação.** README, matriz de rastreabilidade, exemplos YAML e este relatório foram atualizados. O relatório científico preliminar solicitado para remoção e suas referências ativas foram removidos. CSVs, manifestos, figuras, bases e demais resultados anteriores foram preservados.

## Aquisição e reconciliação

Em `acquisition.targets`, `bibliography` e `semantic` aceitam um inteiro global ou um mapa de um único escopo com chave `global`, `field`, `year` ou `field_year`. Uma cota estratificada aplica o mesmo valor separadamente a cada grupo. Ambos os objetivos podem coexistir e usar escopos diferentes. O comando mantém registros bibliograficamente válidos sem resumo e continua até cumprir as duas metas aplicáveis ou detectar falta de cobertura. As chaves antigas `target`, `target_per_field`, `target_per_year` e `target_per_field_year` continuam aceitas para metas bibliográficas. Declarações incompatíveis geram erro. O modo exaustivo percorre os resultados sem cota documental.

`status` mostra recuperados, válidos únicos, elegíveis semânticos, motivos de inelegibilidade, referências utilizáveis, PDFs potenciais, duplicação, rejeições, metas e déficits. Essas categorias se sobrepõem. Uma referência válida basta para a contagem de disponibilidade bibliométrica básica. A disponibilidade efetiva de texto completo permanece fora deste fluxo.

`recover` aceita um ou mais `--stratum CAMPO:ANO`, anos por `--year` ou todos os estratos problemáticos sem seletor. Uma falha temporária com cursor íntegro retoma a página. Uma divergência que requer nova varredura arquiva os contadores e reinicia apenas o cursor daquele estrato. O SQLite mantém o conjunto de trabalhos aceitos e registra os IDs vistos durante a tentativa. Repetições dentro da nova varredura, diferenças da contagem da fonte e IDs aceitos que desapareceram da nova visão permanecem auditáveis. Registros existentes conservam os metadados originais e novos registros recebem a data de recuperação. Mutações de classificação, remoções e mesclagens do OpenAlex podem produzir os mesmos sintomas. Uma reconciliação bem-sucedida se refere à janela da consulta, com a consistência observável das contagens e IDs.

## Controle financeiro

A política padrão usa o endpoint HTTPS oficial, cabeçalho de autenticação, preços vivos para listagem e busca e verificação conservadora antes de cada tentativa tarifável. Singletões identificados e consulta de orçamento são gratuitos segundo o catálogo atual. O fluxo bloqueia operações com classificação ambígua, rotas de sincronização por assinatura e downloads diretos de conteúdo OpenAlex. Verificações de saldo entram no limite de requisições. Cada tentativa tarifável faz reserva local, inclusive em retries. A consulta de saldo descarta a chave que o provedor pode reenviar. [Autenticação e franquias OpenAlex](https://help.openalex.org/api/authentication/), [preços por operação](https://help.openalex.org/access/example-costs/).

Os comandos ativos de aquisição, caracterização, contagens, consulta de campos e tópicos, qualidade, ponderação e descoberta bibliográfica histórica usam o mesmo cliente. Configure `openalex.budget` para esses comandos. A coleta aceita também `acquisition.budget`. O modo pago exige `free_only: false` e tetos explícitos diário e por execução. Um SQLite no perfil local do usuário coordena as reservas e impede dois processos do projeto de enviar simultaneamente operações tarifáveis sob o mesmo perfil. Se um comando declara um teto diário, o teto registrado vale nesse perfil até a virada UTC. Reservas conservadoras são distintas dos créditos informados pelo provedor. Consultas externas, outras máquinas ou mudanças de plano durante a operação estão fora dessa coordenação.

## Desenhos científicos e configuração

`concepts` é a fonte de parâmetros de extração. Aceita YAKE, limite por documento, n-grama, idioma, deduplicação, normalização `v1` e comprimento mínimo. O limiar de frequência na janela histórica é separado. As antigas chaves `link_prediction.top_k` e `link_prediction.ngram` são lidas como compatibilidade quando concordam com a declaração nova. O índice inclui a configuração efetiva, a versão do YAKE, o código e a identidade da bibliografia. A nova representação de pesos anuais tem uma identidade de cache própria.

- **Treinamento.** Sorteio independente da avaliação por corte, uniforme, estratificado ou retrospectivo com retenção de positivos. O modelo só é aplicado após o final do horizonte de emergência de seu corte de treinamento. O manifesto registra classes no universo, na amostra e após ponderação. Se faltar uma classe, o corte registra modelo não treinável.
- **Avaliação.** Censo, amostra uniforme, por distância, comunidade ou ambas, e desenho condicionado aos desfechos. AP e recall ficam nulos quando não há positivos. A insuficiência de positivos é registrada por grupo. No desenho enriquecido, AP bruta e top-K descrevem a amostra e os campos IPW apresentam estimativas separadas. O censo e o tratamento de empates têm a mesma definição da Tarefa 1.
- **Operacional.** `--operational CORTE` produz um ranking dos candidatos até aquele corte sem buscar os desfechos desse ranking. O modelo pode usar cortes anteriores com desfechos disponíveis. A saída operacional contém escores e pares, sem rótulos futuros. Os metadados disponíveis podem ter sido recuperados depois do corte histórico.

O tamanho usa uma opção explícita ou o planejamento por prevalência declarada ou observada em cortes anteriores cujo horizonte terminou. Para desenhar uma amostra, o sistema pode escolher o maior entre o número que alcança uma quantidade **esperada** de positivos e a aproximação de tamanho para uma margem de erro de prevalência, com correção de população finita. Esses cálculos aproximam uma amostra aleatória simples. A precisão de Average Precision, Precision@K ou Recall@K depende também da distribuição de escores, do desenho e da quantidade de positivos efetivamente observada. Tetos ou pressupostos ausentes geram diagnóstico em vez de inferência de precisão.

## Recursos

Sejam D documentos, K conceitos por documento, V conceitos distintos, E arestas recentes, H pares históricos bloqueados, U pares candidatos, P positivos observados, S pares selecionados e M passes de pontuação incluindo sementes. A indexação processa até O(DK²) atualizações em SQLite. A rede ocupa O(V + E) em memória, com pesos agregados no banco. O bloqueio usa H inteiros de 64 bits em ordem canônica. O censo percorre O(U + H) pares, além do custo de atributos, da pontuação e da ordenação. O sorteio uniforme mapeia posições em O(S log H). A estratificação percorre o universo e mantém reservatórios por estrato. Os positivos ainda ocupam O(P) e têm proteção explícita. Distâncias armazenam uma busca por origem de cada vez. Redes densas ainda podem tornar caras as buscas na janela preditora. Rankings ocupam O(SM) em disco, com ordenação externa. Ajuste supervisionado e embeddings usam memória adicional dependente do tamanho da amostra, da rede e do número de sementes.

`--plan` constrói ou reaproveita o índice local e mostra documentos, vocabulário, arestas, universo, operações, estimativa de RAM e espaço de disco para cada corte. Ele não precisa dos desfechos do último corte. O orçamento e a memória são estimativas conservadoras com base nessas estruturas, e o tempo é medido separadamente. `work_budget`, `maximum_memory_mb`, `minimum_free_disk_mb`, `batch_size` e `time_limit_seconds` governam a execução. O limite de tempo é cooperativo entre lotes. Em modo automático, a inviabilidade do censo pode levar a uma amostra documentada. Um pedido de censo que excede os tetos falha explicitamente. O corpus e as regras de novidade são preservados. Um arquivo de candidatos só assume o nome final após completar o corte.

## Comandos PowerShell

```powershell
$Python = '.\.venv\Scripts\python.exe'
& $Python -m pip install -e '.[dev]'
& $Python -m pytest -o addopts='' -p no:cacheprovider

$Ext = 'config/acquisition-exhaustive.yaml'
$Bib = 'config/acquisition-target.yaml'
$Sem = 'config/acquisition-semantic.yaml'
& $Python -m slpe.cli.collect validate --config $Ext
& $Python -m slpe.cli.collect validate --config $Bib
& $Python -m slpe.cli.collect validate --config $Sem
& $Python -m slpe.cli.collect budget --config $Ext
& $Python -m slpe.cli.collect status --config $Ext
& $Python -m slpe.cli.collect run --config $Ext
& $Python -m slpe.cli.collect run --config $Bib
& $Python -m slpe.cli.collect run --config $Sem
& $Python -m slpe.cli.collect resume --config $Ext
& $Python -m slpe.cli.collect status --config $Ext --inconsistent
& $Python -m slpe.cli.collect recover --config $Ext --stratum 17:2020

$Eval = 'config/default.yaml'
$Db = 'data/raw/bibliography.sqlite'
& $Python -m slpe.cli.run_linkpred --validate --config $Eval --field 17
& $Python -m slpe.cli.run_linkpred --plan --config $Eval --field 17 --bibliography $Db
& $Python -m slpe.cli.run_linkpred --config $Eval --field 17 --bibliography $Db
$Run = Get-ChildItem 'results/linkpred' -Directory | Where-Object {
  $Manifest = Get-Content (Join-Path $_.FullName 'manifest.json') -Raw | ConvertFrom-Json
  $Manifest.run_name -eq 'link_prediction' -and $Manifest.status -eq 'completed'
} | Sort-Object LastWriteTime -Descending | Select-Object -First 1
& $Python -m slpe.cli.consolidate $Run.FullName --output results/linkpred-comparison.csv --plot-dir results/linkpred-figures
```

Edite os blocos `evaluation`, `training` e `operational` de `link_prediction` para configurar os desenhos. Use `--operational` com um nome presente em `temporal.cuts` para gerar seleção operacional. Os comandos de rede mostram sua forma de uso e não foram utilizados para aquisição real nesta tarefa.

## Verificação e pendências

A suíte anterior tinha 121 testes. A execução final passou com 139 testes, incluindo 18 novos cenários, sem falhas ou testes omitidos. A validação foi executada em Windows, Python 3.13 e pytest 9.2.0. Os novos cenários exercitam objetivos combinados, déficit e retomada, reconciliação seletiva, mudanças na população da fonte, desfechos operacionais, cache de conceitos, desenho adaptativo, limites de recursos, rotas financeiras e concorrência. O teste sintético final ingere 100.000 publicações em 1.000 páginas, verifica as contagens, a integridade do cursor e o estado final. A ingestão levou 9,00 segundos e gerou 113.176.576 bytes em SQLite nesse ambiente. A suíte usa transporte simulado e armazenamento local.

A escala validada é de ingestão técnica. Extração YAKE e avaliação científica sobre 100.000 documentos semanticamente elegíveis ainda exigem medição. Corpos reais muito densos e múltiplas sementes podem exceder RAM ou tempo. A política de quota foi exercitada com respostas simuladas e conferida na documentação oficial. A caracterização definitiva, a seleção de domínios, a coleta real de grande volume, a aquisição efetiva de PDFs, a disrupção e o RAG ficam para as etapas correspondentes.
