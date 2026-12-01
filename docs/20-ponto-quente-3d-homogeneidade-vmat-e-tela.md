# 20 — Ponto quente no 3D, homogeneidade do VMAT automático e ajustes de tela

## 3D: ponto quente fora do alvo

Reproduzido na próstata (box 4 campos, 60 Gy/20 fx):

| caso | antes | depois |
|---|---|---|
| proteger bexiga e reto (Dmean 20 Gy) | Dmáx 142% fora do alvo, V107 fora 351 cm³ | 108,7%, 6,8 cm³ (bexiga 20,5 → 25,0 Gy) |
| otimizar pesos com órgãos + field-in-field | Dmáx 122% fora, D98 do PTV 53,9 Gy | 103,6%, D98 58,3 Gy |
| field-in-field sozinho | 103,3% no PTV, PA com 33% do peso | 102,5% no PTV, pesos equilibrados |

Causa: as três otimizações de peso (pesos, field-in-field, proteção de órgãos) só olhavam "fora do alvo" onde a
soma dos campos com pesos iguais era alta. A entrada de um campo isolado não entrava na amostra; quando o peso se
concentrava em poucos campos, a entrada deles passava da prescrição sem custo.

Correção: `otimizacao3d.caminho_dos_feixes` — voxels fora do alvo onde algum campo, sozinho, dá ≥ 60% do que dá no
alvo (entrada e caminho de cada feixe). É a amostra de ponto quente das três otimizações:

- `otimizar_pesos(..., corpo=)`: conjunto ativo, nada fora do alvo acima de 103% da média do alvo.
- `_reotimizar` (field-in-field): voxels de fora só entram no ajuste quando passam de 100%.
- `protecao_oar`: limite de 103% com o mesmo peso da cobertura; a rodada só é aceita se o máximo fora do alvo
  ficar ≤ 107% (ou ≤ o de antes + 2%); senão a prioridade dos órgãos cai; se nem assim, sai um aviso.

O caso exato do usuário (quente posterior) não foi reproduzido: faltam as opções usadas.

## VMAT automático: D2 de 110% com D95 = 100%

- A homogeneidade do alvo no VMAT vem de `heterogeneidade_pct` (D2/D98 − 1 pretendido) e do método; objetivos de
  máximo no PTV não mudam o resultado (a redução automática já trabalha contra esse limite).
- O automático usava o padrão de 10% (HI ≈ 0,098; com D95 = 100% dá D2 ≈ 110%). Agora parte de 7,5%
  (medido antes na mesma pelve: HI 0,077–0,083, 1 arco, ~234 s).
- Tentativa seguinte, se ficou quente: método de alta qualidade (2 passadas, mesmo colimador; HI 0,071 medido) e, na
  3ª, 5%. Antes as tentativas só reforçavam objetivos e a última criava 2 arcos com colimadores 0°/90°.
- `campos_vmat`: sem colimador pedido, todos os arcos usam o do primeiro (antes 0°/90°, que cai na partida por
  colunas, de pior homogeneidade). Um valor só no campo "Colimador" vale para todos.
- Assistente: `criar_campos` VMAT aceita `colimador` e cria 1 arco por padrão; `otimizar_modulado` aceita
  `heterogeneidade_pct`, `qualidade` e `reotimizar`, e a descrição diz que é por aí que se mexe na homogeneidade.

## Tela

- Painel de baixo: abas *Campos* (tabela inteira), *Editar feixes*, *Prescrição*, *Avisos* — uma de cada vez.
  Dois cliques num campo da tabela abrem *Editar feixes*.
- *Pacientes*: 1º passo só ID, nome e última alteração; clicando no paciente, as TCs e os planos dele.
  RM e PET ainda não são carregados pelo TPS (só TC).
- Cortes: linha de cada um dos outros dois cortes, com alça na borda; arrastar a linha move o outro corte.
  O ponto clicado virou uma cruz pequena.
- Campos nos cortes: caixa "campos nos cortes" (todos) e o olho na tabela de campos (um por um).

## Pendente

- Exportar 3D no formato que o Monaco abre como "3D": o arquivo enviado tinha só a TC e as estruturas; falta o
  RTPLAN de um plano 3D do Monaco para comparar atributo por atributo.

## Constraints para o Monaco (.hyp)

- A exportação de plano IMRT/VMAT (perfil TPS ou Monaco) grava também `<plano>_<data>.hyp`: a prescrição IMRT do
  Monaco com as funções de custo, na estrutura de um .hyp salvo pelo Monaco 6.1.4 do serviço.
- Códigos confirmados no arquivo do Monaco: `qp` (Target Penalty), `o_q` (Quadratic Overdose), `mxd` (Maximum Dose),
  `se` (Serial) e `pa` (Parallel). DVH máximo (V_d ≤ v%) vira Parallel (dose d, dano médio v%, k = 3): equivalência
  aproximada. DVH mínimo não entra (código não confirmado): fica no CSV e gera um aviso.
- Contorno externo: as três funções do modelo do serviço, proporcionais à prescrição.
- Isocentro em (x, z, −y) do DICOM. Motores de dose e equipamento copiados do exemplo (Precise do serviço).
- **Não validado no Monaco**. A 1ª linha é igual nos dois exemplos (pelve e mama): não é soma de verificação.
  Os pesos são os iniciais.
