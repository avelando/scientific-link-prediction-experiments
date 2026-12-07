# Tarefa 4 — Aquisição bibliográfica definitiva

## Escopo e situação da execução

A configuração `config/acquisition-definitive.yaml` deriva a área ancestral do tópico primário, o tipo `article`, o período de 2013–2022, os cortes e as regras semânticas do artefato de seleção congelada. Física e Astronomia (31) é o domínio principal. Matemática (26) e Neurociência (28) são complementares. As três áreas e os 30 estratos contam para a completude mesmo quando a ordem de processamento ou os estratos escolhidos para uma sessão forem diferentes.

As referências cruzadas, a taxonomia e os hashes da seleção e da caracterização foram verificados. O registro congelado contém a expressão ilustrativa `Referência real da aprovação`. O comando `record-approval` grava um suplemento vinculado ao hash desse registro e ao escopo. Use identificadores ou referências documentais verdadeiros, um para a decisão do pesquisador e outro para a do orientador. O sistema registra essas referências declaradas pelo operador. A verificação do conteúdo da decisão cabe ao usuário. Mudanças de áreas, tipos, idiomas ou critérios exigem outra seleção congelada. O artefato histórico permanece disponível para auditoria.

A coleta se encerra pela exaustão reconciliada dos estratos. A meta de 100 mil documentos semanticamente elegíveis por área orienta a verificação de disponibilidade. Títulos, data, tipo, tópico primário e ID válidos delimitam a aceitação bibliográfica. A elegibilidade semântica acrescenta resumo reconstruível, sem colisões ou posições inválidas, inglês e pelo menos 20 tokens. Referências e URLs são indicadores separados.

## Planejamento atualizado

O [plano local](../results/definitive-bibliography-2013-2022/acquisition-plan.json) inclui as 30 contagens por área e ano, filtros, datas de recuperação, cenários condicionais e estimativas. As referências históricas somam 1.325.725 em Física e Astronomia, 815.157 em Matemática e 625.043 em Neurociência. O catálogo pode alterar esses totais e a varredura compara o total inicial, os mínimos e máximos observados em páginas e os IDs efetivamente retornados.

- A 100 itens por página, são **27.676 listagens** e uma verificação de orçamento por tentativa. Com uma cotação inicial, o cenário base tem **55.353 chamadas**. Um cenário com uma página terminal adicional por estrato tem **55.413 chamadas**, incluindo a cotação. A primeira sessão não pressupõe disponibilidade da franquia diária inteira.
- O cenário base consome **US$ 2,7676 da franquia**, ou **US$ 2,7706** com as páginas terminais adicionais. A tarifa de listagem e a franquia nominal consultadas na documentação são US$ 0,10 por mil chamadas e US$ 1 por dia de chave verificada. Três franquias integrais bastariam no cenário base. Retentativas das verificações e das listagens são contabilizadas separadamente no teto conservador do plano. O padrão autoriza somente requisições cobertas pela franquia atestada e suspende a execução diante de termos ausentes ou incompatíveis. Confirme o saldo real de sua conta antes de iniciar. [Tarifas do OpenAlex](https://help.openalex.org/access/example-costs/) · [Autenticação e franquia](https://help.openalex.org/api/authentication/).
- O SQLite observado da amostra tem 2.216.235.008 bytes para 273.042 registros. A extrapolação base é **22,45 GB**, com cenários de **28,06 GB** e **33,68 GB** para cargas por registro maiores. O plano sugere cerca de **38,68 GB livres**, incluindo a reserva configurada de 5 GB. O uso real depende dos resumos, índices, localizações e do log transacional. Extração de conceitos, redes, exportações volumosas e PDFs exigirão orçamento de disco próprio.
- O banco original da caracterização contém **31.617 candidatos compatíveis** nos três domínios, distribuídos em 10.587, 10.534 e 10.496 na ordem acima. O índice importado contém identificadores, DOI, data de recuperação e hashes das versões, com vínculo ao SHA-256 do banco original. A importação é transacional e idempotente e apenas a varredura pode incorporar registros ao corpus definitivo. Os estados da comparação distinguem igualdade dos campos comuns, alteração, mudança de quadro, correspondência por DOI com outro ID e publicação nova. Cada versão incompatível do mesmo ID ou colisão material fica rastreável. As páginas da varredura ainda são necessárias.
- O cenário intermediário da Tarefa 3 projeta aproximadamente 1.755.072 documentos semanticamente elegíveis e 1.347.135 caminhos externos potenciais de PDF. São cenários condicionais ao rendimento amostral. A consolidação compara os três cenários à cobertura observada no período focal quando houver dados reconciliados.

## Operação e rastreabilidade

O SQLite do coletor mantém os checkpoints por página, um índice único do ID, DOI normalizado, aliases e transações WAL. A camada definitiva acrescenta diário por tentativa, índices dos candidatos anteriores, versões divergentes, indicadores incrementais e atividade da execução. Depois de um cursor inválido, `recover` reabre somente os estratos selecionados e preserva as tentativas e os metadados já confirmados. Uma interrupção com cursor utilizável retoma do checkpoint. Uma contagem instável em qualquer página, IDs repetidos ou sem identidade verificável, ausência de contagem e conflitos de identidade permanecem explícitos. DOIs iguais com divergência de título, tipo, ano ou área ficam retidos para auditoria, sem associação automática de alias. A distribuição da base ao longo de vários dias impede tratá-la como snapshot global.

As listagens usam a paginação por cursor e 100 resultados por página por padrão. A política financeira compartilhada consulta as condições ao vivo e mantém o tráfego sequencial. O campo de orçamento durante a execução representa o último estado informado antes de uma tentativa tarifada. A velocidade e o tempo restante são aproximados em tempo ativo. O tempo até a renovação da franquia fica separado. O comando `status` abre somente uma conexão de leitura, sem acessar o OpenAlex. Ele retorna JSON com o estado de cada estrato, as condições registradas e a estimativa de trabalho restante. Quando houver dados suficientes, o coletor estima o disco necessário pelo tamanho observado do SQLite e do WAL. O piso configurado é verificado antes de cada página. [Paginação por cursor do OpenAlex](https://help.openalex.org/api/paging/).

A projeção conserva o índice invertido, a forma reconstruída para os consumidores existentes, o tópico primário, tópicos secundários e scores, referências e identificadores. O timestamp de recuperação acompanha o total acumulado de citações. O histórico de features deve usar relações datadas admissíveis no corte. `best_oa_location`, `primary_location`, `locations`, `locations_count`, `has_content` e `content_urls` são preservados, com sinalização quando a lista observada de localizações é menor que a declarada. As URLs externas abertas e os indicadores do serviço de conteúdo do OpenAlex são registrados separadamente. A autoria e o vínculo institucional podem ser incluídos por decisão operacional antes da inicialização da base. O padrão evita esse custo porque os experimentos focais usam publicações, conceitos e citações. O sinalizador de truncamento de autores é armazenado quando a projeção opcional é ativada. [Atributos de trabalhos](https://help.openalex.org/data/works/attributes/) · [Projeção de campos](https://help.openalex.org/api/selecting-fields/).

A exportação JSONL ou JSONL compactado é incremental e usa os mesmos IDs do banco. É possível recortar áreas e anos, aplicar o filtro semântico ou exigir referências e indicação de URL externa. `consolidate` gera resumos de cobertura, motivos, cortes e comparação com projeções. O manifesto registra o hash lógico dos metadados, o estado dos estratos e os hashes das tabelas. `verify` executa as verificações do SQLite, checkpoints, diários, cobertura e aliases. Sessões individuais gravam manifestos separados com o uso observado da API.

## Cortes e futuras extensões

As janelas preditoras de cinco anos são 2013–2017, 2015–2019 e 2017–2021, com emergência em 2018, 2020 e 2022. O histórico acumulado se inicia em 2013 no escopo focal. Uma extensão retroativa dependerá de revisão e aprovação versionadas e poderá ser adicionada ao mesmo banco por `extend`. A expansão aplica o mesmo escopo bibliográfico e conserva as janelas originais para comparação. Para analisar a sensibilidade à truncagem do histórico, calcule em etapa posterior a novidade sob os dois inícios de observação.

A coorte de 2022 completa a observação calendárica conservadora de três anos em dezembro de 2025 e de cinco anos em dezembro de 2027. Para modelos supervisionados, fixe a coorte de treino de modo que seus rótulos estejam disponíveis antes do corte de avaliação e reserve uma coorte posterior de avaliação com seguimento completo. A aquisição de citantes focais e de referências permanece uma etapa separada e pode abranger outras áreas. Ampliar somente os trabalhos focais após 2022 não substitui a recuperação de citantes.

## Comandos no Windows PowerShell

Executar a partir do repositório. A sessão deve receber `OPENALEX_API_KEY` pelo procedimento seguro já usado pelo usuário. O fluxo definitivo lê a variável de processo e dispensa a leitura de `.env`.

```powershell
Set-Location "$env:USERPROFILE\Desktop\scientific-link-prediction-experiments"
if (-not (Test-Path .\.venv\Scripts\python.exe)) { py -3.13 -m venv .venv }
$Python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $Python -m pip install -e '.[dev]'
& $Python -m pytest
$Config = 'config/acquisition-definitive.yaml'
& $Python -m slpe.cli.collect definitive validate --config $Config
& $Python -m slpe.cli.collect definitive plan --config $Config
& $Python -m slpe.cli.collect definitive disk --config $Config
& $Python -m slpe.cli.collect definitive status --config $Config

# Só depois que as decisões existirem, registre as duas referências documentais.
$UserReference = Read-Host 'Referência da decisão do pesquisador'
$AdvisorReference = Read-Host 'Referência da decisão do orientador'
& $Python -m slpe.cli.collect definitive record-approval --config $Config --user-reference $UserReference --advisor-reference $AdvisorReference
& $Python -m slpe.cli.collect definitive validate --config $Config

# Verifique a conta autenticada e gere a edição do plano com a cotação atual.
& $Python -m slpe.cli.collect definitive budget --config $Config
& $Python -m slpe.cli.collect definitive plan --config $Config --live-budget

# Início explícito pelo pesquisador. Omitir --field inclui todas as áreas da seleção.
& $Python -m slpe.cli.collect definitive run --config $Config --field 31
# Consulte status em outro terminal. Interrompa o coletor em sua própria janela com Ctrl+C.
& $Python -m slpe.cli.collect definitive status --config $Config
& $Python -m slpe.cli.collect definitive resume --config $Config --order 31 26 28

# Após inspeção, recupere um estrato problemático. O exemplo se aplica se 31:2021 estiver inconsistente.
& $Python -m slpe.cli.collect definitive recover --config $Config --stratum 31:2021
& $Python -m slpe.cli.collect definitive consolidate --config $Config
& $Python -m slpe.cli.collect definitive verify --config $Config
$Export = 'results/definitive-bibliography-2013-2022/field31-semantic.jsonl.gz'
& $Python -m slpe.cli.collect definitive export --config $Config --field 31 --start 2013 --end 2022 --semantic --output $Export
```

Para usar `extend`, copie o YAML no mesmo diretório e acrescente `extension` à seção `definitive`, apontando para um documento JSON de aprovação complementar. O JSON deve conter `selection_approval_sha256` e `scope_sha256` do suplemento existente, `version`, um `period` estritamente maior que o anterior, `user_reference` e `advisor_reference` da aprovação complementar. Após validar a configuração copiada, execute `slpe.cli.collect definitive extend --config CAMINHO_DO_YAML`. As tabelas usam a identificação do período focal para comparar com as projeções da Tarefa 3.

O benchmark sintético reproduzível usa um banco novo, por exemplo `& $Python tests/benchmark_definitive.py "$env:TEMP/slpe-definitive-benchmark.sqlite" --records 150000`. Ele mede escrita local, índices, checkpoints e verificação do SQLite. A sessão de planejamento desta tarefa permanece sem base definitiva iniciada.


## Contagens de referência por ano

| Ano | Física e Astronomia | Matemática | Neurociência | Total |
| --- | ---: | ---: | ---: | ---: |
| 2013 | 135.155 | 75.120 | 63.735 | 274.010 |
| 2014 | 133.776 | 77.077 | 63.327 | 274.180 |
| 2015 | 134.969 | 76.878 | 63.792 | 275.639 |
| 2016 | 137.330 | 77.756 | 63.188 | 278.274 |
| 2017 | 129.736 | 75.789 | 63.090 | 268.615 |
| 2018 | 131.414 | 77.224 | 61.713 | 270.351 |
| 2019 | 133.138 | 79.518 | 62.847 | 275.503 |
| 2020 | 133.361 | 95.210 | 63.109 | 291.680 |
| 2021 | 130.021 | 94.650 | 62.018 | 286.689 |
| 2022 | 126.825 | 85.935 | 58.224 | 270.984 |

## Verificações executadas

Na execução final, 181 testes passaram no Windows com Python 3.13 em 40,39 s, incluindo 11 novos testes. O ensaio sintético gravou 150.000 registros em 1.500 páginas em 30,50 s. O SQLite ocupou 632.201.216 bytes e a verificação de integridade levou 9,00 s. Esses resultados medem o armazenamento local no cenário sintético.

A validação dos hashes, o plano offline e a leitura de status foram executados sobre os artefatos reais. O estado registrado é `not_started`, com `pending_confirmation` para as referências de aprovação. A cota da conta ainda requer verificação ao vivo em uma sessão autenticada antes da coleta. Nenhuma requisição foi enviada à API nesta tarefa.
