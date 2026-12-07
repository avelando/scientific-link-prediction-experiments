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
- A inspeção manual de `inspecao/amostra_conceitos.csv` ainda precisa ser feita por
  um avaliador; a coluna `manual_judgement` está vazia.
