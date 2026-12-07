# Resultados preliminares: relatório consolidado (versão 2)

Demonstrações de **viabilidade**. A hipótese central do doutorado **não foi testada**:
nenhum modelo foi treinado ou avaliado para prever a disrupção de uma conexão, e não há
resultado sobre explicabilidade.

## 1. O que foi executado

| Etapa | Situação |
|---|---|
| Corpus: 102.000 publicações, sorteio estratificado, 3 áreas × 10 anos | executado |
| Previsão de links exaustiva: 4 normalizações × 3 áreas × 3 cortes | 36 experimentos, verificados |
| Sensibilidade ao volume: 25% e 50%, 3 sementes | 54 execuções |
| Amostra independente (menor, outro sorteio) | executada |
| Piloto de disrupção: 300 conexões do corte 2017, normalização corrigida | executado |
| Auditoria independente de N_R | 24 casos |
| Piloto com `conservadora_limpa`; bibliografias extensas restantes; auditoria estratificada | implementados, **não executados** |

Seis métodos topológicos e de popularidade: vizinhos comuns, Jaccard, Adamic-Adar,
alocação de recursos, ligação preferencial e popularidade.

Três razões diferentes, que não devem ser trocadas:

- **AP / prevalência:** AP dividida por positivos/candidatos.
- **AP / aleatória esperada:** AP dividida pela AP esperada de um ranking uniforme.
- **AP / popularidade:** AP dividida pela AP do método de popularidade.

## 2. Previsão de conexões

Tabela compacta para a proposta:
[tabela_resultados_preliminares.md](consolidado/proposta/tabela_resultados_preliminares.md).
A normalização `corrigida` é a principal porque foi fixada antes das demais.

- A AP de Adamic-Adar fica entre 32 e 44 vezes a aleatória esperada nos 9 cortes da
  `corrigida`, e entre 1,6 e 2,3 vezes a da popularidade.
- Em termos absolutos o desempenho é baixo: AP média de 0,006 a 0,010 e Precision@100
  média de 8% a 12%. A razão alta decorre da prevalência muito pequena (0,02% a 0,03%).
- Adamic-Adar tem a maior AP nos 36 experimentos.
- Os três cortes compartilham histórico e não são observações independentes. Não foram
  calculados intervalos de confiança nem testes de significância.

### 2.1 Normalizações (média dos três cortes, Adamic-Adar)

| Área | Normalização | Candidatos (milhões) | Positivos | AP / aleatória | AP / popularidade | P@100 |
|---|---|---|---|---|---|---|
| Física e Astronomia | original | 42,5 | 5.748 | 41,5 | 2,14 | 11,7% |
| | corrigida | 18,6 | 2.527 | 38,9 | 2,10 | 8,3% |
| | conservadora | 42,0 | 5.638 | 42,5 | 2,24 | 12,7% |
| | conservadora limpa | 41,7 | 5.522 | 40,4 | 2,33 | 12,7% |
| Matemática | original | 52,8 | 8.844 | 45,9 | 2,17 | 15,3% |
| | corrigida | 22,4 | 3.368 | 39,9 | 2,04 | 9,7% |
| | conservadora | 51,4 | 8.393 | 46,0 | 2,24 | 13,7% |
| | conservadora limpa | 50,7 | 8.043 | 44,0 | 2,28 | 13,3% |
| Neurociência | original | 43,0 | 9.868 | 41,1 | 1,65 | 10,7% |
| | corrigida | 22,5 | 5.112 | 37,4 | 1,67 | 12,0% |
| | conservadora | 41,2 | 9.182 | 39,5 | 1,68 | 11,3% |
| | conservadora limpa | 40,9 | 9.138 | 39,7 | 1,68 | 11,3% |

**Os universos de candidatos e de positivos são diferentes em todos os cortes.** A tabela
mostra quanto as medidas dependem da normalização e não permite dizer que uma é melhor.
`conservadora_limpa` é uma alternativa exploratória, motivada pela inspeção qualitativa;
não foi escolhida por desempenho. Tabelas completas, com Precision@K e Recall@K:
`consolidado/comparacao/tabelas/`.

### 2.2 Sensibilidade ao volume documental (`corrigida`)

| Área | AP / aleatória, 25% | 50% | 100% |
|---|---|---|---|
| Matemática | 11,6 | 20,6 | 39,9 |
| Neurociência | 11,4 | 22,2 | 37,4 |
| Física e Astronomia | 13,2 | 19,3 | 38,9 |

- A medida **não se estabilizou**: ainda cresce muito de 50% para 100%. Os valores
  absolutos valem para este volume.
- Adamic-Adar tem a maior AP em 9/9 cortes com 100%, 26/27 execuções com 50% e 13/27
  com 25%. Na amostra independente, a ligação preferencial lidera em 6/9 cortes.
- Portanto, a superioridade de Adamic-Adar não pode ser generalizada para outros volumes.

### 2.3 Comparação com a versão 1

A versão 1 usou um corpus ordenado por data, concentrado em 1º de janeiro, e outra
normalização. As razões AP/prevalência de lá (41 a 52) não são comparáveis às atuais
(38 a 40 na `corrigida`): mudaram o corpus, os candidatos e os positivos.

## 3. Disrupção

N_R é o número de trabalhos que citam referências da publicação focal sem citá-la.
Janelas de 3 e 5 anos a partir da data de cada publicação. Rótulo da conexão: mediana
das publicações materializadoras mensuráveis. Informação ausente fica vazia, nunca zero.

Critérios: **principal** (todas as referências resolvidas), **flexível** (≥ 90%
resolvidas) e **restritivo** (principal e ≥ 90% das linhas de referência vinculadas).

### 3.1 Cobertura (286 publicações focais, 300 conexões, 3 anos)

| Variante | Publicações: principal | flexível | restritivo | Conexões: principal | flexível | restritivo | Principal, todas as publicações |
|---|---|---|---|---|---|---|---|
| DI1 e DI5 | 212 | 245 | 142 | 222 | 254 | 152 | 219 |
| DI1noR | 174 | 203 | 129 | 183 | 212 | 138 | 181 |
| DI5noR | 151 | 180 | 118 | 160 | 189 | 127 | 158 |
| as quatro juntas | 150 | 177 | 117 | 159 | 186 | 126 | 157 |

Ter DI1 não implica ter as demais variantes. Detalhes por área e horizonte em
`consolidado/disrupcao/corrigida/tabelas/cobertura.csv`.

Situação das 286 publicações: 245 com recuperação concluída; 38 sem mensuração por
cobertura dos dados (35 sem referências, 3 com referências não resolvidas); 3 com
recuperação parcial por orçamento (bibliografias extensas de Neurociência). A execução
operacional terminar não significa recuperação bibliométrica completa.

**Diferença em relação ao primeiro piloto:** ele deixava 4 bibliografias extensas
pendentes. Uma delas já tinha todas as listas no banco e era pulada pelo orçamento de
páginas; o recálculo sem consultas (`disrupcao/corrigida/`) a mensura. Os demais valores
são idênticos, e o piloto original permanece em `disrupcao/`.

### 3.2 Distribuições (critério principal, por publicação, conjunto comum, 3 anos, n=150)

| Variante | Mediana | Q1 | Q3 | Nulos | Extremos (±1) |
|---|---|---|---|---|---|
| DI1 | −0,0012 | −0,0049 | −0,0003 | 4% | 0% |
| DI5 | −0,0004 | −0,0022 | 0,0003 | 3% | 0% |
| DI1noR | −0,78 | −1,00 | −0,34 | 4% | 42% |
| DI5noR | −0,62 | −1,00 | 0,33 | 3% | 55% |

Com os dados disponíveis por variante, os nulos de DI1 e DI5 sobem para 21% e 32%
(n=212). A comparação depende, portanto, do conjunto usado.

- DI1 e DI5 ficam muito próximos de zero porque N_R domina o denominador.
- As variantes noR assumem ±1 com frequência.
- Spearman (conjunto comum, 3 anos): DI1×DI5 0,69; DI1×DI1noR 0,56; DI1×DI5noR 0,49;
  DI1noR×DI5noR 0,97. **O rótulo depende da variante escolhida.**

### 3.3 Horizontes, datas e fatores

- **3 contra 5 anos** (conjunto comum): Spearman de 0,92 a 0,94 por publicação. A mudança
  absoluta acima de 0,05 é rara em DI1 e DI5 (menos de 1%, reflexo da escala próxima de
  zero) e frequente nas noR (cerca de 50%).
- **Datas imprecisas:** 23 publicações datadas de 1º de janeiro. Ao mover a janela para
  31 de dezembro, DI1 e DI5 nunca mudam mais de 0,05; DI1noR muda em 32% a 43% e DI5noR em
  27% das comparáveis (11 a 19 casos). Excluir essas datas altera pouco as medianas, salvo
  DI5noR em 5 anos (−0,33 para −0,45).
- **Poucos citantes ou referências:** a fração de DI1noR igual a ±1 é de 80% com 1–4
  citantes e 23% com 20 ou mais; 75% com até 10 referências e 26% com 61–100. Parte dos
  valores extremos reflete contagens pequenas. A faixa com mais de 100 referências tem só
  5 a 6 casos.
- **Publicações materializadoras:** 294 das 300 conexões têm uma e seis têm duas. A
  robustez da agregação pela mediana **não pode ser avaliada**: o rótulo é, na prática, o
  índice de um artigo.

### 3.4 Auditoria

As 24 recontagens independentes de N_R concordam. Elas cobrem apenas o horizonte de 3
anos, bibliografias de até 29 referências e um único caso de Neurociência. Não garantem
exatidão universal. Há um procedimento estratificado por área, horizonte e tamanho da
bibliografia (`fapesp_v2_disruption audit`), ainda não executado.

## 4. Limitações

**Conceitos (a mais visível nas figuras).**
- Resíduos de marcação e de referências entre os 30 conceitos mais frequentes:
  `ensuremath`, `mathrm`, `mathbb`, `mathcal`, `text`, `formula`, `phys rev` na
  `corrigida`. A `conservadora_limpa` ainda mantém `ensuremath`, `text`, `formula` e
  `phys rev`.
- `alzheimer s disease` coexiste com `alzheimer disease`: o texto extraído traz espaço
  antes do apóstrofo tipográfico, caso que a regra de possessivo não cobre.
- O efeito desses resíduos sobre as métricas **não foi medido**. As regras não foram
  alteradas, para não ajustá-las depois de ver os domínios avaliados.
- Falta a inspeção manual por avaliador (`manual_judgement` vazio).

**Corpus.** Amostra por área e ano; a uniformidade do sorteio do OpenAlex é presumida.
Resultados dependem do volume (seção 2.2).

**Citações.** Cobertura do OpenAlex: no piloto, 8,5% das linhas de referência auditadas
não têm vínculo. O retrato é o atual da base, não o disponível na época do corte.

**Independência.** A motivação das normalizações veio de inspeção dos domínios avaliados.
O marcador existente de aprovação de domínios é ilustrativo e não é aprovação formal.

## 5. Análises exploratórias

Normalizações `conservadora` e `conservadora_limpa`; critérios flexível e restritivo;
estratos por citantes e referências. Servem para descrever dependências, não para escolher
configuração.

## 6. Pendências e custo

Estimativas feitas só com o banco local (preço de lista US$ 0,0001 por consulta):

| Ação | Consultas estimadas | US$ |
|---|---|---|
| Concluir as 3 bibliografias extensas (`corrigida`) | cerca de 2.536 | 0,25 |
| Piloto com `conservadora_limpa`: 288 focais, 152 já medidas, 136 novas | cerca de 2.369, mais 6 uniões de tamanho desconhecido | 0,24 ou mais |

Cabem na franquia gratuita (limite do projeto: US$ 0,80 por dia).

- **Escala definitiva:** extrapolação linear grosseira do primeiro piloto (cerca de
  US$ 0,31 para 300 conexões) para as 9.376 conexões emergentes de 2017 dá cerca de
  US$ 10, ou 13 dias de franquia. Não considera publicações compartilhadas nem
  bibliografias extensas.
- **Snapshot público:** cerca de 615 GB comprimidos só para `works`, acima do disco
  disponível.
- Fora do escopo desta etapa: modelos supervisionados, GNNs, RAG e explicações.

## 7. Figuras

Em `consolidado/`, em PDF e PNG, com os dados de reconstrução em CSV:

| Figura | Arquivo |
|---|---|
| Rede semântica histórica e emergente | `<normalização>/figuras/rede_semantica_<área>_2017_2018` |
| Cobertura e distribuições de disrupção | `disrupcao/corrigida/figuras/disrupcao_cobertura_distribuicoes` |
| Sensibilidade ao volume | `corrigida/figuras/sensibilidade_tamanho` |
| Comparação das normalizações | `comparacao/figuras/comparacao_normalizacoes` |

Na rede, os 30 vértices são os de maior frequência no histórico, sem olhar o desempenho.
Há poucas conexões emergentes entre eles (5 a 12 por área), e a figura é ilustrativa: não
mede desempenho. Em Física e Matemática aparecem resíduos como `text` e `formula`; se uma
área for escolhida para a proposta por ter menos resíduos, declare esse critério.

## 8. Reprodução

```
python -m slpe.cli.fapesp_v2_figures
python -m slpe.cli.fapesp_v2_disruption run --offline
python -m slpe.cli.fapesp_v2_disruption estimate --configuration conservadora_limpa
python -m slpe.cli.fapesp_v2_bibliometrics
python -m slpe.cli.fapesp_v2_artifacts --package
```

Consultas ao OpenAlex só ocorrem com `run --execute` ou `audit --execute`. Hashes e
verificação de cada execução: `artefatos/rastreabilidade.json`. Os pacotes em
`artefatos/` não contêm bancos nem resumos. Nada foi publicado ou depositado.

Duas ressalvas de rastreabilidade: o manifesto das execuções de sensibilidade já feitas
não registrava o hash do banco bruto (passa a registrar); e os manifestos antigos guardam
o hash do código da época, anterior às alterações desta etapa.
