# Tarefa 3 — Validação da caracterização e seleção de domínios

A seleção usa exclusivamente a execução `field-study-2013-2022-v2`. A CLI abre os SQLite em modo somente leitura e produz resultados em outro diretório. Nenhum comando desta etapa consulta a API. O relatório científico produzido pela CLI contém as contagens observadas, interpretação das ressalvas e recomendação condicionada à aprovação.

## Reproduzir no Windows PowerShell

```powershell
Set-Location "$env:USERPROFILE\Desktop\scientific-link-prediction-experiments"
# Crie a .venv somente se ela ainda estiver ausente.
if (-not (Test-Path .\.venv\Scripts\python.exe)) { py -3.13 -m venv .venv }
$Python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $Python -m pip install -e '.[dev]'
& $Python -m pytest

$Source = 'results/field-study-2013-2022-v2'
$Config = 'config/domain_selection.yaml'
$Audit = 'results/field-selection-2013-2022-audit'
$Out = 'results/field-selection-2013-2022-repro'
& $Python -m slpe.cli.domain_selection validate --source $Source --config $Config --out $Out
# Auditoria avulsa opcional. Use um diretório de saída vazio e separado.
& $Python -m slpe.cli.domain_selection audit --source $Source --config $Config --out $Audit
# Auditoria, triagem, Pareto, sensibilidade, combinações, planejamento, figuras e relatório.
& $Python -m slpe.cli.domain_selection run --source $Source --config $Config --out $Out
& $Python -m slpe.cli.domain_selection verify --source $Source --config $Config --out $Out
# Regenerações opcionais com base nas tabelas verificadas.
& $Python -m slpe.cli.domain_selection figures --source $Source --config $Config --out $Out
& $Python -m slpe.cli.domain_selection report --source $Source --config $Config --out $Out
& $Python -m slpe.cli.domain_selection verify --source $Source --config $Config --out $Out

# Somente depois da aprovação, use os IDs da combinação aprovada e a referência da decisão.
# $ApprovedIds = @(ID1, ID2, ID3)
# & $Python -m slpe.cli.domain_selection freeze --source $Source --config $Config --out $Out --ids $ApprovedIds --approval-reference 'Referência da aprovação'
```

O comando `freeze` aceita apenas uma combinação proposta pelo protocolo e materializa `approved_domains.json` com a decisão, escopo bibliográfico, regra semântica, cortes, taxonomia e hash da seleção. A aprovação fica vinculada à versão verificada. A aquisição exaustiva é uma operação posterior.

## Evidências e regras

- [Execução científica auditada](../results/field-selection-2013-2022-v1/relatorio_caracterizacao_e_selecao.md), [recomendação](../results/field-selection-2013-2022-v1/recommended_domains.json) e [manifesto](../results/field-selection-2013-2022-v1/selection.manifest.json).
- [Protocolo configurável](../config/domain_selection.yaml). As classes de critérios são obrigatória, de confirmação, de preferência e descritiva. Os cenários registram o efeito dos limiares históricos e operacionais, de filtros preferenciais e das alternativas temáticas. O cenário apenas agregado exclui a contribuição amostral comparativa.
- A regra de Pareto compara alternativas só quando todas as dimensões adotadas estão disponíveis. O relatório informa a dimensão e o denominador que legitimam cada comparação. A regra para os conjuntos reduz a sobreposição temática e favorece estabilidade entre cenários. A escolha de desempate e a interpretação vêm explicitadas no relatório.
- Reaproveitamento documental futuro depende de revalidação do escopo. O arquivo de amostras não substitui a verificação exaustiva. Os custos e prazos usam uma cotação local datada e não representam uma execução de aquisição.

## Implementação

- `slpe.characterization.selection_audit` verifica linhagem, diário, banco de amostras e propagação temporal.
- `slpe.characterization.selection` compõe as evidências por área, ano e corte. `selection_protocol` aplica filtros, compara alternativas e projeta as quantidades.
- `slpe.characterization.selection_output` gera artefatos e figuras e `selection_report` gera o relatório científico a partir dos dados estruturados.
- `slpe.cli.domain_selection` integra auditoria, seleção, verificação e congelamento explícito.


## Validação executada

A suíte completa no Windows (Python 3.13, pytest 9.2.0) aprovou 170 testes em 39,40 s, incluindo 11 novos. A execução final não emitiu avisos, falhas ou omissões. A auditoria real usa os artefatos vinculados pelo manifesto e foi executada localmente.
