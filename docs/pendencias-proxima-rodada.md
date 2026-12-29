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
4. **RM e PET na fusão e na árvore do Workflow** (21/12/2026) — o TPS ler RM e PET como imagem secundária (hoje só
   TC), para aparecerem na árvore do Workflow debaixo do estudo delas, ligadas à TC com que foram fundidas.
5. **Fusão automática das imagens com OARs em comum** (21/12/2026) — ao abrir o paciente, as imagens dele que têm
   órgãos de risco em comum (mesma região anatômica) já ficam fundidas, sem o usuário pedir, e aparecem ligadas
   na árvore.
   - **Critério (definido em 21/12):** duas imagens são fundidas quando os conjuntos de estruturas delas têm
     alguma estrutura com o mesmo primeiro nome (a primeira palavra do nome, sem diferenciar maiúsculas), sem
     contar o BODY/externo, as estruturas de mesa e as que começam com "_".
   - O primeiro nome termina no espaço, no "_" ou no "-" (`Reto_IA` e `Reto` contam como iguais).
   - O registro automático é só o rígido; o deformável continua a pedido.
6. **Trocar o nome do TPS para PlanCare** (21/12/2026) — na próxima versão o programa passa a se chamar PlanCare:
   título da janela e da tela, instalador e atalhos, relatórios e check film, nome gravado nos DICOM exportados
   (fabricante/software), documentação. *A ver ao implementar:* o que fazer com o que já existe com o nome
   antigo — pasta de dados (`C:\ProgramData\TPS`), AE do receptor DICOM (`TPS`, já configurado no tomógrafo) e a
   atualização por cima da instalação atual.
7. **Acesso pela rede em HTTPS, como o QualiRT** (29/12/2026) — hoje o endereço para os outros computadores é
   `http://`; o usuário digitou `https://` por hábito (o QualiRT é https) e não abriu. Padronizar em HTTPS:
   certificado próprio gerado na primeira vez, login e dados criptografados na rede.
   *A ver ao implementar:* o aviso de "conexão não particular" nos outros computadores (aceitar uma vez ou
   instalar o certificado); o que fazer com quem digitar `http://` (redirecionar para https); a janela própria
   no computador do TPS continua local; ver como o QualiRT gera e guarda o certificado para fazer igual.
