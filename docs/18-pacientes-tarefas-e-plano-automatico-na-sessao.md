# 18 — Pacientes, tarefas em segundo plano e plano automático na sessão (0.9.14)

Não clínico.

## Pacientes
- **👥 Pacientes** (barra de cima, Arquivo › Pacientes… e aba do caso): todos os pacientes do sistema, com busca por nome ou ID. Para cada um:
  - as TCs (casos), com o estado e os planos automáticos de cada uma;
  - os planos salvos.
  - Clicar numa TC abre a TC com as estruturas mais recentes; clicar num plano abre o plano.
- **Toda TC carregada à mão vira um caso do sistema** (os arquivos da pasta são copiados para a pasta de casos), para o paciente aparecer na lista.
- **TC repetida:** ao carregar uma pasta de um paciente que já está no sistema, a tela avisa (quantas TCs e planos ele já tem, e se é a mesma série) e pergunta:
  - *Abrir o que já existe*; ou
  - *Carregar como outra TC deste paciente*: entra como nova TC do mesmo paciente, ao lado das anteriores e dos planos já feitos.
- **✕ Fechar** (barra de cima e Arquivo › Fechar paciente): fecha o paciente aberto. O que não foi salvo se perde; a tela avisa antes.

## Plano salvo abre com a dose
- Ao salvar, a dose (total e por campo) e o resultado vão para um arquivo ao lado do plano (`<plano>.dose.npz`).
- Ao abrir, se a grade e os campos são os mesmos, o plano já aparece com isodoses, DVH e índices, sem recalcular. Vale para os planos automáticos (3D e VMAT) e para os outros planos da mesma TC.
- **VMAT já otimizado sem dose** (planos antigos): o botão de calcular pergunta se é para *só calcular a dose* (mantém os arcos) ou *otimizar de novo*.
- Corrigido: plano 3D automático não abria (`'NoneType' object is not iterable`): a sessão não tinha isocentro próprio; agora vale o isocentro dos campos.
- Corrigido: com campos estáticos (ex.: box) o botão continuava "Otimizar VMAT"; a técnica da tela agora acompanha o plano.

## Plano automático sem o gatilho
- **⚙ 3D auto** e **⚙ VMAT auto** (barra de cima e menu Plano): fazem o plano automático no paciente aberto, sem depender da aprovação das estruturas.
  - Pedem o alvo, a dose, as frações e o sítio (automático pelo nome do alvo e do exame).
  - São as mesmas tentativas do plano automático dos casos. O plano entra na sessão como rascunho, com a dose.
- **Casos recebidos:** além de *Planejar* (o que falta), *3D auto* e *VMAT auto* fazem ou refazem só aquela técnica, em segundo plano.

## Tarefas em segundo plano
- **⏳ Tarefas** (barra de cima, com o número de tarefas quando há alguma, e Arquivo › Tarefas em segundo plano…):
  - o que está rodando (contorno ou plano automático, paciente, desde quando e a etapa atual);
  - a fila;
  - o último erro e o registro.
- **Cancelar** a tarefa em andamento: ela para na próxima etapa do cálculo (a segmentação por IA só para quando o programa externo termina o órgão em curso). **Tirar da fila** remove uma tarefa que ainda não começou.

## Monte Carlo nos arcos
- O Monte Carlo passou a somar as sub-aberturas de cada intervalo do arco (lâminas em movimento) num segmento só, como o collapsed cone. Antes cada sub-abertura virava um segmento (mais de mil por arco): mais memória e mais tempo.

## Ponto quente de 227% num VMAT automático: duas causas
Caso: alvo `PTV50@25` de 119,5 cm³ dentro de um `PTV50` de 678 cm³; o parecer apontava 113,5 Gy (227%) no reto e nas alças.

1. **Monte Carlo em gás encostado no tecido.** A perda de energia do passo do elétron é calculada com o meio do voxel de partida; quando a "dobradiça" do passo caía no voxel vizinho de gás (ou pulmão), a energia de tecido era creditada a uma massa de gás.
   - Bolsa de gás em água (teste): voxels da borda com 2,7× (ρ 0,08), 1,9× (ρ 0,15) e 1,4× (ρ 0,3) a dose da água; depois da correção, 0,95 a 1,1×.
   - No caso: 45 voxels acima de 65 Gy, máximo de 111 Gy onde o collapsed cone dá 36 Gy; depois, nenhum voxel acima de 65 Gy e máximo de 57 Gy, em tecido.
   - Correção: se o voxel da dobradiça tem densidade mais de 25% diferente do de partida, a energia fica no voxel de partida. A calibração do Monte Carlo é refeita sozinha no primeiro cálculo (alguns minutos, uma vez).
   - O critério de parada do Monte Carlo media a incerteza nos voxels acima de 50% do máximo: com o pico, sobravam só os voxels de gás e o cálculo ia até o limite de histórias.
2. **Dois alvos no plano automático.** As regras do sítio devolviam também o `PTV50` como alvo de 50 Gy, com o arco aberto só para o `PTV50@25`: o PTV50 inteiro recebia 49,6 Gy em média.
   - Agora os alvos do plano automático são só os do grupo prescrito; objetivos para outro PTV/CTV/GTV saem.
   - Aviso (sem depender da IA): "o plano trata só X, que está dentro de Y" quando outro PTV contém o alvo e é bem maior.
   - Depois: máximo de 54,1 Gy no próprio alvo, 12,6 Gy em média a 20–40 mm, PTV50 com 15,8 Gy em média, 170 s, 816 UM.
