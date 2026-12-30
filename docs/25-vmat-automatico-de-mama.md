# 25 — VMAT automático de mama calibrado contra o plano de referência do serviço

Caso de calibração: mama direita sem FSC, 40,05 Gy em 15 frações, Elekta Precise 6 MV, com o plano feito no
Monaco (2 arcos 65° ↔ 205°, 1132 UM).

## O que mudou

| Item | Antes | Agora |
|---|---|---|
| Arcos (mama direita / esquerda) | 225° → 65° / 295° → 135° | 205° → 65° / 295° → 155° (a esquerda é o espelho, ainda sem caso de teste) |
| UM finais | acertadas na grade grossa do refino | acertadas com a dose na grade do plano (`um_na_grade`) |
| Cobertura do alvo | faixa de dose em todos os pontos do PTV | faixa em 95 % do PTV (`cobertura_pct`), piso de 85 % no resto |
| Objetivos de 8 a 16 frações | FAST-Forward | restrições do serviço para 15 frações, em % da dose |
| Avaliação | tabela geral (D98 ≥ 95 %) | conjunto do fracionamento, aplicado sozinho (15 fx: D95 ≥ 94,8 % = 38 Gy) |
| Escolha na tela | — | "poupar mais a mama contralateral" (padrão) ou "o pulmão do lado tratado" |

Em 5 frações os objetivos continuam os do FAST-Forward (regime próprio no `dados/objetivos_sitio/mama.yaml`).

## Por que

- O refino dos pontos de controle trabalha numa grade 2× mais grossa e não vê pontos quentes pequenos: o custo
  real na grade do plano era 2× o que o refino via. Acertar as UM na grade do plano levou o Dmáx de 117 % a 110 %.
- O plano manual deixa a borda medial do PTV mais fria (37,6 Gy de média a menos de 4,5 cm da mama contralateral);
  exigir a faixa em todo o PTV impedia a mama contralateral de baixar. Com a cobertura por volume a máxima da mama
  contralateral caiu de 10,7 para ~5,5 Gy.

## Restrições do serviço (15 frações)

Pulmão ipsilateral V16Gy < 15 % (até 20 %) e V4Gy < 50 % (até 55 %); 38 Gy em 95 % do alvo; coração média
≤ 3,2 Gy (até 4 Gy; mama direita, ideal ~2 Gy); mama contralateral máxima < 5 Gy (se a anatomia não deixar,
reduzir o volume com 3 Gy); pulmão contralateral V4Gy < 10 %.

## Resultado no caso de referência

| | Monaco | Prioridade mama contralateral (3 mm) | Prioridade pulmão (4 mm) |
|---|---|---|---|
| PTV D95 | 38,0 Gy | 38,4 Gy | 38,4 Gy |
| Dmáx no corpo | 107,7 % | 110,4 % | 108,7 % |
| Volume > 105 % | 1,3 cm³ | 4,8 cm³ | 2,6 cm³ |
| Pulmão ipsilateral V16Gy / V4Gy | 14,4 / 40,4 % | 14,8 / 50,1 % | 14,5 / 47,2 % |
| Coração, média | 3,1 Gy | 2,0 Gy | 1,8 Gy |
| Mama contralateral máx / V3Gy | 4,3 Gy / 0,9 % | 5,5 Gy / 1,9 % | 6,5 Gy / 5,8 % |
| Pulmão contralateral V4Gy | 0,1 % | 0,0 % | 2,2 % |

## Em aberto

- "Simular tangente": proteger a região acima do coração (grandes vasos), o fígado (mama direita) e o abdome
  (mama esquerda), mesmo sem estrutura desenhada. Não implementado.
- Mama esquerda e mama com FSC: sem caso de calibração.
- O V4Gy do pulmão ipsilateral fica ~8–10 pontos acima do plano manual.
