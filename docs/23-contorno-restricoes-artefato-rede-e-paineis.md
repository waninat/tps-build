# Contorno, restrições por fracionamento, artefato de metal, rede e painéis (rodada de 28/12)

## Contorno (corte axial)

- **Evitar estrutura(s)**: lista "Evitar estrutura(s)" no painel de contorno. O que o pincel ou o polígono desenha
  não entra nas estruturas marcadas; o que já era da estrutura não muda.
- **Parar na borda da imagem**: caixa "parar na borda da imagem" + tolerância em HU. Do que o traço cobre, fica só
  o tecido com HU a até a tolerância do tecido onde o traço começou e ligado a ele (`Sessao._limitar_pela_borda`:
  imagem levemente suavizada, mediana num disco pequeno em volta do primeiro ponto, componente ligada à semente).
  Com tolerância pequena o pincel fica justo na borda; com grande, vira o pincel comum.
- **Ctrl ao desenhar** (pincel ou polígono): fecha os vazios da estrutura no corte — desenhou o contorno de fora,
  o miolo vem junto. O preenchimento também respeita o que é para evitar.
- **Teclas com pincel/borracha**: ↑ e ↓ mudam o raio; Delete apaga a estrutura do corte. **Page Up / Page Down**
  trocam de corte (próximo / anterior) em qualquer situação; sem ferramenta de contorno, ↑ ↓ continuam trocando de
  corte.
- **Ctrl+arrastar** no corte (fora do modo de contorno): brilho e contraste, como o botão direito arrastando. O
  mover (pan) passou para **Shift+arrastar** (e continua no menu da vista).
- "Nova estrutura" virou **Operações com Estruturas**.

## Densidade atribuída à estrutura (correção)

O valor entrava, mas a linha fechava logo depois e parecia que nada tinha acontecido; sem plano em rascunho o campo
ficava desabilitado sem dizer por quê. Agora a linha fica aberta, o botão mostra o valor em uso ("ρ 1.2"), Enter
confirma, aparece o aviso do que foi aplicado (forçar ou preencher) e o campo desabilitado diz o motivo.

## Lâminas selecionadas → ajustar a uma estrutura

Com lâminas selecionadas (Ctrl / Shift), botão direito no BEV › "Ajustar as N lâminas selecionadas a uma
estrutura…": estrutura, margem, estrutura a proteger (opcional) com a margem dela, e se a proteção pode cortar a
estrutura ajustada. Só as selecionadas mudam; as outras lâminas e os jaws ficam. A abertura é a do ajuste do campo
inteiro calculada numa cópia (`Sessao.ajustar_laminas_selecionadas`), e cada lâmina escolhida vai para onde
estaria ali; o par por onde a estrutura não passa fecha.

## Restrições sugeridas ao criar o plano

`dados/restricoes/conjuntos/*.yaml`: conjuntos por sítio e fracionamento, no mesmo formato do protocolo da clínica,
com a faixa de dose por fração e de número de frações em que valem. Ao criar o plano (do zero ou de template), se
algum conjunto combina com o fracionamento, abre a janela com os conjuntos — o que combina com o sítio e o
fracionamento vem marcado como sugerido — e o escolhido fica no plano (`Plano.protocolo_restricoes`; não entra no
hash do tratamento). Troca-se depois em Avaliação › Restrições › Conjunto…. A clínica põe os seus em
`<pasta de dados>/restricoes/conjuntos/` (um arquivo de mesmo nome substitui o de fábrica).

| Conjunto | Fracionamento | Fonte |
|---|---|---|
| Mama 40 Gy / 15 fx | 2,6–2,75 Gy × 15–16 | Restrições do serviço (ver doc 25) |
| Mama 26 Gy / 5 fx | 5,0–5,5 Gy × 5 | FAST-Forward |
| Próstata 60 Gy / 20 fx | 2,9–3,1 Gy × 19–20 | CHHiP |
| Próstata SBRT 36,25 Gy / 5 fx | 7,0–7,5 Gy × 5 | PACE-B |
| (padrão) QUANTEC / ICRU | 1,8–2,0 Gy | já existia; continua valendo quando não se escolhe conjunto |

Conferidos contra tabelas publicadas: FAST-Forward 26 Gy/5 (pulmão ipsilateral V8Gy < 15 %, coração V1,5Gy < 30 % e
V7Gy < 5 %, alvo V95 % > 95 %, V105 % < 5 %, V107 % < 2 %, máximo < 110 %), CHHiP 60 Gy/20 (reto 24,6/80, 32,4/70,
40,8/60, 48,6/50, 52,8/30, 57/15, 60/3; bexiga 40,8/50, 48,6/25, 60/5; cabeças femorais 40,8/50; bulbo 40,8/50 e
48,6/10) e PACE-B (reto V18,1Gy < 50 %, V29Gy < 20 %, V36Gy < 1 cm³; bexiga V18,1Gy < 40 %, V37Gy < 10 cm³; cabeça
femoral V14,5Gy < 5 %; bulbo V29,5Gy < 50 %; alças V18,1Gy < 5 cm³ e V30Gy < 1 cm³). **Não conferidos em fonte
primária nesta rodada**: os valores de 40 Gy/15 (são os mesmos percentuais da dose do FAST-Forward: 12 Gy, 2 Gy e
10 Gy) e o limite de alças do CHHiP (40,8 Gy < 17 cm³, marcado "conferir" no arquivo). São pontos de partida: a
clínica revisa e aprova os seus.

"Pulmão ipsilateral" (`Lung_Ipsi`) é resolvido pelo lado do alvo: dos dois pulmões, o mais perto do centro do alvo.
O aviso de "dose por fração fora de 1,8–2,0" só aparece com o protocolo geral; com um conjunto, o aviso é se o
fracionamento do plano sai da faixa do conjunto.

## Redução de artefato metálico (`tps/imaging/mar.py`)

Ferramentas › Reduzir artefato de metal na TC…. Método NMAR, corte a corte, só nos cortes com metal (HU acima do
limiar, 2500 por padrão): tira o metal da imagem, reprojeta o corte, marca o traço do metal no sinograma, normaliza
por uma imagem prévia (ar, osso e o resto suavizado), interpola através do traço, e reconstrói **só a diferença**,
que é somada em HU à imagem original. O metal volta com o valor original.

- Numa imagem sintética com duas hastes e artefato simulado no sinograma, o erro médio fora do metal caiu de 108
  para 21 HU (0,9 s por corte de 512²). **Não foi testado em TC real com prótese** (não há uma aqui): mande uma e
  eu confiro.
- **Tem custo onde não há artefato.** Num corte real de tórax, sem artefato, com um "metal" pintado ao lado do
  mediastino (o pior lugar: pulmão de um lado, coração do outro), a correção mexeu em média 11 HU no corpo longe do
  metal (p95 35 HU) e 60 HU nos 2,5 cm em volta dele — são riscos finos novos, da interpolação. Vale quando as
  rajadas do metal são piores que isso; não é para rodar por rotina em toda TC com um clipe.
- É aproximação: não há os dados brutos do tomógrafo, a geometria real é de leque e as correções do fabricante não
  são conhecidas. Reduz as rajadas; não recupera o que o metal escondeu. A imagem tem que ser conferida.
- A TC original (DICOM) não muda: os cortes corrigidos ficam em `mar_tps.npz` na pasta do caso, são reaplicados ao
  abrir, e Ferramentas › Reduzir artefato › Desfazer devolve o original.
- Só sem plano na sessão e sem planos salvos naquela TC (a dose deles foi calculada na imagem como estava).

## Acesso pela rede

Ferramentas › Acesso pela rede…: liga o servidor do TPS para os outros computadores (grava `rede.yaml` na pasta de
dados; vale ao reabrir o TPS) e mostra o endereço — `http://<IP deste computador>:8770`. Nos outros computadores é
só abrir o endereço no Edge ou no Chrome e entrar com usuário e senha. Os dados e os cálculos ficam no computador
do TPS, que precisa estar ligado com o TPS aberto.

- O instalador cria a regra do firewall do Windows para o `TPS.exe` (redes privada e de domínio) — vale também
  para o receptor DICOM.
- A configuração do primeiro usuário e a própria tela de acesso pela rede só funcionam no computador do TPS.
- A conexão é HTTP sem criptografia, para a rede interna da clínica.
- Pelo navegador, as pastas são as do computador do TPS e o botão de escolher pasta não existe (digita-se o
  caminho). **Não testado de outro computador de verdade** nesta rodada — só o servidor aceitando e recusando
  conforme a origem.

## Histórico no Workflow

Botão direito na imagem ou no plano › Ver histórico…: quem criou e quando, última edição, quem aprovou, e a lista
das ações (da trilha de auditoria, mais o que está gravado no plano e os eventos do caso). A partir desta versão
cada registro da auditoria leva a imagem e o plano a que se refere; nos antigos isso é deduzido pela sequência da
sessão. Ações repetidas em sequência (cada pincelada é um registro) viram uma linha com a contagem.

## Painéis

- **Esconder os painéis laterais** (Exibir, ou F9) agora deixa o centro ocupar a tela toda. Antes as colunas
  sumiam mas as vistas caíam numa coluna de largura zero.
- **Fixo / escondido**: caixa "fixo" na linha de abas de cada painel (esquerda, direita, de baixo). Desmarcada, o
  painel se recolhe na borda — as laterais viram uma tira com os nomes das abas, o de baixo fica só com a linha de
  abas — e abre por cima das imagens quando o mouse passa, fechando ao sair (espera enquanto se digita num campo
  ou se escolhe numa lista). Exibir tem "Fixar todos" e "Painéis escondidos na borda". A escolha fica guardada.


## Artefato de metal: ajuste num caso real (28/12, depois da 0.9.24)

Caso: mama direita com expansor e porta metálica, TC GE de 0,98 mm × 2,5 mm, 12 cortes com a porta. Na 0.9.24 a
correção tirava parte das faixas mas deixava riscos claros atravessando o coração e mexia na arcada dentária, que
nem tinha artefato. O que mudou em `tps/imaging/mar.py`:

- **Traço do metal com 4 mm de folga.** Foi o que mais pesou: o clarão em volta do metal também está corrompido
  no sinograma; com o traço só do tamanho do metal sobravam os riscos claros.
- **Prévia em classes chapadas, em duas passadas**: ar = 0, tecido mole = 1, pulmão bem suavizado, osso com o
  valor dele. A segunda passada parte do resultado da primeira (que já tem bem menos risco que a interpolação
  linear). A prévia suavizada da 0.9.24 carregava os riscos da interpolação linear para dentro da correção.
- **Máscara do metal**: núcleo acima do limiar crescido até 80 % dele a no máximo 4 voxels (a casca do metal), e
  fora o que encosta na borda do campo de reconstrução (o brilho de braço truncado era tratado como metal).
- **Escolha de onde corrigir.** A janela lista as regiões com metal ao longo de z, e só a que contém o corte na
  tela vem marcada. Esmalte, coroas e obturações saturam como metal (neste caso, 21 cortes da arcada), e corrigir
  a arcada piora a imagem — não há como separar dente de metal só pelo HU.

Resultado no caso (12 cortes da porta, 18 s em 2 núcleos):

| | Antes | Depois |
|---|---|---|
| tecido a até 4,5 cm do metal abaixo de −200 HU (faixas escuras) | 10,1 % | 2,1 % |
| idem, acima de 250 HU (clarão) | 8,7 % | 1,4 % |
| PTV da mama, densidade relativa nos cortes corrigidos | 1,049 ± 0,256 | 1,041 ± 0,200 |
| coração, idem | 1,049 ± 0,029 | 1,049 ± 0,033 |

O que sobra: riscos fracos novos atravessando o coração nos cortes em que o artefato original era leve (o desvio
padrão no coração sobe de 0,029 para 0,033), e um resto de risco dentro do expansor nos dois cortes piores. No
teste sintético o erro médio fora do metal vai de 108 para 19 HU. Continua sem teste em prótese de quadril.

### Segunda rodada no mesmo caso (cortes com cúpula + ímã)

Retorno: os cortes 70, 75 e 77 ficaram ótimos; 71, 72 e 73 ainda precisavam melhorar. Nesses três a porta
aparece em dois pedaços de metal (a cúpula e o ímã) e sobrava um borrão claro entre eles, além de agulhas
claras e escuras saindo do metal.

O que mudou em `corrigir_corte`:

- O traço trocado no sinograma passou a cobrir, além do metal com 4 mm de folga, o **clarão colado no metal**
  (acima de 300 HU, até 5 mm do metal e ligado a ele) e o **vão entre pedaços de metal próximos** (fechamento
  de 8 mm). É entre dois metais que os raios saem mais errados.
- Na prévia, o que é claro dentro do vão não é tratado como osso.
- Acabamento da região colada no metal (onde não há informação que preste): o que era clarão não pode virar
  buraco (mínimo de 150 HU abaixo do tecido em volta, medido na imagem já corrigida) e mediana 5×5 só nessa
  região, sem mexer no metal.

Medido (mesma conta da rodada anterior, tecido a até 4,5 cm do metal, 8 cortes): abaixo de −200 HU
10 % → 2,2 % (versão anterior) → 1,7 %; acima de 250 HU 10 % → 2,6 % → 1,1 %. PTV MAMA D: densidade relativa
1,049 ± 0,256 → 1,038 ± 0,191. Coração 1,049 ± 0,029 → 1,049 ± 0,032 (não piorou nem melhorou). No fantoma
sintético (dois metais, osso no meio) o erro médio foi de 19 para 23 HU — o traço mais largo custa um pouco
quando não há clarão; com 6 mm de alcance do clarão em vez de 5 o custo subia para 31 HU, por isso 5.

O que continua: faixas fracas no coração nos cortes 72–73 e, colada no metal, a imagem é estimativa (lisa),
não medida. A casca fina de metal em volume parcial fica mais fina.

### Terceira rodada (rajadas e regiões pretas que ainda sobravam nos cortes 71–73)

Retorno: os três cortes continuavam com rajadas e regiões pretas. Testado e descartado, por não mudar nada
visível: o dobro de ângulos na reprojeção, pontas da interpolação suavizadas, prévia do pulmão mais nítida a cada
passada, tecido mole da prévia com o valor medido (este piorou).

O que resolveu, as duas coisas em `tps/imaging/mar.py`:

- **A correção é aplicada 3 vezes em cadeia** (`repeticoes=3`). A reprojeção é feita a partir da imagem, e uns
  3 % do artefato reprojetado caem fora do traço do metal; é isso que voltava como rajada fina e mancha escura
  colada no metal. Num corte simulado (anatomia do corte 75, metal do corte 72, erro com ruído só no traço) o
  erro médio fora do metal foi 41 HU sem correção, 23 com uma vez, 16 com duas, 13 com três, 11 com quatro.
  Ficou em 3: com 4 ou 5 aparece um disco liso em volta do metal.
- **Na prévia, vão escuro estreito perto do metal vira tecido**: o que parece ar/pulmão a até 4 cm do metal mas
  cabe num fechamento de 12 mm de raio entre tecido mole é faixa do artefato. Antes a prévia guardava o buraco.

Medido no caso real (mesma conta): abaixo de −200 HU 1,7 % → 0,5 %; acima de 250 HU 1,1 % → 1,0 %.
PTV MAMA D 1,039 ± 0,189; coração 1,049 ± 0,033.

Custos: o tempo triplica (12 cortes: 18 s → 63 s em 2 núcleos). No fantoma sintético sem ruído o erro médio
subiu de 23 para 25 HU. Continuam faixas fracas no coração nos cortes 72–73 e, no 73, um leque um pouco mais
claro acima da porta.

### Quarta rodada (marcas do usuário sobre o resultado)

O usuário marcou na imagem: em amarelo, onde ficou preto e deveria ser cinza (faixa atravessando a região
medial e a mama do outro lado, parede lateral do outro lado, abaixo da porta nos cortes 71–73); em azul, onde
ficou cinza e é metal (a cúpula da porta nos cortes 72–73, a casca em "U" nos cortes 75–77). As marcas foram
lidas da imagem e viraram máscaras para medir.

Achados:

- **A faixa preta longe do metal era dano da própria correção, não resto do artefato.** Na prévia, a transição
  pele–ar (e pulmão–parede) caía na classe "pulmão", que é suavizada em 6 mm. Para os raios que passam pelo
  metal e correm rente à pele, a correção então borrava a pele de verdade: tecido logo abaixo escurecia, ar logo
  acima clareava. Nas marcas amarelas a fração abaixo de −200 HU era 13 % no original e tinha subido para 26 %.
  Agora a prévia tem **bordas nítidas**: fora do corpo (ar ligado à borda da imagem, cortado em −500 HU) = 0;
  dentro, tecido = 1; região escura só é pulmão/gás se tiver ar de verdade (mais de 3 % abaixo de −700 HU), e aí
  é suavizada só por dentro. Faixa escura sem ar nenhum fica como tecido. Fração abaixo de −200 HU nas marcas:
  3 %. As faixas do coração nos cortes 72–73 também sumiram (coração 1,050 ± 0,029, igual ao original).
- **A casca do metal estava fora da máscara.** A cúpula tem parede fina: fica entre 700 e 2500 HU por média de
  volume, abaixo do limiar, e era tratada como clarão. `_com_a_casca` junta ao metal as cristas finas da imagem
  original que contornam o metal (normal da crista apontando para o centro); as radiais são rajadas e ficam de
  fora. Só cresce a partir de partes finas do metal: em volta de metal maciço a "crista" é a borda borrada dele,
  e juntá-la piorava o fantoma sintético (23 → 33 HU); com a restrição ficou em 23,5.

Medido no caso real: tecido a até 4,5 cm do metal abaixo de −200 HU 0,5 % → 0,2 %; acima de 250 HU
1,1 % → 0,7 %. Corte simulado com ruído: 41 → 11,7 HU. Tempo igual (63 s nos 12 cortes).

Fica: um disco liso fraco em volta da porta nos cortes 71–74 e riscos finos fracos dentro do expansor.

### Quinta rodada (segunda imagem marcada pelo usuário)

Marcas novas: amarelo abaixo da porta (cortes 71–73), numa região entre o expansor e a pele do lado medial
(71–73) e junto ao esterno (73, 75); azul nos vãos entre os arcos (70), no lado esquerdo do anel (72) e em toda a
casca em "U" (77), que estava fina.

- **Casca:** piso de 700 → 450 HU e crista de 250 → 180 HU, mais 1 pixel de beirada onde a imagem ainda passa
  do piso; o alcance passou a ser contado a partir das partes finas do metal (12 mm) e não de qualquer metal,
  para não pegar uma rajada clara junto à parede do tórax. Nas marcas azuis a fração acima de 300 HU foi de
  61 → 100 % (corte 70), 35 → 57 % (72) e 62 → 88 % (77).
- **Abaixo da porta:** `_desconfiar_do_que_mudou_muito`, depois das 3 repetições. No tecido mole, cada voxel
  recebe confiança w = exp(−(mudança/220 HU)²) e passa a valer w·corrigido + (1 − w)·média do tecido mole
  confiável em volta (4, 8 ou 16 mm). Ilhota clara pequena (< 60 mm²) onde a correção mexeu mais de 250 HU é
  tratada como resto de rajada, não osso. Média nas marcas abaixo da porta: −37 → −4, −59 → −48, −58 → −33 HU
  (o fluido do expansor longe do metal mede perto de 0). Com escala de 150 HU ficava mais liso mas apagava a
  cápsula do expansor perto da porta; por isso 220.
- **Região medial entre expansor e pele e junto ao esterno: não mudou, e provavelmente é gordura.** Mede
  −105 a −130 HU e ficou igual em todas as variantes testadas (traço de 8 mm, clarão de 10 mm, metal dos cortes
  vizinhos somado ao traço). A gordura da outra mama mede −115 a −120 HU. Testado e descartado: pontas da
  interpolação por mediana de vários canais (criava riscos novos).

Fantoma sintético 25 HU; corte simulado 11,6 HU; 12 cortes em 68 s.

Ajuste logo depois: com a beirada de 1 pixel no piso de 450 HU os arcos engordavam e se fundiam (cortes 70 e
75 com o metal menos demarcado). A beirada ficou só onde a imagem passa de 1200 HU. Marcas azuis acima de
300 HU: 71 % (70), 38 % (72), 73 % (77) — entre a quarta rodada e a versão com beirada larga.

### Contorno do metal

Retorno: o metal estava com as bordas pouco definidas. A máscara vem de limiar numa imagem cheia de artefato e
sai com rebarbas e degraus; devolvida crua, a borda fica serrilhada. `_definir_bordas_do_metal` (último passo):
tira o pixel de metal com menos de 2 vizinhos de metal, põe o de fora com 5 ou mais, e desenha a borda em média
de volume — a forma suavizada (0,7 pixel) vira a fração de metal de cada pixel, e o valor é
tecido + fração × (metal − tecido). O miolo do metal fica com o valor original. Com a rampa entre 0,32 e 0,72 a
área acima de 300 HU praticamente não muda (259 → 269 pixels no corte 70); com 0,22–0,65 o metal engordava 12 %.
O teste passou a exigir o miolo intacto e todo o metal acima de 1500 HU, em vez de metal idêntico pixel a pixel.

Comparação final do contorno (A = casca inteira, B = só acima de 1200 HU, C = só acima de 1500 HU): o usuário
escolheu a **C**, que virou o padrão (`casca_min_hu=1500`). É a mais fina e parecida com a peça em janela larga;
em troca, no corte 72 o anel da cúpula quase some e nos cortes 72–73 voltam alguns pontos escuros abaixo da
porta e um risco claro na cápsula.

### Acesso pela rede não funcionava (29/12)

Relato: o acesso de outro computador da rede não funciona (0.9.25). Aqui o servidor responde pelo endereço da
rede; o que não é testável aqui é o firewall do Windows, e é onde está a causa mais provável: o instalador
criava a regra só para redes **privada e de domínio** e só para `TPS.exe`. Com a rede classificada como
"Pública" no Windows (o padrão de muita rede cabeada) a entrada fica bloqueada; e o atalho "TPS no navegador"
usa `TPS-cmd.exe`, que não tinha regra.

- Instalador: regra em todos os tipos de rede, para os dois executáveis.
- Janela "Acesso pela rede": mostra como o Windows classifica a rede e se o firewall está liberado para este
  programa (`/api/rede/firewall`, consulta por PowerShell; `avaliar_firewall` é função pura, com teste), avisa
  regra de bloqueio, tem botão "Liberar no firewall" (pede a confirmação de administrador), avisa quando a porta
  configurada estava ocupada e o TPS abriu em outra, e traz o passo a passo do que conferir.

Não verificado: nada disto rodou em Windows (a consulta e o botão dependem do PowerShell de lá).
