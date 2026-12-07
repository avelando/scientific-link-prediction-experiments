# Normalização de conceitos, versão 2

Implementação: `src/slpe/concepts/normalize_v2.py`. A versão original
(`src/slpe/concepts/extract.py`) permanece inalterada. O YAKE roda uma única vez por
publicação (10 expressões, n-gramas de até 3 palavras) e as duas normalizações são
aplicadas à mesma saída, de modo que a comparação isola o efeito das regras.

## Regras

| Regra | Efeito | Salvaguarda |
|---|---|---|
| Possessivos | `Alzheimer's disease` → `alzheimer disease` | Aplicada antes da remoção de pontuação |
| Singular | Só a última palavra da expressão é singularizada | `Higgs boson` não vira `higg boson`; lista de exceções para palavras terminadas em "s" |
| Acrônimos | Expandidos somente quando o próprio documento os define, no padrão `forma longa (FL)` | Acrônimo sem definição local permanece como está |
| Fragmentos | Expressão que só ocorre dentro de outra expressão extraída do mesmo documento é descartada | Uma ocorrência isolada no texto já preserva a expressão |
| Verbo pendente | Expressões terminadas em `based`, `using`, `proposed` etc. são descartadas | — |
| Termos genéricos | Descartada a expressão formada apenas por palavras genéricas | `group theory` e `finite group` são preservadas |

Nenhuma regra funde conceitos por compartilharem palavras. Não há *stemming*,
lematização geral nem similaridade semântica.

## Como os parâmetros foram definidos

- Dados de desenvolvimento: Ciência da Computação (campo 17), 1.981 publicações de
  2013–2016 da amostra aleatória local `results/field-study-2013-2022-v2`.
- A lista de palavras genéricas foi revisada contra os conceitos mais frequentes
  desse conjunto.
- O código foi congelado antes do processamento do corpus principal; o hash está em
  `results/preliminary_fapesp_v2/conceitos/regras_congeladas.sha256`.

**Ressalva de independência.** Os defeitos que motivaram a revisão (`background`,
`group`, `alzheimer s disease`, `higg boson`) foram observados nas figuras da versão 1,
construídas com os domínios principais. As regras não foram ajustadas a partir de
métricas de previsão de nenhum corte, mas a motivação não é totalmente independente
dos domínios avaliados. A lista de exceções de palavras terminadas em "s" vem de
conhecimento geral do inglês científico.

## Efeitos conhecidos

- `group` e `set` isolados são descartados, embora sejam objetos matemáticos; as
  expressões compostas são mantidas.
- A regra de fragmentos reduz o número de conceitos por documento, o que reduz a
  quantidade de coocorrências e o vocabulário elegível. O impacto é reportado em
  `tabelas/`.
- Sinônimos, grafias britânica/americana e acrônimos sem definição local continuam
  separados.
- A regra de fragmentos remove também termos científicos válidos, e decide de forma
  diferente entre documentos para o mesmo conceito (ver a ablação abaixo).
- As colunas `manual_judgement` das amostras em `inspecao/` ainda precisam ser
  preenchidas por um avaliador.

## Ablação da regra de contenção

| Configuração | Regras |
|---|---|
| `original` | Primeira versão do normalizador |
| `corrigida` | Todas as regras acima |
| `conservadora` | `corrigida` sem o descarte por contenção; nada mais muda |
| `conservadora_limpa` | `conservadora` mais as regras de `src/slpe/concepts/cleanup.py` |

`original` e `corrigida` não foram alteradas, nem seus índices e resultados. As novas
configurações usam o mesmo `conceitos/principal-bruto.sqlite`, sem nova execução do
YAKE nem consultas ao OpenAlex.

A `conservadora` também volta a admitir fragmentos de fato (por exemplo, uma palavra
que só aparece dentro do nome composto). A ablação mede o efeito da regra; ela não
mostra que uma configuração é melhor.

### Limpeza (separada da ablação)

| Regra | Efeito |
|---|---|
| `latex_residue` | Descarta expressão com nome de comando LaTeX (`leqslant`, `overline`, `mathbb`). Letras gregas e palavras matemáticas comuns não estão na lista |
| `discourse` | Descarta expressão com `we`/`our` ou terminada em verbo de pesquisa flexionado (`paper we determine`) |
| `head_not_singularized` | Preserva o "s" final de substantivo invariável (`hydrops`, `pancreas`) e de acrônimo de até 5 maiúsculas |

Falso positivo conhecido: palavra curta em maiúsculas que não é acrônimo (`RISKS`,
`COSTS` isoladas) mantém o plural.

### Independência

Os exemplos que motivaram a ablação e a limpeza foram observados na inspeção dos
domínios principais. As regras de limpeza são gerais e foram verificadas em Ciência da
Computação, mas a escolha do que investigar não é independente dos domínios avaliados.
Nenhuma regra foi definida a partir de métricas de previsão, e a normalização não deve
ser escolhida pelo desempenho nos cortes finais. O hash das regras de limpeza está em
`conceitos/regras_limpeza.sha256`.

### Como reproduzir

```
python -m slpe.cli.fapesp_v2_index build --configuration conservadora --configuration conservadora_limpa
python -m slpe.cli.fapesp_v2_ablation
python -m slpe.cli.fapesp_v2_linkpred ablation --configuration conservadora   # opcional
```

Saídas descritivas: `inspecao/amostra_decisoes_ablacao.csv` (expressão, decisão por
configuração, expressões maiores, publicação e motivo), `inspecao/casos_citados.csv`,
`tabelas/ablacao_regras.csv` e `tabelas/ablacao_dimensoes.csv`. A previsão de links das
novas configurações, se executada, grava em `ablacao/<configuração>/`.
