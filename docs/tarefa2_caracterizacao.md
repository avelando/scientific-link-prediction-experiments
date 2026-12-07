# Tarefa 2 — Caracterização científica do OpenAlex

Registro histórico. A [Tarefa 2.1](tarefa2_1_caracterizacao.md) contém os modos e comandos vigentes.

## Escopo e diagnóstico

A caracterização anterior já consultava volumes anuais por área primária, filtrava tipo e resumo, distinguia referências indexadas de disrupção e calculava entropia de subáreas. Os comandos históricos e seus resultados foram preservados. Os pontos ausentes eram o congelamento integral da taxonomia, uma base comum para comparar atribuições, indicadores por publicação com desenho de inclusão conhecido, auditoria por página e integração das sete dimensões em um único fluxo. A Tarefa 2 usa os checkpoints, a bibliografia SQLite, a reconstrução de resumos, o cliente e o orçamento compartilhado existentes. Nenhum domínio é escolhido por esta análise.

Os novos módulos são `characterization/study.py`, `aggregates.py`, `publications.py` e `study_report.py`. A entrada `cli/field_study.py` é acessível também como `slpe-field-study` após instalação editável. A configuração fica em `config/default.yaml`. A aquisição existente ganhou a projeção opcional `include_characterization_metadata`, que guarda `cited_by_count` em bases novas. Bases existentes continuam compatíveis com a configuração original e podem ser reutilizadas. Quando não guardaram citações acumuladas por publicação, os indicadores individuais correspondentes ficam ausentes. Essa situação dispensa refazer a coleta para produzir os demais indicadores. Foram acrescentados testes de integração em `tests/test_field_study.py`.

## Taxonomia, cobertura e proveniência

O comando `taxonomy` percorre os endpoints de domínios, áreas, subáreas e tópicos. A taxonomia congelada contém IDs, nomes, ancestrais, problemas de integridade, comparação opcional com versão anterior, intervalo de recuperação e hash de conteúdo. A quantidade de campos vem das respostas. Uma diferença em relação à referência de 26 campos é registrada e as categorias adicionais permanecem disponíveis. IDs duplicados impedem concluir a aquisição da página. Hierarquias inexistentes, contraditórias ou com nomes conflitantes permanecem identificadas. As classificações inválidas são excluídas das atribuições por artigo.

A área primária define a partição da API. A participação anual usa a população classificada nos campos selecionados, obtida pela mesma consulta global por ano. O arquivo de classificação global distingue sem área, sem correspondência com a taxonomia congelada e áreas reconhecidas fora da seleção. A documentação do OpenAlex registra mudanças recentes na posição hierárquica de tópicos. Sua classificação contemporânea não estabelece quais metadados estavam disponíveis na data histórica do artigo. [Hierarquia OpenAlex](https://help.openalex.org/data/aboutness/), [tópicos e mudanças](https://help.openalex.org/data/topics/).

Cada diretório `--run` é uma aquisição independente. Consultas, parâmetros, páginas, contagens e datas são registrados em `queries.sqlite`. A retomada conserva páginas validadas e continua do cursor pendente. O cache HTTP global fica desativado para essas etapas. Quando uma partição agrupada não soma a contagem do provedor ou o total muda entre páginas, aquela resposta fica indisponível para inferência e a divergência entra em `indicator_coverage`. Uma aquisição que atravessa vários dias pode observar mudanças do OpenAlex. Para atualizar dados ou trocar o desenho da caracterização, use outro diretório. [Agrupamentos](https://help.openalex.org/api/grouping/), [paginação](https://help.openalex.org/api/paging/).

## Indicadores, populações e denominadores

| Dimensão | Resultados e interpretação |
| --- | --- |
| Produção | Contagens anuais de todos os tipos por área primária, participação na partição classificada, crescimento absoluto e relativo e CAGR entre extremos. O crescimento relativo usa o volume anterior, e o CAGR exige volume inicial positivo e pelo menos dois anos. Há séries independentes para `article`, `article\|conference-paper`, artigos com fonte primária `journal` e trabalhos com tipo ou fonte de conferência. Os dois indicadores de conferência podem se sobrepor. [Tipos de trabalhos](https://help.openalex.org/data/work-types/), [tipos de fontes](https://help.openalex.org/data/sources/attributes/) |
| Cobertura documental | `bibliographic_proxy` conta os tipos e filtros de referência configurados no OpenAlex. Resumo, idioma, potencial semântico, referências e acesso aberto agregados usam esse universo filtrado como denominador. O corpus local valida título utilizável, reconstrução, comprimento e idioma declarado, e registra motivos de inelegibilidade. A língua textual não é validada por novo classificador. |
| Cobertura bibliométrica | Referências e citações acumuladas maiores que zero são indicadores retrospectivos da API, acompanhados dos complementos quando as contagens reconciliam. As distribuições locais incluem média, desvio, mediana, quartis e caudas. Referências indexadas podem omitir referências reais. Citações acumuladas não medem o horizonte fixo. [Referências e citações](https://help.openalex.org/data/works/citations/) |
| Acesso aberto | A API fornece status e cobertura agregados. O processamento local distingue melhor localização aberta, fonte primária, alternativas, múltiplas cópias, licenças, versões, hospedagem e truncamento. A classificação por representante considera primeiro a melhor localização com PDF externo. PDF e TEI hospedados pelo OpenAlex permanecem separados. URL externa em localização aberta indica potencial. Permissão de coleta automatizada, reutilização textual e PDF verificado ficam ausentes. [Localizações](https://help.openalex.org/data/locations/), [acesso aberto](https://help.openalex.org/data/works/open-access/), [conteúdo](https://help.openalex.org/access/fulltext/) |
| Estrutura temática | Subáreas cadastradas vêm da taxonomia. Subáreas presentes e sua distribuição anual vêm de agrupamentos primários reconciliados. Tópicos e scores vêm dos registros analisados. Frequências de tópicos associados podem somar mais que o número de trabalhos. Entropia e concentração usam pesos normalizados dentro da distribuição indicada. |
| Diversidade | O universo local classificado suporta atribuição primária, uniforme e ponderada, dominância, empates, concordância, discordância, entropia, número efetivo de áreas, concentração e peso externo. A atribuição fracionária total usa pesos de inclusão de todos os estratos analisados. |
| Viabilidade | O histórico acumulado, a janela preditora e a emergência são separados para os cortes de 2017, 2019 e 2021. As janelas posteriores registram cobertura de anos disponíveis. A maturação de 3 e 5 anos usa a data de referência e o limite de publicação correspondente. `potentially_disruption_eligible` conta coorte madura com referências indexadas. Citantes distintos no horizonte e mensurabilidade efetiva não foram adquiridos. O escopo de citações futuras deverá incluir trabalhos de fora do campo focal. |

`field_summary` reúne as dimensões sem normalização composta ou ranking de áreas. `field_year_statistics`, `field_distributions`, `field_temporal_coverage` e `field_disruption_eligibility` mantêm as granularidades originais. A análise de sensibilidade inclui tipo e fonte de conferências, corpus bibliográfico versus semântico, taxas gerais versus apenas abertas, três cortes, horizontes de maturação e três limiares iniciais de peso externo.

## Adaptação de Brito, Silva e Amancio

Foi preservado o mapeamento ascendente de temas para áreas amplas e a distribuição da massa de cada publicação. O artigo usa subáreas MAG, divide a contribuição por seus ancestrais amplos e, em seguida, soma os pesos das publicações para classificar autores. Aqui o OpenAlex fornece um campo ancestral por tópico e a publicação é a unidade final. A classificação primária é a do tópico primário validado na taxonomia congelada. Nenhuma etapa agrega autores ou usa suas citações para selecioná-los. [Brito et al. (2023)](https://doi.org/10.1007/s11192-023-04669-7).

Para tópicos válidos distintos, o método uniforme soma `1 / |T(p)|` por campo. O ponderado soma scores positivos por campo e divide pela sua soma. Duplicatas são reduzidas ao maior score válido do mesmo tópico. Scores inválidos, fora de [0,1], ausentes ou iguais a zero não recebem massa ponderada. O caso sem massa positiva usa a distribuição uniforme somente se houver tópicos válidos, com registro de fallback. Esses pesos operacionais representam relevância relativa. Empates são registrados antes de calcular concordância. Só entram no denominador de concordância publicações com área primária válida e dominante única.

A entropia usa logaritmo natural. O número efetivo é `exp(H)`. São registrados `H/log(k)` para as áreas associadas, `H/log(K)` para o total possível na taxonomia, o maior peso, `sum(w²)` e seu complemento. Uma única área tem entropia zero e número efetivo um. O peso externo é `1 − w(primária)` se houver peso válido nessa área. A matriz de coatribuição é simétrica, com massa da presença conjunta e normalização de Jaccard. A matriz de transferência é condicionada à área primária e normalizada pela massa da linha. Ambas descrevem atribuição temática.

## Desenho individual e planejamento

O modo `sample` sorteia sem reposição dentro de cada estrato área primária–ano de uma bibliografia exaustiva reconciliada. `census` examina todo o quadro e `none` restringe a execução aos indicadores agregados. A configuração inicial usa variabilidade de pior caso `p(1-p)=0,25`, confiança de 95% e margem de 5 pontos percentuais. O tamanho vem da fórmula normal para proporções com correção finita. O registro de amostragem contém IDs, sementes, população, probabilidade `n/N` e data de recuperação. A contribuição é ponderada por `N/n`. Razões agregadas usam totais Horvitz–Thompson de valores observados e denominadores válidos. Registramos não resposta sem imputação. Os intervalos Wilson por estrato usam os respondentes e não aplicam correção finita no intervalo. Razões combinadas, quantis, entropias e matrizes não recebem intervalos IID por conveniência. Os histogramas de medidas fracionárias usam resolução 0,001.

A documentação atual descreve amostragem com semente no OpenAlex. O fluxo usa sorteio local com probabilidade demonstrável, sem atribuir igualdade de inclusão a um mecanismo remoto insuficientemente especificado. Consultas de agregação evitam recuperar milhões de metadados apenas para volumes, idioma, referências ou acesso aberto. Uma base local compatível é a primeira fonte para indicadores individuais. Se não existir e for necessário obter todos os campos, o snapshot aberto reduz chamadas API e melhora a consistência da fonte, mas exige armazenamento, transferência, filtragem e integração local. Essa importação ainda não é automatizada. A API pode preencher um quadro local compatível com o coletor existente, mediante execução explícita e planejamento prévio. [Receitas da API](https://help.openalex.org/how-to/api-recipes/), [snapshot do OpenAlex](https://help.openalex.org/access/snapshot/).

`plan --quote` usa a consulta gratuita de franquia e os preços vigentes para estimar o orçamento e o número de dias. O plano diferencia páginas agregadas, checagens de orçamento e a eventual aquisição bibliográfica individual. A área, os estratos, os grupos, as páginas vazias e as retentativas influenciam a contagem efetiva. O consumo real observado está nos manifestos de aquisição. O orçamento é gratuito por padrão e pode renovar em dias diferentes. Uma estimativa de armazenamento para toda a bibliografia fica indisponível enquanto não houver medida representativa de bytes por registro. A execução só consultou a taxonomia e a franquia. A aquisição de publicações, os PDFs e os resultados quantitativos das áreas permanecem previstos para execução posterior. [Franquias](https://help.openalex.org/api/authentication/), [preços](https://help.openalex.org/access/example-costs/).

O plano registrado durante a implementação contém 1.310 indicadores consultáveis, correspondentes a 1.206 consultas agregadas distintas estimadas após a reutilização de respostas idênticas. A uma página por consulta, a estimativa é **1.206 páginas agregadas e 1.206 verificações de orçamento**, além da consulta gratuita do próprio planejamento. O consumo estimado é **US$ 0,1206 da franquia verificada**, sem retentativas ou páginas adicionais. O congelamento da taxonomia consumiu 51 créditos medidos pelo provedor. As previsões excluem a eventual construção do quadro de publicações.

## Execução no PowerShell

```powershell
$Python = '.\.venv\Scripts\python.exe'
& $Python -m pip install -e '.[dev]'
& $Python -m pytest -o addopts='' -p no:cacheprovider

$Config = 'config/default.yaml'
$Run = 'results/field-study-2013-2022-v1'
& $Python -m slpe.cli.collect budget --config $Config
& $Python -m slpe.cli.field_study validate --config $Config
& $Python -m slpe.cli.field_study taxonomy --config $Config --run $Run
& $Python -m slpe.cli.field_study plan --config $Config --run $Run --quote
& $Python -m slpe.cli.field_study acquire --config $Config --run $Run
& $Python -m slpe.cli.field_study status --config $Config --run $Run
& $Python -m slpe.cli.field_study resume --config $Config --run $Run

$Bibliography = 'data/raw/bibliography.sqlite'
& $Python -m slpe.cli.field_study process --config $Config --run $Run --bibliography $Bibliography
& $Python -m slpe.cli.field_study figures --config $Config --run $Run
& $Python -m slpe.cli.field_study verify --config $Config --run $Run
```

Interrupções na etapa de taxonomia podem ser retomadas com o próprio comando `taxonomy`. Para registrar diferenças, use `taxonomy --previous-taxonomy CAMINHO` com um novo diretório. A opção `plan --write-acquisition-config CAMINHO.yaml` gera uma configuração para o quadro exaustivo com os campos congelados. Isso apenas escreve o YAML. O coletor `slpe.cli.collect` pode ser usado depois com esse arquivo. Para processar agregados sem quadro local, omita `--bibliography`. O manifesto registra os indicadores individuais pendentes. Para um desenho exclusivamente agregado, configure `field_study.individual_design: none` antes de criar o diretório.

As tabelas podem sair em CSV e Parquet. Figuras PDF e PNG a 300 dpi são derivadas das tabelas verificadas, com fontes, unidades e valores ausentes indicados. Correspondem às famílias implementadas e são produzidas conforme a cobertura disponível. `verify` checa os hashes das tabelas, da taxonomia, do diário de consultas, da configuração e das figuras. Reexecuções de `process` devem ser seguidas da regeneração das figuras correspondentes.

## Validação e pendências

A suíte completa passou com **149 testes**, incluindo 10 novos, sem falhas ou testes omitidos. A execução ocorreu em Windows, Python 3.13 e pytest 9.2.0. Os testes cobrem hierarquia, paginação, interrupção, retomada, divergências, configurações congeladas, volume, pesos, maturação, associação temática, incerteza por estrato, PDFs potenciais, CSV, Parquet, figuras, manifestos e adulteração de artefatos. Os dados sintéticos usados nesses testes não são resultados científicos. A taxonomia real foi congelada em 28 de novembro de 2026. Foram observados 4 domínios, 26 áreas, 252 subáreas e 4.516 tópicos, sem inconsistências hierárquicas detectadas. Os SHA-256 da taxonomia e do diário foram conferidos contra o manifesto. Os indicadores quantitativos das áreas ainda aguardam a aquisição definitiva. Também permanecem pendentes a integração completa do snapshot, a mensuração de citações no horizonte e a avaliação jurídica ou técnica da aquisição de PDFs. A seleção multicritério dos domínios pertence à Tarefa 3.
