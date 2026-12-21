# Relatórios, DRR, TC estendida, várias lâminas e velocidade (rodada de 18/12)

## Relatórios (`tps/app/relatorio_pdf.py`)

- **Os três cortes sempre com a isodose de prescrição.** `alvos_com_dose(s)` lista os alvos e a dose de cada um
  (objetivos do tipo alvo; nome com número — `PTV50`, `PTV4500`; o alvo da prescrição). Com um nível de dose, os
  três cortes passam pelo centro do alvo; com dois, axial e sagital no de dose maior e coronal no outro; com três,
  um corte por alvo. Em cada corte: a isodose de prescrição daquele alvo em amarelo grosso, 95 % tracejada, 107 %
  só no nível da prescrição do plano, a prescrição dos outros alvos pontilhada, o contorno do alvo mais grosso e o
  título "Axial — PTV50: 50 Gy". Janela de CT fixa (antes cada corte se autoescalava) e quadro recortado no corpo.
- **Relatório do médico em uma página**: fontes menores, cobertura por alvo (V95 %, V100 % da dose *dele*), DVH
  compacto ao lado da tabela de órgãos, tudo dentro de um `KeepInFrame` que encolhe se precisar.
- **Relatório da física**: sai a tabela de estruturas e doses (fica a de restrições) e entra a "Cobertura dos
  alvos"; a conferência independente de UM vai para o fim, com um parágrafo dizendo como é feita; a aprovação
  fecha o relatório em negrito sobre fundo amarelo ("APROVADO POR … em …" ou "PLANO NÃO APROVADO").

### Como é a conferência independente de UM

`tps/planejamento/um_tabela.py`. Não usa o motor de dose: para cada campo calcula a dose no ponto de referência
pelas tabelas medidas da máquina — TMR na profundidade radiológica, Sc e Sp no quadrado equivalente (Clarkson por
setores na abertura do MLC, segmento a segmento), OAR fora do eixo, fator de bandeja/cunha, inverso do quadrado — e
compara com a dose do CCC naquele ponto. Tolerância: 3 % por campo em 3D; em IMRT/VMAT, 5 % no ponto composto (os
campos somados), porque campo a campo o ponto cai em gradiente. É independente do algoritmo, mas não dos dados: usa
as mesmas medidas de comissionamento.

## DRR (`tps/app/drr.py`)

O check film e o fundo do BEV usavam a soma da densidade relativa ao longo do raio: no check film, na resolução
do CT mas com 400 px, passo de 1,5 mm e a mesa junto; no BEV, na grade de dose (3–4 mm). Agora:

- integral no CT em numba, passo de 1 mm, só no trecho do raio que cruza o volume, 0,4 mm/px no check film
  (480–900 px) e 512 px no BEV;
- atenuação "de quilovoltagem": o osso (HU > 120) pesa 2,6× a mais, o ar (< −850 HU) não conta;
- fora do contorno externo é zero: a mesa e os imobilizadores somem;
- acabamento: contraste local (tira a tendência da espessura do paciente e normaliza pela vizinhança de 18 mm),
  nitidez leve, osso claro sobre fundo preto; retícula e textos do check film em cores claras.

O volume de atenuação fica guardado na sessão enquanto o CT e o externo não mudam (0,7 s por DRR depois do
primeiro). Limite que continua: com cortes de 3 mm, o degrau entre cortes aparece na direção crânio-caudal.

## Rasterização por varredura (`tps/raster.py`)

Polígono → máscara pela regra par-ímpar em numba, no lugar do teste ponto a ponto do matplotlib. Mesmo resultado
(conferido em polígonos aleatórios, inclusive os que se cruzam), dezenas de vezes mais rápido: o corpo na
resolução do CT (123 cortes de 512²) caiu de 31 s para 0,1 s. Vale para abrir RTSTRUCT, editar contornos, o
acabamento do contorno automático e o DRR. Eixos não uniformes continuam no caminho antigo.

## Plano: Salvar como e botão direito

- **Arquivo › Salvar como…**: cópia do plano com outro nome, já gravada (`/plano/copiar` com `salvar: true`); passa
  a ser o plano de trabalho e o original fica como está.
- **Botão direito num plano** (aba Workflow e seletor de planos): Abrir, Renomear…, Copiar…, Excluir…. Renomear um
  plano salvo leva o arquivo para o nome novo e manda o antigo para a lixeira (antes ficavam os dois na lista).
  Plano aprovado não renomeia nem exclui; plano automático ainda não aberto só abre e copia.
- Correção: a aba Workflow lia `resumo.planos`, que não existe (`planos_sessao`): os planos da sessão não
  apareciam nela.

## Estender a TC (`Sessao.estender_ct`, `imaging.ct.estender_serie`)

Ferramentas › Estender a TC (cabeça / pés)…: N cortes em cada sentido, cópias do último corte daquela extremidade,
no mesmo passo e na mesma grade. Os cortes novos são DICOM na pasta do caso, com UID próprio e
`ImageComments = "TPS: corte estendido (copia do corte da extremidade)"`; os originais não mudam. O contorno
externo é repetido nos cortes novos (os outros contornos não); a grade de dose ganha planos nas pontas com o mesmo
alinhamento, então as máscaras existentes continuam valendo. `extensao_tps.json` na pasta guarda quantos cortes
foram acrescentados, para o externo do RTSTRUCT acompanhar ao reabrir. Só sem plano na sessão e com as estruturas
não aprovadas; planos já salvos dessa TC reabrem sem a dose (a grade mudou) e pedem novo cálculo.

## Várias lâminas no BEV

Ctrl+clique soma/tira uma lâmina da seleção; Shift+clique pega o bloco entre a última clicada e esta (do mesmo
banco); arrastar qualquer selecionada move todas pelo mesmo deslocamento; clicar fora ou Esc limpa. O servidor
recebe a lista (`laminas: [{par, banco, pos}]`) e aplica as mesmas regras mecânicas de uma lâmina só.

## Velocidade

### Contorno automático

Medido na TC de tórax de 123 cortes (512², 3 mm), CPU de 2 núcleos, pedindo coração, pulmões, medula, esôfago,
traqueia, grandes vasos e as duas mamas:

| Etapa | Antes | Agora |
|---|---|---|
| rede geral (16 classes de tórax) | 3 rodadas de ~51 s; a 2ª morria por memória | 1 rodada, 45 s |
| rede das mamas (alta resolução) | 476 s | 294 s |
| acabamento no TPS (mamas, coração, pulmões, revisão) | 220 s | 24 s |
| **total** | **~14 min** (quando não faltava memória) | **~6 min** |

- **Volume de rótulos.** O TPS entrega o volume já lido (NIfTI, recortado na caixa do paciente) e recebe um único
  volume de rótulos, em vez de um RTSTRUCT por grupo de 8 classes: a conversão para RTSTRUCT era o que gastava
  memória e obrigava a repetir a rede. Leitura e escrita do NIfTI são do próprio TPS (`ler_rotulos`,
  `gravar_nifti`), sem biblioteca nova; os contornos saem da máscara da rede sem perda (conferido: rasterizar o
  contorno devolve a máscara). Se a versão instalada não devolver a tabela de rótulos, vale o caminho antigo; se
  faltar memória com muitas classes, repete em grupos de 8.
- **Mamas.** O ganho da rede das mamas (476 → 294 s) vem de receber o volume recortado na caixa do paciente; a
  mama acabada fica a Dice 0,99 (E) e 0,98 (D) da obtida pelo caminho antigo. Há um recorte mais justo, só a
  região das mamas (`caixa_das_mamas`), que leva a 194 s — mas aí a mama acabada cai para 0,98 e 0,96 da original
  (a rede não responde igual quando a caixa muda), e o acabamento foi calibrado contra contorno manual com a TC
  inteira. Fica **desligado**; liga-se com `mamas_regiao: true` em `<pasta de dados>/ia/preferencias.yaml`.
- **Acabamento** (`posprocessamento.mama_ate_parede`, `Sessao._estrutura_de_volume`), com resultado idêntico voxel
  a voxel ao de antes: casco convexo pelos extremos de cada linha (30× mais rápido que triangular todos os
  pontos); a "sombra" do músculo espalhada só a partir dos pontos da parede que têm músculo (era uma dilatação em
  tons de cinza da imagem inteira, 1,1 s por corte); a caixa torácica calculada uma vez para os dois lados;
  dilatação/erosão de 18 mm pela transformada de distância; suavização e preenchimento só na caixa da estrutura.
- **Instalação.** O PyTorch atual removeu uma função que o `timm` fixado pela rede ainda usa, e a segmentação
  morria ao abrir. O instalador confere se a rede importa e, se não, atualiza o `timm`; a mensagem de erro agora
  diz para reinstalar.
- **Estatísticas de uso desligadas.** O TotalSegmentator avisa os autores a cada rodada (tarefa, versão, sistema;
  nada do paciente). O TPS desliga isso no arquivo de configuração dele antes de rodar.
- **Placa de vídeo**: já é aceita (instalação com a opção GPU NVIDIA; Ferramentas › Segmentação automática ›
  dispositivo). É onde está o ganho grande que resta para as mamas: a rede de alta resolução leva minutos na CPU e
  dezenas de segundos numa placa de 8 GB. Não foi medido aqui (este ambiente não tem placa).

### Cálculo

Perfil de um campo no CCC (grade de 3 mm, 2,6 milhões de voxels, 2 núcleos): 13 s, dos quais 11 s na superposição,
que já é código compilado e paralelo; o resto (DVH, restrições, conferência de UM) soma 0,5 s. Só os campos
alterados são recalculados. Um atalho exato (pular o trecho do raio antes do feixe) não rendeu nada, porque a
transmissão das lâminas deixa TERMA em quase toda a grade. O que sobra é mudar a física (cortar o transporte longe
do campo) ou reescrever a superposição para placa de vídeo — as duas coisas exigem revalidar contra o
comissionamento e ficaram fora desta rodada.

## Tela

Lista de estruturas sem os campos de densidade em cada linha (botão ρ abre os da estrutura; fica aceso quando há
densidade atribuída), nomes inteiros, "todas as estruturas" alinhada, abas da direita numa linha só, DVH na
largura do painel.

## Workflow em árvore (21/12)

A aba Workflow passou de duas listas (imagens, planos) para a árvore do paciente, como no Monaco:
estudo › imagem › conjunto de estruturas › planos (`tps/app/workflow.py`, `GET /api/{sid}/workflow`).

- **Estudo**: o `StudyInstanceUID` do cabeçalho; mostra o StudyID (ou a data) e a descrição. Abre e fecha, e o
  estado fica guardado no computador.
- **Imagem**: cada TC do paciente (caso), com a descrição da série, a data e o número de cortes. A que está
  aberta fica em azul itálico. Clicar abre a imagem sem plano.
- **Conjunto de estruturas**: o RTSTRUCT da pasta (ou "Estruturas do TPS"), com ✓ quando aprovado.
- **Planos**, debaixo da imagem em que foram feitos: os da sessão, os salvos (pela pasta da TC gravada no plano) e
  os automáticos. ✓ verde no aprovado; o aberto em azul itálico. Botão direito: abrir, renomear, copiar, excluir.
- **Fusão**: as duas imagens ficam ligadas por um conector à direita e ganham o sinal ⇄. A ligação é gravada no
  caso da TC principal quando a secundária é carregada (`fusoes` no caso.yaml), então continua aparecendo depois;
  o registro em si (rígido/deformável) ainda vive só na sessão.

Limites: a fusão do TPS só carrega TC como secundária, então RM e PET ainda não aparecem na árvore; plano salvo
cuja TC não existe mais vai para "Planos sem imagem".
