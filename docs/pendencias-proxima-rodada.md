# Pendências anotadas para a próxima rodada

Itens pedidos para implementar juntos, quando a lista fechar. Não implementar antes do pedido.

1. **BODY automático não pegar a mesa** — na borda inferior (posterior) o contorno do BODY encosta no tampo da mesa
   e leva uma lasca dele. Subir um pouco essa linha para ficar só no paciente. É pouco: a correção deve ser de
   poucos milímetros, sem cortar as costas do paciente. (Imagem de referência: corte de tórax com a mesa visível
   embaixo; anotado em 04/12/2026.)
2. **Workflow: apagar com o botão direito** — na aba Workflow, clicar com o botão direito numa imagem (TC etc.) ou
   num plano abre a opção de apagar aquele item. Vale para os dois tipos. (Hoje só o plano salvo tem a lixeira; a
   imagem só se apaga pela janela de pacientes. Anotado em 04/12/2026.)
   *Parte do plano feita em 18/12 (botão direito no plano: abrir, renomear, copiar, excluir — pedido à parte);
   falta a imagem.*
3. **Receptor DICOM: deixar claro o que está acontecendo** (08/12/2026, a partir de uma TC enviada do tomógrafo que
   "não apareceu"):
   - registrar no log cada série que chega pelo receptor (quantos arquivos, paciente), não só quando vira caso;
   - avisar no log quando uma TC recebida é ignorada por já existir no TPS (hoje não faz nada e não diz);
   - a janela Automação mostrar o estado do receptor (ouvindo/parado, porta, AE) e a pasta de destino;
   - responder ao teste de conexão do tomógrafo (C-ECHO);
   - o instalador criar a regra de entrada no firewall para a porta do receptor.
