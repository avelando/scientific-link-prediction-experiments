# Tarefa 2.1 — Amostragem, reconciliação e inferência

## Diagnóstico e implementação

A Tarefa 2 já congelava a taxonomia, executava consultas agrupadas com checkpoints e calculava indicadores individuais sobre um quadro SQLite reconciliado. A verificação confirmou três lacunas principais. A amostra individual dependia do censo local dos estratos. A conclusão da paginação não distinguia divergências dentro de uma consulta ou entre numeradores e denominadores. As proporções locais consolidadas apresentavam os pesos, mas a incerteza ficava limitada aos estratos e o plano financeiro se concentrava nas agregações.

- `characterization/api_sample.py` é o novo adaptador da amostragem por API. Ele usa a validação e deduplicação bibliográfica de `collection/acquire.py` e armazena publicações e checkpoints em SQLite.
- `characterization/study.py` distingue conclusão técnica, respostas reconciliadas e inconsistências, arquiva revisões e importa páginas compatíveis. `aggregates.py` define severidade e propaga células inválidas até resultados dependentes.
- `characterization/inference.py`, `publications.py` e `study_report.py` implementam estimação estratificada local, descrições remotas, cobertura semântica temporal e figuras com marcação de inconsistências.
- A CLI em `cli/field_study.py` recebeu `reuse`, `counts`, `sample`, `inconsistencies` e `recover`. Os modos `sample` local, `census` e `none` continuam disponíveis. O YAML principal usa `api_sample` para viabilidade operacional, com confiança de 95% e margem de 3 pontos percentuais no dimensionamento.
- A execução anterior, os resultados históricos e a taxonomia original foram preservados. A configuração mudou e a execução nova foi criada em `results/field-study-2013-2022-v2`. Os hashes da taxonomia antiga e da cópia são idênticos.

## Amostra direta

O plano usa a contagem agrupada reconciliada de cada área primária e ano. Para uma proporção com variância de pior caso, calcula-se `n0 = z² × 0,25 / margem²` e, para população finita N, `n = ceil(N × n0 / (N − 1 + n0))`, limitado a N. É uma regra de esforço amostral no modo remoto. Para censo local ela é dispensada.

O endpoint aceita até 10 mil resultados por amostra e até 100 por página. A execução usa paginação básica e uma semente determinística por estrato a partir da semente do projeto. A definição congelada inclui filtros, tamanho, semente e projeção. Cada página confirma em uma transação os IDs, documentos válidos, decisões de deduplicação, datas e próximo número de página. As perdas permanecem no relatório. Uma amostra que excede a restrição da API fica bloqueada com o tamanho planejado registrado. Uma retomada usa o mesmo desenho e preserva as páginas confirmadas. O catálogo pode mudar entre páginas. Uma definição incompatível exige outra execução para evitar combinar sorteios diferentes. [Limites atuais do OpenAlex](https://help.openalex.org/api/authentication/), [paginação](https://help.openalex.org/api/paging/), [documentação oficial anterior sobre amostragem paginada](https://github.com/ourresearch/openalex-docs/blob/main/how-to-use-the-api/get-lists-of-entities/sample-entity-lists.md).

A documentação descreve a seleção aleatória, mas não estabelece probabilidades individuais verificáveis para inferência populacional nesse fluxo. A amostra direta registra `inclusion_probability` ausente. Proporções, distribuições, pesos temáticos e coatribuição são descrições das publicações válidas observadas. Os campos de totais inferenciais e intervalos permanecem vazios. O desenho preserva os três métodos de atribuição temática da Tarefa 2 e mantém as contribuições para áreas secundárias separadas das áreas primárias do quadro.

## Reconciliação e populações

`inconsistencies` lista problemas por consulta. Partição com soma incompatível, ano fora do filtro e relações de subconjunto impossíveis bloqueiam os indicadores afetados. As células dependentes ficam ausentes com estado de inconsistência. Divergências entre ano declarado e filtro pela data de publicação recebem ressalva, pois os dois universos podem diferir legitimamente. O resultado passa a `completed_with_qualifications` quando os dados foram obtidos com ressalvas, `incomplete` quando faltam indicadores ou há bloqueios de consistência, `interrupted` quando a execução para por orçamento ou indisponibilidade temporária, e `failed` em falhas impeditivas. Zeros observados e zeros estruturais ficam separados de ausências e estimandos indefinidos.

`recover` arquiva os cursores, as páginas, as datas e o diagnóstico dos alvos, e reinicia somente as consultas selecionadas e seus aliases dependentes. Sem `--query`, seleciona consultas com inconsistência impeditiva ou falha registrada. Uma recuperação interrompida é retomada por `resume` usando a seleção persistida. A comparação entre populações registra o total atual, o quadro local quando disponível, a diferença absoluta e relativa, as perdas, os critérios e as datas. Igualdade numérica de contagens não estabelece igualdade dos quadros e a tabela assinala que esses universos ficam separados para inferência.

## Incerteza e cortes temporais

No modo local `sample`, a unidade é a publicação. Os estratos são independentes no desenho e cada publicação sorteada tem inclusão `n_h/N_h`. Totais Horvitz–Thompson somam `N_h × média_h`. Frações usam a razão do total estimado do numerador pelo total estimado de observações válidas. A variância do total soma `N_h² × (1 − n_h/N_h) × s²_h/n_h`. Para a razão, `s²_h` é calculada sobre o resíduo `y − R × indicador_válido` e a variância resultante é dividida pelo quadrado do denominador estimado. Os intervalos são aproximações normais no nível configurado, com limites naturais para proporções. Censos têm variância amostral zero. Estratos não censitários com uma observação, estimandos sem respostas válidas e variância observada nula podem produzir intervalo ausente. Não há imputação de não resposta, nem intervalos para quantis ou matrizes de associação.

A inferência cobre elegibilidade semântica, PDFs potenciais, referências, elegibilidade potencial para disrupção e médias de diversidade, incluindo entropia, número efetivo, peso externo e concentração. Os cortes de 2017–2018, 2019–2020 e 2021–2022 exibem, separadamente, histórico acumulado, janela preditora e emergência. Cada janela mantém `semantic_proxy`, `semantic_validated_estimate`, intervalos locais quando definidos e a fração descritiva no modo remoto. Janelas posteriores servem como calendário de observação. O volume das publicações posteriores não substitui citações focais, e maturação não implica mensurabilidade efetiva da disrupção.

## Planejamento medido

Foram recuperadas somente as **26 consultas anuais de enquadramento**, cobrindo **260 estratos** de 2013 a 2022. A soma das contagens agregadas é **54.125.967**. A correção finita resultou em **273.101 publicações planejadas**, de **936 a 1.067 por estrato**. O plano detalhado está em `results/field-study-2013-2022-v2/planned-usage.json`.

| Etapa restante | Páginas estimadas | Consumo estimado de franquia na consulta registrada |
| --- | ---: | ---: |
| Agregações restantes | 1.180 | US$ 0,1180 |
| Amostragem individual | 2.850 | US$ 0,2850 |
| Total | 4.030 | US$ 0,4030 |

A estimativa base adiciona uma verificação gratuita de saldo por página. São 8.060 chamadas previstas para a execução restante e uma consulta gratuita usada no próprio plano. A margem de erro de planejamento não é garantia de precisão para nenhum indicador remoto. O plano inclui um cenário conservador de retentativas a partir da configuração do cliente. A projeção das páginas já inclui título, resumo, referências, citações acumuladas e metadados de localizações. A cotação exclui novas consultas de citantes e downloads. Os valores em dólares expressam unidades de franquia ao preço consultado, não débitos financeiros. A política compartilhada preserva o modo gratuito e volta a verificar o saldo a cada tentativa. [Preços e consumo OpenAlex](https://help.openalex.org/access/example-costs/).

## Ordem de execução no PowerShell

```powershell
$Python = '.\.venv\Scripts\python.exe'
& $Python -m pip install -e '.[dev]'
& $Python -m pytest -o addopts='' -p no:cacheprovider

$Config = 'config/default.yaml'
$Old = 'results/field-study-2013-2022-v1'
$Run = 'results/field-study-2013-2022-v2'

& $Python -m slpe.cli.collect budget --config $Config
& $Python -m slpe.cli.field_study validate --config $Config

# Reutilize v2, que já contém a taxonomia e as contagens. Para separar outra configuração:
# & $Python -m slpe.cli.field_study reuse --config $Config --run 'results/field-study-v3' --from-run $Run
& $Python -m slpe.cli.field_study counts --config $Config --run $Run
& $Python -m slpe.cli.field_study plan --config $Config --run $Run --quote

& $Python -m slpe.cli.field_study acquire --config $Config --run $Run
& $Python -m slpe.cli.field_study status --config $Config --run $Run
& $Python -m slpe.cli.field_study inconsistencies --config $Config --run $Run
# Recupere um ID indicado no diagnóstico. Omita --query para recuperar os problemas impeditivos detectados.
# & $Python -m slpe.cli.field_study recover --config $Config --run $Run --query 'field/17/annual/semantic_proxy'
# & $Python -m slpe.cli.field_study resume --config $Config --run $Run

& $Python -m slpe.cli.field_study sample --config $Config --run $Run
# Após interrupção individual, repita sample com o mesmo diretório.
& $Python -m slpe.cli.field_study process --config $Config --run $Run
& $Python -m slpe.cli.field_study figures --config $Config --run $Run
& $Python -m slpe.cli.field_study verify --config $Config --run $Run
```

Para inferência populacional local, copie a configuração, use `individual_design: sample` ou `census`, crie outro diretório com `reuse` e forneça a bibliografia exaustiva reconciliada usando `process --bibliography CAMINHO.sqlite`. Para a análise exclusivamente agregada, use `individual_design: none`. O reaproveitamento compara definição e hash antes de copiar consultas. A origem e o diretório anterior continuam rastreáveis.

## Validação e limites

A suíte completa aprovou 159 testes no Windows com Python 3.13, incluindo 10 regressões novas, sem falhas ou testes omitidos. Os testes cobrem retomada remota, sementes, limite da API, perdas, duplicação, recuperação seletiva, contagens e pesos estratificados, ausência de inferência na API, propagação para janelas temporais e artefatos. A aquisição individual e o restante das agregações permanecem para a execução científica explícita. A seleção de áreas, a validação de PDFs e a mensuração integral da disrupção permanecem fora desta etapa.
