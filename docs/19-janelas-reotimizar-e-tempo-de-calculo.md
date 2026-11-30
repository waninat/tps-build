# 19 — Tela reorganizada, várias janelas, reotimizar e tempo de cálculo

## Tela

- **Painel de baixo** reúne o que se edita junto: *Campos e feixes* (tabela + arranjos, bolus, setup e edição do
  campo), *Prescrição* (máquina, dose, normalização, modelos) e *Avisos*. O painel da esquerda ficou só com
  *Paciente* e *Otimização*.
- **Aprovação e exportação** saiu das abas: botão na barra abre uma gaveta à direita (checklist, QA, aprovar,
  exportar, envio DICOM).
- **Barra** em duas linhas fixas: ações (paciente, salvar, calcular, automáticos, aprovar, relatórios, tarefas) e
  visualização (janela do CT, isodoses, estruturas, régua/HU). Copiar/remover/apagar plano ficam no menu *Plano*;
  os três relatórios, num menu só.
- **Visual por estrutura**: clique no quadrado de cor da estrutura. Desenho (contorno/sólido/geral) e transparência
  separados para os cortes e para o BEV. Fica guardado no computador (`tps_est_vis_por`).

## Várias janelas

- *Arquivo → Nova janela* (ou “＋ Outra janela” na tela de espera): até 3 janelas, cada uma com o seu paciente.
- No servidor a trava passou a ser **por sessão**; até `MAX_CALCULOS = 3` cálculos pesados ao mesmo tempo (o 4º
  recebe um aviso, não fica na fila). Cada cálculo usa todos os núcleos: dois ao mesmo tempo demoram mais cada um.
- **Cancelar** na tela de espera: `POST /api/{sid}/cancelar`; o cálculo para na próxima etapa.

## Exportar sem aprovar

`POST /api/{sid}/exportar` com `sem_aprovar: true` (a tela pede confirmação). O RTPLAN sai com
`ApprovalStatus = UNAPPROVED`; a auditoria registra `aprovado: false`. Continua pedindo a senha e a dose calculada.

## Tempo de cálculo

- O cálculo é todo na **CPU** (numba, todos os núcleos). Não há caminho de GPU: portar o collapsed cone e o Monte
  Carlo é trabalho de motor e precisa de validação dosimétrica própria numa máquina com GPU.
- **Dose final**: o padrão agora é o collapsed cone em todas as técnicas. Antes, o VMAT terminava com Monte Carlo a
  1% — a etapa mais lenta. Monte Carlo continua disponível (padrão 2%; 1% e 0,5% à escolha).
- **Grade de cálculo** ao carregar/abrir a TC: 2 / 2,5 / 3 (padrão) / 4 / 5 mm. O tempo cresce com o número de
  voxels (2 mm ≈ 3,4× o de 3 mm; 4 mm ≈ 0,4×).
- **VMAT**: método (simples/padrão/alta), varreduras de refino, tamanho do setor, espaçamento dos pontos de
  controle, abertura mínima, tempo de entrega. **IMRT**: nº de segmentos, área e UM mínimas.
- Medido e **não adotado**: dose final do arco com cones reduzidos — 2,3× mais rápida, mas −0,7% na média do PTV
  (rms 0,35%, máx. 3,4% do máximo). Diferença sistemática demais para a dose final.

## Otimizar × reotimizar (VMAT)

Com o plano já otimizado, *Calcular* oferece:

- **Reotimizar (ajuste rápido)**: parte dos pontos de controle e das UM que o plano tem; pula a etapa de fluência e
  a geração das aberturas; faz até 3 varreduras de refino com os objetivos atuais. Exige os mesmos arcos (se o arco
  ou o colimador mudou, é otimizar do zero).
- **Otimizar do zero**: tudo de novo.
- **Só calcular a dose**: mesmos pontos de controle.

`vmat.reotimizar = true` no corpo de `/calcular`; `otimizar_vmat(..., reotimizar=True)`.
