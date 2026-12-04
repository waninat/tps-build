# 21 — Levantamento para o sistema integrado (QualiRT 1.8.0 + SecDose + TPS)

Feito sobre o fonte `qualirt-1.8.0-fonte.zip` (04/12/2026), só lendo o código. Nada foi executado nem alterado.

## O que existe

| | QualiRT 1.8.0 | SecDose avulso | TPS 0.9.22 |
|---|---|---|---|
| Base | Django, 21 apps, ~54 mil linhas, templates no servidor | FastAPI + SQLite próprio | FastAPI + página única (JS) |
| Banco | PostgreSQL ou SQLite | SQLite | arquivos YAML/DICOM + banco próprio de usuários |
| Usuários | grupos do Django: Físico, Técnico, Gestor, Auditor, Médico, Dosimetrista, Administrativo; 2º fator, bloqueio, assinatura eletrônica, registro de acesso | próprios | próprios: admin, físico, médico, dosimetrista |
| Pacientes | `Paciente` (unidade, prontuário, convênio), `Tratamento`, fluxo por etapas com papéis e prazos; leitura do Mosaiq | pelo DICOM | pelo DICOM (pasta de casos) |
| Máquinas | `Equipamento` + `Energia`; comissionamento do SecDose ligado a ele | pasta `machines/` | `dados/maquinas/` |
| Servidor | cheroot, local ou rede com HTTPS | próprio | uvicorn local |
| Empacotamento | Nuitka + Inno Setup | zip | Nuitka + Inno Setup |

O repositório do QualiRT já é "fonte única" dele e do SecDose: a física fica só em `secdose/secdose/` e o app
`verificacao` do QualiRT é o SecDose dentro dele, usando o mesmo núcleo.

## Como os 21 apps caem nos módulos propostos

- **Núcleo (não é módulo de tela):** `sistema` (login, 2º fator, assinatura, auditoria, configuração), `core`
  (unidades, documentos, anexos, registros oficiais, permissões).
- **Fluxo / gerenciamento:** `pacientes` (cadastro, quadro, cursos, etapas), `fichas`, `faturamento`, `mosaiq`,
  painel e "meu trabalho" do `core`, parte de `indicadores`.
- **Controle / garantia de qualidade:** `equipamentos`, `dosimetria`, `testes`, `imagem` (Winston-Lutz, starshot,
  check film — é CQ, não imagem de paciente), `cqpaciente`, `protecao`, `pessoas`, `risco`, `qualidade`,
  `conformidade`, `relatorios` (dossiê), `indicadores`.
- **Ferramentas:** `ferramentas` (estender TC, conversões DICOM, EQD2, pausas), `assistente`.
- **SecDose:** `verificacao`.
- **Imagens (de paciente):** não existe. O TPS tem o visualizador e a fusão; o QualiRT guarda só o que a
  verificação precisa.
- **TPS:** fora do QualiRT hoje.

O menu do QualiRT já está agrupado quase assim (fluxo, SecDose, CQ de paciente, CQ de máquina, gestão,
ferramentas): a divisão em três é mais de menu, permissões e empacotamento do que de reescrita.

## Achado que precisa de decisão: o motor de dose do TPS e o do SecDose são o mesmo código

`tps/engine/ccc.py` × `secdose/engine/ccc.py`: 98% iguais. `beam_model.py`: 96%. Mesmos nomes de arquivo em
`engine/` e `physics/` (kernels, espectro, dados).

Consequência: para um plano calculado no TPS com collapsed cone, o SecDose **não é verificação independente** —
um erro no kernel, no modelo de feixe ou na geometria aparece igual dos dois lados e a comparação passa. Para
planos do Monaco/Eclipse o SecDose continua independente.

Saídas possíveis (a escolher): (a) a verificação de planos do TPS usa outro algoritmo — o Monte Carlo do TPS, com
dados de feixe próprios — e o relatório diz qual foi; (b) o SecDose ganha um segundo motor; (c) aceitar e deixar
escrito que, para planos do TPS, o SecDose confere transcrição/consistência, não o cálculo. Enquanto não houver
decisão, a integração não deve apresentar o SecDose como "cálculo independente" de planos do TPS.

## Desenho sugerido

1. **O principal é o QualiRT** (com outro nome, se for o caso): já tem login, papéis, paciente, fluxo, equipamento,
   auditoria e rede com HTTPS. Não faz sentido construir outro.
2. **TPS continua um processo separado** (página única, cálculo pesado, versões frequentes), aberto pelo principal
   já no paciente, com:
   - login único: o principal emite um passe de curta duração; o TPS aceita e deixa de ter usuários próprios;
   - papéis do principal mapeados nos do TPS (Físico, Médico, Dosimetrista; os outros não entram);
   - paciente e máquina vindos do cadastro do principal (prontuário ↔ PatientID; `Equipamento` ↔ máquina do TPS).
3. **Volta do TPS para o principal:** plano aprovado → cria o `PlanoRT`, dispara a verificação e conclui a etapa
   do fluxo; plano exportado → registro na trilha do paciente.
4. **Imagens:** um arquivo DICOM único do paciente (TC, RM, PET, estruturas, planos, doses) no principal; TPS e
   SecDose leem dali em vez de cada um ter a sua pasta. É a parte nova de verdade.
5. **Instalação:** um instalador com os módulos, ou dois (principal + TPS) com o principal detectando o TPS.

## Ordem

1. Decidir o item do motor de dose.
2. Login único + abrir o TPS no paciente (pequeno, visível, não mexe em dado).
3. Plano aprovado no TPS → verificação e etapa do fluxo.
4. Menu do principal nos três grupos (fluxo, CQ, ferramentas) + SecDose + TPS.
5. Arquivo de imagens do paciente; TPS e SecDose passam a usar.

## Não verificado

Não rodei o QualiRT nem os testes dele; o levantamento é de leitura. Não comparei os dados de feixe (kernels,
espectros, comissionamento) dos dois lados — só o código do motor. Não olhei o histórico do repositório
`waninat/qualirt-build`.
