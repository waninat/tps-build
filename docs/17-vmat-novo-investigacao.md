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

## O que foi testado e não ficou
- **Otimização por gradiente das lâminas** depois da geração de colunas:
  - piora no motor de grade grossa (6 mm), que não resolve deslocamentos de 2–3 mm;
  - fica para um polimento com a dose na grade fina.
- **Resolução progressiva** (pontos-chave interpolados; opção `progressivo`):
  - consistente com o motor, mas converge para aberturas grandes;
  - custo 0,26 contra 0,11 do "segurar e mover".
- **Média dos pontos de controle** para transformar aberturas estáticas em arco contínuo: destrói o plano (custo 0,10 → 0,96).

## Pendências
- **Homogeneidade do alvo** ainda atrás do Monaco. Hipóteses:
  - polimento fino das bordas;
  - menos UM nos intervalos de movimento (passo desigual: parada longa, movimento curto);
  - jaws X acompanhando a abertura;
  - mais aberturas (3º arco).
- **Tempo de otimização:** o motor por intervalo na grade grossa domina; GPU ou mais núcleos.
- **Taxa de dose discreta** do Precise e UM mínima por cm de lâmina: ainda fora da otimização.
- **Validação** em outros sítios (próstata, cabeça e pescoço, mama, SBRT).
