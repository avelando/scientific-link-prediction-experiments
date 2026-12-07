# Tarefa 5 — Aquisição autorizada e processamento de textos completos

## Integração e estado da base

O pipeline de documentos usa a base definitiva da Tarefa 4 e lê seus checkpoints SQLite por índice, em lotes. A fila mantém o ID canônico OpenAlex, a geração bibliográfica, o hash do escopo e da seleção, a taxonomia, as regras bibliográficas e a prova de reconciliação por área e ano. A seleção desta execução abrange Física e Astronomia (31), Matemática (26) e Neurociência (28), de 2013 a 2022. O vínculo é conferido antes das operações documentais. Um estrato exaurido e reconciliado pode ser processado mesmo que outros estratos ainda estejam pendentes. Uma revisão do estrato torna a prova antiga inativa para processamento e exportação, preservando seus artefatos e diário.

A auditoria encontrou os campos documentais necessários na infraestrutura da Tarefa 4. Foram reutilizados o leitor SQLite, a verificação da seleção, o ledger financeiro OpenAlex, a linguagem de localizações dos metadados e a detecção heurística de seções do módulo PDF histórico. O coletor exploratório e sua validação em memória continuam atendendo a seus chamadores. O fluxo definitivo tem fila em disco, avaliações separadas de integridade e identidade, download em streaming e representações textuais com localização das evidências.

A validação real desta tarefa confirmou **zero estratos bibliográficos reconciliados** e ausência da base definitiva. As referências documentais reais da aprovação também continuam pendentes. O [plano offline](../results/definitive-documents-2013-2022/document_acquisition_plan.json) usa projeções condicionais da Tarefa 3. O inventário definitivo e a aquisição aguardam esses pré-requisitos.

## Política por fonte revisada em 28/11/2026

| Fonte | Regra efetiva | Proveniência |
| --- | --- | --- |
| PubMed Central | Habilita XML JATS por OAI-PMH `GetRecord`, com PMCID vindo do OpenAlex. A página pública de PDF fica bloqueada para automação. O limite oficial é de três requisições por segundo, sem concorrência, com prescrições para volume superior a 100 durante o horário de pico. O projeto usa uma requisição por segundo e suspende chamadas no pico ao alcançar o limiar. A licença do artigo é conferida no JATS antes da extração. | [PMC OAI-PMH](https://pmc.ncbi.nlm.nih.gov/tools/oai/) · [Condições de reutilização](https://pmc.ncbi.nlm.nih.gov/about/copyright/) |
| Zenodo | Admite rotas de arquivo público conhecidas por URL fornecida pelo OpenAlex, com licença suportada. O intervalo de três segundos é uma escolha conservadora do projeto. O serviço publica limites de visitantes e pode aplicar limites menores por endpoint. | [Documentação do Zenodo](https://developers.zenodo.org/) |
| arXiv | URLs e identificadores entram no inventário. O acesso de PDFs em lote documentado usa S3 com cobrança ao solicitante. A aquisição automática gratuita permanece bloqueada na configuração padrão. | [Acesso em lote do arXiv](https://info.arxiv.org/help/bulk_data.html) · [Regras para automação](https://info.arxiv.org/help/robots.html) |
| HAL e demais repositórios institucionais | HAL fica pendente. A interface de metadados documentada requer avaliação distinta dos termos de obtenção dos arquivos. Outros hosts exigem uma regra por hostname e rota, com data, fonte e intervalo justificado. | [API HAL](https://api.archives-ouvertes.fr/docs/) |
| Conteúdo hospedado pelo OpenAlex | Inventariado como conteúdo potencialmente tarifado e bloqueado. A consulta complementar de metadados fica desligada por padrão. Quando explicitamente configurada, usa somente IDs já conhecidos, sem localizações utilizáveis, com limite local e confirmação autenticada de tarifa zero por singleton. | [Preços OpenAlex](https://help.openalex.org/access/example-costs/) · [Singletons](https://help.openalex.org/api/get-single-entities/) |

A localização registrada, o acesso aberto, a autorização de automação e os direitos de processamento constam de campos diferentes. A extração automática deste protocolo admite CC0, CC BY e CC BY-SA. Outras licenças e termos ficam registrados para avaliação. Os artefatos gerados destinam-se ao processamento local. A redistribuição requer aplicação dos termos correspondentes, incluindo atribuição. Para um repositório adicional, o adaptador `direct_pdf` requer uma regra `allowed` por hostname exato, prefixo de caminho HTTPS sem query, documentação, data e intervalo. Alterações de política geram novos registros de inventário. Uma representação anterior pode ser reaproveitada quando a prova do estrato, a localização, as regras textuais e os hashes continuarem compatíveis.

## Inventário, coleta e checkpoints

O plano e o inventário usam `best_oa_location`, `primary_location`, `locations`, identificadores e os indicadores de conteúdo/truncamento da base bibliográfica. Eles registram denominadores por publicação e por localização. O padrão prioriza JATS autorizado, melhor localização aberta e a ordem de versões configurada. Candidatos com licenças incertas, URL inválida, origem não avaliada, armazenamento potencialmente tarifado e localizações truncadas ficam explícitos. Uma URL sem arquivo avaliado permanece uma possibilidade.

A fila comporta até 1.000 trabalhos ativos por padrão, com reposição incremental. Há um coletor por banco, requisições sequenciais globais e pausas por fonte, inclusive por `Retry-After`. Alternativas permitidas são avaliadas após falha e só se esgotam quando o diário registra as situações das localizações. `resume` conserva checkpoints, inclusive arquivos confirmados. `recover` seleciona trabalhos, estratos, fontes ou falhas recuperáveis/permanentes para nova avaliação. Uma mudança das regras de fonte é tratada pelo inventário versionado. O limite de tentativas, a pausa e a adoção da nova política permanecem no diário. As políticas são conservadoras e devem ser revistas antes de uma execução longa.

A transferência recusa URLs com credenciais, hosts locais ou endereços DNS fora do espaço público. Cada salto usa uma rota autorizada, conexão ao endereço DNS validado, verificação TLS com o nome original e limites de bytes. Não há uso de proxies do ambiente, cookies de sessão ou credenciais de fontes documentais. Consultas com parâmetros fora dos formatos públicos suportados ficam fora do diário. A aquisição opcional de metadados usa a política financeira compartilhada. As chamadas HTTPS diretas consomem banda, disco e processamento mesmo quando o acesso é gratuito.

O padrão percorre os trabalhos elegíveis ao longo de todos os estratos, sem meta numérica de PDFs. Para uma execução por meta, defina `mode: target` e `target: {scope: field_year, count: 100, requires_text: true}`, ajustando a unidade e a contagem ao desenho aprovado. O alcance é contado por publicação com identidade compatível ou confirmada, licença suportada e, se solicitado, texto utilizável. Um hash compartilhado por IDs canônicos diferentes fica excluído da elegibilidade automática e indicado para revisão. Cobertura bibliográfica, semântica e textual são dimensões independentes.

## Validação, extração e tempo

PDFs são abertos com PyMuPDF após checagem de MIME, assinatura e terminador. Arquivos truncados, reparados pelo parser, criptografados ou acima dos limites são recusados. PDFs digitalizados podem ser estruturalmente válidos. O OCR local é opcional por `ocr: true`, tenta somente páginas predominantemente rasterizadas e requer a instalação local de Tesseract e seus dados de idioma em ambiente compatível. Transcrições por OCR ficam sinalizadas para revisão. PyMuPDF foi escolhido pela compatibilidade com o projeto e pelas coordenadas de blocos. JATS usa o parser local da biblioteca padrão com rejeição de DTD e entidades. Uma página de apresentação genérica fica fora do fluxo.

A identidade é conferida com DOI primário declarado, PMCID do registro e evidências de título. Identificador compatível mais evidência suficiente permite confirmação. Similaridade forte de títulos no cabeçalho permite apenas compatibilidade, com limiar padrão de 0,86 e pelo menos quatro palavras. DOI ou PMCID conflitante, indício de suplemento e tipos como correção ou retratação podem impedir aceitação. Casos inconclusivos permanecem auditáveis, sem exportação automática para uso como evidência.

A saída gzip JSONL registra o texto bruto, a forma normalizada, a página, as caixas dos blocos ou o caminho de seções no JATS. Mantém referências, fórmulas e legendas disponíveis para decisões futuras de segmentação. Sinaliza possíveis colunas múltiplas, linhas repetidas, hifenização, símbolos e caracteres inválidos. A ordem de PDF segue a ordem fornecida pelo arquivo. As coordenadas permitem revisão posterior. Nenhum desses sinais comprova a fidelidade de uma equação extraída. Versões documentais continuam distintas mesmo quando correspondem ao mesmo ID científico. A fonte, a licença, o hash, a data de recuperação e a evidência de versão ficam persistidos.

Os adaptadores atuais não comprovam a disponibilidade histórica da versão exata. Por isso, as representações ficam marcadas como retrospectivas. O filtro `--cutoff-year` exige evidência confirmada da versão naquele corte. Data de publicação ou aquisição por si só não preenche essa condição.

## Armazenamento e resultados estruturados

A projeção intermediária da Tarefa 3 foi de cerca de **1.347.135 caminhos externos potenciais**. A hipótese de 2 MB por arquivo em todos esses caminhos exigiria cerca de **2,69 TB só para PDFs**. O plano registra também os cenários de 0,5, 1 e 5 MB. A taxa de recuperação, o tamanho médio e o prazo reais permanecem por medir. A projeção do corpus bibliográfico da Tarefa 4 é de 22 a 34 GB.

O arquivo de configuração permite apontar o banco, os PDFs, os textos e a área temporária para volumes diferentes. Os limites iniciais são 40 GB de armazenamento documental local, 128 MB temporários, 64 MB por arquivo e reserva livre de 5 GB. Banco WAL, tamanho temporário e cópia de publicação atômica contam nas verificações. Os artefatos são particionados por prefixo do SHA-256. A política padrão é `keep`. A opção `processed_only` e a política `keep_fields` com `retain_fields` só removem PDFs por comando explícito. A remoção depende de identidade validada, texto utilizável, licença e verificação dos hashes, com registro de intenção e conclusão. O texto extraído não preserva a representação integral do PDF.

SQLite concentra inventário, localizações, tentativas, representações, extração, políticas, arquivos e remoções. `consolidate` produz a cobertura JSON, a política e o manifesto com hashes e provas dos estratos, evitando exportar a base toda. O exportador seleciona representações e metadados por área, ano, fonte e, quando aplicável, corte. `verify --revalidate` confere a integridade e reavalia a identidade dos arquivos originais ainda presentes. A reprodutibilidade da extração depende da existência dos artefatos preservados. As fontes externas podem alterar ou retirar os arquivos.

## Comandos no Windows PowerShell

```powershell
Set-Location "$env:USERPROFILE\Desktop\scientific-link-prediction-experiments"
if (-not (Test-Path .\.venv\Scripts\python.exe)) { py -3.13 -m venv .venv }
$Python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $Python -m pip install -e '.[dev]'
& $Python -m pytest
$Bibliography = 'config/acquisition-definitive.yaml'
$Documents = 'config/document_acquisition.yaml'
& $Python -m slpe.cli.collect definitive validate --config $Bibliography
& $Python -m slpe.cli.collect_documents validate --config $Documents
& $Python -m slpe.cli.collect_documents policies --config $Documents
& $Python -m slpe.cli.collect_documents disk --config $Documents
& $Python -m slpe.cli.collect_documents plan --config $Documents
& $Python -m slpe.cli.collect_documents status --config $Documents

# Use a configuração revisada de discos, políticas e retenção.
# Somente após aprovação e reconciliação do estrato exemplificado.
& $Python -m slpe.cli.collect_documents inventory --config $Documents --stratum 31:2021
& $Python -m slpe.cli.collect_documents run --config $Documents --stratum 31:2021
# Em outro terminal, consulte o status. No terminal do coletor, Ctrl+C interrompe.
& $Python -m slpe.cli.collect_documents status --config $Documents
& $Python -m slpe.cli.collect_documents resume --config $Documents --stratum 31:2021
& $Python -m slpe.cli.collect_documents recover --config $Documents --stratum 31:2021 --source zenodo --failure retry
# Opcional, após configurar supplemental_cap e disponibilizar OPENALEX_API_KEY no processo.
# & $Python -m slpe.cli.collect_documents supplement --config $Documents --stratum 31:2021
& $Python -m slpe.cli.collect_documents extract --config $Documents --stratum 31:2021
& $Python -m slpe.cli.collect_documents consolidate --config $Documents
& $Python -m slpe.cli.collect_documents verify --config $Documents --revalidate
& $Python -m slpe.cli.collect_documents export --config $Documents --stratum 31:2021 --output '.\documentos-31-2021.jsonl'
# Somente após autorizar a remoção dos PDFs e configurar uma política diferente de keep.
# & $Python -m slpe.cli.collect_documents retain --config $Documents --confirm-removal
```

O benchmark local do inventário pode ser reproduzido em um diretório temporário novo com `& $Python tests/benchmark_documents.py "$env:TEMP/slpe-document-benchmark" --rows 100000`. Ele usa metadados sintéticos e mede persistência, checkpoints e verificação SQLite, sem aquisição ou extração.


## Verificações executadas

A suíte final aprovou 198 testes, incluindo 17 casos novos, em 41,56 s no Windows com Python 3.13 e pytest 9.2.0, sem avisos, falhas ou testes omitidos. Foram usados HTTP simulado, XML controlado e PDFs sintéticos, incluindo um PDF digitalizado, um truncado e um criptografado. A fixture textual foi renderizada e conferida visualmente. O Poppler emitiu avisos de substituição de fontes sem impedir a revisão da página. O executável Tesseract não foi encontrado no PATH e o OCR efetivo ficou sem validação neste ambiente.

O ensaio de inventário persistiu 100.000 registros sintéticos e seus checkpoints em 30,02 s. O SQLite ocupou 75.149.312 bytes e retornou integridade ok. A fixture do ensaio não habilitou localizações, logo a medida não estima tráfego, taxa de sucesso ou produtividade na extração de documentos reais.

Os comandos validate, plan e status foram executados sobre os artefatos reais. O estado documental permanece not_started e o plano registra zero estratos bibliográficos reconciliados. Nenhum artigo foi baixado e nenhuma chamada à API OpenAlex foi feita nesta tarefa.
