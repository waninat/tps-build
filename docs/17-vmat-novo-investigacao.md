# 17 — VMAT novo: investigação e mudanças (ramo `vmat`)

Situação em 28/11/2026. Não clínico. Caso de referência: pelve com cadeias, 50 Gy em 25 frações, plano VMAT do Monaco 6.1.4 para o Precise (MLCi).

## Referência (Monaco)
- **Arco:** um feixe em ida e volta (187°→350°→187°), 302 pontos de controle, 1124,6 UM.
- **Janela:** estreita (~2 cm) varrendo, com os jaws X acompanhando. A 1ª passada trata a metade −x do alvo, a 2ª a metade +x.
- **Entrega estimada:** ~236 s (com os nossos limites: 6 °/s, 2 cm/s, 500 UM/min).
- **Dose:**
  - HI 0,071; CI Paddick 0,72; R50 7,99;
  - Dmax 110,6%, dentro do PTV;
  - doses médias: reto 36,8 Gy; bexiga 33,7; alças 19,6; fêmures 9,1 e 10,5; genitália 15,2.
- **Queda de dose** fora do PTV (média): 96% a 3–6 mm; 82% a 9–12 mm; 56% a 20–25 mm; 42% a 30–40 mm.

## O que foi medido
1. **O motor de dose não é o problema.** O plano do Monaco recalculado no nosso CCC (3 mm) dá +2,4% de média no PTV, com desvio de 1,5%. No corpo acima de 10% da dose o desvio é de 2%.
2. **O VMAT 0.9.11** (2 arcos, objetivos das regras), normalizado como o Monaco:
   - bexiga ~40 Gy; fêmures 16–20 Gy; R50 9,3;
   - 47 min de otimização neste ambiente (2 núcleos).
3. **Causas:**
   - **Objetivos sem "empurrar":** o custo só tinha os limites do protocolo (ex.: reto V30 ≤ 60%) e um tecido normal frouxo. Cumprido isso, parava.
   - **Fluência do setor projetada no ângulo errado:** o setor de 40° virava janela deslizante. A ±20° do meio do setor, um ponto a 5 cm do isocentro está 1,7 cm fora do lugar.
   - **Modelo rápido por intervalo errado em 30–50% por abertura** (16% na dose total):
     - o borramento entre pares usava um gaussiano amostrado no centro da célula de 10 mm: ~0% de vazamento para o par vizinho, quando o certo é ~14%;
     - não tinha transmissão;
     - não tinha dose fora do campo (20–25% da dose dos fêmures).
   - **Etapa de lâminas sem efeito:** com esse modelo, a otimização direta não melhorava o custo real.
   - **Polimento na grade fina:** piorava e era descartado, depois de gastar ~25 min.
   - **Importação de RTPLAN:** arcos vinham como campo estático (corrigido).

## O que mudou
- **Importação de arcos** (`importacao/rtplan.py`): pontos de controle, sentido e UM. Permite recalcular e comparar planos de outro TPS.
- **Redução automática de dose** (`imrt.Custo.reducoes`, `ajustar_reducao`):
  - cada órgão, um anel de 3 cm e todo o tecido normal entram com média + quadrática da dose;
  - o fator sobe enquanto o alvo ficar dentro da heterogeneidade pedida (D2/D98; padrão 7,5%);
  - a faixa do alvo e um teto na casca PTV − CTV mantêm o máximo dentro do CTV;
  - a queda de dose por distância foi calibrada (`limite_queda`).
- **Modelo por intervalo novo** (`vmat.ModeloIntervalos`):
  - penumbra com média por célula entre pares;
  - dois gaussianos largos;
  - termo de fração aberta, transmissão e dose fora do campo;
  - coeficientes ajustados à dose do motor (`calibrar`); o erro na dose total caiu de ~16% para ~4,5%.
- **Arcos por geração de colunas** (`gerar_por_colunas`):
  - cada abertura nasce no seu gantry, com o mesmo custo, respeitando o percurso das lâminas até as vizinhas;
  - aberturas compactas (largura mínima, sem pares isolados, bordas suaves);
  - entrega "segurar e mover": a abertura fica parada num intervalo (o motor e o acelerador entregam exatamente ela) e as lâminas andam no intervalo seguinte, com a UM mínima.
- **Refino com a dose exata do motor** (`refinar_por_colunas`): uma abertura por vez é refeita. O modelo propõe; a troca só fica se o custo com a dose do motor cair.
- **Fator da redução acertado no arco real** (`equilibrar`): só com as UM e a matriz exata.
- **Pares fechados** assentados com percurso mínimo (`_assentar_fechados`); overtravel imposto em `reparar`.
- **Tela:** "Redução automática" e "Heterogeneidade do alvo" nas opções do VMAT.

## Limites da máquina (entrega segura)
- **Percurso das lâminas entre duas aberturas paradas:** no máximo `percurso_movimento_mm` (40 mm = 2 s a 2 cm/s).
  - A geração e o refino só propõem aberturas que as lâminas alcançam a partir das vizinhas, inclusive os pares fechados.
  - Um par que não consegue fechar a tempo fica aberto no mínimo que alcança.
  - Sem esse limite, as transições chegavam a 9–20 cm de percurso; o homogêneo do alvo também melhorou com ele (D2/D98 1,086 → 1,073).
- **Taxa de dose mínima** (`taxa_dose_min_um_min`; a menor faixa, 7,8 UM/min, a confirmar):
  - cada intervalo recebe pelo menos a UM que a máquina dá no tempo em que gantry e lâminas andam (`piso_de_um`);
  - antes disso, 53 de 89 transições pediam menos que a taxa mínima.
- **Conferência final** (`verificar_entrega`), ponto a ponto e intervalo a intervalo:
  - gap, overtravel, extensão, jaws e interdigitação de cada ponto de controle;
  - número de pontos por arco;
  - UM por grau;
  - taxa de dose mínima.
  - O resultado sai no resumo do arco (`entregavel`) e num item do checklist do plano (erro exige justificativa para aprovar).
- **A confirmar na máquina:** menor taxa de dose com o feixe ligado, velocidade mínima do gantry e velocidade dos jaws.

## O que foi testado e não ficou
- **Otimização por gradiente das lâminas** depois da geração de colunas:
  - piora no motor de grade grossa (6 mm), que não resolve deslocamentos de 2–3 mm;
  - fica para um polimento com a dose na grade fina.
- **Resolução progressiva** (pontos-chave interpolados; opção `progressivo`):
  - consistente com o motor, mas converge para aberturas grandes;
  - custo 0,26 contra 0,11 do "segurar e mover".
- **Média dos pontos de controle** para transformar aberturas estáticas em arco contínuo: destrói o plano (custo 0,10 → 0,96).

- **Polimento das bordas por gradiente, com as paradas amarradas** (±3 e ±1,5 mm): o motor recusou as duas tentativas.
- **Regularização mais frouxa** das aberturas (largura mínima 7,5 mm, pares isolados, sem suavizar): pior (D2/D98 1,083 contra 1,076).
- **Percurso de 20 mm** entre aberturas: restringe demais (HI 0,117, órgãos +8 Gy no teste de 4°).
- **Jaws Y acompanhando a abertura** (`jaw_y_segue`): sem ganho claro no teste rápido; ficou como opção desligada.

## Resultado (pelve de referência, grade fina, normalizado em D98 = 50,07 Gy como o Monaco)

| | Monaco | VMAT novo (2 arcos, 2°) |
|---|---|---|
| HI | 0,071 | 0,075 |
| Dmax | 110,6% (PTV) | 111,0% (PTV) |
| CI Paddick | 0,72 | 0,80 |
| R50 | 7,99 | 6,24 |
| V50% | 5423 cc | 4235 cc |
| Dose integral | 403 Gy·L | 376 Gy·L |
| Reto (média) | 36,8 Gy | 36,1 Gy |
| Bexiga | 33,7 | 35,9 |
| Alças | 19,6 | 17,8 |
| Fêmures | 9,1 / 10,5 | 10,7 / 12,2 |
| Genitália | 15,2 | 14,0 |
| UM | 1125 | 560 |
| Entrega estimada | ~236 s | 432 s |

- Conferência de entrega: os dois arcos entregáveis; menor taxa de dose 8,6 UM/min (mínima 7,8); checklist `vmat_entrega` ok.
- Otimização: ~34 min neste ambiente (2 núcleos).

## Entrega contínua (29/11/2026)
O "segurar e mover" gastava ~80% do tempo esperando lâmina com a UM mínima (432 s). Agora o padrão é a **entrega contínua**: as lâminas andam e a dose sai em todos os intervalos, com o tempo do arco como restrição.

- **Motor:** o intervalo com lâminas em movimento é a soma de sub-aberturas interpoladas (uma a cada 4 mm de percurso), e não mais uma abertura média parada. Vale para a otimização, a dose final, o Monte Carlo e os arcos importados.
- **Tempo como restrição:** "Tempo de entrega" na tela (padrão: 4 min por volta completa). O tempo é repartido entre os intervalos; em cada um, o percurso das lâminas e a UM cabem no tempo dele. A UM de um intervalo só cresce tirando tempo dos outros.
- **Partida por janela deslizante** (1 arco): a fluência de cada setor é varrida pelas lâminas na velocidade que cabe no tempo; depois cada ponto de controle é refeito com a dose exata do motor (o modelo propõe, o motor decide).
- **Partida por geração de colunas** (2 ou mais arcos): uma abertura por ponto de controle, dentro do alcance das lâminas.
- **Jaws X acompanhando a janela** (como o Monaco faz nesta máquina): fora da janela a fuga passa a ser lâmina + diafragma. O jaw só anda o que cabe no tempo do intervalo (`jaw_vel_max_mm_s`, 15 mm/s no Precise — a confirmar).
- **Passagens em linha reta:** pontos de controle só com a UM mínima vão direto de uma abertura útil à outra.

### Resultados na pelve (grade fina, D98 = 50,07 Gy)

| | Monaco | 1 arco, janela + jaws X | 2 arcos, colunas | "Segurar e mover" |
|---|---|---|---|---|
| Entrega | ~236 s | 234 s | 232 s | 432 s |
| UM | 1125 | 982 | 538 | 560 |
| HI | 0,071 | 0,077 | 0,091 | 0,075 |
| Dmax | 110,6% | 110,6% | 112,5% | 111,0% |
| CI Paddick | 0,72 | 0,72 | 0,74 | 0,80 |
| R50 | 7,99 | 7,12 | 6,51 | 6,24 |
| Reto | 36,8 | 36,4 | 36,2 | 36,1 |
| Bexiga | 33,7 | 37,1 | 37,6 | 35,9 |
| Alças | 19,6 | 19,2 | 18,2 | 17,8 |
| Fêmures | 9,1 / 10,5 | 12,7 / 11,2 | 9,7 / 11,5 | 10,7 / 12,2 |
| Genitália | 15,2 | 12,9 | 14,8 | 14,0 |

Todos entregáveis pela conferência (`verificar_entrega`).

### Fluência que cabe no tempo e método de alta qualidade (29/11/2026, tarde)
- **Fluência com o tempo de entrega:** a janela deslizante paga em UM as subidas da fluência ao longo do percurso das lâminas. O tempo de UM que a fluência pede (somado nos setores) é limitado ao que sobra do tempo do arco depois de as lâminas atravessarem o campo; o que passa é penalizado na etapa de fluência.
- **Janela equilibrada por setor:** a largura da janela sai do equilíbrio entre o tempo das lâminas e o da UM em cada setor.
- **Tetos de UM pelo tempo desde o início** (não só no refino): o arco nunca sai do tempo pedido.
- **Método** (tela, opções do VMAT):
  - *padrão*: 1 arco em janela deslizante, 4 min por volta;
  - *alta qualidade*: duas passadas com o mesmo colimador, cada uma varrendo metade da largura do campo (com 1 arco no plano, a volta é criada), 5 min, até 10 varreduras de refino.

| | Monaco | Padrão (1 arco) | Alta qualidade (2 passadas) |
|---|---|---|---|
| Entrega | ~236 s | 234 s | 308 s |
| UM | 1125 | 1138 | 1487 |
| HI | 0,071 | 0,081 | 0,071 |
| Dmax | 110,6% | 111,2% | 110,5% |
| CI Paddick | 0,72 | 0,75 | 0,78 |
| R50 | 7,99 | 7,02 | 6,84 |
| Reto | 36,8 | 36,0 | 35,8 |
| Bexiga | 33,7 | 36,1 | 35,4 |
| Alças | 19,6 | 19,1 | 19,1 |
| Fêmures | 9,1 / 10,5 | 11,8 / 11,2 | 11,1 / 11,7 |
| Genitália | 15,2 | 13,4 | 14,4 |
| Otimização (2 núcleos) | — | 49 min | 106 min |

Depois dessas rodadas o tempo dos arcos ganhou 4% de folga para a normalização final (a alta qualidade tinha passado de 300 para 308 s).

### Heterogeneidade de 10% e objetivos próprios (29/11/2026, fim da tarde; versão 0.9.12)
Método padrão (1 arco), mesma pelve:

| | Monaco | 7,5% | 10% (novo padrão) | 7,5% + objetivos de bexiga e fêmures |
|---|---|---|---|---|
| Entrega | ~236 s | 234 s | 224 s | 218 s |
| HI | 0,071 | 0,081 | 0,098 | 0,096 |
| Dmax | 110,6% | 111,2% | 113,5% | 114,2% |
| CI Paddick | 0,72 | 0,75 | 0,76 | 0,72 |
| R50 | 7,99 | 7,02 | 6,71 | 6,91 |
| Reto | 36,8 | 36,0 | 34,1 | 36,0 |
| Bexiga | 33,7 | 36,1 | 33,0 | 32,1 |
| Alças | 19,6 | 19,1 | 18,5 | 19,0 |
| Fêmures | 9,1 / 10,5 | 11,8 / 11,2 | 10,4 / 10,6 | 8,1 / 8,1 |
| Genitália | 15,2 | 13,4 | 10,8 | 13,5 |

- **Com 7,5% o fator da redução fica no piso** (o alvo não chega à homogeneidade pedida), e os órgãos ficam com o que sobra. Por isso mudar o peso dos órgãos na redução (`prioridades` ×3) não muda nada.
- **Com 10% a redução entra de fato** (fator 0,06): todos os órgãos caem. O padrão da tela e da sessão passou a 10%.
- **Objetivos próprios** (dose média da bexiga ≤ 30 Gy, peso 3; fêmures ≤ 8 Gy, peso 2) puxam esses órgãos para baixo do Monaco, mas passam por cima da heterogeneidade pedida (HI 0,096 com 7,5% pedido).
- **Agility (fantoma):** o método padrão roda e passa na conferência de entrega (130 s).

### Três métodos e 3D automático (29/11/2026, noite; versão 0.9.13)
**Método simples** (para casos que seriam 3D): duas passadas com colimadores cruzados, aberturas geradas uma a uma (geração de colunas, sem janela deslizante), largura mínima de 15 mm, jaws parados, limite de tecido normal forte, 200 s para duas voltas. No checklist, o item de QA vira "verificação secundária" (continua como aviso; o QA irradiado fica a critério do serviço).

Pelve de referência (alvo largo e em "U", caso difícil para este método), normalizado em D98 = 50,07 Gy:

| | 3D automático (novo) | VMAT simples | VMAT padrão (10%) |
|---|---|---|---|
| Entrega | — | 187 s | 224 s |
| UM | — | 511 | 1035 |
| HI | 0,042 | 0,112 | 0,098 |
| Dmax | 107%, no PTV | 116,5%, a 7 mm do PTV | 113,5%, no PTV |
| Volume > 107% fora do PTV | 0 | 47 cc | 2 cc |
| CI Paddick | 0,39 | 0,68 | 0,76 |
| Reto | 47,6 | 37,1 | 34,1 |
| Bexiga | 48,5 | 39,1 | 33,0 |
| Alças V45 | 252 cc | 164 cc | 149 cc |
| Fêmures | 22,6 / 22,9 | 10,8 / 12,0 | 10,4 / 10,6 |
| Otimização (2 núcleos) | 6–10 min | 70 min | 80 min |

- O simples ganha do 3D em órgãos e conformidade, mas **perde em homogeneidade e ponto quente** nesta pelve. Em alvos menores e convexos a expectativa é melhor; não foi medido.
- Tentativas descartadas para o simples: lâminas conformadas ao alvo com refino (`partida="conformado"`: Dmax 127%); janela deslizante em 150 s com setores de 45° (Dmax 117% fora do PTV, 841 UM); colunas em 176 s com largura de 20 mm (Dmax 123% no meio do "U").

**3D automático:**
- Nas tentativas seguintes, com ponto quente: field-in-field fino em **todos** os campos (antes só nos do modelo, ex.: laterais).
- Com restrições de órgãos não cumpridas: **proteção de órgãos** (subcampos + pesos) com objetivos tirados das restrições que falharam (`_protecoes_3d`).
- Para de tentar quando o que resta são só órgãos e a proteção já foi usada.
- Pelve: HI 0,089 → 0,042; Dmax 109,8% fora do PTV → 106,2% no PTV; volume > 107% fora do PTV 103 cc → 0; bexiga 50,8 → 48,1 Gy; reto 49,1 → 47,3; alças V45 283 → 249 cc; fêmures 18,9/18,2 → 22,4/22,7 (pioram).

### O que foi testado na entrega contínua
- **1 arco por colunas** (sem a janela): muito pior (custo 0,052 contra 0,022).
- **2 arcos em janela, cada um varrendo metade do campo** (mesmo colimador): bom sem limite de UM (HI 0,077, Paddick 0,78), mas a UM foi a 1353 e a entrega a 308 s; preso ao tempo, parte muito mal e não recupera em 6 varreduras.
- **Repartir o tempo e alisar as passagens** nos 2 arcos por colunas: ganho pequeno (HI 0,092 → 0,091).
- **O Monaco** neste caso: 2 passadas de ~333°, 118 s cada; percurso mediano de 13 mm por intervalo; 71% dos intervalos limitados pela lâmina e 29% pela taxa de dose; jaws X colados na janela.

## Pendências
- **Bexiga e fêmures** ainda acima do Monaco em 1–2,5 Gy (reto, alças e genitália estão abaixo): a redução automática trata os órgãos por igual; objetivos próprios para bexiga e fêmures deslocam o compromisso.
- O fator da redução fica no piso porque a homogeneidade está no limite pedido.
- **Tempo de otimização:** o motor por intervalo na grade grossa domina; GPU ou mais núcleos.
- **Taxa de dose discreta** do Precise e UM mínima por cm de lâmina: ainda fora da otimização.
- **Validação** em outros sítios (próstata, cabeça e pescoço, mama, SBRT).
