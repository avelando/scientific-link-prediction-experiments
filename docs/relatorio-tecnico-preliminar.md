# Relatório técnico do estudo preliminar

## Escopo e evidência de partida

O checkout da Área de Trabalho contém a caracterização de 26 áreas, as tabelas de seleção, um banco SQLite amostral de 2,2 GB, caches de respostas, resultados anteriores de previsão e um piloto de PDFs. A caracterização v2 e a seleção v1 são as fontes das contagens por área. O arquivo de recomendação identifica a seleção como pendente e o arquivo de aprovação contém a expressão ilustrativa “Referência real da aprovação”. O validador da coleta definitiva identifica esse marcador. A etapa exploratória usa um banco próprio.

O caminho de dados parte de uma publicação normalizada em SQLite, com resumo reconstruído, referências e localizações. A indexação YAKE guarda publicações, conceitos e pares com ano e contagens. O ledger de novidade consulta o histórico desde 2013. O grafo preditor usa a janela móvel de cinco anos. A avaliação combina planejamento de recursos, geração de candidatos, escores e rankings SQLite. O pipeline documental mantém sua própria fila, política por mecanismo e origem, catálogo de arquivos, validação de identidade, evidências temporais e extração.

## Implementação e execução

| Componente | Uso nesta etapa |
|---|---|
| Coleta bibliográfica | Configuração exploratória exclusiva para artigos nas áreas 31, 26 e 28 entre 2013 e 2022. Projeção bibliográfica completa, página de 100 e teto diário compartilhado de US$ 0,80. |
| Experimentos | CLI independente, amostragem aninhada por hash do identificador, validação de ano e conteúdo, reaproveitamento de ConceptHistory, CandidateUniverse, RankingStore e sete métodos. |
| Rastreabilidade | Índices locais ligam cada artigo aos termos extraídos. Os exemplos incluem frequências, vizinhanças, comunidades, escores, ranks e identificadores de publicações. |
| Verificação histórica | Auditoria de cada positivo avaliado com extração adicional em um quadro mais amplo. O cache usa hash de título, resumo, versão do extrator e parâmetros. |
| Figuras | Vinte figuras da escala de 3.000 artigos em PDF, SVG e PNG, com tabelas. Foram preservados os relatórios e gráficos anteriores. |
| Documentos | Sorteio independente da elegibilidade semântica ou da presença de links. A mesma fila e os mesmos validadores processam o piloto e a modalidade progressiva. |
| Comandos | Registros para a seleção de domínios, coleta definitiva, coleta documental, execução preliminar, figuras e auditoria histórica. |

O ranking de desenvolvimento inicial usou 100 artigos por área e ano, três sementes para o controle aleatório e o limiar histórico existente de três documentos por termo. A auditoria usou os artigos elegíveis recuperados na caracterização e no teste bibliográfico posterior. A união dos bancos manteve 31.816 publicações, das quais 19.765 atenderam aos filtros semânticos. A tabela de proveniência preserva a origem de cada registro. A população de candidatos continua condicionada à cobertura do experimento. As publicações do teste de cursor concentram-se em 2013 e em uma única área.

## Orçamento, paginação e integração real

Em 30 de novembro de 2026, a documentação oficial indicava US$ 1 de franquia diária para conta gratuita, renovação à meia-noite UTC, 30 requisições por segundo e até 100 resultados por página. A listagem filtrada custa US$ 0,0001 por requisição. O cursor depois da primeira página requer chave. A consulta real de orçamento retornou franquia de US$ 1,00, saldo gratuito de US$ 1,00 e saldo pré-pago zero. [Preços](https://help.openalex.org/access/example-costs/) · [Autenticação e limites](https://help.openalex.org/api/authentication/) · [Paginação](https://help.openalex.org/api/paging/)

Para os três volumes históricos, arredondados por área, são pelo menos 27.661 listagens de 100 artigos. A divisão anual e páginas terminais podem elevar o número. O consumo equivalente é aproximadamente US$ 2,77, distribuído em ao menos quatro franquias diárias a US$ 0,80, se a conta estiver livre de outro uso. O cliente atual obtém uma cotação ao autorizar cada listagem. Isso implica aproximadamente uma chamada auxiliar gratuita por requisição tarifada, além de verificações avulsas. O verificador também protege contra uso da mesma conta fora deste processo. Alterações de contagem, retentativas e reinícios podem elevar o total.

| Operação real da integração | Medição |
|---|---:|
| Verificação inicial de conta | 1 chamada auxiliar |
| Duas execuções com limite de 3 chamadas cada | 2 listagens e 4 chamadas auxiliares |
| Páginas recebidas no mesmo cursor retomável | 2 |
| Registros recebidos e aceitos | 200 e 199 |
| Reserva local somada | US$ 0,0002 equivalentes |
| Consumo informado pelos cabeçalhos do provedor | 2 créditos |
| Retentativas de rede | 0 |

Os dois manifestos são `collection_d2d9d8c136284a0c8e05d4b386ef1821.manifest.json` e `collection_08f078192bb74fdbac902241d007799b.manifest.json`. Ambos registraram interrupção pelo teto de teste. O estrato 31/2013 permanece parcial. A listagem exaustiva de milhões de registros ainda depende de execução em sucessivas franquias. As verificações conservadoras não exigem cadastrar pagamento ou baixar arquivos da API de conteúdo.

## Fontes e direitos documentais

O pipeline carrega o arquivo indicado em `config/document_acquisition.yaml`, atualmente `config/document_sources.yaml`. O arquivo `document_sources_v5.yaml` contém uma política anterior com menos mecanismos. A política ativa preserva os catálogos adicionais de PMC e arXiv. A licença de cada versão e a validação do conteúdo determinam sua inclusão.

| Fonte | Evidência e decisão operacional |
|---|---|
| PMC | O subconjunto OA admite mineração por mecanismos oficiais. Foram mantidos OAI/JATS e o catálogo de objetos por versão, com verificação de licença e integridade. [PMC Open Access](https://pmc.ncbi.nlm.nih.gov/tools/openftlist/) |
| Europe PMC | O EMBL-EBI descreve o acesso programático e o subconjunto OA. A revisão isolada inclui a rota por PMCID para XML, com exigência de licença reconhecida no conteúdo. [EMBL-EBI](https://www.ebi.ac.uk/training/online/courses/europepmc-quick-tour/what-is-europe-pmc/) |
| arXiv | OAI fornece metadados. O caminho de texto completo no projeto usa o catálogo e o objeto anônimo versionado da distribuição pública quando há licença confirmada. O S3 requester-pays fica bloqueado. [Acesso em massa](https://info.arxiv.org/help/bulk_data.html) |
| Zenodo | A API possui mecanismos de recuperação de arquivos. O adaptador restringe host, rota e licença do item. [Documentação da API](https://developers.zenodo.org/) |
| HAL | A documentação consultada estabelece acesso programático a metadados. A autorização para baixar textos em lote permanece pendente na política. [API HAL](https://api.archives-ouvertes.fr/docs) |
| SciELO | Há textos XML JATS, HTML e PDF. A documentação de formatos e intercâmbio consultada é insuficiente para habilitar uma rota indiscriminada de coleta. [SciELO](https://www.scielo.org/documents/5/priority-lines-action-2024-2028.pdf) |
| Unpaywall | O registro por DOI serve à descoberta complementar de localizações. O experimento medido usou apenas as localizações preservadas do OpenAlex. [Documentação do produto](https://help.openalex.org/access/unpaywall/) |
| Periódicos e repositórios institucionais | O host, a rota, a licença e a versão precisam satisfazer a política. Frontiers tem adaptador específico. IOP está bloqueado. OSTI e outras origens com política indeterminada ficam pendentes. |

O inventário de 3.000 publicações bibliográficas incluiu 30 estratos, com 977 publicações enfileiradas e 2.023 sem elegibilidade imediata. Um piloto de transferência independente selecionou duas por célula, totalizando 60. Houve 5 trabalhos com texto elegível (8,3%), 18 com alternativas esgotadas e 37 sem elegibilidade. As sete representações validadas compreendem três PDFs e quatro XMLs. O registro teve 86 tentativas internas, incluindo tentativas recusadas pela política, e 34 respostas 200 registradas. Esses números medem unidades distintas. As datas de captura e os resultados temporais são registrados por representação. A validade para cortes históricos exige comprovar a disponibilidade da versão específica.

## Validação e limitações

A suíte anterior concluiu com sucesso. A cópia isolada com três testes adicionais concluiu com **208 testes aprovados**. Os novos casos exercitam a inclusão dos artigos sem URL no denominador, a propriedade de aninhamento, a revalidação temporal e textual e a restrição da rota Europe PMC. Os testes simulados e o benchmark sintético de ingestão são distintos dos dois testes reais de listagem, dos downloads documentais e dos rankings retrospectivos.

Durante o piloto, a fila herdada contabilizou localizações de política pendente como tentativas. O patch aplicado após o piloto distingue esses estados e mantém as localizações pendentes de revisão fora da fila operacional. Também inclui reconciliação por ID e DOI num banco analítico independente, limite diário de US$ 0,80 como teto do modo gratuito compartilhado desde a primeira operação e testes da rota complementar Europe PMC. As medições de 60 publicações descrevem a política vigente durante aquela execução. Um novo diretório de saída permite testar a nova política e comparar seus resultados com a linha de base preservada.

O processamento efetivamente validado cobre PDF e XML JATS. TEI e HTML científico exigem adaptadores de fonte e validação de direitos por versão. A ampliação até 300 mil documentos depende de haver elegíveis adicionais nos 30 estratos. Uma nova execução usando o mesmo banco amostral teria essencialmente os mesmos documentos da escala de desenvolvimento, pois cada estrato possui menos de mil elegíveis. O cálculo opcional de disrupção e a avaliação de RAG e de explicações por modelos de linguagem seguem fora desta execução.
