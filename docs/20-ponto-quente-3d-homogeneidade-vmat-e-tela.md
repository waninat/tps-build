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

## Mama (caso de referência: mama direita, 26 Gy / 5 fx, PTV26_EVAL de 1.770 cm³, plano VMAT do Monaco)

### 3D
- **Field-in-field compensador** (`field_in_field_compensador`, modo `compensador`): subcampos pelo mapa, no BEV, da
  dose média no alvo ao longo de cada raio; os níveis vão do raio mais quente ao mais frio e os pesos saem por
  mínimos quadrados. A isodose quente em 3D não serve em tangentes (a entrada e a saída são quentes em todos os raios
  e a sombra cobre o miolo frio). Medido: V107 no alvo 71% → 3%, D2 116% → 108%.
- Modelos de mama: normalização por cobertura 95% do volume com 95% da dose (o que o plano do Monaco entrega).
- **Limite físico**: com 6 MV e essa separação sobra ±5–7% ao longo de cada raio, que subcampo não corrige.
- **Pulmão**: as tangentes dão V8Gy ≈ 23% (limite 15%). A blindagem do pulmão profundo (`limite_pulmao.blindar`)
  chegou a 16,5% com o alvo pior — fica desligada; o plano avisa quando o limite não é cumprido. Não resolvido.

### VMAT
- Objetivos de mama hipofracionada (≤ 16 frações) em % da prescrição (`regimes` em `objetivos_sitio/mama.yaml`):
  pulmão ipsilateral V30% ≤ 15% e coração V25% ≤ 5%, V5% ≤ 30% (FAST-Forward); contralaterais pela prática do
  serviço. O limite obrigatório do pulmão entra com alvo de 14% e peso 6.
- Tempo de entrega de 300 s (com 230 s a fluência modulada não cabe: alvo frio junto ao pulmão), faixa do alvo
  com peso 30, heterogeneidade pretendida de 7,5%, auto-flash de 12 mm.
- Testado e não adotado: heterogeneidade de 4%, faixa 60, 10 varreduras. D2 106,5 → 105,4% e V107 1,4 → 0,7%, mas
  pulmão ipsilateral V8Gy 14,5 → 16,1% (acima do limite) e Dmax 111,6 → 114,2% (fora do PTV26). O lado quente
  (±5% em torno da mediana; Monaco ±2,5%) continua em aberto.
- `ajustar_reducao`: a redução automática também não pode derrubar a cobertura (D98/média); antes só olhava
  D2/D98 e esfriava o alvo inteiro quando a meta de homogeneidade já não era atingida.
- Mama: uma tentativa só no automático (as seguintes repetiam o mesmo plano, ~1 h cada).
- Sítio pelos órgãos contornados (`sitio_das_estruturas`); "MAMA CONTRA" sem lado vale como contralateral.

| | Monaco | 1ª rodada | objetivos + 300 s |
|---|---|---|---|
| PTV26_EVAL V95 / D98 | 95,6% / 94,2% | 99,5% / 96,1% | 96,4% / 94,1% |
| D2 (mediana) | 100,2% (97,5%) | 105,0% (99,8%) | 106,5% (100,0%) |
| Pulmão D V8Gy / média | 14,3% / 4,1 Gy | 34,5% / 7,9 | 14,5% / 4,15 |
| Coração média | 0,79 Gy | 2,89 | 1,00 |
| Mama contralateral média | 0,80 Gy | 1,59 | 1,09 |

## Pasta de entrada e listas de casos (depois da 0.9.16)

- `estado()` não devolve mais as chaves internas (`_series` guardava cabeçalhos DICOM: "Erro interno" na tela
  enquanto uma TC estabilizava).
- Varredura com `os.walk` (pasta que some no meio não aborta a varredura); série que falha na cópia volta para a
  espera, sem caso pela metade.
- **Série com cortes faltando**: `varrer` guarda a posição de cada corte; com buraco, a série espera o resto por até
  15 min (`ESPERA_INCOMPLETA_S`) e avisa no log. Série já recebida ganha os cortes que chegarem depois
  (`receber_serie`) e o contorno volta para a fila. `read_ct_series` diz "TC incompleta: faltam N corte(s)…".
- **Listas** (`lista_do_caso`): *recebidos* até alguém abrir no TPS (`importado`); *em andamento* daí até um plano
  ser aprovado (`plano_aprovado`, gravado por `/aprovar`; `/desaprovar` devolve para em andamento); depois só em
  Pacientes. A janela *Casos* tem as duas abas.
- **TC direto do tomógrafo** (`read_ct_series`): ficam só os cortes axiais da maior série; localizador, outras
  séries e imagens soltas fora do passo são deixados de fora e citados nos avisos (`CTVolume.avisos`). Buraco
  múltiplo do passo continua sendo "TC incompleta". Na automação, localizador e séries com menos de 10 imagens não
  viram caso.
- **Apagar TC / paciente** (`/api/casos/{cid}/apagar`, `/api/pacientes/apagar`): senha; a pasta do caso vai para
  `casos_lixeira` e os planos salvos que dependem dela para a lixeira de planos; plano aprovado ou paciente aberto
  impedem. A série fica em `series_apagadas`: a automação não a recebe de novo; carregar a pasta à mão traz de volta.
- **Mamas pela IA** (`posprocessamento.mamas`): a classe única "breast" é separada por um corte só, no vale entre as
  duas mamas (a linha média do corpo corte a corte cortava a ponta de uma mama em corpo assimétrico); cada mama é
  fechada (5 mm), preenchida e levada até a pele (tecido a ≤ 8 mm da máscara e ≤ 8 mm da superfície).
- **Coração pela IA** (`posprocessamento.coracao`): envelope em 3D (fecha reentrâncias e vãos de até 24 mm), buracos
  preenchidos, a maior peça em cada corte; não entra no pulmão (HU < −350) nem nos órgãos vizinhos segmentados
  (esôfago, pulmões, fígado, estômago, traqueia, medula); não cresce em z além do que a IA marcou.
- **Combinar estruturas** (*Estruturas → Nova estrutura → Combinar…*; `operacao: "composta"` em
  `/api/{sid}/estrutura`): lista de operações na ordem — somar, subtrair, interseção —, cada estrutura com a sua
  margem (uniforme ou por direção, em mm; negativa contrai), "aplicar a todas", recorte na superfície do paciente
  (a N mm da pele) e substituição de uma estrutura derivada já existente. A janela fica aberta para a próxima.
- **Contorno à mão**: segurar **Alt** apaga (pincel → borracha; polígono → polígono de apagar); vale para o traço
  inteiro em que o Alt estava apertado no clique.
- **Grandes vasos pela IA** (`posprocessamento.grandes_vasos`, órgão `grandes_vasos`): aorta, cava superior, veias
  pulmonares, tronco e veias braquiocefálicas unidos numa peça só por corte, do topo do coração ao topo do arco
  aórtico; sem ar, osso, traqueia, esôfago e medula. A aorta descendente (longe do grupo) fica de fora.
- **Traqueia** (`posprocessamento.traqueia`): em cada corte o contorno cresce pelo ar ligado à máscara (até 14 mm),
  sem entrar nos pulmões. **Medula** (`posprocessamento.medula`): abertura, maior peça, casco convexo, fora do
  osso; corte com área > 1,5× a mediana dos vizinhos é limitado à forma deles.
- **Mama**: reentrâncias da borda (dentro do casco convexo do corte) fecham quando o tecido é gordura.
- **Revisão automática dos delineamentos** (`tps/ia/revisao.py`, `Sessao._revisar_delineamentos`; `revisar: true`
  em `/contorno/ia`, padrão): ao fim da segmentação cada estrutura é conferida por regras fixas — fora do corpo,
  pedaços soltos, buracos, cortes faltando, mais de uma peça por corte, degrau de área, sobreposição entre órgãos —
  e recebe o acabamento do órgão (coração, traqueia, medula, mama). A estrutura original fica como a segmentação
  entregou; a corrigida é criada como `<nome>_IA`. O que não tem correção automática sai como "conferir". A tela
  mostra o relatório; na pasta de entrada ele vai para os avisos do caso. Os modelos de plano continuam casando
  com o nome original.
- **Revisão dos delineamentos pela IA** (`tps/ia/revisao_claude.py`; `revisar: "auto" | "ia" | "regras" | false`):
  uma imagem por estrutura (6 axiais + coronal + sagital, recortados em volta do órgão, contorno em amarelo) mais
  volume, extensão e achados das regras. A IA responde `ok` / `ajustar` (operações de uma lista fixa, executadas
  pelo TPS numa cópia) / `conferir`. Havendo correção, uma segunda chamada mostra antes (amarelo) e depois (ciano)
  e ela aceita ou recusa; só correção aceita vira `<nome>_IA`. Exige `revisao_imagens: true` na configuração do
  assistente (desligado de fábrica): é a única função que envia recortes da TC — sem nome, ID ou cabeçalho. Sem
  autorização, sem chave ou com falha da API, vale a revisão por regras, com aviso. Tudo o que foi enviado
  (imagens incluídas) fica em `<dados>/ia/claude/revisao-…/`.

## Coração, mama e grandes vasos como se desenha no planejamento (calibrado num caso contornado à mão)

A rede entrega as câmaras cardíacas e a glândula mamária; quem contorna desenha outra coisa. Comparando com um caso
de mama contornado no Monaco (Dice contra o contorno manual; a rede crua entre parênteses):

- **Coração** — `posprocessamento.saco_pericardico`: casco convexo, corte a corte, de coração ∪ aorta ascendente ∪
  cava superior ∪ apêndice atrial, mais 5 mm de tecido em volta (gordura/folheto pericárdico); nada entra em ar,
  osso, pulmões, esôfago, fígado nem na aorta descendente; alisado em z. Dice 0,91 (0,75).
- **Mama** — `posprocessamento.mama_ate_parede`: tecido entre a pele e a caixa torácica (casco de pulmões, coração e
  fígado mais as costelas, seguido corte a corte, + 4 mm), a mais de 25 mm da linha média, à frente da linha axilar
  média, a até 12 mm da mama da rede; músculo encostado na parede sai; a cauda superior fina (área < 50% da maior)
  é cortada. Dice 0,94 (0,90, com vãos na pele e na parede).
- **Grandes vasos** — `posprocessamento.grandes_vasos`: casco de aorta ascendente/arco ∪ cava ∪ braquiocefálicos,
  + 3 mm, do topo do coração ao fim dos braquiocefálicos; sem traqueia, esôfago e aorta descendente.

Coração e mama: a estrutura com o nome do órgão continua sendo a da rede; a versão "como se desenha" sai sempre em
`_IA` (acabamento que define o órgão — a revisão por IA recebe já essa versão para conferir).

Classes de apoio (`segmentacao.APOIO`) entram no pedido sem virar estrutura. O "total" roda em grupos de
`MAX_CLASSES = 8` (a memória cresce com o número de classes) e a saída do segmentador vai para arquivo: se o
processo principal for encerrado pelo sistema (falta de memória), o TPS avisa na hora em vez de esperar o tempo
máximo com os processos filhos pendurados.

Mama, segunda passada: além do que a rede marcou só entra (a) tudo até a pele e (b), em direção à parede, só
gordura colada na mama da rede (5 mm) ou nas reentrâncias dela — peitoral e gordura axilar ficam fora; os cortes
planos (linha axilar, linha média) são reaplicados depois do alisamento; maioria de 5 cortes em z tira os degraus
no sagital. Dice 0,945; volume 1495 cc contra 1490 cc do contorno manual.
Mama, terceira passada (conferida corte a corte contra o contorno manual): em todos os cortes da mama a região é a
faixa inteira pele–parede (não acompanha o afilamento da glândula nas pontas); limite medial a 32 mm da linha
média; limite posterior = borda posterior da mama da rede naquele corte − 4 mm (suavizado em z); gordura entra se
colada na rede (6 mm), nas reentrâncias dela ou a até 20 mm da pele; músculo ligado à parede sai mesmo quando a
rede o marcou. Dice 0,956; 1537 cc contra 1490 cc.
Mama, quarta passada: o peitoral sai por "sombra" — tecido não gorduroso em peça que encosta na parede, e tudo o
que fica entre ele e a parede (mesmo ponto mais próximo da caixa), estendido ~12 mm ao longo da parede; a borda
profunda passa a seguir a face anterior do músculo. Abertura/fechamento de 5 cortes em z tira entalhes no sagital.
Dice 0,97; 1509 cc contra 1490 cc.
Mama, quinta passada (cortes inferiores e médios): o músculo só é tirado da altura da maior área da mama − 30 mm
para cima (peitoral); abaixo disso a faixa vai inteira até as costelas, músculo da parede abdominal incluído. Nas
pontas (área da rede < 75% da maior) o limite posterior é a média entre a borda do corte e a do corte cheio mais
próximo. Na altura do peitoral a caixa ganha mais 3 mm (intercostais/serrátil); recuo posterior de 6 mm.
Dice 0,977; 1505 cc contra 1490 cc.
Mama, sexta passada (z=−79, −73 e 68): abaixo do peitoral a região é o limite inteiro (sem teto de profundidade);
a sombra do músculo se estende ao longo da parede caindo 0,3 mm/mm (até 40 mm), o que fecha o bolso fundo no canto
póstero-lateral dos cortes superiores; na ponta superior o limite posterior recua mais 3 mm.

## Criar plano: do zero ou de template

Os botões de arranjo (AP/PA, laterais, caixa, 3 campos) e a caixa "Plano a partir de modelo" saíram da tela. O
botão **Criar plano** abre uma janela com duas saídas: *Criar do zero* (o plano vazio de sempre) e *Puxar
template*. Template = arquivo YAML: os de fábrica em `dados/modelos_plano/` (arranjos gerais, modelos por sítio,
`vmat_2arcos`, `imrt_5campos`, `imrt_7campos`) e os da clínica em `<dados>/modelos_plano/`.

- `tecnica: 3D | IMRT | VMAT`. Em IMRT/VMAT o template cria os feixes (`campos` ou `arcos`) e devolve os
  `objetivos` (estrutura por TG-263 ou nome, dose em % da prescrição; `@alvo` = o alvo do plano) e as
  `opcoes_inverso`; a otimização fica para o *Calcular*.
- **Novo template do plano atual** (`POST /api/{sid}/modelo_plano/salvar`, `Sessao.modelo_do_plano`): técnica,
  feixes, dose/frações, normalização, objetivos e opções.
- **Apagar** (`DELETE /api/modelos_plano/{id}`): o da clínica é apagado; o de fábrica fica oculto
  (`_ocultos.yaml`) e volta em *Restaurar os de fábrica* (`POST /api/modelos_plano/restaurar`).
- Mama 3D: `margem_posterior_mm: 3` (lado do pulmão) — pulmão ipsilateral V8Gy 22,9 → 19,8% no caso de teste, com
  a mesma cobertura; continua acima de 15%: duas tangentes não cumprem esse limite nessa anatomia.

## Demais órgãos contra o contorno manual (mesmo caso)

Dice total / nos cortes em comum: Coração_IA 0,92 / 0,93; pulmões 0,96 (faltam ~12 mm na base, modelo rápido);
esôfago 0,71 / 0,73 (órgão fino; mesmo volume); medula 0,89 nos cortes em comum (a rede vai além do que foi
contornado); traqueia da rede 0,73 / 0,81. **Traqueia** passou a ter acabamento fixo (`_IA` sempre): luz inteira,
+ 2 mm de parede e corte na carina (onde a luz vira duas peças ou dobra de largura) — 0,87 / 0,90.
Mama: limite posterior na ponta inferior recua conforme a área da rede cai abaixo de 65% da maior (até 16 mm);
limite medial a 34 mm da linha média. Dice 0,977.

VMAT de mama, mais uma rodada: tempo de entrega pedido 300 → 380 s (entregue: 346 s, 1779 UM). No caso de teste:
V95 96,4 → 96,7%; D98 94,1 → 94,4%; D2 106,5 → 106,0%; V107 1,4 → 0,9%; pulmão ipsilateral V8Gy 14,5 → 13,9% e
média 4,15 → 4,02 Gy; coração 1,00 → 0,83 Gy; mama contralateral 1,09 → 1,16 Gy. Adotado (`mama_tempo_entrega_s`).

## Tela: estruturas, roda, abas e Workflow

- **Janela da estrutura** (clique no quadrado de cor ou no nome): além do visual, **nome e cor**
  (`POST /api/{sid}/estrutura/{nome}/editar`, `Sessao.editar_estrutura`). Estrutura aprovada não muda; com o plano
  aprovado, o nome não muda. O nome novo vai para a prescrição, os campos, as densidades, as derivadas e o DVH.
- **Roda do mouse / setas**: para cima, o corte sobe (índice +1); para baixo, desce.
- **"todas as estruturas"**: caixa acima da lista que marca/desmarca todas (fica em estado intermediário quando só
  algumas estão visíveis).
- **Abas arrastáveis** (esquerda, as de dentro de Paciente, as de baixo e as da direita): a ordem fica em
  `localStorage` (`tps_ordem_abas_*`).
- **Workflow** (antes "Abrir plano"): imagens e planos do paciente aberto — TCs do sistema, planos da sessão,
  automáticos e salvos; trocar, abrir e apagar plano salvo dali. RM/PET só aparecem como imagem secundária.
- **3D auto / VMAT auto** pedem o **nome do plano** (`rotulo` em `/plano_automatico`); nome repetido é recusado.

## Pelve contra o contorno manual (um caso ginecológico)

- **Reto** — a rede só tem "cólon": acabava em z=−51 (o contorno manual vai a −102) e, em cima, levava o sigmoide.
  `posprocessamento.reto_completo` (acabamento fixo → `Reto_IA`): para cima, acima da ampola só a continuação do
  tubo, sem aumentar de área; para baixo, segue o tubo de tecido mole cercado de gordura até a borda anal (disco de
  9 mm, até 115 mm de comprimento total ou 16 mm da pele). Dice 0,58 → 0,75. Canal anal, parede retal e a exclusão
  da bolsa intestinal passam a sair do reto completo.
- **Bolsa intestinal** — `envelope_alcas(..., hu, cavidade_mm=40)`: além do fechamento de 12 mm, um de 40 mm em
  que só entra gordura/gás (mesentério). Dice no intervalo contornado 0,82 → 0,89.
- **Fêmur** — `CABECA_FEMORAL_MM` 70 → 115 (cabeça, colo e trocanteres). Dice 0,78–0,81 → 0,95–0,96.
- **Bexiga** — 0,945, sem mudança.
