# 24 — Consulta de dose por estrutura e aba Isodoses à esquerda (29/12/2026)

Pedido: na avaliação do plano, poder perguntar em cada estrutura quanto ela recebe em % e em cc (quanto do
pulmão recebe 16 Gy; 1,2 cc da medula recebem quantos Gy); e a aba Isodoses ir para a esquerda, com Paciente e
Otimização.

## Consulta de dose (aba Avaliação)

- Duas perguntas por estrutura: **o volume que recebe uma dose** (dose em Gy ou em % da prescrição → resposta em
  % do volume e em cc) e **a dose que chega a um volume** (volume em cc ou em % → resposta em Gy e em % da
  prescrição).
- As consultas ficam numa lista guardada neste computador (`tps_consultas_dose`) e são refeitas a cada cálculo;
  só aparecem as das estruturas que existem no caso aberto.
- Conta feita no servidor com os voxels da estrutura, não com a curva do DVH: `Sessao.consultar_dose`,
  `POST /api/{sid}/dose/consulta`. D…cc e D…% usam a mesma função das restrições (`restricoes.metrica`), então
  batem com a tabela de restrições e com o D95 da tabela de estatísticas.
- Vale para o plano atual (não para a soma de planos nem para a dose importada de comparação).
- Limite: o volume é contado em voxels inteiros da grade de dose; para volumes pequenos (0,03 cc) a resposta é a
  do voxel mais quente quando o voxel é maior que isso.

## Isodoses

A aba saiu do painel da direita e virou a terceira aba do painel da esquerda. O menu Exibir → Isodoses… e o
botão de engrenagem ao lado de "isodoses" abrem essa aba.

## Verificado

Teste automático (`test_conjuntos…`, no mesmo plano SBRT): D95 % igual ao da tabela, V em Gy igual ao V em % da
prescrição, cc coerente com %, erros para volume maior que a estrutura e estrutura inexistente. No navegador:
abas nas posições novas, 10 curvas na aba Isodoses, seis consultas feitas, removidas e mantidas após recarregar.
