"use strict";
// TPS — interface. Toda a física roda no servidor; aqui só desenho e interação.

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const E = {
  sid: null, resumo: null, info: null,
  idx: { axial: 0, coronal: 0, sagital: 0 }, cruz: null, camposOcultos: {},
  wl: { janela: 400, nivel: 40 },
  imgs: {}, sobre: {}, campoSel: null, bev: null, bevSeg: 0, drrImg: null, lamSel: null,
  ocultas: new Set(), dvh: null, arrasto: null, token: null, usuario: null,
  isoCfg: { niveis: [], ref: "rx", unidade: "pct" }, fonte: "plano", dvhAlt: {}, bevDes: { pts: [], mouse: null, livre: false },
};
try { const c = JSON.parse(localStorage.getItem("tps_iso") || "null"); if (c) E.isoCfg = { ...E.isoCfg, ...c }; } catch (e) { /* ok */ }
try { const w = JSON.parse(localStorage.getItem("tps_wl") || "null"); if (w && w.janela > 0) E.wl = w; } catch (e) { /* ok */ }
E.isoCfg.gy = E.isoCfg.gy || [];
if (E.isoCfg.unidade === "gy" && E.isoCfg.niveis && E.isoCfg.niveis.length && !E.isoCfg.v2) E.isoCfg.niveis = [];   // antes: níveis em Gy
E.isoCfg.v2 = true;
const NIVEIS_PADRAO = [30, 50, 70, 80, 90, 95, 100, 105, 107, 110];
try { E.token = sessionStorage.getItem("tps_token"); } catch (e) { /* sem storage */ }
try {                                                    // janela aberta por "Outra janela": o login vem no endereço
  const m = /[#&]t=([^&]+)/.exec(location.hash || "");
  if (m) { E.token = decodeURIComponent(m[1]); sessionStorage.setItem("tps_token", E.token); history.replaceState(null, "", location.pathname); }
} catch (e) { /* ok */ }
const ISO_CORES = { 30: "#3355ff", 50: "#00b7ff", 70: "#00e08a", 80: "#9be000", 90: "#ffe100", 95: "#ffae00",
                    100: "#ff7a00", 105: "#ff2d55", 107: "#ff00c8", 110: "#ffffff" };

const PALETA_ISO = ["#3355ff", "#00b7ff", "#00e08a", "#9be000", "#ffe100", "#ffae00", "#ff7a00", "#ff2d55", "#ff00c8", "#ffffff"];
function corIso(nivel) {
  if (E.isoRef && E.isoRef.dif) return nivel < 0 ? (nivel <= -5 ? "#3b6bff" : "#8db0fe") : (nivel >= 5 ? "#ff3030" : "#ff9a7b");
  // cor pela fração da referência (100% = prescrição ou máximo): mesma cor para o mesmo % em Gy ou em %
  const ref = E.isoRef, pct = ref && ref.unidade === "gy" ? nivel / ref.cem_gy * 100 : nivel;
  if (ISO_CORES[Math.round(pct * 10) / 10]) return ISO_CORES[Math.round(pct * 10) / 10];
  const marcos = [30, 50, 70, 80, 90, 95, 100, 105, 107, 110];
  let k = marcos.findIndex(m => pct < m); if (k < 0) k = marcos.length - 1; else if (k > 0 && pct - marcos[k - 1] < marcos[k] - pct) k--;
  return PALETA_ISO[k];
}
function lerNiveis(txt) {
  // aceita "97 94 91", "97; 94", "97,94,91" e vírgula decimal ("97,5")
  const out = [];
  for (const tk of String(txt).trim().split(/[\s;]+/).filter(Boolean)) {
    const p = tk.split(",");
    if (p.length > 2 || (p.length === 2 && +p[1] >= 10)) p.forEach(x => x && out.push(+x));
    else out.push(+tk.replace(",", "."));
  }
  if (out.some(v => !isFinite(v) || v <= 0)) throw new Error("Níveis inválidos: use números separados por espaço");
  return out;
}

// ------------------------------------------------------------------ comunicação
async function api(metodo, url, corpo, msg) {
  if (msg) ocupado(msg);
  try {
    const op = { method: metodo, headers: {} };
    if (E.token) op.headers["X-Token"] = E.token;
    if (corpo instanceof FormData) op.body = corpo;
    else if (corpo !== undefined) { op.body = JSON.stringify(corpo); op.headers["Content-Type"] = "application/json"; }
    const r = await fetch(url, op);
    const j = await r.json().catch(() => ({ erro: `Resposta inválida (${r.status})` }));
    if (r.status === 401 && j.login) { ocupado(null); await entrar(); return api(metodo, url, corpo, msg); }
    if (!r.ok) throw new Error(j.erro || `Erro ${r.status}`);
    return j;
  } finally { if (msg) ocupado(null); }
}
function ocupado(msg) { $("#ocupado").classList.toggle("oculto", !msg); if (msg) $("#ocupado-txt").textContent = msg; else $("#oc-cancelar").classList.add("oculto"); }
// Outra janela do TPS (até 3): outro paciente enquanto um cálculo roda. A janela nova já entra com o mesmo login.
function voxelPadrao() { const v = +($("#ct-voxel") && $("#ct-voxel").value); return v >= 1.5 && v <= 6 ? v : 3; }
async function novaJanela() {
  const url = location.origin + "/#t=" + encodeURIComponent(E.token || "");
  if (window.pywebview && window.pywebview.api && window.pywebview.api.nova_janela) {
    const r = await window.pywebview.api.nova_janela(url);
    if (r && !r.ok) aviso(r.erro || "Não foi possível abrir outra janela");
    return;
  }
  E._janelas = (E._janelas || []).filter(w => w && !w.closed);
  if (E._janelas.length >= 2) return aviso("Já há 3 janelas abertas");
  const w = window.open(url, "_blank");
  if (w) E._janelas.push(w); else aviso("O navegador bloqueou a nova janela (permita pop-ups para o TPS)");
}
let toastT = null;
function aviso(msg, info = false) {
  const t = $("#toast"); t.textContent = msg; t.className = info ? "info" : "";
  clearTimeout(toastT); toastT = setTimeout(() => t.classList.add("oculto"), info ? 3500 : 8000);
}
async function tentar(fn) { try { await fn(); } catch (e) { if (e.message !== "cancelado") aviso(e.message); } }

function modal(titulo, html, { ok = "OK", cancelar = true } = {}) {
  return new Promise((resolve, reject) => {
    $("#modal-titulo").textContent = titulo; $("#modal-corpo").innerHTML = html;
    $("#modal-ok").textContent = ok; $("#modal-cancelar").classList.toggle("oculto", !cancelar);
    $("#modal").classList.remove("oculto");
    const campos = $$("#modal-corpo input, #modal-corpo select, #modal-corpo textarea");
    if (campos[0]) setTimeout(() => campos[0].focus(), 50);
    const fechar = (v, erro) => { $("#modal").classList.add("oculto"); $("#modal-ok").onclick = $("#modal-cancelar").onclick = null; erro ? reject(new Error("cancelado")) : resolve(v); };
    const valores = () => Object.fromEntries(campos.filter(c => c.name).map(c => [c.name, c.type === "checkbox" ? c.checked : c.value]));
    $("#modal-ok").onclick = () => fechar(valores());
    $("#modal-cancelar").onclick = () => fechar(null, true);
    $("#modal-corpo").onkeydown = (ev) => { if (ev.key === "Enter" && ev.target.tagName !== "TEXTAREA") fechar(valores()); };
  });
}

async function entrar() {
  const info = E.info || await (await fetch("/api/info")).json();
  for (;;) {
    let r;
    if (info.configurar) {
      const v = await modal("Primeiro uso: crie o seu usuário",
        `<p class="pequeno-txt">Será o primeiro físico do sistema, com direito de cadastrar os outros usuários.</p>
         <label>Login<input name="login"></label><label>Nome completo<input name="nome"></label>
         <label>Senha (mín. 8 caracteres)<input name="senha" type="password"></label>`, { ok: "Criar", cancelar: false });
      r = await fetch("/api/configurar", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(v) });
    } else {
      const v = await modal("Entrar no TPS", `<label>Login<input name="login" autocomplete="username"></label>
        <label>Senha<input name="senha" type="password" autocomplete="current-password"></label>`, { ok: "Entrar", cancelar: false });
      r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(v) });
    }
    const j = await r.json();
    if (r.ok) {
      E.token = j.token; E.usuario = j.usuario; info.configurar = false;
      try { sessionStorage.setItem("tps_token", j.token); } catch (e) { /* ok */ }
      mostrarUsuario();
      return;
    }
    aviso(j.erro || "Falha no login");
  }
}
function mostrarUsuario() {
  if (E.usuario) $("#usuario-txt").textContent = `${E.usuario.nome} · ${E.info ? E.info.papeis[E.usuario.papel] : E.usuario.papel}`;
}

async function assinatura(acao) {
  const v = await modal(`Assinar: ${acao}`, `<p class="pequeno-txt">Confirme com a sua senha. A ação fica registrada na
    trilha de auditoria com o seu nome.</p><label>Senha<input name="senha" type="password"></label>`, { ok: "Assinar" });
  return v.senha;
}

// ------------------------------------------------------------------ início
async function iniciar() {
  E.info = await api("GET", "/api/info");
  $("#versao").textContent = E.info.versao;
  $("#maquina").innerHTML = E.info.maquinas.map(m => `<option value="${m.id}">${m.nome}</option>`).join("");
  const pm = E.info.maquinas.find(m => m.id === "radioserra_precise"); if (pm) $("#maquina").value = pm.id;
  try { ligar(); } catch (e) {          // uma falha na tela não pode impedir o login
    console.error(e); aviso("Erro ao montar a tela: " + e.message + " — feche e abra o TPS; se continuar, avise o suporte");
  }
  if (!E.token) await entrar();
  else {
    try { E.usuario = await api("GET", "/api/eu"); } catch (e) { await entrar(); }
  }
  mostrarUsuario();
  await listarPlanos();
  try {
    E.modelos = await api("GET", "/api/modelos_plano");
  } catch (e) { /* sem modelos */ }
  mostrarIA();
  carregarSitios();
  try { E.claude = await api("GET", "/api/claude"); } catch (e) { E.claude = null; }
  window.addEventListener("resize", () => desenharTudo());
}

function ligar() {
  $$(".aba").forEach(b => b.onclick = () => {
    $$(".aba").forEach(x => x.classList.toggle("ativa", x === b));
    $$(".painel-aba").forEach(p => p.classList.toggle("oculto", p.id !== "aba-" + b.dataset.aba));
  });
  $$(".aba-d").forEach(b => b.onclick = () => {
    $$(".aba-d").forEach(x => x.classList.toggle("ativa", x === b));
    $$(".painel-d").forEach(p => p.classList.toggle("oculto", p.id !== "pd-" + b.dataset.abad));
    if (b.dataset.abad === "aval") desenharDvh();
  });
  $("#plano-sel").onchange = () => tentar(async () => {
    const r = await api("POST", `/api/${E.sid}/plano/trocar`, { rotulo: $("#plano-sel").value }, "Trocando de plano…");
    E.campoSel = null; atualizar(r); preencherPrescricao(r);
  });
  $("#plano-sel").addEventListener("contextmenu", (ev) => {
    const p = E.resumo && E.resumo.plano; if (!p) return;
    ev.preventDefault(); menuPlano(ev, { plOrigem: "sessao", plRot: p.rotulo, plEstado: p.estado });
  });
  $("#b-plano-copiar").onclick = () => tentar(async () => {
    const v = await modal("Copiar plano", `<label>Rótulo da cópia<input name="rotulo" maxlength="16" value="${(E.resumo.plano.rotulo + "_2").slice(0, 16)}"></label>
      <div class="pequeno-txt">A cópia é um rascunho com os mesmos campos, prescrição e opções (sem a aprovação).</div>`, { ok: "Copiar" });
    if (!v) return;
    const r = await api("POST", `/api/${E.sid}/plano/copiar`, { rotulo: v.rotulo }, "Copiando…");
    atualizar(r); preencherPrescricao(r);
  });
  $("#b-plano-rem").onclick = () => tentar(async () => {
    const rot = E.resumo.plano.rotulo;
    if (!confirm(`Tirar o plano ${rot} desta sessão? (o arquivo salvo, se houver, continua)`)) return;
    const r = await api("DELETE", `/api/${E.sid}/plano/${encodeURIComponent(rot)}`);
    E.campoSel = null; atualizar(r); preencherPrescricao(r);
  });
  $("#o-fif-modo").onchange = () => $("#o-filtro").classList.toggle("oculto", $("#o-fif-modo").value !== "filtro");
  $("#b-renorm").onclick = () => tentar(async () => {
    const corpo = { so_normalizar: true, ...normalizacaoDoForm() };
    atualizar(await api("POST", `/api/${E.sid}/calcular`, corpo, "Renormalizando…"));
    aviso("Plano renormalizado (dose relativa igual, UM novas)", true);
  });
  $("#b-iso-cfg").onclick = () => abaEsquerda("iso");
  $("#o-tecnica").onchange = () => {
    const t = $("#o-tecnica").value, im = t === "IMRT" || t === "VMAT", dca = t === "DCA";
    $("#o-imrt").classList.toggle("oculto", !im); $("#o-3d").classList.toggle("oculto", im);
    $("#o-dca").classList.toggle("oculto", !dca);
    Array.from($("#o-3d").children).forEach((e, k) => { if (k > 0) e.classList.toggle("oculto-dca", dca); });
    $$("#o-imrt .so-imrt").forEach(e => e.classList.toggle("oculto", t !== "IMRT"));
    $$("#o-imrt .so-vmat").forEach(e => e.classList.toggle("oculto", t !== "VMAT"));
    $("#b-calc").textContent = t === "IMRT" ? "Otimizar IMRT" : t === "VMAT" ? "Otimizar VMAT" : "Calcular dose";
    $("#b-calc-topo").textContent = "▶ " + $("#b-calc").textContent;
    if (im && !(E.objetivos || []).length) tentar(sugerirObjetivos);
  };
  $("#b-dca-arcos").onclick = () => tentar(async () => {
    if (E.resumo.plano.campos.length && !confirm("Substituir os campos atuais pelos arcos conformacionais?")) return;
    E.campoSel = null;
    const lista = (t) => t.split(/[,;\s]+/).filter(x => x !== "").map(Number);
    const col = $("#dca-col").value.trim().toLowerCase();
    const r = await api("POST", `/api/${E.sid}/dca/arcos`, { n: +$("#dca-n").value, inicio: +$("#dca-ini").value,
      fim: +$("#dca-fim").value, sentido: $("#dca-sent").value, colimadores: col === "" || col === "auto" ? "auto" : lista(col),
      margem_mm: +$("#dca-mg").value, passo_cp: +$("#dca-passo").value, mesas: lista($("#dca-mesa").value),
      max_bloqueio_pct: +$("#dca-bloq").value,
      oars: Array.from($("#dca-oars").selectedOptions).map(o => ({ estrutura: o.value, margem_mm: +$("#dca-oar-mg").value })) },
      "Criando os arcos conformacionais…");
    atualizar(r);
    $("#dca-info").innerHTML = Object.entries(r.dca || {}).map(([n, i]) => `${n}: colimador ${i.colimador}°, ${i.pontos} pontos, ` +
      `${i.area_fora_cm2} cm² além do alvo${i.bloqueio_pct ? `, ${i.bloqueio_pct}% do alvo bloqueado` : ""}`).join("<br>") +
      "<br>Agora calcule a dose (marque “otimizar pesos” para ajustar as UM de cada arco).";
  });
  $("#b-cq-calc").onclick = () => tentar(janelaCQ);
  $("#b-vm-arcos").onclick = () => tentar(async () => {
    if (E.resumo.plano.campos.length && !confirm("Substituir os campos atuais pelos arcos?")) return;
    E.campoSel = null;
    atualizar(await api("POST", `/api/${E.sid}/vmat/arcos`, { n: +$("#vm-n").value, inicio: +$("#vm-ini").value,
      fim: +$("#vm-fim").value, sentido: $("#vm-sent").value, colimadores: $("#vm-col").value, margem_mm: +$("#vm-mg").value },
      "Criando os arcos…"));
  });
  $("#b-im-campos").onclick = () => tentar(async () => {
    if (E.resumo.plano.campos.length && !confirm("Substituir os campos atuais por campos equiespaçados?")) return;
    E.campoSel = null;
    atualizar(await api("POST", `/api/${E.sid}/imrt/campos`, { n: +$("#im-n").value, inicio: +$("#im-ini").value,
      margem_mm: +$("#im-mg").value }, "Criando os campos…"));
  });
  $("#b-obj-sug").onclick = () => tentar(async () => {
    if ((E.objetivos || []).length && !confirm("Substituir os objetivos atuais pelos sugeridos pelas restrições?")) return;
    await sugerirObjetivos(true);
  });
  $("#b-avoid-add").onclick = () => { E.avoid = E.avoid || []; E.avoid.push({ estrutura: "", modo: "ambos" }); listarAvoid(); };
  $("#b-qa").onclick = () => tentar(async () => {
    const pr = $("#qa-prof").value.trim();
    const r = await api("POST", `/api/${E.sid}/qa_paciente`, { fantoma: $("#qa-fan").value, modo: $("#qa-modo").value,
      profundidade_iso_mm: pr === "" ? null : +pr.replace(",", ".") }, "Calculando o plano no fantoma…");
    $("#qa-res").innerHTML = `Isocentro: <b>${f1(r.dose_iso_gy * 100, 1)} cGy</b> · máx ${f1(r.dmax_gy * 100, 1)} cGy · ${r.um_total} UM<br>` +
      r.arquivos.map(a => `<a href="/api/${E.sid}/arquivo?caminho=${encodeURIComponent(a)}&t=${encodeURIComponent(E.token)}">${a.split(/[\\/]/).pop()}</a>`).join("<br>") +
      (E.janela ? `<br><button class="pequeno" id="b-abrir-qa">Abrir a pasta</button>` : "");
    if (E.janela) $("#b-abrir-qa").onclick = () => window.pywebview.api.abrir_pasta(r.pasta);
  });
  $("#fonte-dose").onchange = () => { E.fonte = $("#fonte-dose").value; E.sobre = {}; carregarSobre(); desenharDvh(); };
  const mostrarFonte = (f) => {
    const sel = $("#fonte-dose"); sel.classList.remove("oculto");
    sel.querySelector(`option[value=${f}]`).disabled = false;
    E.fonte = f; sel.value = f; E.fonteVer = (E.fonteVer || 0) + 1; E.sobre = {}; carregarSobre(); desenharDvh();
  };
  $("#b-comparar").onclick = () => tentar(async () => {
    const a = $("#cmp-a").value, b = $("#cmp-b").value;
    const r = await api("POST", `/api/${E.sid}/comparar_planos`, { a, b }, "Comparando os planos…");
    const dados = {};
    for (const [n, d] of Object.entries(r.dvh_a)) dados[n] = { ...d, ref: r.dvh_b[n] };
    E.dvhAlt.dif = { dados, rx: r.rx_a, titulo: `${a} (cheio) × ${b} (tracejado)` };
    $("#cmp-planos").innerHTML = `UM total: ${a} ${r.um[0]} · ${b} ${r.um[1]} · HI ${r.hi[0] != null ? r.hi[0].toFixed(3) : "—"} × ${r.hi[1] != null ? r.hi[1].toFixed(3) : "—"}` +
      ` · gama 3%/3 mm (${b} vs ${a}): ${r.gama_3_3 != null ? r.gama_3_3 + "%" : "—"} · diferença de ${f1(r.dif_min_gy, 2)} a +${f1(r.dif_max_gy, 2)} Gy`;
    const nomes = { Dmean: "Dméd", D95: "D95", D2: "D2", Dmax: "Dmax" };
    $("#tab-cmp-planos tbody").innerHTML = Object.entries(r.tabela).map(([n, t]) => Object.entries(t).map(([k, [va, vb]], i) => {
      const dif = vb - va, cls = Math.abs(dif) < 0.5 ? "" : (dif > 0 ? "ruim" : "bom");
      return `<tr>${i ? "<td></td>" : `<td>${n}</td>`}<td>${nomes[k] || k}</td><td>${f1(va, 2)}</td><td>${f1(vb, 2)}</td><td class="${cls}">${dif > 0 ? "+" : ""}${f1(dif, 2)}</td></tr>`;
    }).join("")).join("");
    $("#tab-cmp-planos").classList.remove("oculto");
    mostrarFonte("dif");
  });
  $("#b-somar").onclick = () => tentar(async () => {
    const rotulos = $$("#soma-lista input:checked").map(i => i.value);
    const r = await api("POST", `/api/${E.sid}/soma_planos`, { rotulos, modo: $("#soma-modo").value,
      ab_alvo: +$("#soma-ab-alvo").value, ab_oar: +$("#soma-ab-oar").value }, "Somando os planos…");
    E.dvhAlt.soma = { dados: r.dvh, rx: r.rx_gy, titulo: `Soma ${r.rotulos.join(" + ")}${r.modo === "eqd2" ? " (EQD2)" : ""}` };
    $("#soma-res").innerHTML = `Prescrição somada ${r.modo === "eqd2" ? "(EQD2, α/β alvo " + r.ab.alvo + ")" : ""}: <b>${f1(r.rx_gy, 2)} Gy</b> · Dmax ${f1(r.dmax_gy, 2)} Gy`;
    $("#tab-soma tbody").innerHTML = Object.entries(r.estatisticas).map(([n, q]) =>
      `<tr><td>${n}</td><td>${f1(q.Dmean, 1)}</td><td>${f1(q.D95, 1)}</td><td>${f1(q.D2, 1)}</td><td>${f1(q.Dmax, 1)}</td></tr>`).join("");
    $("#tab-soma").classList.remove("oculto");
    const rr = (r.restricoes && r.restricoes.resultados) || [];
    $("#tab-soma-rest tbody").innerHTML = rr.map(q => `<tr><td>${q.estrutura}</td><td>${q.metrica}</td><td>${q.op.replace(">=", "≥").replace("<=", "≤")} ${q.limite}</td>` +
      `<td class="${q.ok ? "ok" : (q.tipo === "objetivo" ? "avisotxt" : "falha")}">${f1(q.valor, 1)}</td></tr>`).join("");
    $("#tab-soma-rest").classList.toggle("oculto", !rr.length);
    mostrarFonte("soma");
  });
  // janela própria (pywebview): seletor de pasta do sistema e "abrir pasta"
  const comJanela = () => {
    if (!(window.pywebview && window.pywebview.api)) return;
    E.janela = true;
    $$(".so-janela").forEach(b => b.classList.remove("oculto"));
    $$("[data-pasta]").forEach(b => b.onclick = () => tentar(async () => {
      const alvo = $("#" + b.dataset.pasta), p = await window.pywebview.api.escolher_pasta(alvo.value || "");
      if (p) { alvo.value = p; if (b.dataset.pasta === "ct-pasta") $("#b-ct").click(); }
    }));
  };
  window.addEventListener("pywebviewready", comJanela); comJanela();
  $("#b-k-op").onclick = () => tentar(async () => {
    const nome = $("#k-est").value, outra = $("#k-outra").value;
    if (!nome || !outra) throw new Error("Escolha as duas estruturas");
    const r = await api("POST", `/api/${E.sid}/contorno/operar`, { nome, operacao: $("#k-op").value, outra, margem_mm: +$("#k-mg").value || 0 }, "Calculando a estrutura…");
    atualizar(r); aviso(`${nome}: ${r.contorno.volume_cc} cc (desfazer volta ao anterior)`, true);
  });
  const auto = (orgaos, msg) => tentar(async () => {
    const r = await api("POST", `/api/${E.sid}/contorno/orgaos`, { orgaos }, msg);
    atualizar(r); aviso("Criado: " + r.contorno.criadas.map(n => `${n} (${r.contorno.volumes_cc[n]} cc)`).join(", ") + " — revise", true);
  });
  $("#b-auto-body").onclick = () => tentar(() => janelaBody("BODY"));
  $("#b-auto-pulm").onclick = () => auto(["pulmoes"], "Contornando os pulmões…");
  $("#b-auto-ossos").onclick = () => auto(["ossos"], "Contornando os ossos…");
  $("#b-ia").onclick = () => tentar(async () => {
    const orgaos = Array.from($("#ia-orgaos").selectedOptions).map(o => o.value);
    if (!orgaos.length) throw new Error("Escolha os órgãos (Ctrl+clique para vários)");
    const zr = $("#ia-reto-z").value.trim();
    const tp = acompanharProgresso();
    let r;
    try {
      r = await api("POST", `/api/${E.sid}/contorno/ia`, { orgaos, reto_zmax_mm: zr === "" ? null : +zr.replace(",", "."),
        suavizar_mm: +$("#ia-suave").value, revisar: $("#ia-revisar").value === "nao" ? false : $("#ia-revisar").value }, "Segmentando com IA (1–5 min por grupo na CPU)…");
    } finally { clearInterval(tp); }
    atualizar(r);
    const c = r.contorno;
    aviso("Criado: " + c.criadas.join(", ") + (c.nao_encontrados.length ? ` · não encontrado: ${c.nao_encontrados.join(", ")}` : "") +
      (c.reto_limite_superior_mm != null ? ` · reto até z = ${c.reto_limite_superior_mm} mm (junção retossigmoide)` : "") + " — revise", true);
    if (c.reto_limite_superior_mm != null) $("#ia-reto-z").placeholder = `auto (${c.reto_limite_superior_mm})`;
    if (c.revisao) janelaRevisao(c.revisao, c);
  });
  $("#b-pp").onclick = () => tentar(async () => {
    const nome = $("#k-est").value;
    if (!nome) throw new Error("Escolha a estrutura em Contorno (desenhar/editar)");
    const r = await api("POST", `/api/${E.sid}/contorno/pos`, { nome, suavizar_mm: +$("#pp-suave").value, fechar_mm: +$("#pp-fechar").value,
      abrir_mm: +$("#pp-abrir").value, preencher: $("#pp-encher").checked, ilhas_cc: +$("#pp-ilhas").value, so_maior: $("#pp-maior").checked },
      "Pós-processando o contorno…");
    atualizar(r);
    const c = r.contorno;
    aviso(`${c.nome}: ${c.volume_antes_cc} → ${c.volume_cc} cm³ (desfazer: botão desfazer)`, true);
  });
  $("#b-rest").onclick = () => tentar(async () => {
    const corpo = { estrutura: $("#r-est").value, metrica: $("#r-met").value.trim(), op: $("#r-op").value,
      valor: $("#r-val").value, tipo: $("#r-tipo").value, na_clinica: $("#r-clin").checked };
    atualizar(await api("POST", `/api/${E.sid}/restricao`, corpo));
    aviso(corpo.na_clinica ? "Restrição gravada no protocolo da clínica" : "Restrição acrescentada ao plano", true);
    $("#r-val").value = "";
  });
  const setupCampo = async (g, nome) => api("POST", `/api/${E.sid}/setup`, { nome: nome || "", gantry: g, x_cm: +$("#s-x").value,
    y_cm: +$("#s-y").value, mesa: +$("#s-mesa").value });
  $("#b-setup").onclick = () => tentar(async () => { atualizar(await setupCampo(+$("#s-gantry").value, $("#s-nome").value.trim())); $("#s-nome").value = ""; });
  $("#b-setup-ap-lat").onclick = () => tentar(async () => {
    const lat = await modal("Setup AP + lateral", `<label>Lateral<select name="g"><option value="90">90° (esquerda do paciente, HFS)</option>
      <option value="270">270° (direita do paciente, HFS)</option></select></label>`, { ok: "Adicionar" });
    if (!lat) return;
    await setupCampo(0, "SETUP AP"); atualizar(await setupCampo(+lat.g, `SETUP LAT${lat.g === "90" ? "E" : "D"}`));
  });
  $("#b-setup-ortog").onclick = () => tentar(async () => {
    let r; for (const [g, n] of [[0, "SETUP AP"], [90, "SETUP LATE"], [180, "SETUP PA"], [270, "SETUP LATD"]]) r = await setupCampo(g, n);
    atualizar(r);
  });
  $("#bev-ferr").onchange = () => {
    const f = $("#bev-ferr").value, des = f !== "editar";
    $("#bev-enc").classList.toggle("oculto", !des);
    $("#bev-dica").textContent = des ? "clique os vértices (duplo clique fecha) ou arraste à mão livre · Esc cancela" : "arraste a ponta da lâmina ou o jaw (Shift + arrastar: jaw sobre a lâmina)";
    E.bevDes = { pts: [], mouse: null, livre: false }; desenharBev();
  };
  $("#b-ct").onclick = () => tentar(async () => carregarTC(await api("POST", "/api/caso/ct", { pasta: $("#ct-pasta").value.trim(), registrar: true, voxel_mm: voxelPadrao() }, "Lendo CT e estruturas…"), false));
  $("#ct-upload").onchange = (ev) => tentar(async () => {
    const fd = new FormData(); for (const f of ev.target.files) fd.append("arquivos", f, f.name);
    try { await carregarTC(await api("POST", `/api/caso/upload?registrar=1&voxel_mm=${voxelPadrao()}`, fd, `Enviando ${ev.target.files.length} arquivos…`), true); }
    finally { ev.target.value = ""; }
  });
  $("#ct-voxel").value = String(lerGuardado("tps_voxel") || 3);
  if (!$("#ct-voxel").value) $("#ct-voxel").value = "3";
  $("#ct-voxel").onchange = () => guardar("tps_voxel", +$("#ct-voxel").value);
  $("#oc-janela").onclick = () => tentar(novaJanela);
  $("#oc-cancelar").onclick = () => tentar(async () => {
    $("#oc-cancelar").disabled = true;
    try { await fetch(`/api/${E.sid}/cancelar`, { method: "POST", headers: { "X-Token": E.token } }); $("#ocupado-txt").textContent = "Cancelando: o cálculo para na próxima etapa…"; }
    finally { setTimeout(() => { $("#oc-cancelar").disabled = false; }, 4000); }
  });
  $("#b-pacientes").onclick = () => tentar(janelaPacientes);
  $("#b-pacientes-aba").onclick = () => tentar(janelaPacientes);
  $("#b-fechar-pac").onclick = () => tentar(fecharPaciente);
  $("#b-tarefas").onclick = () => tentar(janelaTarefas);
  $("#b-auto-3d").onclick = () => tentar(() => planoAutomatico("3D"));
  $("#b-auto-vmat").onclick = () => tentar(() => planoAutomatico("VMAT"));
  setInterval(atualizarTarefas, 8000); setTimeout(atualizarTarefas, 1500);
  $("#b-fantoma").onclick = () => tentar(async () => abrirCaso(await api("POST", "/api/caso/fantoma", {
    tipo: $("#f-tipo").value, largura: +$("#f-larg").value * 10, espessura: +$("#f-esp").value * 10,
    comprimento: +$("#f-comp").value * 10, paciente_id: $("#f-id").value, paciente_nome: $("#f-nome").value }, "Criando fantoma…")));
  $("#b-wf-pacientes").onclick = () => tentar(janelaPacientes);
  $("#b-wf-atualizar").onclick = () => tentar(desenharWorkflow);
  $("#maquina").onchange = () => tentar(async () => { if (E.sid) atualizar(await api("POST", `/api/${E.sid}/maquina`, { id: $("#maquina").value })); });
  $("#p-metodo").onchange = mostrarPonto; mostrarPonto();
  $("#b-plano").onclick = () => tentar(janelaCriarPlano);
  $("#b-iso").onclick = () => tentar(async () => {
    if (!E.cruz) throw new Error("Clique num corte para posicionar a cruz");
    atualizar(await api("POST", `/api/${E.sid}/isocentro`, { xyz: E.cruz, arredondar_mm: +$("#iso-arr").value || 0 }, "Movendo o isocentro…"));
  });
  $("#b-iso-ir").onclick = () => tentar(async () => irParaIso());
  $("#b-iso-est").onclick = () => tentar(async () => {
    atualizar(await api("POST", `/api/${E.sid}/isocentro`, { estrutura: $("#iso-est").value, arredondar_mm: +$("#iso-arr").value || 0 }, "Movendo o isocentro…"));
    irParaIso();
  });
  $("#b-iso-xyz").onclick = () => tentar(async () => {
    const xyz = ["#iso-x", "#iso-y", "#iso-z"].map(k => +String($(k).value).replace(",", "."));
    if (xyz.some(v => !isFinite(v))) throw new Error("Informe x, y e z em mm");
    atualizar(await api("POST", `/api/${E.sid}/isocentro`, { xyz, arredondar_mm: +$("#iso-arr").value || 0 }, "Movendo o isocentro…"));
    irParaIso();
  });
  $("#b-renomear").onclick = () => tentar(async () => {
    const novo = $("#p-rotulo").value.trim();
    if (!E.resumo.plano || novo === E.resumo.plano.rotulo) throw new Error("Escreva o novo nome no campo Rótulo e clique em ✎");
    atualizar(await api("POST", `/api/${E.sid}/plano/renomear`, { rotulo: novo })); aviso(`Plano renomeado para ${novo}`, true);
  });
  const ref = (corpo) => tentar(async () => { const r = await api("POST", `/api/${E.sid}/referencia`, corpo, "Procurando…"); atualizar(r.resumo); mostrarDeslocamentos(); if (r.aviso) aviso(r.aviso); });
  $("#b-ref-cruz").onclick = () => { if (!E.cruz) return aviso("Clique num corte para posicionar a cruz"); ref({ xyz: E.cruz }); };
  $("#b-ref-auto").onclick = () => ref({ automatico: true });
  $("#b-ref-rem").onclick = () => ref({ xyz: null });
  $("#b-ref-ir").onclick = () => { const p = E.resumo.plano; if (p && p.referencia_mm) { irPara(p.referencia_mm); doseCruz(); } };
  $("#c-modo").onchange = () => {
    const r = $("#c-modo").value === "retangular";
    $("#c-conformado").classList.toggle("oculto", r); $("#c-retangular").classList.toggle("oculto", !r);
  };
  $("#b-campo-todos").onclick = () => tentar(aplicarATodos);
  $("#b-campo").onclick = () => tentar(salvarCampo);
  $("#b-campo-novo").onclick = () => { E.campoSel = null; preencherForm(null); listarCampos(); };
  $("#b-campo-rem").onclick = () => tentar(async () => {
    if (!E.campoSel) return;
    atualizar(await api("DELETE", `/api/${E.sid}/campo/${encodeURIComponent(E.campoSel)}`));
    E.campoSel = null; preencherForm(null);
  });
  $("#b-calc").onclick = () => tentar(calcular);
  $("#b-aprovar").onclick = () => tentar(async () => {
    const fora = ((E.resumo.resultado || {}).conferencia_um || []).filter(k => !k.ok && !k.compensado);
    const chk = await carregarChecklist();
    const errs = chk.filter(i => i.estado === "erro" && i.id !== "conferencia_um");
    let corpo;
    if (fora.length || errs.length) {
      const v = await modal("Aprovar com pendências",
        `${fora.length ? `<p class="pequeno-txt">Conferência independente fora de ±3% em: <b>${fora.map(k => `${k.campo} (${k.dif_pct >= 0 ? "+" : ""}${f1(k.dif_pct, 1)}%)`).join(", ")}</b>.</p>` : ""}
         ${errs.length ? `<ul class="pequeno-txt falha">${errs.map(i => `<li><b>${i.titulo}:</b> ${i.detalhe}</li>`).join("")}</ul>` : ""}
         <p class="pequeno-txt">Só aprove depois de investigar. A justificativa fica no plano, no relatório e na auditoria.</p>
         <label>Justificativa<textarea name="justificativa" rows="3"></textarea></label>
         <label>Senha<input name="senha" type="password"></label>`, { ok: "Aprovar" });
      if (!v) return;
      corpo = v;
    } else {
      corpo = { senha: await assinatura("aprovar o plano") };
    }
    atualizar(await api("POST", `/api/${E.sid}/aprovar`, corpo));
    aviso("Plano aprovado e bloqueado para edição", true);
  });
  $("#b-desaprovar").onclick = () => tentar(async () => {
    const v = await modal("Desaprovar o plano", `<label>Motivo (fica no histórico)<input name="motivo"></label>
      <label>Senha<input name="senha" type="password"></label>`, { ok: "Desaprovar" });
    if (!v.motivo) throw new Error("Informe o motivo");
    atualizar(await api("POST", `/api/${E.sid}/desaprovar`, v));
  });
  $("#b-exportar").onclick = () => tentar(exportar);
  $("#b-salvar").onclick = () => tentar(async () => { aviso("Salvo em " + (await api("POST", `/api/${E.sid}/salvar`)).arquivo, true); listarPlanos(); });
  $("#b-relatorio").onclick = () => window.open(`/api/${E.sid}/relatorio.pdf?t=${encodeURIComponent(E.token)}`, "_blank");
  $("#t-wash").onchange = () => { if ($("#t-wash-topo")) $("#t-wash-topo").checked = $("#t-wash").checked; desenharTudo(); };
  $("#wash-min").onchange = $("#wash-max").onchange = () => desenharTudo();
  $("#wash-un").onchange = () => {                       // troca a unidade convertendo os valores
    const rx = (E.resumo && E.resumo.plano && E.resumo.plano.prescricao && E.resumo.plano.prescricao.dose_total_gy) || 0;
    if (rx) for (const sel of ["#wash-min", "#wash-max"]) {
      const v = parseFloat($(sel).value);
      if (isFinite(v)) $(sel).value = $("#wash-un").value === "gy" ? +(v * rx / 100).toFixed(2) : +(v / rx * 100).toFixed(1);
    }
    desenharTudo();
  };
  $("#b-rel-medico").onclick = () => window.open(`/api/${E.sid}/relatorio_medico.pdf?t=${encodeURIComponent(E.token)}`, "_blank");
  $("#b-checkfilm").onclick = () => window.open(`/api/${E.sid}/checkfilm.pdf?t=${encodeURIComponent(E.token)}`, "_blank");
  $("#b-sair").onclick = () => tentar(async () => {
    await api("POST", "/api/logout"); E.token = null;
    try { sessionStorage.removeItem("tps_token"); } catch (e) { /* ok */ }
    location.reload();
  });
  $("#b-auditoria").onclick = () => tentar(verAuditoria);
  $("#b-bolus").onclick = () => tentar(async () => {
    const campos = Array.from($("#bo-campos").selectedOptions).map(o => o.value);
    atualizar(await api("POST", `/api/${E.sid}/bolus`, { espessura_mm: +$("#bo-esp").value, campos }, "Criando bolus…"));
  });
  $("#ne-op").onchange = () => {
    const op = $("#ne-op").value;
    $("#ne-margens").classList.toggle("oculto", !["margem", "contrair"].includes(op));
    $("#ne-sim").classList.toggle("oculto", !["margem", "contrair"].includes(op));
    $("#ne-anel").classList.toggle("oculto", op !== "anel");
    $("#ne-iso").classList.toggle("oculto", op !== "isodose");
    $("#ne-lb").classList.toggle("oculto", !["uniao", "intersecao", "subtracao"].includes(op));
  };
  $("#ne-op").onchange();
  const simetrica = () => {
    const on = $("#ne-simetrica").checked;
    $$("#ne-margens [data-m]").forEach(i => { i.disabled = on; if (on) i.value = $("#ne-m-todos").value; });
    $("#ne-m-todos").disabled = !on;
  };
  $("#ne-simetrica").onchange = simetrica; $("#ne-m-todos").oninput = simetrica; simetrica();
  $("#b-nova-est").onclick = () => tentar(async () => {
    const op = $("#ne-op").value, margens = {};
    $$("#ne-margens [data-m]").forEach(i => margens[i.dataset.m] = +i.value || 0);
    const corpo = { nome: $("#ne-nome").value, operacao: op === "contrair" ? "margem" : op, contrair: op === "contrair",
      a: $("#ne-a").value, b: $("#ne-b").value, margens, interno_mm: +$("#ne-int").value, externo_mm: +$("#ne-ext").value,
      nivel_gy: +$("#ne-gy").value, recortar_pele_mm: $("#ne-pele").checked ? (+$("#ne-pele-mm").value || 0) : null };
    atualizar(await api("POST", `/api/${E.sid}/estrutura`, corpo, "Criando estrutura…"));
    $("#ne-nome").value = "";
  });
  $("#b-combinar-est").onclick = () => tentar(janelaCombinar);
  $("#b-ponto").onclick = () => tentar(async () => {
    if (!E.cruz) throw new Error("Clique num corte para posicionar a cruz");
    atualizar(await api("POST", `/api/${E.sid}/ponto`, { nome: $("#pt-nome").value, xyz: E.cruz }));
    $("#pt-nome").value = "";
  });
  $("#t-iso").onchange = () => desenharTudo();
  ligarInterface();
  $("#bev-campo").onchange = () => tentar(() => carregarBev($("#bev-campo").value));
  $("#t-drr").onchange = () => tentar(() => carregarBev(E.bev && E.bev.campo.nome));
  $("#bev-dose").onchange = () => {
    $("#bev-dose-est").innerHTML = `<option value="">corpo</option>` + ((E.resumo && E.resumo.estruturas) || [])
      .filter(e => e.tipo !== "EXTERNAL").map(e => `<option>${esc(e.nome)}</option>`).join("");
    if ($("#bev-dose").value && E.resumo && !E.resumo.dose_atualizada) aviso("Calcule a dose para ver o colorwash no BEV");
    carregarBevDose(E.bev && E.bev.campo.nome); desenharBev();
  };
  $("#bev-dose-min").onchange = $("#bev-dose-est").onchange = () => { carregarBevDose(E.bev && E.bev.campo.nome); desenharBev(); };
  $("#bev-seg-r").oninput = (e) => { E.bevSeg = +e.target.value; desenharBev(); };
  for (const v of ["axial", "coronal", "sagital"]) {
    const cv = $(`#v-${v} canvas`);
    cv.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      if (ev.ctrlKey || ev.metaKey) zoomVista(v, ev.deltaY > 0 ? 1 / 1.15 : 1.15, ev); else mudarCorte(v, ev.deltaY > 0 ? -1 : 1);   // roda para cima: sobe
    }, { passive: false });
    cv.addEventListener("click", (ev) => {
      if (E.semClique) { E.semClique = false; return; }
      if (v === "axial" && contornoAtivo() && !E.modoVista) return; clicarCorte(v, ev);
    });
  }
  iniciarContorno();
  const bc = $("#v-bev canvas");
  bc.addEventListener("mousedown", bevBaixo); bc.addEventListener("mousemove", bevMove);
  bc.addEventListener("dblclick", bevDuplo);
  bc.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    if (!E.resumo || !E.resumo.ct) return;
    const Ssel = lamSelDoCampo();
    menuContexto(ev, [
      ...(Ssel ? [{ t: `Ajustar as ${Ssel.size} lâmina(s) selecionada(s) a uma estrutura…`, off: !bevEditavel(), f: () => tentar(ajustarSelecionadas) },
        { t: "Limpar a seleção de lâminas", k: "Esc", f: () => lamSelLimpar() }, "-"] : []),
      { t: "Vista 3D (estruturas e campos)", f: () => vista3d() },
      { t: "Linhas dos cortes das 3 vistas", marcado: $("#t-bev-cortes").checked, f: () => { $("#t-bev-cortes").checked = !$("#t-bev-cortes").checked; desenharBev(); } },
      { t: "DRR", marcado: $("#t-drr").checked, f: () => { $("#t-drr").checked = !$("#t-drr").checked; $("#t-drr").onchange(); } },
      { t: E.estVis && E.estVis.modo === "solido" ? "Estruturas só delineadas" : "Estruturas sólidas", f: () => { $("#est-modo").value = E.estVis.modo === "solido" ? "contorno" : "solido"; $("#est-modo").onchange(); } },
      { t: $("#v-bev").classList.contains("max") ? "Restaurar layout" : "Maximizar o BEV", f: () => maximizarVista("bev") },
    ]);
  });
  window.addEventListener("mouseup", bevSolta);
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && E.bevDes.pts.length) { E.bevDes = { pts: [], mouse: null, livre: false }; desenharBev(); }
    if (ev.key === "Escape" && E.lamSel) lamSelLimpar();
    if (ev.key === "PageUp" || ev.key === "PageDown") {       // Page Up: próximo corte; Page Down: anterior (em qualquer lugar)
      if (ev.target.tagName === "TEXTAREA" || !$("#modal").classList.contains("oculto")) return;
      ev.preventDefault(); mudarCorte("axial", ev.key === "PageUp" ? 1 : -1); return;
    }
    if (ev.target.tagName === "INPUT" || ev.target.tagName === "SELECT" || ev.target.tagName === "TEXTAREA") return;
    if (ev.key === "ArrowUp") mudarCorte("axial", 1);       // como a roda: para cima, sobe
    if (ev.key === "ArrowDown") mudarCorte("axial", -1);
  });
}

function mostrarPonto() {
  const m = $("#p-metodo").value;
  $("#p-ponto-linha").classList.toggle("oculto", m !== "ponto");
  $("#p-cob-linha").classList.toggle("oculto", m !== "cobertura");
  $("#p-iso-linha").classList.toggle("oculto", m === "um_fixas" || m === "cobertura");
}
function algoritmoDoForm() {
  const a = $("#o-alg").value;
  return { ...(a ? { algoritmo: a } : {}), incerteza_mc: +$("#o-mc-inc").value, dose_na_agua: $("#o-mc-agua").checked };
}
function acompanharProgresso() {                          // etapa do cálculo (o servidor responde sem a trava)
  $("#oc-cancelar").classList.remove("oculto");            // cálculo longo: dá para cancelar
  return setInterval(async () => {
    try { const pr = await fetch(`/api/${E.sid}/progresso`, { headers: { "X-Token": E.token } }).then(x => x.json());
      if (pr.progresso) $("#ocupado-txt").textContent = pr.progresso; } catch (e) { /* ok */ }
  }, 2000);
}
function avisoMC(r) {
  const mc = ((r.resultado || {}).info || {}).mc;
  if (mc) aviso(`Dose final por Monte Carlo: incerteza ${f1(mc.incerteza_pct, 2)}% (1σ, voxels > 50% da dose máxima) · ` +
    `${(mc.historias / 1e6).toFixed(0)} M histórias · ${Math.round(mc.tempo_s)} s · ${mc.dose_na_agua ? "dose na água" : "dose no meio"}`, mc.incerteza_pct <= 2);
}
function normalizacaoDoForm() {
  const metodo = $("#p-metodo").value, o = { metodo };
  if (metodo === "ponto") o.ponto = [+$("#p-px").value, +$("#p-py").value, +$("#p-pz").value];
  if (metodo === "cobertura") { o.cobertura_volume_pct = +$("#p-cobv").value; o.cobertura_dose_pct = +$("#p-cobd").value; o.isodose_pct = 100; }
  else if (metodo !== "um_fixas") o.isodose_pct = +$("#p-isopct").value || 100;
  return o;
}
function preencherPrescricao(r) {
  const p = r.plano; if (!p) return;
  const rx = p.prescricao;
  $("#p-rotulo").value = p.rotulo; $("#p-dose").value = rx.dose_total_gy; $("#p-fx").value = rx.fracoes;
  if (rx.estrutura_alvo) $("#p-alvo").value = rx.estrutura_alvo;
  $("#p-metodo").value = rx.metodo; $("#p-isopct").value = rx.isodose_pct || 100;
  if (rx.cobertura_volume_pct) $("#p-cobv").value = rx.cobertura_volume_pct;
  if (rx.cobertura_dose_pct) $("#p-cobd").value = rx.cobertura_dose_pct;
  if (rx.ponto_mm) { $("#p-px").value = rx.ponto_mm[0]; $("#p-py").value = rx.ponto_mm[1]; $("#p-pz").value = rx.ponto_mm[2]; }
  mostrarPonto();
}
// ------------------------------------------------------------------ caso e plano
async function abrirCaso(r) {
  E.sid = r.id; E.imgs = {}; E.sobre = {}; E.campoSel = null; E.bev = null; E.dvh = null; E.ocultas = new Set();
  const ct = r.ct;
  E.idx = { axial: Math.floor(ct.z[2] / 2), coronal: Math.floor(ct.y[2] / 2), sagital: Math.floor(ct.x[2] / 2) };
  if (r.tipo === "fantoma") { $("#p-metodo").value = "ponto"; mostrarPonto(); }
  if (!r.maquina) atualizar(await api("POST", `/api/${E.sid}/maquina`, { id: $("#maquina").value }));
  else atualizar(r);
  preencherPrescricao(E.resumo);
  if (r.isocentro) irPara(r.isocentro);
  carregarCortes();
  abaEsquerda(E.resumo.plano ? "campos" : "plano");
}

async function janelaRestricoes(aoCriar, sitio) {
  // Conjunto de restrições do plano (por sítio e fracionamento). Ao criar o plano, só aparece se algum conjunto
  // combinar com o fracionamento; pelo botão da Avaliação, aparece sempre.
  if (!E.sid || !E.resumo || !E.resumo.plano) throw new Error("Crie ou abra um plano primeiro");
  const R = await api("GET", `/api/${E.sid}/restricoes/conjuntos?sitio=${encodeURIComponent(sitio || "")}`);
  if (aoCriar && !R.conjuntos.some(c => c.combina)) return;
  const sug = R.conjuntos.find(c => c.sugerido);
  const marcado = aoCriar ? (sug ? sug.id : "") : (R.atual || "");
  const dpf = (R.dose_total / Math.max(R.fracoes, 1)).toFixed(2).replace(".", ",");
  const linha = (id, nome, sub, itens, selo) => `<label class="rc-item"><input type="radio" name="conj" value="${esc(id)}" ${id === marcado ? "checked" : ""}>
    <span><b>${esc(nome)}</b>${selo || ""}<br><span class="pequeno-txt">${sub}</span>
    ${itens && itens.length ? `<details><summary class="pequeno-txt">ver os ${itens.length} limites</summary><div class="rc-lim">${itens.map(esc).join("<br>")}</div></details>` : ""}</span></label>`;
  const v = await modal("Restrições de dose do plano", `<p class="pequeno-txt">Plano de <b>${R.dose_total} Gy em ${R.fracoes} frações</b> (${dpf} Gy/fração).
      O conjunto escolhido é o critério da tabela de Restrições e dos relatórios; pode ser trocado depois em Avaliação › Restrições › Conjunto.
      São pontos de partida publicados: a clínica deve revisar e aprovar os seus.</p>
    <div class="rc-lista">${R.conjuntos.map(c => linha(c.id, c.nome, `${esc(c.sitio)} · ${esc(c.descricao)}<br>Fonte: ${esc(c.fonte)}${c.proprio ? " · da clínica" : ""}`, c.itens,
      (c.sugerido ? ' <span class="rc-selo ok">sugerido</span>' : c.combina ? ' <span class="rc-selo">mesmo fracionamento</span>' : ' <span class="rc-selo nao">outro fracionamento</span>'))).join("")}
    ${linha("", R.padrao || "Protocolo da clínica", "Limites gerais de fracionamento convencional (1,8–2,0 Gy/fração), pelos nomes das estruturas.", null, "")}</div>`,
    { ok: aoCriar ? "Associar ao plano" : "Usar este conjunto" });
  if (!v) return;
  const id = (document.querySelector("#modal-corpo input[name=conj]:checked") || {}).value || "";
  if (id === (R.atual || "")) return;
  atualizar(await api("POST", `/api/${E.sid}/restricoes/conjunto`, { id: id || null }));
  const c = R.conjuntos.find(x => x.id === id);
  aviso(`Restrições do plano: ${c ? c.nome : (R.padrao || "protocolo da clínica")}`, true);
}

async function criarDeTemplate(mid, rotulo, dose, fx) {
  E.campoSel = null;
  $("#p-rotulo").value = rotulo; $("#p-dose").value = dose; $("#p-fx").value = fx;
  const r = await api("POST", `/api/${E.sid}/modelo_plano`, { modelo: mid, rotulo, dose_total: dose, fracoes: fx, calcular: true },
    "Criando o plano do template…");
  atualizar(r); preencherPrescricao(r);
  const mi = r.modelo_aplicado || {}, op = mi.opcoes || {};
  try { await janelaRestricoes(true, ((E.modelos || []).find(m => m.id === mid) || {}).sitio || ""); } catch (e) { if (e && e.message && e.message !== "cancelado") aviso(e.message); }
  if (mi.tecnica === "VMAT" || mi.tecnica === "IMRT") {       // plano inverso: feixes prontos, objetivos carregados
    $("#o-tecnica").value = mi.tecnica; $("#o-tecnica").onchange();
    if ((mi.objetivos || []).length) { E.objetivos = mi.objetivos; listarObjetivos(); }
    for (const [k, v] of Object.entries(mi.opcoes_inverso || {})) {
      const el = document.getElementById(k); if (!el) continue;
      if (el.type === "checkbox") el.checked = !!v; else el.value = v;
    }
    aviso(`Plano ${mi.tecnica} criado do template (alvo ${mi.alvo}): confira os objetivos e clique em Calcular`, true);
    (mi.avisos || []).forEach(x => aviso(x, true));
    abaEsquerda("otim");
    if (r.isocentro) irPara(r.isocentro);
    return;
  }
  if (op.field_in_field) {
    $("#o-fif-modo").value = ["filtro", "compensador"].includes(op.field_in_field.modo) ? op.field_in_field.modo : "otimizado"; $("#o-fif-modo").onchange();
    $("#o-fil-niveis").value = (op.field_in_field.niveis || []).join(" "); $("#o-fil-peso").value = op.field_in_field.peso_pct;
    Array.from($("#o-fil-campos").options).forEach(o => o.selected = (op.field_in_field.campos || []).includes(o.value));
    $("#o-fil-fino").checked = !!op.field_in_field.ajuste_fino;
  }
  E.oarCfg = {};
  for (const o of ((op.proteger_oars || {}).oars || [])) E.oarCfg[o.estrutura] = { on: true, metrica: o.metrica, valor: o.valor ?? "", vol: o.volume_pct ?? "", prio: o.prioridade };
  listarOars();
  const t = mi.tangentes;
  aviso(`Plano do template criado (alvo ${mi.alvo})` + (t ? ` · tangentes ${t.medial}° / ${t.lateral}° (pulmão no campo ${t.fracao_pulmao}%)` : ""), true);
  if (r.isocentro) irPara(r.isocentro);
}

// opções da otimização inversa que um template guarda (ids dos campos do formulário)
const OPCOES_TEMPLATE = ["vm-setor", "vm-it", "vm-red", "vm-qual", "vm-tempo", "vm-het", "vm-cp", "vm-larg", "im-niveis", "im-ummin", "im-area", "im-it", "im-forma"];

async function janelaCriarPlano() {
  // Uma entrada só para criar plano: do zero (formulário da Prescrição) ou de um template. Os templates são os de
  // fábrica (arranjos e modelos por sítio) mais os da clínica; dá para apagar qualquer um e gravar o plano atual.
  if (!E.sid) throw new Error("Abra um paciente primeiro");
  const esc = (t) => String(t ?? "").replace(/[&<>"]/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
  const temPlano = !!(E.resumo && E.resumo.plano);
  const rotuloLivre = () => {
    const usados = new Set(((E.resumo.planos || {}).planos || []).map(p => p.rotulo).concat(temPlano ? [E.resumo.plano.rotulo] : []));
    let r = $("#p-rotulo").value.trim() || "PLANO1";
    for (let n = 2; usados.has(r) && n < 99; n++) r = `PLANO${n}`;
    return r;
  };
  let filtro = "todos", escolhido = null, acao = null;
  const pr = modal("Criar plano", `<div class="cp">
    <div class="cp-modos"><button id="cp-zero" class="cp-modo"><b>Criar do zero</b><span>plano vazio com o alvo, a dose e a normalização da aba Prescrição; os campos você cria depois</span></button>
      <button id="cp-tpl" class="cp-modo"><b>Puxar template</b><span>arranjos prontos e modelos por sítio — 2D/3D, IMRT ou VMAT</span></button></div>
    <div id="cp-templates" class="oculto">
      <div class="cp-filtros">${[["todos", "Todos"], ["3D", "2D / 3D"], ["IMRT", "IMRT"], ["VMAT", "VMAT"]].map(([v, t]) => `<button class="pequeno" data-cpf="${v}">${t}</button>`).join("")}
        <span class="cp-esp"></span><button class="pequeno" id="cp-salvar" ${temPlano ? "" : "disabled"} title="grava o plano que está aberto (técnica, feixes, dose, normalização e, nos inversos, os objetivos) como template da clínica">＋ Novo template do plano atual…</button>
        <button class="pequeno" id="cp-restaurar" title="volta a mostrar os templates de fábrica que foram apagados">Restaurar os de fábrica</button></div>
      <div id="cp-lista" class="cp-lista"></div>
      <div id="cp-usar" class="cp-usar oculto"><b id="cp-usar-nome"></b>
        <label>Rótulo<input id="cp-rot" maxlength="16"></label><label>Dose (Gy)<input id="cp-dose" type="number" step="0.1"></label>
        <label>Frações<input id="cp-fx" type="number"></label><button id="cp-criar" class="primario">Criar plano</button></div>
      <div id="cp-msg" class="pequeno-txt"></div>
    </div></div>`, { ok: "Fechar", cancelar: false });
  pr.catch(() => {});
  const fechar = () => $("#modal-ok").click();
  const listar = () => {
    const ms = (E.modelos || []).filter(m => filtro === "todos" || m.tecnica === filtro);
    $$("[data-cpf]").forEach(b => b.classList.toggle("ativo", b.dataset.cpf === filtro));
    $("#cp-lista").innerHTML = ms.map(m => `<div class="cp-item${escolhido === m.id ? " sel" : ""}" data-cpm="${esc(m.id)}">
      <span class="cp-tec cp-${m.tecnica}">${m.tecnica === "3D" ? "2D/3D" : m.tecnica}</span>
      <span class="cp-txt"><b>${esc(m.nome)}</b> <i>${esc(m.sitio)}${m.proprio ? " · da clínica" : ""}</i><br><span class="pequeno-txt">${esc(m.descricao)}${m.dose_total ? ` Sugestão: ${m.dose_total} Gy / ${m.fracoes} fx.` : ""}</span></span>
      <button class="pequeno perigo" data-cpdel="${esc(m.id)}" title="apagar este template">Apagar</button></div>`).join("")
      || `<div class="pequeno-txt">Nenhum template desta técnica. Monte um plano e use “Novo template do plano atual”.</div>`;
    $$("[data-cpm]").forEach(d => d.onclick = (ev) => {
      if (ev.target.closest("[data-cpdel]")) return;
      escolhido = d.dataset.cpm; const m = E.modelos.find(x => x.id === escolhido);
      $("#cp-usar").classList.remove("oculto"); $("#cp-usar-nome").textContent = m.nome;
      $("#cp-rot").value = rotuloLivre(); $("#cp-dose").value = m.dose_total || $("#p-dose").value; $("#cp-fx").value = m.fracoes || $("#p-fx").value;
      listar();
    });
    $$("[data-cpdel]").forEach(b => b.onclick = () => tentar(async () => {
      const m = E.modelos.find(x => x.id === b.dataset.cpdel);
      if (!confirm(`Apagar o template “${m.nome}”?` + (m.proprio ? "" : "\n(É de fábrica: sai da lista e pode voltar em “Restaurar os de fábrica”.)"))) return;
      E.modelos = await api("DELETE", `/api/modelos_plano/${encodeURIComponent(m.id)}`);
      if (escolhido === m.id) { escolhido = null; $("#cp-usar").classList.add("oculto"); }
      listar();
    }));
  };
  $("#cp-zero").onclick = () => { acao = "zero"; fechar(); };
  $("#cp-tpl").onclick = () => { $("#cp-templates").classList.remove("oculto"); $$(".cp-modo").forEach(b => b.classList.toggle("ativo", b.id === "cp-tpl")); listar(); };
  $$("[data-cpf]").forEach(b => b.onclick = () => { filtro = b.dataset.cpf; listar(); });
  $("#cp-restaurar").onclick = () => tentar(async () => { E.modelos = await api("POST", "/api/modelos_plano/restaurar", {}); listar(); });
  $("#cp-salvar").onclick = () => { acao = "salvar"; fechar(); };
  $("#cp-criar").onclick = () => {
    if (!$("#cp-rot").value.trim()) { $("#cp-msg").textContent = "Dê um rótulo ao plano."; return; }
    acao = { mid: escolhido, rotulo: $("#cp-rot").value.trim(), dose: +$("#cp-dose").value, fx: +$("#cp-fx").value }; fechar();
  };
  $("#modal-corpo").onkeydown = null;
  await pr;
  if (acao === "zero") return criarPlano();
  if (acao === "salvar") return salvarTemplate();
  if (acao && acao.mid) return criarDeTemplate(acao.mid, acao.rotulo, acao.dose, acao.fx);
}

async function salvarTemplate() {
  const p = E.resumo && E.resumo.plano;
  if (!p) throw new Error("Abra ou monte um plano primeiro");
  const v = await modal("Novo template do plano atual", `<p class="pequeno-txt">Guarda a técnica, os feixes (campos ou arcos), a dose, as frações, a normalização e — em IMRT/VMAT — os
      objetivos (em % da prescrição, pelas estruturas com nome padrão) e as opções da otimização. Fica na lista de templates deste computador.</p>
    <label>Nome do template<input name="nome" maxlength="60" placeholder="ex.: Próstata VMAT 60 Gy / 20 fx"></label>
    <label>Sítio<input name="sitio" maxlength="30" placeholder="ex.: Pelve"></label>
    <label>Descrição<input name="descricao" maxlength="160"></label>`, { ok: "Gravar" });
  if (!v || !v.nome.trim()) return;
  const opcoes = {};
  for (const k of OPCOES_TEMPLATE) { const el = document.getElementById(k); if (el) opcoes[k] = el.type === "checkbox" ? el.checked : el.value; }
  const mg = {}; for (const k of ["x1", "x2", "y1", "y2"]) { const el = document.getElementById(`c-${k}m`); if (el && el.value !== "") mg[k] = +el.value; }
  const r = await api("POST", `/api/${E.sid}/modelo_plano/salvar`, { nome: v.nome.trim(), sitio: v.sitio.trim(), descricao: v.descricao.trim(),
    objetivos: E.objetivos || [], opcoes, margem: Object.keys(mg).length === 4 ? mg : null });
  E.modelos = r.modelos;
  aviso(`Template “${r.gravado.nome}” gravado (${r.gravado.tecnica === "3D" ? "2D/3D" : r.gravado.tecnica})`, true);
}

async function criarPlano() {
  const n = normalizacaoDoForm();
  if (E.resumo.plano && E.resumo.plano.rotulo === $("#p-rotulo").value.trim()) {
    const v = await modal("Novo plano nesta TC", `<label>Rótulo do novo plano<input name="rotulo" maxlength="16" value=""></label>
      <div class="pequeno-txt">O plano ${E.resumo.plano.rotulo} continua na sessão; troque entre eles no seletor do topo.</div>`, { ok: "Criar" });
    if (!v || !v.rotulo.trim()) return;
    $("#p-rotulo").value = v.rotulo.trim();
  }
  E.campoSel = null;
  atualizar(await api("POST", `/api/${E.sid}/plano`, {
    rotulo: $("#p-rotulo").value, dose_total: +$("#p-dose").value, fracoes: +$("#p-fx").value,
    alvo: $("#p-alvo").value, metodo: n.metodo, ponto: n.ponto || null, isodose: n.isodose_pct || 100,
    cobertura_volume_pct: n.cobertura_volume_pct, cobertura_dose_pct: n.cobertura_dose_pct,
  }));
  if (E.resumo.isocentro) irPara(E.resumo.isocentro);
  abaEsquerda("campos");
  try { await janelaRestricoes(true, ""); } catch (e) { if (e && e.message && e.message !== "cancelado") aviso(e.message); }
}

function atualizar(r) {
  E.resumo = r;
  { const k = [E.sid, r.plano && r.plano.rotulo, r.plano && r.plano.estado, (r.planos_sessao || []).length].join("|");
    if (k !== E.wfChave) { E.wfChave = k; setTimeout(() => desenharWorkflow().catch(() => {}), 0); } }
  mostrarAprovEst(r);
  const p = r.plano;
  $("#caso-nome").textContent = r.nome ? `${r.nome} ${r.paciente && r.paciente.id ? "(" + r.paciente.id + ")" : ""}` : "Caso";
  $("#estado").textContent = p ? `${p.rotulo} · ${p.estado}${r.dose_atualizada ? "" : " · dose desatualizada"}` : "sem plano";
  $("#estado").className = "selo " + (p ? p.estado : "");
  if (r.maquina) $("#maquina").value = r.maquina.id;
  // estruturas
  const alvos = r.estruturas.map(e => e.nome);
  const preferido = alvos.find(n => /ptv/i.test(n)) || alvos[0] || "";
  for (const sel of ["#p-alvo", "#c-alvo"]) {
    const atual = $(sel).value;
    $(sel).innerHTML = (sel === "#p-alvo" && r.tipo === "fantoma" ? `<option value="">(ponto)</option>` : "") +
      alvos.map(n => `<option>${n}</option>`).join("");
    $(sel).value = alvos.includes(atual) ? atual : (sel === "#p-alvo" && r.tipo === "fantoma" ? "" : preferido);
  }
  $("#c-blind").innerHTML = alvos.map(n => `<option>${n}</option>`).join("");
  { const atual = $("#k-est").value, nomes = r.estruturas.filter(e => e.tipo !== "BOLUS").map(e => e.nome);
    $("#k-est").innerHTML = nomes.map(n => `<option>${n}</option>`).join("");
    if (nomes.includes(atual)) $("#k-est").value = atual;
    const ev = new Set(Array.from($("#k-evitar").selectedOptions).map(o => o.value));
    $("#k-evitar").innerHTML = nomes.map(n => `<option${ev.has(n) ? " selected" : ""}>${esc(n)}</option>`).join(""); }
  { const atual = $("#r-est").value; $("#r-est").innerHTML = alvos.map(n => `<option>${n}</option>`).join(""); if (alvos.includes(atual)) $("#r-est").value = atual; }
  $("#b-rest").disabled = !p;
  for (const sel of ["#ne-a", "#ne-b"]) { const atual = $(sel).value; $(sel).innerHTML = alvos.map(n => `<option>${n}</option>`).join(""); if (alvos.includes(atual)) $(sel).value = atual; }
  $("#b-nova-est").disabled = !r.estruturas.length;
  { const atual = $("#k-outra").value; $("#k-outra").innerHTML = alvos.map(n => `<option>${n}</option>`).join(""); if (alvos.includes(atual)) $("#k-outra").value = atual; }
  listarOars();
  const dens = (p && p.densidades) || {};
  const aprovEst = new Set((r.estruturas_aprovadas && r.estruturas_aprovadas.nomes) || []);
  const rasc = p && p.estado === "RASCUNHO";
  $("#lista-estruturas").innerHTML = r.estruturas.map(e => {
    const d = dens[e.nome], dv = d == null ? "" : (typeof d === "object" ? d.valor : d), dm = d && typeof d === "object" ? d.modo : "forcar";
    const trav = aprovEst.has(e.nome);
    return `<li class="${d != null || (E.densAbertas && E.densAbertas.has(e.nome)) ? "dens-aberta" : ""}"><input type="checkbox" data-est="${esc(e.nome)}" ${E.ocultas.has(e.nome) ? "" : "checked"}>
    <span class="cor ${(E.estVisPor || {})[e.nome] ? "com-visual" : ""}" data-vis-est="${esc(e.nome)}" title="nome, cor e visual desta estrutura (contorno ou sólida e transparência, nos cortes e no BEV)" style="background:rgb(${e.cor})"></span><span class="est-nome" data-vis-est="${esc(e.nome)}" title="${esc(e.nome)} — clique para renomear, trocar a cor ou o visual">${esc(e.nome)}</span>${trav ? `<span title="aprovada: desaprove para alterar ou apagar">🔒</span>` : ""}<span class="vol">${e.volume_cc} cc</span>
    <button class="pequeno" data-centro-est="${esc(e.nome)}" title="ir para o centro de ${esc(e.nome)} nas 3 vistas">⌖</button>
    <button class="pequeno" data-info-est="${esc(e.nome)}" title="HU e densidade médias, volume e extensão">ⓘ</button>
    <button class="pequeno rem-est" data-rem-est="${esc(e.nome)}" ${trav ? "disabled" : ""} title="${trav ? "aprovada: desaprove as estruturas para apagar" : "apagar a estrutura " + esc(e.nome)}">🗑</button>
    <button class="pequeno b-dens ${d != null ? "ativa" : ""}" data-dens-abrir="${esc(e.nome)}" title="densidade atribuída à estrutura${d != null ? " (em uso: " + dv + ")" : " (nenhuma: usa a do CT)"} — clique para mostrar/esconder">ρ${d != null ? " " + dv : ""}</button>
    <input class="dens ${d != null ? "ativa" : ""}" data-dens="${esc(e.nome)}" title="${rasc ? "densidade eletrônica relativa atribuída, de 0 a 4 (água = 1). Digite e tecle Enter; vazio = volta à do CT" : (p ? "plano aprovado: a densidade não muda" : "crie ou abra um plano para atribuir densidade")}"
      placeholder="${rasc ? "ρe (Enter)" : (p ? "aprovado" : "sem plano")}" value="${dv}" inputmode="decimal" ${rasc ? "" : "disabled"}>
    <select class="dens-modo" data-dens-modo="${esc(e.nome)}" ${rasc ? "" : "disabled"} title="forçar: toda a estrutura com este valor · preencher: só onde o CT é menos denso (ar, gás), o resto mantém o CT">
      <option value="forcar" ${dm !== "preencher" ? "selected" : ""}>forçar</option><option value="preencher" ${dm === "preencher" ? "selected" : ""}>preencher</option></select></li>`;
  }).join("");
  const enviarDens = (nome) => tentar(async () => {
    const v = $(`[data-dens="${CSS.escape(nome)}"]`).value.trim(), m = $(`[data-dens-modo="${CSS.escape(nome)}"]`).value;
    atualizar(await api("POST", `/api/${E.sid}/densidade`, { estrutura: nome, valor: v || null, modo: m }));
    aviso(v ? `${nome}: densidade ${v.replace(",", ".")} (${m === "preencher" ? "preencher: só onde o CT é menos denso" : "forçar: a estrutura toda"}). Recalcule a dose.` : `${nome}: densidade de volta à do CT. Recalcule a dose.`, true);
  });
  $$("[data-dens-abrir]").forEach(b => b.onclick = () => {
    const li = b.closest("li"), n = b.dataset.densAbrir; E.densAbertas = E.densAbertas || new Set();
    li.classList.toggle("dens-aberta");
    if (li.classList.contains("dens-aberta")) { E.densAbertas.add(n); const c = li.querySelector("input.dens"); if (!c.disabled) { c.focus(); c.select(); } else aviso(c.title); }
    else E.densAbertas.delete(n);
  });
  $$("[data-dens]").forEach(c => { c.onchange = () => enviarDens(c.dataset.dens);
    c.onkeydown = (ev) => { if (ev.key === "Enter") { ev.preventDefault(); c.blur(); } }; });
  $$("[data-dens-modo]").forEach(c => c.onchange = () => { if ($(`[data-dens="${CSS.escape(c.dataset.densModo)}"]`).value.trim()) enviarDens(c.dataset.densModo); });
  $$("[data-centro-est]").forEach(b => b.onclick = () => tentar(async () => {
    const i = await api("GET", `/api/${E.sid}/estrutura_info/${encodeURIComponent(b.dataset.centroEst)}`);
    irPara(i.centro_mm); doseCruz();
    for (const v of Object.keys(VISTAS)) { const Z = E.vz && E.vz[v]; if (Z && Z.z > 1) { const V = VISTAS[v], k = { x: 0, y: 1, z: 2 }; centralizarEm(v, [i.centro_mm[k[V.h]], i.centro_mm[k[V.v]]]); } }
  }));
  $$("[data-info-est]").forEach(b => b.onclick = () => tentar(() => infoEstrutura(b.dataset.infoEst)));
  $$("[data-vis-est]").forEach(b => b.onclick = () => tentar(() => visualEstrutura(b.dataset.visEst)));
  $$("[data-rem-est]").forEach(b => b.onclick = () => tentar(async () => {
    if (!confirm(`Apagar a estrutura ${b.dataset.remEst}? (sai também do RTSTRUCT exportado)`)) return;
    atualizar(await api("DELETE", `/api/${E.sid}/estrutura/${encodeURIComponent(b.dataset.remEst)}`));
  }));
  const marcarTodas = () => { const t = $("#est-todas"), n = r.estruturas.length, o = r.estruturas.filter(e => E.ocultas.has(e.nome)).length;
    t.checked = n > 0 && o === 0; t.indeterminate = o > 0 && o < n; };
  $$("[data-est]").forEach(c => c.onchange = () => { c.checked ? E.ocultas.delete(c.dataset.est) : E.ocultas.add(c.dataset.est); marcarTodas(); desenharTudo(); desenharDvh(); });
  $("#est-todas").onchange = (ev) => {
    r.estruturas.forEach(e => ev.target.checked ? E.ocultas.delete(e.nome) : E.ocultas.add(e.nome));
    $$("[data-est]").forEach(c => c.checked = ev.target.checked); marcarTodas(); desenharTudo(); desenharDvh();
  };
  marcarTodas();
  $("#iso-txt").textContent = r.isocentro ? r.isocentro.map(v => v.toFixed(1)).join(", ") : "—";
  { const atual = $("#iso-est").value; $("#iso-est").innerHTML = alvos.filter(n => !/^(body|external|corpo|externo)$/i.test(n)).map(n => `<option>${esc(n)}</option>`).join("");
    if (alvos.includes(atual)) $("#iso-est").value = atual; }
  if (r.isocentro && document.activeElement && !document.activeElement.id.startsWith("iso-")) ["#iso-x", "#iso-y", "#iso-z"].forEach((k, i) => $(k).value = r.isocentro[i].toFixed(1));
  { const pode = !!p && p.estado === "RASCUNHO";
    $("#b-iso-est").disabled = !pode; $("#b-iso-xyz").disabled = !pode; $("#b-renomear").disabled = !p || p.estado === "APROVADO";
    ["#b-ref-cruz", "#b-ref-auto"].forEach(k => $(k).disabled = !p); $("#b-ref-rem").disabled = $("#b-ref-ir").disabled = !(p && p.referencia_mm); }
  mostrarDeslocamentos();
  // estados dos botões
  const temPlano = !!p, aprovado = p && p.estado === "APROVADO";
  $("#b-plano").disabled = !E.sid;
  $("#b-plano").textContent = temPlano ? "Novo plano" : "Criar plano";
  const ps = r.planos_sessao || [];
  $("#planos-sessao").classList.toggle("oculto", !ps.length);
  $("#plano-sel").innerHTML = ps.map(q => `<option value="${q.rotulo}" ${q.atual ? "selected" : ""}>${q.rotulo} · ${q.estado.toLowerCase()} · ${q.campos} campo(s)${q.dose ? "" : " · sem dose"}</option>`).join("");
  $("#b-plano-copiar").disabled = !temPlano; $("#b-plano-rem").disabled = !temPlano || aprovado;
  { const comDose = ps.filter(q => q.dose), opts = comDose.map(q => `<option>${q.rotulo}</option>`).join("");
    const va = $("#cmp-a").value, vb = $("#cmp-b").value;
    $("#cmp-a").innerHTML = opts; $("#cmp-b").innerHTML = opts;
    if (comDose.some(q => q.rotulo === va)) $("#cmp-a").value = va;
    if (comDose.some(q => q.rotulo === vb)) $("#cmp-b").value = vb; else if (comDose.length > 1) $("#cmp-b").selectedIndex = 1;
    $("#b-comparar").disabled = comDose.length < 2; $("#b-somar").disabled = comDose.length < 2;
    const marc = new Set($$("#soma-lista input:checked").map(i => i.value));
    $("#soma-lista").innerHTML = comDose.map(q => `<label class="check"><input type="checkbox" value="${q.rotulo}" ${marc.has(q.rotulo) ? "checked" : ""}> ${q.rotulo}</label>`).join("") ||
      `<div class="pequeno-txt">Calcule pelo menos dois planos desta TC.</div>`; }
  $("#b-renorm").disabled = !temPlano || aprovado || !r.dose_atualizada;
  const setup = (p && p.campos_setup) || [];
  $("#lista-setup").innerHTML = setup.map(c => `<li>${c.nome} · G${c.gantry.toFixed(0)} M${c.mesa.toFixed(0)} · ${f1((c.jaw_x ? c.jaw_x[1] - c.jaw_x[0] : c.mlc_b[20] - c.mlc_a[20]) / 10, 0)}×${f1((c.jaw_y[1] - c.jaw_y[0]) / 10, 0)} cm
    ${aprovado ? "" : `<button class="pequeno" data-rem-setup="${c.nome}">×</button>`}</li>`).join("");
  $$("[data-rem-setup]").forEach(b => b.onclick = () => tentar(async () => atualizar(await api("DELETE", `/api/${E.sid}/setup/${encodeURIComponent(b.dataset.remSetup)}`))));
  $$("#sec-setup button").forEach(b => { if (!b.dataset.remSetup) b.disabled = !temPlano || aprovado; });
  { const sel = new Set(Array.from($("#o-fil-campos").selectedOptions).map(o => o.value));
    const base = p ? p.campos.filter(c => !c.campo_pai) : [];
    if (!sel.size) base.filter(c => [90, 270].includes(Math.round(c.gantry) % 360)).forEach(c => sel.add(c.nome));
    $("#o-fil-campos").innerHTML = base.map(c => `<option ${sel.has(c.nome) ? "selected" : ""}>${c.nome}</option>`).join(""); }
  $("#form-campo").disabled = !temPlano || aprovado;
  $("#b-iso").disabled = !temPlano || aprovado;
  $("#b-calc").disabled = !temPlano || aprovado || !p.campos.length;
  $("#b-aprovar").disabled = !temPlano || aprovado || !r.dose_atualizada;
  $("#b-desaprovar").disabled = !aprovado;
  $("#b-exportar").disabled = !(temPlano && r.dose_atualizada);
  $("#b-exportar").textContent = aprovado ? "Exportar RTPLAN" : "Exportar sem aprovar…";
  $("#b-qa").disabled = !(temPlano && r.dose_atualizada);
  $("#b-salvar").disabled = !temPlano; $("#b-relatorio").disabled = !temPlano; $("#b-rel-medico").disabled = !(temPlano && r.dose_atualizada);
  $("#b-checkfilm").disabled = !(temPlano && E.resumo.plano.campos.length);
  const pd = r.planos_dicom || [];
  $("#planos-dicom").classList.toggle("oculto", !pd.length);
  $("#lista-planos-dicom").innerHTML = pd.map(q => `<li><b>${q.rotulo}</b> · ${q.campos} campo(s) · ${q.maquina} · ${q.fabricante}
    ${q.dose ? "· com dose" : ""} <button class="pequeno" data-imp="${q.arquivo}">importar</button></li>`).join("");
  $$("[data-imp]").forEach(b => b.onclick = () => tentar(async () => {

    const r2 = await api("POST", `/api/${E.sid}/importar_plano`, { arquivo: b.dataset.imp }, "Importando o plano…");
    atualizar(r2); preencherPrescricao(r2);
    aviso("Plano importado como mais um plano desta TC (o anterior continua no seletor do topo)", true);
    if (r2.isocentro) irPara(r2.isocentro);
  }));
  if (p && p.prescricao && p.prescricao.metodo === "um_fixas") $("#p-metodo").value = "um_fixas";
  const cmp = r.resultado && r.resultado.comparacao;
  $("#comparacao").classList.toggle("oculto", !cmp);
  if (cmp) {
    $("#cmp-fonte").textContent = cmp.fonte;
    $("#cmp-resumo").textContent = `Gama 3%/3 mm (global, limiar 10%): ${f1(cmp.gama_3_3, 1)}% · Dmax do outro: ${f1(cmp.dmax_ref, 2)} Gy · DVH do outro tracejado`;
    $("#tab-cmp tbody").innerHTML = Object.entries(cmp.estatisticas).map(([n, q]) =>
      `<tr><td>${n}</td><td>${f1(q.Dmean_ref, 2)}</td><td>${f1(q.Dmean_tps, 2)}</td><td class="${Math.abs(q.dif_pct) > 3 ? "avisotxt" : ""}">${q.dif_pct > 0 ? "+" : ""}${f1(q.dif_pct, 1)}%</td></tr>`).join("");
  }
  $("#b-ponto").disabled = !temPlano; $("#b-bolus").disabled = !temPlano || aprovado;
  $("#bo-campos").innerHTML = p ? p.campos.filter(c => !c.campo_pai).map(c => `<option>${c.nome}</option>`).join("") : "";
  $("#lista-bolus").innerHTML = p ? p.bolus.map(b => `<li>${b.nome} · ${b.volume_cc} cc · ${b.campos.join(", ")}
    ${aprovado ? "" : `<button class="pequeno" data-rem-bolus="${b.nome}">remover</button>`}</li>`).join("") : "";
  $$("[data-rem-bolus]").forEach(b => b.onclick = () => tentar(async () => atualizar(await api("DELETE", `/api/${E.sid}/bolus/${encodeURIComponent(b.dataset.remBolus)}`))));
  $("#tab-pontos tbody").innerHTML = p ? p.pontos.map(q => `<tr title="${Object.entries(q.campos || {}).map(([n, d]) => n + ": " + d + " Gy").join(" | ")}">
    <td>${q.nome}</td><td>${f1(q.total_gy, 2)}</td><td>${f1(q.pct)}</td><td><button data-ir="${q.xyz}">ir</button>
    <button data-rem-pt="${q.nome}">×</button></td></tr>`).join("") : "";
  $$("[data-ir]").forEach(b => b.onclick = () => irPara(b.dataset.ir.split(",").map(Number)));
  $$("[data-rem-pt]").forEach(b => b.onclick = () => tentar(async () => atualizar(await api("DELETE", `/api/${E.sid}/ponto/${encodeURIComponent(b.dataset.remPt)}`))));
  doseCruz();
  listarCampos(); tabelas(); atualizarBarra();
  $("#avisos").innerHTML = (r.avisos || []).map(a => `<li>${a}</li>`).join("");
  $("#n-avisos").textContent = (r.avisos || []).length || "";
  if (p) {                                                // a técnica da tela acompanha o plano
    const sel = $("#o-tecnica"), arco = (p.campos || []).some(c => c.arco_fim != null), tem = t => Array.from(sel.options).some(o => o.value === t);
    let t = sel.value;
    if (E._tecDoPlano !== p.rotulo) { E._tecDoPlano = p.rotulo; if (tem(p.tecnica)) t = p.tecnica; }
    else if (p.tecnica === "IMRT" || p.tecnica === "VMAT" || p.tecnica === "DCA") t = p.tecnica;
    if ((t === "VMAT" || t === "DCA") && !arco && (p.campos || []).length) t = p.tecnica === "IMRT" ? "IMRT" : "3D";   // campos estáticos (ex.: box)
    if (t !== sel.value) { sel.value = t; sel.onchange(); }
  }
  { const sel = $("#dca-oars"), atual = new Set(Array.from(sel.selectedOptions).map(o => o.value));
    const alvo = p && p.prescricao.estrutura_alvo;
    sel.innerHTML = (r.estruturas || []).filter(e => e.nome !== alvo && !/^(EXTERNAL|BOLUS)$/i.test(e.tipo) &&
      !/^(body|external|corpo|externo)$/i.test(e.nome) && !/^(PTV|CTV|GTV|ITV)/i.test(e.nome))
      .map(e => `<option ${atual.has(e.nome) ? "selected" : ""}>${esc(e.nome)}</option>`).join(""); }
  if (p && p.calculo_dose) {
    const cd = p.calculo_dose;
    if (cd.algoritmo) $("#o-alg").value = cd.algoritmo;
    if (cd.incerteza_pct) $("#o-mc-inc").value = String(cd.incerteza_pct);
    $("#o-mc-agua").checked = !!cd.dose_na_agua;
  }
  if (p && p.perfil && $("#obj-perfil") && $("#obj-perfil").value !== p.perfil) tentar(() => aplicarPerfil(p.perfil, false));
  if (p && p.objetivos_imrt && p.objetivos_imrt.length && !(E.objetivos || []).length) { E.objetivos = p.objetivos_imrt; listarObjetivos(); }
  if (E.objetivos && E.objetivos.length) listarObjetivos();
  if (p && r.dose_atualizada) carregarChecklist(); else $("#checklist").innerHTML = p ? `<div class="pequeno-txt">Calcule a dose para conferir o plano.</div>` : "";
  { const res = r.resultado, b = $("#dmax-topo");
    const ok = r.dose_atualizada && res && res.dmax_gy != null && p;
    b.classList.toggle("oculto", !ok);
    if (ok) {
      const pct = res.dmax_gy / p.prescricao.dose_total_gy * 100;
      b.innerHTML = `Dmax <b>${f1(res.dmax_gy, 2)} Gy</b> · ${f1(pct, 1)}%`;
      b.className = pct > 107 ? "quente" : (pct > 105 ? "morno" : "");
      b.onclick = () => res.dmax_xyz && irPara(res.dmax_xyz);
    } }
  $("#log").innerHTML = (r.log || []).slice().reverse().map(a => `<li>${a}</li>`).join("");
  // BEV
  const nomes = p ? [...p.campos.map(c => c.nome), ...(p.campos_setup || []).map(c => c.nome)] : [];
  const bsel = $("#bev-campo").value;
  $("#bev-campo").innerHTML = nomes.map(n => `<option>${n}</option>`).join("");
  if (nomes.length) {
    const alvo = nomes.includes(E.campoSel) ? E.campoSel : (nomes.includes(bsel) ? bsel : nomes[0]);
    $("#bev-campo").value = alvo; carregarBev(alvo).catch(e => aviso(e.message));
  } else { E.bev = null; desenharBev(); }
  E.sobre = {}; E.wash = {}; E.doseVer = (E.doseVer || 0) + 1; carregarSobre();
  if (r.dose_atualizada) carregarDvh(); else { E.dvh = null; desenharDvh(); }
}

function listarCampos() {
  const p = E.resumo && E.resumo.plano;
  if (!$("#tab-campos")) { $("#b-campo").textContent = E.campoSel ? "Atualizar campo" : "Adicionar campo"; listarCamposDoca(); return; }
  $("#tab-campos tbody").innerHTML = !p ? "" : p.campos.map(c => `<tr data-campo="${c.nome}" class="${c.campo_pai ? "sub" : ""} ${c.nome === E.campoSel ? "sel" : ""}">
    <td>${c.nome}</td><td>${c.arco_fim != null ? `${c.gantry.toFixed(0)}→${c.arco_fim.toFixed(0)} ${c.sentido}` : c.gantry.toFixed(0)}</td><td>${c.colimador.toFixed(0)}</td><td>${c.mu != null ? c.mu.toFixed(1) : "—"}</td>
    <td title="${c.arco_fim != null ? "pontos de controle" : "segmentos"}">${c.arco_fim != null ? (c.n_pontos ? c.n_pontos + " PC" : "arco") : (c.n_segmentos || (c.campo_pai ? "sub" : 1))}</td></tr>`).join("");
  $$("#tab-campos tbody tr").forEach(tr => tr.onclick = () => {
    E.campoSel = tr.dataset.campo; const c = p.campos.find(x => x.nome === E.campoSel);
    preencherForm(c); listarCampos(); $("#bev-campo").value = c.nome; carregarBev(c.nome).catch(e => aviso(e.message));
  });
  $("#b-campo").textContent = E.campoSel ? "Atualizar campo" : "Adicionar campo";
  listarCamposDoca();
}
function listarCamposDoca() {
  const p = E.resumo && E.resumo.plano, f = (v, n = 1) => v == null || !isFinite(v) ? "—" : (+v).toFixed(n);
  const tipo = c => c.campo_pai ? "sub-campo" : c.arco_fim != null ? (c.n_pontos ? "arco (VMAT/DCA)" : "arco") : c.n_segmentos > 1 ? "estático (segm.)" : "estático";
  $("#tab-campos-doca tbody").innerHTML = !p ? "" : p.campos.map(c => {
    const sp = c.spec || {}, m = sp.margem, jx = c.jaw_x, jy = c.jaw_y || [null, null];
    const marg = m == null ? "" : typeof m === "object" ? `${m.x1}/${m.x2}/${m.y1}/${m.y2} mm` : `${m} mm`;
    const bl = (sp.blindagens || []).map(b => `${b.nome}${b.margem ? ` +${b.margem}` : ""}`).join(", ");
    return `<tr data-campo="${esc(c.nome)}" class="${c.campo_pai ? "sub" : ""} ${c.nome === E.campoSel ? "sel" : ""}">
      <td><button class="pequeno olho ${E.camposOcultos[c.nome] ? "" : "ligado"}" data-olho="${esc(c.nome)}" title="mostrar/ocultar este campo nos cortes">👁</button></td>
      <td>${esc(c.nome)}</td><td>${tipo(c)}</td><td>${f(c.energia_mv, 0)}</td>
      <td>${c.arco_fim != null ? `${f(c.gantry, 0)}→${f(c.arco_fim, 0)} ${c.sentido || ""}` : f(c.gantry, 0)}</td>
      <td>${f(c.colimador, 0)}</td><td>${f(c.mesa, 0)}</td>
      <td>${jx ? f(-jx[0] / 10) : "—"}</td><td>${jx ? f(jx[1] / 10) : "—"}</td><td>${f(jy[0] != null ? -jy[0] / 10 : null)}</td><td>${f(jy[1] != null ? jy[1] / 10 : null)}</td>
      <td>${f(c.peso, 3)}</td><td><b>${f(c.mu)}</b></td><td>${c.ssd_mm ? f(c.ssd_mm / 10) : "—"}</td>
      <td>${c.arco_fim != null ? (c.n_pontos || "—") : (c.n_segmentos || 1)}</td>
      <td>${esc(c.alvo_conformado || sp.alvo || "")}${marg ? ` · ${marg}` : ""}</td><td>${esc(bl)}</td></tr>`;
  }).join("");
  const um = p ? p.campos.reduce((a, c) => a + (c.mu || 0), 0) : 0;
  $("#doca-resumo").textContent = p ? `${p.campos.length} campo(s) · ${um.toFixed(1)} UM no total · mandíbulas em cm (X1/Y1 positivos para fora)` : "";
  $$("#tab-campos-doca tbody tr").forEach(tr => tr.onclick = () => {
    E.campoSel = tr.dataset.campo; const c = p.campos.find(x => x.nome === E.campoSel);
    if (!c.campo_pai) preencherForm(c);
    listarCampos(); $("#bev-campo").value = c.nome; carregarBev(c.nome).catch(e => aviso(e.message));
  });
  $$("#tab-campos-doca [data-olho]").forEach(b => b.onclick = (ev) => { ev.stopPropagation();
    const n = b.dataset.olho; if (E.camposOcultos[n]) delete E.camposOcultos[n]; else E.camposOcultos[n] = true;
    b.classList.toggle("ligado", !E.camposOcultos[n]); desenharTudo(); });
  $$("#tab-campos-doca tbody tr").forEach(tr => tr.ondblclick = () => abaDoca("feixes"));   // dois cliques: editar o campo
  const av = (E.resumo && E.resumo.avisos) || [];
  $("#doca-n-avisos").textContent = av.length ? `(${av.length})` : "";
  $("#lista-avisos-doca").innerHTML = av.map(a => `<li>${esc(a)}</li>`).join("") || `<li class="pequeno-txt">sem avisos</li>`;
}

function preencherForm(c) {
  const s = c && c.spec ? c.spec : {};
  $("#c-nome").value = c ? c.nome : "";
  $("#c-gantry").value = c ? c.gantry : 0; $("#c-col").value = c ? c.colimador : 0; $("#c-mesa").value = c ? c.mesa : 0;
  $("#c-peso").value = c ? c.peso : 1;
  $("#c-modo").value = s.modo || "conformado"; $("#c-modo").onchange();
  if (s.alvo) $("#c-alvo").value = s.alvo;
  const m = s.margem && typeof s.margem === "object" ? s.margem : { x1: 7, x2: 7, y1: 7, y2: 7 };
  $("#c-x1m").value = m.x1; $("#c-x2m").value = m.x2; $("#c-y1m").value = m.y1; $("#c-y2m").value = m.y2;
  $("#c-encontro").value = s.ponto_encontro || "fora";
  $("#c-otcol").checked = !!s.otimizar_colimador;
  const bl = (s.blindagens || []).map(b => b.nome);
  Array.from($("#c-blind").options).forEach(o => o.selected = bl.includes(o.value));
  if (s.blindagens && s.blindagens[0]) $("#c-blind-m").value = s.blindagens[0].margem;
  if (s.modo === "retangular") { $("#c-x1").value = s.x1 / 10; $("#c-x2").value = s.x2 / 10; $("#c-y1").value = s.y1 / 10; $("#c-y2").value = s.y2 / 10; }
}

function specDoForm(extra = {}) {
  const blind = Array.from($("#c-blind").selectedOptions).map(o => ({ nome: o.value, margem: +$("#c-blind-m").value }));
  const s = {
    nome: $("#c-nome").value.trim() || undefined, gantry: +$("#c-gantry").value, colimador: +$("#c-col").value,
    mesa: +$("#c-mesa").value, peso: +$("#c-peso").value, modo: $("#c-modo").value, alvo: $("#c-alvo").value,
    margem: { x1: +$("#c-x1m").value, x2: +$("#c-x2m").value, y1: +$("#c-y1m").value, y2: +$("#c-y2m").value },
    ponto_encontro: $("#c-encontro").value, blindagens: blind, otimizar_colimador: $("#c-otcol").checked,
    x1: +$("#c-x1").value * 10, x2: +$("#c-x2").value * 10, y1: +$("#c-y1").value * 10, y2: +$("#c-y2").value * 10,
  };
  if (E.campoSel) s.nome_antigo = E.campoSel;
  return Object.assign(s, extra);
}

async function salvarCampo() {
  const r = await api("POST", `/api/${E.sid}/campo`, specDoForm(), "Ajustando o campo…");
  E.campoSel = r.campo_salvo.campo.nome;
  atualizar(r);
  (r.campo_salvo.avisos || []).forEach(a => aviso(a, true));
}

async function aplicarATodos() {
  const p = E.resumo && E.resumo.plano;
  const estaticos = p ? p.campos.filter(c => !c.campo_pai && c.arco_fim == null) : [];
  if (!estaticos.length) throw new Error("Crie os campos primeiro (ex.: Criar plano › template Caixa — 4 campos)");
  const sp = specDoForm();
  delete sp.nome; delete sp.nome_antigo; delete sp.gantry; delete sp.colimador; delete sp.mesa; delete sp.peso;
  const bl = (sp.blindagens || []).map(b => `${b.nome} (${b.margem} mm)`).join(", ");
  if (!confirm(`Aplicar a ${estaticos.length} campo(s): alvo ${sp.alvo}, margens ${sp.margem.x1}/${sp.margem.x2}/${sp.margem.y1}/${sp.margem.y2} mm, ` +
    `ponto de encontro ${sp.ponto_encontro}` + (bl ? `, blindagens ${bl}` : "") + (sp.otimizar_colimador ? ", colimador otimizado" : "") + "?")) return;
  const r = await api("POST", `/api/${E.sid}/campos/todos`, { spec: sp }, `Ajustando ${estaticos.length} campos…`);
  atualizar(r);
  const a = r.ajuste_todos;
  aviso(`Ajustados: ${a.campos.join(", ")}` + (a.erros.length ? ` · falhou: ${a.erros.join("; ")}` : ""), !a.erros.length);
  (a.avisos || []).slice(0, 6).forEach(x => aviso(x, true));
}

async function calcular() {
  const comp = $("#o-comp").checked ? { niveis: +$("#o-niveis").value, um_min: +$("#o-ummin").value } : null;
  const modo = $("#o-fif-modo").value;
  let fif = false;
  if (modo === "otimizado") fif = true;
  if (modo === "compensador") fif = { modo: "compensador" };
  if (modo === "filtro") fif = { modo: "filtro", niveis: lerNiveis($("#o-fil-niveis").value), peso_pct: +$("#o-fil-peso").value,
    campos: Array.from($("#o-fil-campos").selectedOptions).map(o => o.value) };
  const tec = $("#o-tecnica").value;
  const pl = E.resumo && E.resumo.plano;
  E._reot = false;
  if (tec === "VMAT" && pl && pl.campos.length && pl.campos.every(c => c.arco_fim != null && c.n_pontos)) {
    // o plano já tem os arcos otimizados (ex.: plano aberto sem a dose): calcular a dose sem refazer a otimização
    let so = null;
    const pr = modal("Arcos já otimizados", `<p>Este plano já tem os arcos otimizados (${pl.campos.map(c => esc(c.nome) + ": " + c.n_pontos + " pontos de controle").join(", ")}).</p>
      <div class="botoes"><button id="vm-reot" class="primario">Reotimizar (ajuste rápido)</button><button id="vm-reotim">Otimizar do zero</button><button id="vm-so-dose">Só calcular a dose</button></div>
      <p class="pequeno-txt"><b>Reotimizar</b>: parte dos arcos que o plano já tem e só refaz as UM e 2 varreduras de refino com os objetivos e a heterogeneidade atuais — bem mais rápido, para ajustes num plano pronto.
        <b>Otimizar do zero</b>: refaz tudo (fluência, arcos e refino) com as opções da tela. <b>Só calcular a dose</b>: mantém os arcos e as UM relativas.</p>`, { ok: "Cancelar", cancelar: false });
    E._reot = false;
    $("#vm-so-dose").onclick = () => { so = true; $("#modal-ok").click(); };
    $("#vm-reotim").onclick = () => { so = false; $("#modal-ok").click(); };
    $("#vm-reot").onclick = () => { so = false; E._reot = true; $("#modal-ok").click(); };
    await pr;
    if (so === null) return;
    if (so) {
      const t = acompanharProgresso();
      let r;
      try { r = await api("POST", `/api/${E.sid}/calcular`, { ...normalizacaoDoForm(), ...algoritmoDoForm() }, "Calculando a dose dos arcos…"); } finally { clearInterval(t); }
      atualizar(r); avisoMC(r);
      return;
    }
  }
  if (tec === "IMRT" || tec === "VMAT") {
    const objetivos = (E.objetivos || []).map(o => ({ estrutura: o.estrutura, tipo: o.tipo, dose_gy: +String(o.dose_gy).replace(",", "."),
      volume_pct: o.volume_pct === "" || o.volume_pct == null ? null : +String(o.volume_pct).replace(",", "."), peso: +o.peso || 1,
      restrito: !!o.restrito }));
    const comum = { objetivos, perfil: perfilAtual(), avoidance: (E.avoid || []).filter(a => a.estrutura),
      flash_mm: $("#im-flash").checked ? +$("#im-flash-mm").value : 0, flash_pele_mm: +$("#im-flash-pele").value };
    const corpo = tec === "VMAT"
      ? { ...normalizacaoDoForm(), ...algoritmoDoForm(), vmat: { ...comum, setor_graus: +$("#vm-setor").value, iteracoes: +$("#vm-it").value,
          peso_nto: +$("#vm-nto").value, espacamento_cp: $("#vm-cp").value ? +$("#vm-cp").value : null,
          reducao: $("#vm-red").value === "1", heterogeneidade_pct: +$("#vm-het").value,
          aperto_queda: +$("#vm-het").value >= 20 ? 0.5 : 1.0,
          tempo_entrega_s: +$("#vm-tempo").value || null, qualidade: $("#vm-qual").value,
          largura_min_mm: +$("#vm-larg").value || null, reotimizar: !!E._reot } }
      : { ...normalizacaoDoForm(), ...algoritmoDoForm(), imrt: { ...comum, niveis: +$("#im-niveis").value, um_min: +$("#im-ummin").value,
          area_min_cm2: +$("#im-area").value, peso_nto: +$("#im-nto").value, iteracoes: +$("#im-it").value,
          forma_segmentos: $("#im-forma").checked } };
    const t = acompanharProgresso();
    let r;
    try { r = await api("POST", `/api/${E.sid}/calcular`, corpo, `Otimizando ${tec} (pode levar alguns minutos)…`); } finally { clearInterval(t); }
    atualizar(r);
    avisoMC(r);
    const vm = r.resultado.info.vmat;
    if (vm) {
      const viol = Object.entries(vm.restricoes || {}).filter(([, v]) => v > 1);
      const arcos = Object.entries(vm.arcos).map(([n, a]) => `${n} ${f1(a.um, 0)} UM ~${Math.round(a.tempo_s)} s`).join(" · ");
      aviso(`VMAT: ${arcos} · otimização ${Math.round(vm.tempo_s)} s` +
        (Object.keys(vm.restricoes || {}).length ? (viol.length ? ` · restrições NÃO cumpridas: ${viol.map(([n, v]) => `${n} (+${v}%)`).join(", ")}` : " · restrições cumpridas") : ""), !viol.length);
    }
    const im = r.resultado.info.imrt;
    if (im) {
      const viol = Object.entries(im.restricoes || {}).filter(([, v]) => v > 1);
      aviso(`IMRT: ${Object.values(im.segmentos).reduce((a, b) => a + b, 0)} segmentos em ${Object.keys(im.segmentos).length} campos · ${im.um_total} UM · ${Math.round(im.tempo_s)} s` +
        (Object.keys(im.restricoes || {}).length ? (viol.length ? ` · restrições NÃO cumpridas: ${viol.map(([n, v]) => `${n} (+${v}%)`).join(", ")}` : " · restrições cumpridas") : ""), !viol.length);
    }
    return;
  }
  if (fif && fif.modo === "filtro") fif.ajuste_fino = $("#o-fil-fino").checked;
  const corpo = { otimizar_pesos: $("#o-pesos").checked, field_in_field: fif, compensador: comp, ...normalizacaoDoForm(),
    ...algoritmoDoForm() };
  const oars = Object.entries(E.oarCfg || {}).filter(([n, o]) => o.on && E.resumo.estruturas.some(e => e.nome === n))
    .map(([n, o]) => ({ estrutura: n, metrica: o.metrica, valor: o.valor === "" ? null : +o.valor, volume_pct: o.vol === "" ? null : +o.vol, prioridade: +o.prio || 5 }));
  if (oars.length) corpo.proteger_oars = { oars, subcampos: $("#oar-sub").checked, margem_mm: +$("#oar-mg").value };
  if (tec === "DCA") { corpo.field_in_field = false; corpo.compensador = null; delete corpo.proteger_oars; }
  const mc = corpo.algoritmo === "MC";
  const t = acompanharProgresso();
  let r;
  try { r = await api("POST", `/api/${E.sid}/calcular`, corpo, mc ? "Calculando a dose (Monte Carlo)…" : "Calculando a dose (collapsed cone)…"); }
  finally { clearInterval(t); }
  atualizar(r);
  avisoMC(r);
  const i = r.resultado.info || {};
  if (i.protecao_oars) {
    const t = Object.entries(i.protecao_oars.oars).map(([n, q]) => `${n} Dméd ${f1(q.antes.Dmean, 1)}→${f1(q.depois.Dmean, 1)} Gy`).join(" · ");
    aviso(`Proteção de OARs: ${t} · HI ${i.protecao_oars.hi_antes.toFixed(3)} → ${i.protecao_oars.hi_depois.toFixed(3)}`, true);
  }
  if (i.compensador) aviso(`Compensador: HI ${i.compensador.hi_antes.toFixed(3)} → ${i.compensador.hi_depois.toFixed(3)}`, true);
  if (i.field_in_field) aviso(`Field-in-field${i.field_in_field.modo === "filtro" ? " (filtro)" : ""}: HI ${i.field_in_field.hi_antes.toFixed(3)} → ${i.field_in_field.hi_depois.toFixed(3)}` +
    (i.field_in_field.dmax_depois ? ` · Dmax ${f1(i.field_in_field.dmax_antes, 1)}% → ${f1(i.field_in_field.dmax_depois, 1)}%` : ""), true);
}

async function exportar() {
  const corpo = { modo_segmentos: $("#e-modo").value, pasta: $("#e-pasta").value.trim() || null, rtstruct: $("#e-rs").checked };
  if ($("#m-enviar").checked) corpo.enviar = { host: $("#m-host").value, porta: +$("#m-porta").value, ae_destino: $("#m-ae").value };
  if (E.resumo.plano.estado !== "APROVADO") {
    await modal("Exportar sem aprovar", `<p>O plano <b>${esc(E.resumo.plano.rotulo)}</b> ainda não foi aprovado.</p>
      <p>O RTPLAN sai marcado como <b>não aprovado</b> (UNAPPROVED), sem revisor. Use para testes, QA ou para revisar em outro sistema; para tratar, aprove antes.</p>`, { ok: "Exportar sem aprovar" });
    corpo.sem_aprovar = true;
  }
  corpo.senha = await assinatura("exportar o plano");
  if ($("#e-imagens").checked) corpo.incluir_imagens = true;
  const r = await api("POST", `/api/${E.sid}/exportar`, corpo, "Exportando…");
  $("#exportados").innerHTML = r.arquivos.filter(a => !/imagens_/.test(a)).map(a => `<div><a href="/api/${E.sid}/arquivo?t=${encodeURIComponent(E.token)}&caminho=${encodeURIComponent(a)}">${a.split(/[\\/]/).pop()}</a></div>`).join("") +
    (r.envio ? `<div class="ok">Enviado: ${r.envio.enviados.length} arquivo(s)</div>` : "") + `<div class="pequeno-txt">${r.pasta}</div>` +
    (E.janela ? `<button class="pequeno" id="b-abrir-exp">Abrir a pasta</button>` : "") +
    ((r.entregabilidade || []).length ? `<h3>Entregabilidade (regras da máquina)</h3><ul class="assist-lista">` +
      r.entregabilidade.map(i => `<li class="${i.gravidade === "erro" ? "falha" : "avisotxt"}">${esc(i.feixe)}: ${esc(i.msg)}${i.n > 1 ? ` (${i.n} pontos de controle)` : ""}</li>`).join("") + `</ul>`
      : `<div class="ok pequeno-txt">Entregabilidade: sem problemas nas regras da máquina</div>`) +
    (r.arquivos.some(a => /OBJ_Monaco_/.test(a)) ? `<div class="pequeno-txt">OBJ_Monaco_…csv: os objetivos traduzidos para as funções de custo do Monaco (o DICOM não leva objetivos)</div>` : "") +
    (r.arquivos.some(a => /OBJ_Eclipse_/.test(a)) ? `<div class="pequeno-txt">OBJ_Eclipse_…xml/csv: modelo de objetivos do Eclipse (Upper/Lower/Mean/gEUD + NTO) para reotimizar lá (o DICOM não leva objetivos)</div>` : "");
  if (E.janela) $("#b-abrir-exp").onclick = () => window.pywebview.api.abrir_pasta(r.pasta);
  const erros = (r.entregabilidade || []).filter(i => i.gravidade === "erro").length;
  aviso(erros ? `RTPLAN exportado, mas com ${erros} problema(s) de entregabilidade: veja a lista` : "RTPLAN exportado e conferido", !erros);
}

function listarOars() {
  const r = E.resumo; if (!r) return;
  E.oarCfg = E.oarCfg || {};
  const p = r.plano, alvo = p && p.prescricao.estrutura_alvo;
  const nomes = r.estruturas.filter(e => e.nome !== alvo && !/^(EXTERNAL|BOLUS)$/i.test(e.tipo) && !/^(body|external|corpo|externo)$/i.test(e.nome) && !/^(PTV|CTV|GTV|ITV)/i.test(e.nome)).map(e => e.nome);
  $("#tab-oars tbody").innerHTML = nomes.map(n => {
    const o = E.oarCfg[n] || { on: false, metrica: "Dmean", valor: "", vol: "", prio: 5 };
    return `<tr data-oar="${n}"><td><input type="checkbox" data-k="on" ${o.on ? "checked" : ""}></td><td>${n}</td>
      <td><select data-k="metrica"><option value="Dmean" ${o.metrica === "Dmean" ? "selected" : ""}>Dméd ≤</option><option value="Dmax" ${o.metrica === "Dmax" ? "selected" : ""}>Dmáx ≤</option>
        <option value="V" ${o.metrica === "V" ? "selected" : ""}>V(Gy) ≤ vol</option></select></td>
      <td><input data-k="valor" value="${o.valor}" placeholder="mín."></td><td><input data-k="vol" value="${o.vol}" ${o.metrica === "V" ? "" : "disabled"}></td>
      <td><input data-k="prio" type="number" min="1" max="10" value="${o.prio}"></td></tr>`;
  }).join("");
  $$("#tab-oars tbody tr").forEach(tr => tr.querySelectorAll("[data-k]").forEach(i => i.onchange = () => {
    const n = tr.dataset.oar, o = E.oarCfg[n] || { on: false, metrica: "Dmean", valor: "", vol: "", prio: 5 };
    o[i.dataset.k] = i.type === "checkbox" ? i.checked : i.value;
    if (i.dataset.k !== "on") o.on = true;
    E.oarCfg[n] = o; listarOars();
  }));
}
async function sugerirObjetivos(refazer = false) {
  E.objetivos = await api("GET", `/api/${E.sid}/imrt/objetivos${refazer ? "?refazer=true" : ""}`);
  listarObjetivos();
}
function listarAvoid() {
  const nomes = (E.resumo.estruturas || []).map(e => e.nome);
  $("#tab-avoid tbody").innerHTML = (E.avoid || []).map((a, k) => `<tr data-k="${k}">
    <td><select data-c="estrutura"><option value=""></option>${nomes.map(n => `<option ${n === a.estrutura ? "selected" : ""}>${n}</option>`).join("")}</select></td>
    <td><select data-c="modo">${[["entrada", "só entrada"], ["saida", "só saída"], ["ambos", "entrada e saída"]].map(([v, t]) => `<option value="${v}" ${v === a.modo ? "selected" : ""}>${t}</option>`).join("")}</select></td>
    <td><button class="pequeno" data-rem-av="${k}">×</button></td></tr>`).join("");
  $$("#tab-avoid [data-c]").forEach(i => i.onchange = () => { E.avoid[+i.closest("tr").dataset.k][i.dataset.c] = i.value; });
  $$("[data-rem-av]").forEach(b => b.onclick = () => { E.avoid.splice(+b.dataset.remAv, 1); listarAvoid(); });
}
function listarObjetivos() {
  const nomes = (E.resumo.estruturas || []).map(e => e.nome);
  const tipos = { alvo: "alvo (uniforme)", min: "mínimo ≥", max: "máximo ≤", media: "média ≤", dvh: "DVH: V(Gy) ≤ vol%",
    serial: "serial: EUD(k) ≤", paralelo: "paralelo: ≤ v% acima" };
  $("#tab-objetivos tbody").innerHTML = (E.objetivos || []).map((o, k) => `<tr data-k="${k}">
    <td><select data-c="estrutura">${nomes.map(n => `<option ${n === o.estrutura ? "selected" : ""}>${n}</option>`).join("")}</select></td>
    <td><select data-c="tipo">${Object.entries(tipos).map(([v, t]) => `<option value="${v}" ${v === o.tipo ? "selected" : ""}>${t}</option>`).join("")}</select></td>
    <td><input data-c="dose_gy" value="${o.dose_gy ?? ""}"></td>
    <td><input data-c="volume_pct" value="${o.volume_pct ?? (o.tipo === "serial" ? 8 : "")}" ${["dvh", "paralelo", "serial"].includes(o.tipo) ? "" : "disabled"}></td>
    <td><input data-c="peso" type="number" min="0.1" step="0.5" value="${o.peso ?? 1}"></td>
    <td><input data-c="restrito" type="checkbox" ${o.restrito ? "checked" : ""} ${o.tipo === "alvo" ? "disabled" : ""}></td>
    <td><button class="pequeno" data-rem-obj="${k}">×</button></td></tr>`).join("");
  $$("#tab-objetivos [data-c]").forEach(i => i.onchange = () => {
    const k = +i.closest("tr").dataset.k; E.objetivos[k][i.dataset.c] = i.type === "checkbox" ? i.checked : i.value;
    if (i.dataset.c === "tipo") { if (i.value === "serial" && !E.objetivos[k].volume_pct) E.objetivos[k].volume_pct = 8; listarObjetivos(); }
  });
  $$("[data-rem-obj]").forEach(b => b.onclick = () => { E.objetivos.splice(+b.dataset.remObj, 1); listarObjetivos(); });
}

async function carregarChecklist() {
  const el = $("#checklist");
  if (!E.sid || !E.resumo || !E.resumo.plano) { el.innerHTML = ""; return []; }
  let lista = [];
  try { lista = await api("GET", `/api/${E.sid}/checklist`); } catch (e) { return []; }
  const ic = { ok: "✓", aviso: "!", erro: "✗" };
  const n = lista.filter(i => i.estado === "erro").length, a = lista.filter(i => i.estado === "aviso").length;
  el.innerHTML = `<div class="chk-titulo">Checklist do plano ${n ? `<span class="falha">${n} pendência(s)</span>` : (a ? `<span class="avisotxt">${a} aviso(s)</span>` : `<span class="ok">tudo certo</span>`)}</div>` +
    lista.map(i => `<div class="chk chk-${i.estado}" title="${i.detalhe.replace(/"/g, "&quot;")}"><span>${ic[i.estado]}</span> ${i.titulo}<small>${i.detalhe}</small></div>`).join("");
  return lista;
}

function mostrarIA() {
  const ia = (E.info && E.info.ia) || {};
  $("#ia-estado").textContent = ia.disponivel ? "instalado" : (ia.motivo || "não instalado neste computador");
  const grupos = {};
  (ia.orgaos || []).forEach(o => (grupos[o.grupo || "Órgãos"] = grupos[o.grupo || "Órgãos"] || []).push(o));
  $("#ia-orgaos").innerHTML = Object.entries(grupos).map(([g, os]) => `<optgroup label="${g}">` +
    os.map(o => `<option value="${o.id}">${o.nome.replace(/_/g, " ")}</option>`).join("") + "</optgroup>").join("");
  $("#ia-orgaos").disabled = !ia.disponivel; $("#b-ia").disabled = !ia.disponivel;
  $("#b-ia-instalar").textContent = ia.disponivel ? "Configurar…" : "Instalar…";
}

// ------------------------------------------------------------------ tabelas
const f1 = (v, n = 1) => v == null || isNaN(v) ? "—" : (+v).toFixed(n);

// Consulta de dose: lista de perguntas (estrutura, tipo, valor, unidade) guardada neste computador e refeita a cada cálculo.
const CONS = { itens: null, pedido: 0 };
function consultasGuardadas() {
  if (!CONS.itens) { const g = lerGuardado("tps_consultas_dose"); CONS.itens = Array.isArray(g) ? g : []; }
  return CONS.itens;
}
function unidadesDaConsulta() {
  const v = $("#cd-tipo").value === "V", u = $("#cd-uni"), antes = u.value;
  u.innerHTML = v ? '<option value="gy">Gy</option><option value="pct">% da prescrição</option>' : '<option value="cc">cm³ (cc)</option><option value="pct">% do volume</option>';
  if ([...u.options].some(o => o.value === antes)) u.value = antes;
  $("#cd-rot").firstChild.textContent = v ? "Dose" : "Volume"; $("#cd-val").placeholder = v ? "ex.: 16" : "ex.: 1,2";
}
function textoDaConsulta(q) {
  const n = String(q.valor).replace(".", ",");
  return q.tipo === "V" ? `volume que recebe ≥ ${n} ${q.unidade === "pct" ? "% da prescrição" : "Gy"}` : `dose em ${n} ${q.unidade === "pct" ? "% do volume" : "cc"}`;
}
function respostaDaConsulta(x) {
  if (!x) return "—";
  if (x.erro) return `<span class="avisotxt">${esc(x.erro)}</span>`;
  const v = (a, n) => f1(a, n).replace(".", ",");
  return x.tipo === "V" ? `<b>${v(x.volume_pct, 1)} %</b> · ${v(x.volume_cc, 2)} cc${x.unidade === "pct" ? ` <span class="pequeno-txt">(${v(x.dose_gy, 2)} Gy)</span>` : ""}`
    : `<b>${v(x.dose_gy, 2)} Gy</b> · ${v(x.dose_pct, 1)} % da prescrição${x.unidade === "pct" ? ` <span class="pequeno-txt">(${v(x.volume_cc, 2)} cc)</span>` : ""}`;
}
async function consultasDeDose() {
  const tb = $("#tab-cons tbody"); if (!tb) return;
  const todas = consultasGuardadas(), ests = E.resumo ? (E.resumo.estruturas || []).map(e => e.nome) : [];
  const daqui = todas.map((q, i) => ({ ...q, i })).filter(q => ests.includes(q.estrutura));
  const temDose = !!(E.resumo && E.resumo.resultado);
  const linhas = (R) => daqui.map((q, k) => `<tr><td><div><b>${esc(q.estrutura)}</b> · ${textoDaConsulta(q)}</div><div class="cons-res">${temDose ? respostaDaConsulta(R && R[k]) : '<span class="pequeno-txt">calcule a dose</span>'}</div></td>` +
    `<td><button class="pequeno" data-rem-cons="${q.i}" title="tirar esta consulta da lista">×</button></td></tr>`).join("");
  tb.innerHTML = linhas(null);
  tb.onclick = (ev) => { const b = ev.target.closest("[data-rem-cons]"); if (!b) return; todas.splice(+b.dataset.remCons, 1); guardar("tps_consultas_dose", todas); consultasDeDose(); };
  if (!temDose || !daqui.length || !E.sid) return;
  const pedido = ++CONS.pedido;
  try {
    const r = await api("POST", `/api/${E.sid}/dose/consulta`, { itens: daqui.map(({ estrutura, tipo, valor, unidade }) => ({ estrutura, tipo, valor, unidade })) });
    if (pedido === CONS.pedido) tb.innerHTML = linhas(r.itens);
  } catch (e) { /* sem dose no servidor: a tabela fica com as perguntas */ }
}
function novaConsultaDeDose() {
  const valor = parseFloat(String($("#cd-val").value).replace(",", "."));
  if (!$("#cd-est").value) throw new Error("Escolha a estrutura");
  if (!(valor >= 0)) throw new Error("Digite o valor da consulta");
  const q = { estrutura: $("#cd-est").value, tipo: $("#cd-tipo").value, valor, unidade: $("#cd-uni").value };
  const todas = consultasGuardadas();
  if (!todas.some(x => x.estrutura === q.estrutura && x.tipo === q.tipo && x.valor === q.valor && x.unidade === q.unidade)) todas.push(q);
  guardar("tps_consultas_dose", todas); $("#cd-val").value = "";
  if (!(E.resumo && E.resumo.resultado)) aviso("Consulta guardada: o resultado aparece quando a dose for calculada.", true);
  consultasDeDose();
}

function tabelas() {
  const r = E.resumo, res = r && r.resultado;
  { const ests = r ? (r.estruturas || []).map(e => e.nome) : [], s = $("#cd-est"), atual = s.value;
    s.innerHTML = ests.map(n => `<option>${esc(n)}</option>`).join(""); if (ests.includes(atual)) s.value = atual;
    if (!$("#cd-uni").options.length) unidadesDaConsulta(); }
  consultasDeDose();
  if (!res) {
    $("#tab-estat tbody").innerHTML = ""; $("#resumo-dose").textContent = r && r.plano ? "Dose ainda não calculada" : "—"; $("#tab-indices").innerHTML = "";
  } else {
    const rx = r.plano.prescricao;
    $("#resumo-dose").innerHTML = `Prescrição ${rx.dose_total_gy} Gy / ${rx.fracoes} fx · Dmax ${f1(res.dmax_gy, 2)} Gy (${f1(res.dmax_gy / rx.dose_total_gy * 100)}%)` +
      (res.hi != null ? ` · HI ${f1(res.hi, 3)}` : "");
    const ix = res.indices || {};
    $("#tab-indices").innerHTML = !ix.tv_cc ? "" : [
      ["Alvo", `${rx.estrutura_alvo} · ${f1(ix.tv_cc, 1)} cm³`, ""],
      ["Cobertura", `V95% ${f1(ix.v95_pct, 1)}% · V100% ${f1(ix.v100_pct, 1)}%`, "do alvo"],
      ["D98 / D95 / D50 / D2", `${f1(ix.d98_gy, 2)} / ${f1(ix.d95_gy, 2)} / ${f1(ix.d50_gy, 2)} / ${f1(ix.d2_gy, 2)} Gy`, ""],
      ["HI (ICRU 83)", f1(ix.hi, 3), "(D2−D98)/D50 · ideal 0"],
      ["CI (RTOG)", f1(ix.ci_rtog, 2), "V(isodose Rx)/V(alvo) · ideal 1"],
      ["CI de Paddick", f1(ix.ci_paddick, 3), "ideal 1"],
      ["GI de Paddick", f1(ix.gi, 2), "V50%/V100% · menor = queda mais rápida"],
      ["R50%", f1(ix.r50, 2), "V50%/V(alvo) (SBRT)"],
      ["D2cm", ix.d2cm_pct != null ? `${f1(ix.d2cm_pct, 1)}%` : "—", "dose máx. a ≥ 2 cm do alvo (SBRT)"],
    ].map(([a, b, c]) => `<tr><td>${a}</td><td><b>${b}</b></td><td class="pequeno-txt">${c}</td></tr>`).join("");
    $("#tab-estat tbody").innerHTML = Object.entries(res.estatisticas).map(([n, h]) =>
      `<tr><td>${n}</td><td>${f1(h.Dmean, 2)}</td><td>${f1(h.D95, 2)}</td><td>${f1(h.D2, 2)}</td><td>${f1(h.Dmax, 2)}</td></tr>`).join("");
  }
  const rr = res && res.restricoes;
  $("#rest-prot").textContent = rr && rr.protocolo ? `(${rr.protocolo})` : (r.plano && r.plano.protocolo_restricoes ? "(conjunto do plano; calcule a dose para avaliar)" : "");
  $("#rest-avisos").textContent = rr ? [...(rr.avisos || []), ...(rr.erro ? [rr.erro] : [])].join(" ") : "";
  $("#tab-rest tbody").innerHTML = !rr ? "" : (rr.resultados || []).map(q => {
    const cls = q.ok ? "ok" : (q.tipo === "limite" ? "falha" : "avisotxt");
    return `<tr title="${q.tg263} · ${q.tipo} · ${q.fonte}${q.obs ? " · " + q.obs : ""}" class="${q.extra != null ? "propria" : ""}"><td>${q.estrutura}</td><td>${q.metrica}</td>` +
      `<td>${q.op.replace(">=", "≥").replace("<=", "≤")} ${q.limite} ${q.unidade === "Gy" ? "" : q.unidade.startsWith("%") ? "%" : q.unidade}</td><td class="${cls}">${f1(q.valor, 1)}</td>` +
      `<td>${q.extra != null ? `<button class="pequeno" data-rem-rest="${q.extra}" title="remover restrição própria">×</button>` : ""}</td></tr>`;
  }).join("");
  $$("[data-rem-rest]").forEach(b => b.onclick = () => tentar(async () => atualizar(await api("DELETE", `/api/${E.sid}/restricao/${b.dataset.remRest}`))));
  const p = r && r.plano;
  const conf = res ? Object.fromEntries(res.conferencia_um.map(k => [k.campo, k])) : {};
  $("#tab-um tbody").innerHTML = !p ? "" : p.campos.map(c => {
    const k = conf[c.nome];
    const t = !k ? "—" : k.informativo ? `<span class="pequeno-txt" title="subcampo: conferido junto com o campo principal (mesmo feixe)">no feixe</span>` :
      `<span class="${k.ok ? "ok" : (k.compensado ? "avisotxt" : "falha")}" title="motor ${f1(k.motor_cgy_um, 4)} × tabela ${f1(k.tabela_cgy_um, 4)} cGy/UM${k.feixe ? " — feixe inteiro (campo + " + k.subcampos.join(", ") + ")" : ""}">${k.dif_pct >= 0 ? "+" : ""}${f1(k.dif_pct, 2)}%${k.feixe ? "*" : ""}</span>`;
    return `<tr class="${c.campo_pai ? "sub" : ""}"><td>${c.nome}</td><td>${f1(c.mu)}</td><td>${c.ssd_mm ? f1(c.ssd_mm / 10) : "—"}</td><td>${t}</td></tr>`;
  }).join("");
}

// ------------------------------------------------------------------ cortes
const VISTAS = {
  axial:   { h: "x", v: "y", invV: false },
  coronal: { h: "x", v: "z", invV: true },
  sagital: { h: "y", v: "z", invV: true },
};
const EIXO_IDX = { axial: "z", coronal: "y", sagital: "x" };
function eixo(k) { const [a, b, n] = E.resumo.ct[k]; return { a, b, n, d: n > 1 ? (b - a) / (n - 1) : 1 }; }
function posDoIdx(vista, i) { const e = eixo(EIXO_IDX[vista]); return e.a + i * e.d; }
function idxDaPos(vista, mm) { const e = eixo(EIXO_IDX[vista]); return Math.max(0, Math.min(e.n - 1, Math.round((mm - e.a) / e.d))); }

const COR_VISTA = { axial: "#ffd84d", coronal: "#5fe08a", sagital: "#ff7ad1" };
function linhasRef(vista) {                    // posição dos outros dois cortes nesta vista
  if (!E.resumo || !E.resumo.ct) return [];
  const V = VISTAS[vista];
  return Object.keys(VISTAS).filter(o => o !== vista).map(o => ({ outra: o, horizontal: EIXO_IDX[o] === V.v, mm: posDoIdx(o, E.idx[o]) }))
    .filter(L => L.horizontal || EIXO_IDX[L.outra] === V.h);
}
function linhaRefPerto(vista, ev) {            // linha de referência a menos de 6 px do cursor
  const cv = $(`#v-${vista} canvas`), r = cv.getBoundingClientRect(), T = transf(vista, r.width, r.height);
  const x = ev.clientX - r.left, y = ev.clientY - r.top;
  return linhasRef(vista).find(L => Math.abs((L.horizontal ? T.px(0, L.mm)[1] - y : T.px(L.mm, 0)[0] - x)) <= 6) || null;
}
function mudarCorte(vista, d) {
  if (!E.resumo) return;
  const n = eixo(EIXO_IDX[vista]).n;
  E.idx[vista] = Math.max(0, Math.min(n - 1, E.idx[vista] + d));
  carregarCorte(vista);
}
function irPara(xyz) {
  E.cruz = xyz.slice();
  E.idx.axial = idxDaPos("axial", xyz[2]); E.idx.coronal = idxDaPos("coronal", xyz[1]); E.idx.sagital = idxDaPos("sagital", xyz[0]);
  carregarCortes();
}
function chaveCorte(vista, i) {               // a fusão (TC secundária) tem a sua própria imagem em cache
  const fu = E.fusaoVer || "";
  return `${vista}:${i}` + (fu ? `:${fu}:${E.fusaoAlfa}:${E.fusaoV || 0}` : "");
}
function carregarCortes() { for (const v of Object.keys(VISTAS)) carregarCorte(v); }
function carregarCorte(vista) {
  if (!E.sid) return;
  const fu = E.fusaoVer || "", i = E.idx[vista], chave = chaveCorte(vista, i);
  if (!E.imgs[chave]) {
    const img = new Image();
    img.onload = () => desenharCorte(vista);
    img.src = fu
      ? `/api/${E.sid}/fusao_corte/${vista}/${i}.png?modo=${fu}&alfa=${E.fusaoAlfa}&janela=${E.wl.janela}&nivel=${E.wl.nivel}&v=${E.fusaoV || 0}&t=${encodeURIComponent(E.token)}`
      : `/api/${E.sid}/corte/${vista}/${i}.png?janela=${E.wl.janela}&nivel=${E.wl.nivel}&t=${encodeURIComponent(E.token)}`;
    E.imgs[chave] = img;
  }
  carregarSobreVista(vista);
  desenharCorte(vista);
  for (const o of Object.keys(VISTAS)) if (o !== vista) desenharCorte(o);     // a linha deste corte nas outras vistas
  if (E.bev && $("#t-bev-cortes") && $("#t-bev-cortes").checked) desenharBev();
}
function carregarSobre() { for (const v of Object.keys(VISTAS)) carregarSobreVista(v); }
async function carregarSobreVista(vista) {
  if (!E.sid) return;
  const i = E.idx[vista], chave = `${vista}:${i}`;
  if (E.sobre[chave]) return desenharCorte(vista);
  E.sobre[chave] = "carregando";
  const c = E.isoCfg, q = `?ref=${c.ref}&unidade=pct&fonte=${E.fonte}&niveis=${encodeURIComponent(E.fonte === "dif" ? "" : (c.niveis || []).join(","))}` +
    `&niveis_gy=${encodeURIComponent(E.fonte === "dif" ? "" : (c.gy || []).join(","))}`;
  try { E.sobre[chave] = await api("GET", `/api/${E.sid}/sobreposicao/${vista}/${i}${q}`); if (E.sobre[chave].iso_ref) E.isoRef = E.sobre[chave].iso_ref; }
  catch (e) { delete E.sobre[chave]; return; }
  desenharCorte(vista);
}

function prepararCanvas(cv) {
  const dpr = window.devicePixelRatio || 1, r = cv.getBoundingClientRect();
  if (cv.width !== Math.round(r.width * dpr) || cv.height !== Math.round(r.height * dpr)) {
    cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr);
  }
  const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { g, w: r.width, h: r.height };
}

function transf(vista, w, h) {
  // mm → px preservando proporção; a imagem cobre [a − d/2, b + d/2] em cada eixo
  const V = VISTAS[vista], eh = eixo(V.h), ev = eixo(V.v);
  const H0 = eh.a - eh.d / 2, H1 = eh.b + eh.d / 2, V0 = ev.a - ev.d / 2, V1 = ev.b + ev.d / 2;
  const Z = (E.vz && E.vz[vista]) || { z: 1, ph: 0, pv: 0 };   // zoom e pan da vista
  const s = Math.min(w / (H1 - H0), h / (V1 - V0)) * Z.z;
  const hc = (H0 + H1) / 2 + Z.ph, vc = (V0 + V1) / 2 + Z.pv;
  const ox = w / 2 - (hc - H0) * s, oy = V.invV ? h / 2 - (V1 - vc) * s : h / 2 - (vc - V0) * s;
  return {
    s, ox, oy, H0, H1, V0, V1,
    px: (hh, vv) => [ox + (hh - H0) * s, V.invV ? oy + (V1 - vv) * s : oy + (vv - V0) * s],
    mm: (x, y) => [H0 + (x - ox) / s, V.invV ? V1 - (y - oy) / s : V0 + (y - oy) / s],
  };
}

function desenharTudo() { for (const v of Object.keys(VISTAS)) desenharCorte(v); desenharBev(); desenharDvh(); }

function desenharCorte(vista) {
  const cv = $(`#v-${vista} canvas`), { g, w, h } = prepararCanvas(cv);
  g.fillStyle = "#000"; g.fillRect(0, 0, w, h);
  if (!E.resumo || !E.resumo.ct) return;
  const T = transf(vista, w, h), i = E.idx[vista];
  let img = E.imgs[chaveCorte(vista, i)];
  if (img && img.complete && img.naturalWidth) E.ultImg = { ...(E.ultImg || {}), [vista]: { i, img } };
  else if (E.ultImg && E.ultImg[vista] && E.ultImg[vista].i === i) img = E.ultImg[vista].img;
  if (img && img.complete && img.naturalWidth) {
    g.imageSmoothingEnabled = true;
    g.drawImage(img, T.ox, T.oy, (T.H1 - T.H0) * T.s, (T.V1 - T.V0) * T.s);
  }
  const sobW = E.sobre[`${vista}:${i}`];
  if ($("#t-wash") && $("#t-wash").checked && sobW && sobW !== "carregando" && sobW.wash) {
    const un = $("#wash-un").value, min = +$("#wash-min").value || 0, max = +$("#wash-max").value || 0;
    const chave = `${vista}:${i}:${un}:${min}:${max}:${E.doseVer || 0}:${E.fonte}:${E.fonteVer || 0}`;
    E.wash = E.wash || {};
    let wi = E.wash[chave];
    if (!wi) {
      wi = new Image(); wi.onload = () => desenharCorte(vista);
      wi.src = `/api/${E.sid}/dose_corte/${vista}/${i}.png?minimo=${min}&maximo=${max}&unidade=${un}&fonte=${E.fonte}&v=${E.doseVer || 0}-${E.fonteVer || 0}&t=${encodeURIComponent(E.token)}`;
      E.wash[chave] = wi;
    }
    if (wi.complete && wi.naturalWidth) {
      const [xa, ya] = T.px(sobW.wash.h[0], sobW.wash.v[0]), [xb, yb] = T.px(sobW.wash.h[1], sobW.wash.v[1]);
      g.imageSmoothingEnabled = true;
      g.drawImage(wi, Math.min(xa, xb), Math.min(ya, yb), Math.abs(xb - xa), Math.abs(yb - ya));
    }
    if (vista === "axial") {          // barra de cores
      const dif = sobW.wash.dif;
      const gy = un === "gy" && !dif, rxg = sobW.wash.rx_gy || 1, dmaxU = gy ? sobW.wash.dmax_pct * rxg / 100 : sobW.wash.dmax_pct;
      const x0 = 10, y0 = h - 22, larg = Math.min(220, w - 20), lo = dif ? -10 : min, hi = dif ? 10 : (max > min ? max : Math.max(dmaxU, lo + (gy ? 0.1 : 1)));
      const grad = g.createLinearGradient(x0, 0, x0 + larg, 0);
      (dif ? ["#3b4cc0", "#8db0fe", "#dddddd", "#f49a7b", "#b40426"] : ["#00008f", "#0000ff", "#00ffff", "#7fff7f", "#ffff00", "#ff0000", "#800000"])
        .forEach((c, k, a) => grad.addColorStop(k / (a.length - 1), c));
      g.fillStyle = grad; g.fillRect(x0, y0, larg, 8);
      g.fillStyle = "#fff"; g.font = "10px system-ui";
      const u = gy ? " Gy" : "%";
      g.fillText(`${gy ? lo.toFixed(1) : lo}${u}`, x0, y0 - 3); g.fillText(`${hi.toFixed(gy ? 1 : 0)}${u}`, x0 + larg - 34, y0 - 3);
    }
  }
  const pos = posDoIdx(vista, i);
  $(`#v-${vista} .pos`).textContent = `${EIXO_IDX[vista]} = ${pos.toFixed(1)} mm (${i + 1}/${eixo(EIXO_IDX[vista]).n})`;
  const sob = E.sobre[`${vista}:${i}`];
  const linha = (pts, fechar) => { g.beginPath(); pts.forEach(([a, b], k) => { const [x, y] = T.px(a, b); k ? g.lineTo(x, y) : g.moveTo(x, y); }); if (fechar) g.closePath(); g.stroke(); };
  if (sob && sob !== "carregando") {
    g.lineWidth = 1.4;
    for (const c of sob.contornos) {
      if (E.ocultas.has(c.nome)) continue;
      const alfa = alfaEstrutura(c.nome, "corte", c.tipo === "EXTERNAL" || c.nome === "BODY");
      if (alfa > 0) {   // preenchido (furos: par-ímpar)
        g.beginPath();
        for (const l of c.linhas) l.forEach(([a, b], k) => { const [x, y] = T.px(a, b); k ? g.lineTo(x, y) : g.moveTo(x, y); });
        g.fillStyle = `rgba(${c.cor},${alfa})`; g.fill("evenodd");
      }
      g.strokeStyle = `rgb(${c.cor})`; c.linhas.forEach(l => linha(l, true));
    }
    if ($("#t-iso").checked) {
      g.lineWidth = 1.2;
      for (const iso of sob.isodoses) {
        if (iso.absoluta) { g.setLineDash([6, 3]); g.lineWidth = 1.8; g.strokeStyle = corAbs(iso.nivel); }
        else { g.setLineDash([]); g.lineWidth = 1.2; g.strokeStyle = corIso(iso.nivel); }
        iso.linhas.forEach(l => linha(l, false));
      }
      g.setLineDash([]);
    }
    if (!$("#t-feixes") || $("#t-feixes").checked) {
      g.setLineDash([5, 4]);
      for (const f of sob.feixes || []) {
        if (E.camposOcultos[f.nome] || (f.pai && E.camposOcultos[f.pai])) continue;
        const sel = f.nome === E.campoSel;
        g.strokeStyle = sel ? "#ffd84d" : "rgba(120,200,255,.75)"; g.lineWidth = 1;
        for (const b of f.bordas) linha(b, false);
        if (f.secao) { g.lineWidth = sel ? 1.6 : 1.1; linha(f.secao, true); }
        if (!f.secao) { g.strokeStyle = "rgba(255,255,255,.45)"; linha([f.fonte, f.cax_fim], false); }
        if (f.entrada) {                                   // entrada do eixo central na pele
          const [ex, ey] = T.px(...f.entrada); g.setLineDash([]);
          g.fillStyle = sel ? "#ffd84d" : (f.entrada_no_corte ? "#9fd3ff" : "rgba(159,211,255,.4)");
          g.beginPath(); g.moveTo(ex, ey - 4); g.lineTo(ex + 4, ey); g.lineTo(ex, ey + 4); g.lineTo(ex - 4, ey); g.closePath(); g.fill();
          g.setLineDash([5, 4]);
        }
        const ent = f.secao ? f.secao[0] : [f.iso[0] + (f.fonte[0] - f.iso[0]) * 0.17, f.iso[1] + (f.fonte[1] - f.iso[1]) * 0.17];
        const [lx, ly] = T.px(...ent); g.fillStyle = sel ? "#ffd84d" : "#9fd3ff"; g.font = "11px system-ui";
        g.fillText(f.nome, Math.min(Math.max(lx + 4, 4), w - 50), Math.min(Math.max(ly - 4, 12), h - 4));
      }
      g.setLineDash([]);
    }
  }
  // isocentro e cruz
  const iso = E.resumo.isocentro;
  if (iso) {
    const V = VISTAS[vista], k = { x: 0, y: 1, z: 2 };
    const [x, y] = T.px(iso[k[V.h]], iso[k[V.v]]);
    g.strokeStyle = "#ff4d4d"; g.lineWidth = 1.5; g.beginPath(); g.arc(x, y, 5, 0, 2 * Math.PI);
    g.moveTo(x - 9, y); g.lineTo(x + 9, y); g.moveTo(x, y - 9); g.lineTo(x, y + 9); g.stroke();
  }
  for (const L of linhasRef(vista)) {                      // onde estão os outros cortes; a alça arrasta o corte
    const p = L.horizontal ? T.px(0, L.mm)[1] : T.px(L.mm, 0)[0], cor = COR_VISTA[L.outra];
    g.strokeStyle = cor; g.globalAlpha = .55; g.lineWidth = 1; g.beginPath();
    if (L.horizontal) { g.moveTo(0, p); g.lineTo(w, p); } else { g.moveTo(p, 0); g.lineTo(p, h); }
    g.stroke(); g.globalAlpha = 1; g.fillStyle = cor; g.beginPath();
    if (L.horizontal) { g.moveTo(w - 2, p - 8); g.lineTo(w - 9, p - 2); g.lineTo(w - 9 + 14, p - 2); g.moveTo(w - 2, p + 8); g.lineTo(w - 9, p + 2); g.lineTo(w + 5, p + 2); }
    else { g.moveTo(p - 8, h - 2); g.lineTo(p - 2, h - 9); g.lineTo(p - 2, h + 5); g.moveTo(p + 8, h - 2); g.lineTo(p + 2, h - 9); g.lineTo(p + 2, h + 5); }
    g.fill();
  }
  if (E.cruz) {                                             // ponto clicado (leitura de dose, isocentro, referência)
    const V = VISTAS[vista], k = { x: 0, y: 1, z: 2 };
    const [x, y] = T.px(E.cruz[k[V.h]], E.cruz[k[V.v]]);
    g.strokeStyle = "rgba(255,230,0,.9)"; g.lineWidth = 1; g.beginPath();
    g.moveTo(x - 7, y); g.lineTo(x - 2, y); g.moveTo(x + 2, y); g.lineTo(x + 7, y); g.moveTo(x, y - 7); g.lineTo(x, y - 2); g.moveTo(x, y + 2); g.lineTo(x, y + 7); g.stroke();
  }
  if (vista === "axial") desenharContornoPreview(g, T);
  desenharRegua(g, T, vista);
  if (E.voi) {                                            // VOI do BODY (caixa de busca do contorno externo)
    const V = E.voi, ax = { axial: ["x", "y"], coronal: ["x", "z"], sagital: ["y", "z"] }[vista];
    const [a0, b0] = T.px(V[ax[0]][0], V[ax[1]][0]), [a1, b1] = T.px(V[ax[0]][1], V[ax[1]][1]);
    const fora = vista === "axial" && (pos < Math.min(...V.z) || pos > Math.max(...V.z));
    g.save(); g.setLineDash([7, 4]); g.lineWidth = 1.6; g.strokeStyle = fora ? "#888" : "#ffd33d";
    g.strokeRect(Math.min(a0, a1), Math.min(b0, b1), Math.abs(a1 - a0), Math.abs(b1 - b0));
    g.fillStyle = g.strokeStyle; g.font = "11px system-ui"; g.fillText("VOI do BODY", Math.min(a0, a1) + 4, Math.min(b0, b1) + 13);
    g.restore();
  }
  // ponto de dose máxima do plano (sempre que estiver neste corte)
  const res = E.resumo.resultado, mx = E.resumo.dose_atualizada && res && res.dmax_xyz;
  if (mx) {
    const V = VISTAS[vista], k = { x: 0, y: 1, z: 2 }, ax = EIXO_IDX[vista];
    if (Math.abs(mx[k[ax]] - posDoIdx(vista, i)) <= Math.max(eixo(ax).d, 2.5) * 0.75) {
      const [x, y] = T.px(mx[k[V.h]], mx[k[V.v]]);
      g.fillStyle = "#ff00c8"; g.strokeStyle = "#000"; g.lineWidth = 1;
      g.beginPath(); g.moveTo(x, y - 7); g.lineTo(x + 6, y + 4); g.lineTo(x - 6, y + 4); g.closePath(); g.fill(); g.stroke();
    }
  }
  // legenda de isodoses (curvas escolhidas + máximo do plano)
  if (vista === "axial" && sob && sob.iso_ref && $("#t-iso").checked) {
    const ir = sob.iso_ref, gy = E.isoCfg.unidade === "gy" && !ir.dif;
    g.font = "11px system-ui"; let yy = 16;
    const txtMax = ir.dif ? `máx +${f1(ir.dmax_gy, 2)} Gy` : gy ? `máx ${f1(ir.dmax_gy, 2)} Gy` : `máx ${f1(ir.dmax_gy / ir.cem_gy * 100, 1)}%`;
    g.fillStyle = "#ff00c8"; g.textAlign = "right"; g.fillText("▲ " + txtMax, w - 6, yy); yy += 14;
    for (const n of ir.niveis.slice().reverse()) {
      const sn = ir.dif && n > 0 ? "+" : "";
      g.fillStyle = corIso(n); g.fillText(gy ? `${sn}${+(n * ir.cem_gy / 100).toFixed(2)} Gy` : `${sn}${+n.toFixed(1)}%`, w - 6, yy); yy += 13;
    }
    for (const n of (ir.niveis_gy || []).slice().reverse()) {
      g.fillStyle = corAbs(n); g.fillText(`┄ ${+n.toFixed(2)} Gy (${f1(n / ir.cem_gy * 100, 1)}%)`, w - 6, yy); yy += 13;
    }
    g.fillStyle = "#8b95a3"; g.fillText(ir.dif ? `${ir.descricao} · % de ${f1(ir.rx_gy, 2)} Gy` : (ir.referencia === "max" ? `100% = máx (${f1(ir.cem_gy, 2)} Gy)` : `100% = ${f1(ir.rx_gy, 2)} Gy`) + (ir.fonte === "soma" ? ` · ${ir.descricao}` : ""), w - 6, yy + 2);
    g.textAlign = "left";
  }
}

function clicarCorte(vista, ev) {
  if (!E.resumo || !E.resumo.ct) return;
  const cv = $(`#v-${vista} canvas`), r = cv.getBoundingClientRect();
  const T = transf(vista, r.width, r.height), [a, b] = T.mm(ev.clientX - r.left, ev.clientY - r.top);
  const V = VISTAS[vista], k = { x: 0, y: 1, z: 2 };
  const c = E.cruz ? E.cruz.slice() : [0, 0, posDoIdx("axial", E.idx.axial)];
  c[k[V.h]] = a; c[k[V.v]] = b;
  c[k[EIXO_IDX[vista]]] = posDoIdx(vista, E.idx[vista]);
  E.cruz = c.map(v => Math.round(v * 10) / 10);
  for (const outra of Object.keys(VISTAS)) if (outra !== vista) E.idx[outra] = idxDaPos(outra, E.cruz[k[EIXO_IDX[outra]]]);
  carregarCortes(); doseCruz();
  if ($("#p-metodo").value === "ponto" && ev.shiftKey) { $("#p-px").value = E.cruz[0]; $("#p-py").value = E.cruz[1]; $("#p-pz").value = E.cruz[2]; }
}

// ------------------------------------------------------------------ BEV
async function carregarBev(nome) {
  if (!nome || !E.sid) return;
  E.bev = await api("GET", `/api/${E.sid}/bev/${encodeURIComponent(nome)}`);
  E.bevSeg = 0;
  const ns = E.bev.segmentos.length;
  $("#bev-seg").classList.toggle("oculto", ns === 0);
  $("#bev-seg-r").max = Math.max(0, ns); $("#bev-seg-r").value = 0;
  if ($("#t-drr").checked) {
    const img = new Image(); img.onload = () => desenharBev(); img.src = `/api/${E.sid}/drr/${encodeURIComponent(nome)}.png?t=${encodeURIComponent(E.token)}&r=${Date.now()}`; E.drrImg = img;
  } else E.drrImg = null;
  carregarBevDose(nome);
  desenharBev();
}
function carregarBevDose(nome) {
  const modo = $("#bev-dose").value;
  $("#bev-dose-min").classList.toggle("oculto", !modo); $("#bev-dose-est").classList.toggle("oculto", !modo);
  E.bevDoseImg = null;
  if (!modo || !nome || !E.resumo || !E.resumo.dose_atualizada) return;
  const est = $("#bev-dose-est").value;
  const img = new Image(); img.onload = () => desenharBev(); img.onerror = () => { E.bevDoseImg = null; };
  img.src = `/api/${E.sid}/bev_dose/${encodeURIComponent(nome)}.png?modo=${modo}&minimo=${+$("#bev-dose-min").value || 0}` +
    `&estrutura=${encodeURIComponent(est)}&t=${encodeURIComponent(E.token)}&r=${Date.now()}`;
  E.bevDoseImg = img;
}

function bevT(w, h) {
  const ext = 110; // mm mostrados em volta do isocentro (ajustado ao campo abaixo)
  let r = ext;
  if (E.bev) { const c = E.bev.campo; const m = Math.max(Math.abs(c.jaw_y[0]), Math.abs(c.jaw_y[1]), ...(c.jaw_x || [Math.min(...c.mlc_a.filter(isFinite)), Math.max(...c.mlc_b)]).map(Math.abs)); r = Math.min(200, Math.max(60, m * 1.35)); }
  const s = Math.min(w, h) / (2 * r);
  return { s, r, px: (u, v) => [w / 2 + u * s, h / 2 - v * s], mm: (x, y) => [(x - w / 2) / s, (h / 2 - y) / s] };
}

function formaAtual() {
  const c = E.bev.campo;
  if (E.bevSeg > 0 && E.bev.segmentos[E.bevSeg - 1]) { const s = E.bev.segmentos[E.bevSeg - 1]; return { a: s.mlc_a, b: s.mlc_b, peso: s.peso }; }
  return { a: c.mlc_a, b: c.mlc_b };
}

function desenharBev() {
  const cv = $("#v-bev canvas"), { g, w, h } = prepararCanvas(cv);
  g.fillStyle = "#05070a"; g.fillRect(0, 0, w, h);
  if (!E.bev) return;
  const T = bevT(w, h), B = E.bev, c = B.campo, lim = B.limites, F = formaAtual();
  if (E.drrImg && E.drrImg.complete && E.drrImg.naturalWidth) {
    const [x0, y0] = T.px(-200, 200), [x1, y1] = T.px(200, -200);
    g.globalAlpha = 0.85; g.drawImage(E.drrImg, x0, y0, x1 - x0, y1 - y0); g.globalAlpha = 1;
  }
  if (E.bevDoseImg && E.bevDoseImg.complete && E.bevDoseImg.naturalWidth) {   // dose (máx. no raio / plano do iso)
    const [x0, y0] = T.px(-200, 200), [x1, y1] = T.px(200, -200);
    g.imageSmoothingEnabled = true; g.drawImage(E.bevDoseImg, x0, y0, x1 - x0, y1 - y0);
  }
  // lâminas
  const L = T.r * 1.1;
  for (let i = 0; i < lim.length - 1; i++) {
    const [, ya] = T.px(0, lim[i + 1]), [, yb] = T.px(0, lim[i]);
    if (yb < 0 || ya > h) continue;
    const [xa] = T.px(F.a[i], 0), [xb] = T.px(F.b[i], 0), [xe] = T.px(-L, 0), [xd] = T.px(L, 0);
    const arr = E.arrasto && E.arrasto.par === i, S = lamSelDoCampo();
    for (const [bc, xi, wi] of [["a", xe, xa - xe], ["b", xb, xd - xb]]) {
      const marcada = S && S.has(bc + i);
      g.fillStyle = arr && (E.arrasto.banco === bc || marcada) ? "rgba(255,216,77,.55)" : marcada ? "rgba(77,184,255,.62)" : "rgba(92,108,124,.62)";
      g.fillRect(xi, ya, wi, yb - ya);
      g.strokeStyle = marcada ? "rgba(190,230,255,.95)" : "rgba(10,14,18,.9)"; g.lineWidth = marcada ? 1 : 0.6; g.strokeRect(xi, ya, wi, yb - ya);
    }
  }
  // jaws
  g.strokeStyle = "#ffa62b"; g.lineWidth = 2;
  for (const v of c.jaw_y) { const [, y] = T.px(0, v); g.beginPath(); g.moveTo(0, y); g.lineTo(w, y); g.stroke(); }
  if (c.jaw_x) { g.strokeStyle = "#4db8ff"; g.setLineDash([6, 4]); for (const u of c.jaw_x) { const [x] = T.px(u, 0); g.beginPath(); g.moveTo(x, 0); g.lineTo(x, h); g.stroke(); } g.setLineDash([]); }
  // projeções
  g.lineWidth = 1.6;
  for (const p of B.projecoes) {
    if (E.ocultas.has(p.nome)) continue;
    const alfa = alfaEstrutura(p.nome, "bev", false);
    if (alfa > 0) {
      g.beginPath();
      for (const l of p.linhas) l.forEach(([u, v], k) => { const [x, y] = T.px(u, v); k ? g.lineTo(x, y) : g.moveTo(x, y); });
      g.fillStyle = `rgba(${p.cor},${alfa})`; g.fill("evenodd");
    }
    g.strokeStyle = `rgb(${p.cor})`;
    for (const l of p.linhas) { g.beginPath(); l.forEach(([u, v], k) => { const [x, y] = T.px(u, v); k ? g.lineTo(x, y) : g.moveTo(x, y); }); g.stroke(); }
  }
  // altura dos cortes mostrados nas 3 vistas (interseção do plano do corte com o plano do isocentro)
  if (B.quadro && $("#t-bev-cortes") && $("#t-bev-cortes").checked && E.resumo && E.resumo.ct) {
    const Q = B.quadro, R = T.r * 1.2;
    g.save(); g.setLineDash([6, 5]); g.lineWidth = 1.2; g.font = "10px system-ui";
    for (const [vista, k, cor, rot] of [["axial", 2, "#ffe14d", "ax"], ["coronal", 1, "#5dd6ff", "cor"], ["sagital", 0, "#ff8de0", "sag"]]) {
      const pos = posDoIdx(vista, E.idx[vista]), du = Q.u[k], dv = Q.v[k], c0 = pos - Q.iso[k];
      if (Math.abs(du) < 1e-3 && Math.abs(dv) < 1e-3) continue;
      let p0, p1;
      if (Math.abs(dv) >= Math.abs(du)) { p0 = [-R, (c0 + R * du) / dv]; p1 = [R, (c0 - R * du) / dv]; }
      else { p0 = [(c0 + R * dv) / du, -R]; p1 = [(c0 - R * dv) / du, R]; }
      const [x0, y0] = T.px(...p0), [x1, y1] = T.px(...p1);
      g.strokeStyle = cor; g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke();
      const lx = Math.min(Math.max(Math.min(x0, x1) + 4, 4), w - 30), ly = Math.abs(dv) >= Math.abs(du) ? (x0 < x1 ? y0 : y1) - 3 : 22;
      g.fillStyle = cor; g.fillText(rot, Math.abs(dv) >= Math.abs(du) ? 6 : Math.min(x0, x1) + 3, Math.abs(dv) >= Math.abs(du) ? Math.min(Math.max(ly, 12), h - 4) : 24);
    }
    g.restore();
  }
  // eixo central
  const [cx, cy] = T.px(0, 0); g.strokeStyle = "rgba(255,255,255,.5)"; g.lineWidth = 1;
  g.beginPath(); g.moveTo(cx - 10, cy); g.lineTo(cx + 10, cy); g.moveTo(cx, cy - 10); g.lineTo(cx, cy + 10); g.stroke();
  g.fillStyle = "#cfd8e3"; g.font = "11px system-ui";
  g.fillText(`${c.nome} · G${c.gantry.toFixed(0)} C${c.colimador.toFixed(0)} M${c.mesa.toFixed(0)} · ${c.mu != null ? c.mu.toFixed(1) + " UM" : "UM —"}` +
    (F.peso ? ` · segmento ${E.bevSeg}/${B.segmentos.length} (${(F.peso * 100).toFixed(0)}%)` : ""), 8, 14);
  g.fillText("A ←   → B", 8, h - 8);
  { const S = lamSelDoCampo(); if (S) { g.fillStyle = "#8fd0ff"; g.fillText(`${S.size} selecionada(s): arraste uma para mover todas · botão direito: ajustar a uma estrutura`, 90, h - 8); g.fillStyle = "#cfd8e3"; } }
  const D = E.bevDes;
  if (D.pts.length) {
    g.strokeStyle = "#ffd84d"; g.fillStyle = "rgba(255,216,77,.12)"; g.lineWidth = 1.5; g.setLineDash([4, 3]);
    g.beginPath(); D.pts.forEach(([u, v], k) => { const [x, y] = T.px(u, v); k ? g.lineTo(x, y) : g.moveTo(x, y); });
    if (D.mouse && !D.livre) { const [x, y] = T.px(...D.mouse); g.lineTo(x, y); }
    g.closePath(); g.fill(); g.stroke(); g.setLineDash([]);
  }
  if (E.arrasto && E.arrasto.pos !== undefined) {
    g.fillStyle = "#ffd84d";
    g.fillText(E.arrasto.jaw ? `${E.arrasto.jaw.toUpperCase()} ${(E.arrasto.pos / 10).toFixed(2)} cm` :
      (E.arrasto.grupo ? `${E.arrasto.grupo.size} lâminas · ` : "") + `par ${E.arrasto.par + 1} ${E.arrasto.banco.toUpperCase()} ${(E.arrasto.pos / 10).toFixed(2)} cm`, 8, 28);
    if (E.arrasto.motivo) { g.fillStyle = "#ff6b6b"; g.font = "bold 12px system-ui"; g.fillText("⚠ " + E.arrasto.motivo, 8, 44); g.font = "11px system-ui"; }
  }
  $("#bev-seg-t").textContent = E.bevSeg ? `${E.bevSeg}/${B.segmentos.length}` : "envelope";
}

function bevPos(ev) {
  const cv = $("#v-bev canvas"), r = cv.getBoundingClientRect(), T = bevT(r.width, r.height);
  return { T, mm: T.mm(ev.clientX - r.left, ev.clientY - r.top) };
}
// lâminas selecionadas no BEV (como no Eclipse): Ctrl+clique soma/tira uma, Shift+clique pega o bloco entre a
// primeira clicada e esta; arrastar qualquer uma das selecionadas move todas juntas pelo mesmo deslocamento
function lamSelDoCampo() {
  const L = E.lamSel; return L && E.bev && L.campo === E.bev.campo.nome && L.itens.size ? L.itens : null;
}
function lamSelLimpar() { if (E.lamSel) { E.lamSel = null; desenharBev(); } }
function moverGrupo(a0, b0, itens, delta) {
  let a = a0.slice(), b = b0.slice(), pior = 0;
  // quem vai na frente primeiro (as de trás não empurram as da frente além do pedido)
  const ordem = [...itens].map(k => ({ banco: k[0], par: +k.slice(1) })).sort((p, q) => p.par - q.par);
  for (const { banco, par } of ordem) {
    const alvo = (banco === "a" ? a0[par] : b0[par]) + delta;
    [a, b] = acomodarLamina(a, b, par, banco, alvo);
    pior = Math.max(pior, Math.abs((banco === "a" ? a[par] : b[par]) - alvo));
  }
  return [a, b, pior];
}
async function ajustarSelecionadas() {
  // só as lâminas selecionadas vão para a projeção da estrutura (com margem), tirando ou não outra estrutura
  const S = lamSelDoCampo(); if (!S) throw new Error("Selecione lâminas com Ctrl+clique ou Shift+clique");
  const c = E.bev.campo, nomes = E.resumo.estruturas.filter(e => e.tipo !== "BOLUS").map(e => e.nome);
  const alvoPad = (E.resumo.plano && E.resumo.plano.prescricao && E.resumo.plano.prescricao.estrutura_alvo) || c.alvo_conformado || nomes[0];
  const ult = lerGuardado("tps_ajuste_sel") || {};
  const op = (sel, vazio) => (vazio ? `<option value="">${vazio}</option>` : "") + nomes.map(n => `<option${n === sel ? " selected" : ""}>${esc(n)}</option>`).join("");
  const v = await modal(`Ajustar ${S.size} lâmina(s) selecionada(s) — ${esc(c.nome)}`, `
    <p class="pequeno-txt">Só as lâminas selecionadas mudam; as outras e os jaws ficam como estão. Cada uma vai para a borda da projeção da
      estrutura naquele par (o par em que a estrutura não passa fecha).</p>
    <div class="linha2"><label>Ajustar a<select name="alvo">${op(ult.alvo && nomes.includes(ult.alvo) ? ult.alvo : alvoPad)}</select></label>
      <label>Margem (mm)<input name="margem" type="number" min="0" max="50" step="0.5" value="${ult.margem != null ? ult.margem : 0}"></label></div>
    <div class="linha2"><label>Proteger (opcional)<select name="proteger">${op(ult.proteger && nomes.includes(ult.proteger) ? ult.proteger : "", "— nenhuma —")}</select></label>
      <label>Margem da proteção (mm)<input name="margem_protecao" type="number" min="0" max="50" step="0.5" value="${ult.margem_protecao != null ? ult.margem_protecao : 0}"></label></div>
    <label class="check"><input type="checkbox" name="prioridade_alvo" ${ult.prioridade_alvo ? "checked" : ""}> a proteção não corta a estrutura ajustada (só o que sobra em volta dela)</label>`, { ok: "Ajustar" });
  if (!v) return;
  if (v.proteger && v.proteger === v.alvo) throw new Error("A estrutura protegida é a mesma do ajuste");
  guardar("tps_ajuste_sel", { alvo: v.alvo, margem: +v.margem || 0, proteger: v.proteger, margem_protecao: +v.margem_protecao || 0, prioridade_alvo: !!v.prioridade_alvo });
  const laminas = [...S].map(k => ({ banco: k[0], par: +k.slice(1) }));
  const r = await api("POST", `/api/${E.sid}/campo/${encodeURIComponent(c.nome)}/lamina`, { laminas, ajustar_a: v.alvo, margem: +v.margem || 0,
    proteger: v.proteger || null, margem_protecao: +v.margem_protecao || 0, prioridade_alvo: !!v.prioridade_alvo }, "Ajustando as lâminas…");
  atualizar(r); await carregarBev(c.nome);
  const a = r.ajuste_laminas || {};
  aviso(`${a.laminas} lâmina(s) ajustada(s) a ${a.alvo}${a.proteger ? ", protegendo " + a.proteger : ""}${a.fechadas ? ` · ${a.fechadas} fechada(s): a estrutura não passa por esses pares` : ""}`, true);
}
function bevEditavel() { return E.bev && E.bevSeg === 0 && E.resumo.plano && E.resumo.plano.estado === "RASCUNHO"; }
function motivoLimite(banco, pos) {
  const B = E.bev, lmax = B.lamina_max || 200, ot = B.overtravel || 125, g = B.gap || 0, cm = (v) => (v / 10).toFixed(1);
  if (banco === "a" && pos > ot) return `não passa: overtravel máximo ${cm(ot)} cm além do eixo central`;
  if (banco === "b" && pos < -ot) return `não passa: overtravel máximo ${cm(ot)} cm além do eixo central`;
  if (Math.abs(pos) > lmax - g) return `fim de curso da lâmina (±${cm(lmax)} cm)`;
  return "posição não permitida (gap mínimo / lâminas vizinhas)";
}
// cópia em JS de ajuste_mlc.acomodar_lamina (prévia durante o arrasto; o servidor refaz e confere a mecânica)
function acomodarLamina(a, b, par, banco, pos) {
  const B = E.bev, g = B.gap || 0, n = a.length, lmax = B.lamina_max || 200, ot = B.overtravel || 125;
  a = a.slice(); b = b.slice();
  if (banco === "a") { a[par] = Math.max(-lmax, Math.min(pos, ot, lmax - g)); if (b[par] - a[par] < g) b[par] = a[par] + g; }
  else { b[par] = Math.min(lmax, Math.max(pos, -ot, -lmax + g)); if (b[par] - a[par] < g) a[par] = b[par] - g; }
  if (B.interdigitacao === false) {
    const fila = [par]; let k = 0;
    while (fila.length && k++ < 8 * n) {
      const i = fila.shift();
      for (const j of [i - 1, i + 1]) {
        if (j < 0 || j >= n) continue;
        const fechado = b[j] - a[j] <= g + 1e-6; let mudou = false;
        if (a[i] > b[j] - g + 1e-9) { b[j] = a[i] + g; if (fechado) a[j] = b[j] - g; mudou = true; }
        if (b[i] < a[j] + g - 1e-9) { a[j] = b[i] - g; if (fechado) b[j] = a[j] + g; mudou = true; }
        if (mudou) { if (b[j] - a[j] < g) b[j] = a[j] + g; fila.push(j); }
      }
    }
  }
  return [a, b];
}
function bevBaixo(ev) {
  if (!bevEditavel()) return;
  const { T, mm: [u, v] } = bevPos(ev), c = E.bev.campo, lim = E.bev.limites, tol = 6 / T.s;
  const ferr = $("#bev-ferr").value;
  if (ferr !== "editar") {                                  // desenho: vértice ou início de traço à mão livre
    E.bevDes.pts.push([u, v]); E.bevDes.baixo = [u, v]; E.bevDes.livre = false; ev.preventDefault(); desenharBev(); return;
  }
  // jaws primeiro (linha a até 6 px)
  const jaws = [["y1", c.jaw_y[0], Math.abs(v - c.jaw_y[0])], ["y2", c.jaw_y[1], Math.abs(v - c.jaw_y[1])]];
  if (c.jaw_x) jaws.push(["x1", c.jaw_x[0], Math.abs(u - c.jaw_x[0])], ["x2", c.jaw_x[1], Math.abs(u - c.jaw_x[1])]);
  let par = -1; for (let i = 0; i < lim.length - 1; i++) if (v >= lim[i] && v < lim[i + 1]) par = i;
  const da = par >= 0 ? Math.abs(u - c.mlc_a[par]) : Infinity, db = par >= 0 ? Math.abs(u - c.mlc_b[par]) : Infinity;
  const jmin = jaws.reduce((m, j) => j[2] < m[2] ? j : m, ["", 0, Infinity]);
  // a lâmina tem prioridade (o jaw X do MLCi costuma coincidir com a lâmina mais aberta); Shift pega o jaw
  const noCorpo = par >= 0 && (u <= c.mlc_a[par] + tol || u >= c.mlc_b[par] - tol);
  const selecionando = (ev.shiftKey && E.lamSel && E.lamSel.campo === c.nome && E.lamSel.ancora && noCorpo) || ((ev.ctrlKey || ev.metaKey) && noCorpo);
  if (!selecionando && jmin[2] <= tol && (ev.shiftKey || Math.min(da, db) > tol)) {
    E.arrasto = { jaw: jmin[0], jy: c.jaw_y.slice(), jx: c.jaw_x ? c.jaw_x.slice() : null, a: c.mlc_a.slice(), b: c.mlc_b.slice() };
  } else {
    if (par < 0) { lamSelLimpar(); return; }
    // a lâmina pode ser pega em qualquer ponto do corpo dela (ou perto da ponta); o arrasto mantém a distância à ponta
    const noA = u <= c.mlc_a[par] + tol, noB = u >= c.mlc_b[par] - tol;
    if (!noA && !noB) { if (!ev.ctrlKey && !ev.metaKey && !ev.shiftKey) lamSelLimpar(); return; }
    let banco = noA && !noB ? "a" : !noA && noB ? "b" : (Math.abs(da - db) < 1e-6 ? (u < c.mlc_a[par] ? "a" : "b") : (da < db ? "a" : "b"));
    const ponta = banco === "a" ? c.mlc_a[par] : c.mlc_b[par];
    const chave = banco + par;
    if (ev.ctrlKey || ev.metaKey || ev.shiftKey) {            // seleção, sem mover
      if (!E.lamSel || E.lamSel.campo !== c.nome) E.lamSel = { campo: c.nome, itens: new Set(), ancora: null };
      const L = E.lamSel;
      if (ev.shiftKey && L.ancora && L.ancora.banco === banco) {
        for (let i = Math.min(L.ancora.par, par); i <= Math.max(L.ancora.par, par); i++) L.itens.add(banco + i);
      } else if (ev.shiftKey) { L.itens.add(chave); L.ancora = { banco, par }; }
      else { L.itens.has(chave) ? L.itens.delete(chave) : L.itens.add(chave); L.ancora = { banco, par }; }
      ev.preventDefault(); desenharBev(); return;
    }
    const S = lamSelDoCampo();
    if (S && !S.has(chave)) { E.lamSel = null; }               // clicou fora da seleção: volta a mover uma só
    E.arrasto = { par, banco, a: c.mlc_a.slice(), b: c.mlc_b.slice(), desvio: ponta - u, grupo: S && S.has(chave) ? new Set(S) : null };
  }
  ev.preventDefault();
}
function bevMove(ev) {
  if (!E.bev) return;
  const { mm: [u, v] } = bevPos(ev);
  if ($("#bev-ferr").value !== "editar") {
    const D = E.bevDes; D.mouse = [u, v];
    if (D.baixo && ev.buttons & 1) {                        // arrastando: mão livre
      const ult = D.pts[D.pts.length - 1];
      if (Math.hypot(u - ult[0], v - ult[1]) > 1.5) { D.pts.push([u, v]); D.livre = true; }
    }
    desenharBev(); return;
  }
  if (!E.arrasto) return;
  const A = E.arrasto, c = E.bev.campo, uu = Math.round(u * 2) / 2, vv = Math.round(v * 2) / 2;
  if (A.jaw) {
    if (A.jaw[0] === "y") { const k = A.jaw === "y1" ? 0 : 1; c.jaw_y = A.jy.slice(); c.jaw_y[k] = vv; }
    else { const k = A.jaw === "x1" ? 0 : 1; c.jaw_x = A.jx.slice(); c.jaw_x[k] = uu; }
    A.pos = A.jaw[0] === "y" ? vv : uu;
  } else {
    const alvo = Math.round((u + (A.desvio || 0)) * 2) / 2;
    if (A.grupo) {
      const orig = A.banco === "a" ? A.a[A.par] : A.b[A.par]; let pior;
      [c.mlc_a, c.mlc_b, pior] = moverGrupo(A.a, A.b, A.grupo, alvo - orig);
      A.pos = A.banco === "a" ? c.mlc_a[A.par] : c.mlc_b[A.par]; A.delta = alvo - orig;
      A.motivo = pior > 0.25 ? "alguma lâmina da seleção parou no limite (gap, vizinha ou fim de curso)" : "";
    } else {
      [c.mlc_a, c.mlc_b] = acomodarLamina(A.a, A.b, A.par, A.banco, alvo);
      A.pos = A.banco === "a" ? c.mlc_a[A.par] : c.mlc_b[A.par];
      A.motivo = Math.abs(A.pos - alvo) > 0.25 ? motivoLimite(A.banco, alvo) : "";
    }
  }
  desenharBev();
}
function bevSolta() {
  if ($("#bev-ferr") && $("#bev-ferr").value !== "editar") {
    const D = E.bevDes; const livre = D.livre; D.baixo = null;
    if (livre && D.pts.length >= 3) enviarDesenho();
    return;
  }
  if (!E.arrasto) return;
  const A = E.arrasto; E.arrasto = null;
  const c = E.bev.campo;
  if (A.pos === undefined) { desenharBev(); return; }
  if (A.motivo) aviso(`Lâmina ${A.banco.toUpperCase()}${A.par + 1}: ${A.motivo}`);
  tentar(async () => {
    const corpo = A.jaw ? { jaw: A.jaw, pos: A.pos }
      : A.grupo ? { laminas: [...A.grupo].map(k => ({ banco: k[0], par: +k.slice(1) })).sort((p, q) => p.par - q.par)
          .map(x => ({ ...x, pos: (x.banco === "a" ? A.a[x.par] : A.b[x.par]) + A.delta })) }
      : { par: A.par, banco: A.banco, pos: A.pos };
    try { atualizar(await api("POST", `/api/${E.sid}/campo/${encodeURIComponent(c.nome)}/lamina`, corpo)); }
    catch (e) { c.mlc_a = A.a; c.mlc_b = A.b; if (A.jy) c.jaw_y = A.jy; if (A.jx) c.jaw_x = A.jx; desenharBev(); throw e; }
  });
}
function bevDuplo(ev) {
  if ($("#bev-ferr").value === "editar" || !E.bevDes.pts.length) return;
  ev.preventDefault();
  // o duplo clique acrescenta 2 vértices repetidos: tira-os
  const P = E.bevDes.pts;
  while (P.length > 1 && Math.hypot(P[P.length - 1][0] - P[P.length - 2][0], P[P.length - 1][1] - P[P.length - 2][1]) < 1) P.pop();
  if (P.length >= 3) enviarDesenho();
}
function enviarDesenho() {
  const pts = E.bevDes.pts.map(([u, v]) => [Math.round(u * 10) / 10, Math.round(v * 10) / 10]);
  E.bevDes = { pts: [], mouse: null, livre: false };
  const nome = E.bev.campo.nome;
  tentar(async () => {
    const r = await api("POST", `/api/${E.sid}/campo/${encodeURIComponent(nome)}/desenho`,
      { pontos: pts, modo: $("#bev-ferr").value, encontro: $("#bev-enc").value }, "Ajustando as lâminas ao desenho…");
    atualizar(r); (r.desenho_avisos || []).forEach(a => aviso(a, true));
  });
  desenharBev();
}

// ------------------------------------------------------------------ DVH
async function carregarDvh() { E.dvh = await api("GET", `/api/${E.sid}/dvh`); desenharDvh(); }
function desenharDvh() {
  const cv = $("#dvh"), { g, w, h } = prepararCanvas(cv);
  g.fillStyle = "#0c0f13"; g.fillRect(0, 0, w, h);
  const m = { l: 34, r: 8, t: 8, b: 24 }, W = w - m.l - m.r, H = h - m.t - m.b;
  g.strokeStyle = "#2b323c"; g.fillStyle = "#8b95a3"; g.font = "10px system-ui"; g.lineWidth = 1;
  const alt = E.fonte !== "plano" ? E.dvhAlt[E.fonte] : null;
  const dados = alt ? alt.dados : E.dvh;
  if (!dados) { g.fillText("Calcule a dose para ver o DVH", m.l + 8, m.t + 20); return; }
  const rx = alt ? alt.rx : E.resumo.plano.prescricao.dose_total_gy;
  const dmax = Math.max(rx * 1.15, ...Object.values(dados).map(d => d.dose[d.dose.length - 1] || 0),
    ...Object.values(dados).map(d => d.ref ? d.ref.dose[d.ref.dose.length - 1] || 0 : 0));
  for (let k = 0; k <= 5; k++) {
    const y = m.t + H - k / 5 * H; g.beginPath(); g.moveTo(m.l, y); g.lineTo(m.l + W, y); g.stroke(); g.fillText(`${k * 20}`, 6, y + 3);
  }
  const passo = dmax > 60 ? 20 : 10;
  for (let d = 0; d <= dmax; d += passo) { const x = m.l + d / dmax * W; g.beginPath(); g.moveTo(x, m.t); g.lineTo(x, m.t + H); g.stroke(); g.fillText(`${d}`, x - 6, h - 8); }
  const xr = m.l + rx / dmax * W; g.strokeStyle = "rgba(255,255,255,.35)"; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(xr, m.t); g.lineTo(xr, m.t + H); g.stroke(); g.setLineDash([]);
  g.lineWidth = 1.6;
  for (const [n, d] of Object.entries(dados)) {
    if (E.ocultas.has(n)) continue;
    g.strokeStyle = `rgb(${d.cor})`; g.beginPath();
    d.dose.forEach((x, k) => { const px = m.l + x / dmax * W, py = m.t + H - d.volume[k] / 100 * H; k ? g.lineTo(px, py) : g.moveTo(px, py); });
    g.stroke();
    if (d.ref) {
      g.setLineDash([4, 3]); g.beginPath();
      d.ref.dose.forEach((x, k) => { const px = m.l + x / dmax * W, py = m.t + H - d.ref.volume[k] / 100 * H; k ? g.lineTo(px, py) : g.moveTo(px, py); });
      g.stroke(); g.setLineDash([]);
    }
  }
  g.fillStyle = "#8b95a3"; g.fillText("Gy", w - 18, h - 8); g.fillText("%", 4, 10);
  if (alt) { g.fillStyle = "#ffd84d"; g.textAlign = "right"; g.fillText(alt.titulo, w - 10, m.t + 12); g.textAlign = "left"; }
}

async function doseCruz() {
  const el = $("#dose-cruz");
  if (!E.cruz) { el.textContent = "Clique num corte"; return; }
  const pos = `(${E.cruz.map(v => v.toFixed(1)).join(", ")}) mm`;
  if (!E.resumo || !E.resumo.dose_atualizada) { el.textContent = pos; return; }
  try {
    const d = await api("GET", `/api/${E.sid}/dose?x=${E.cruz[0]}&y=${E.cruz[1]}&z=${E.cruz[2]}`);
    el.innerHTML = d.total_gy == null ? pos + " — fora da grade" :
      `${pos} · <b>${d.total_gy.toFixed(2)} Gy</b> (${d.pct.toFixed(1)}%)<br>` +
      Object.entries(d.campos).map(([n, v]) => `${n} ${v.toFixed(2)}`).join(" · ");
  } catch (e) { el.textContent = pos; }
}

async function listarPlanos() { return desenharWorkflow(); }

async function desenharWorkflow() {
  // Aba Workflow: a árvore do paciente aberto, como no Monaco — estudo › imagem › conjunto de estruturas › planos.
  // As imagens fundidas ficam ligadas por um conector à direita.
  const el = $("#wf"); if (!el) return;
  const r = E.resumo, pac = r && r.paciente;
  if (!E.sid || !pac || (!pac.id && !pac.nome)) { el.innerHTML = `<p class="pequeno-txt">Abra um paciente para ver as imagens e os planos dele.</p>`; return; }
  let A; try { A = await api("GET", `/api/${E.sid}/workflow`); } catch (e) { return; }
  const dtc = (d) => /^\d{8}$/.test(d || "") ? d.slice(6) + "/" + d.slice(4, 6) + "/" + d.slice(0, 4) : (d || "");
  const data = (t) => esc(String(t || "").replace("T", " ").slice(0, 16));
  const fechados = new Set(lerGuardado("tps_wf_fechados") || []);
  const fundidas = new Set(A.fusoes.flatMap(f => [f.a, f.b]));
  const plano = (x, n) => {
    const aprov = x.estado && x.estado !== "RASCUNHO";
    const ds = x.origem === "sessao" ? `data-pl-origem="sessao"` : x.origem === "salvo" ? `data-pl-origem="salvo" data-pl-arq="${esc(x.arquivo)}" data-pl-chave="${esc(x.chave || "")}"`
      : `data-pl-origem="auto" data-pl-caso="${esc(x.caso)}"`;
    const bt = x.origem === "sessao" ? `data-wf-trocar="${esc(x.rotulo)}" ${x.atual ? "disabled" : ""}` : x.origem === "salvo" ? `data-wf-salvo="${esc(x.arquivo)}"`
      : `data-wf-auto="${esc(x.caso)}" data-plano="${esc(x.rotulo)}" ${x.arquivo ? "" : "disabled"}`;
    const info = x.origem === "sessao" ? `${x.campos != null ? x.campos + " campo(s)" : ""}${x.dose ? "" : " · sem dose"}${x.atual ? " · aberto" : " · nesta sessão"}`
      : x.origem === "salvo" ? `salvo em ${data(x.atualizado)}` : `automático${x.tecnica ? " · " + esc(x.tecnica) : ""}`;
    return `<li class="wf-no wf-pl${x.atual ? " atual" : ""}" ${ds} data-pl-rot="${esc(x.rotulo)}" data-pl-estado="${esc(x.estado || "")}">
      <div class="wf-linha"><span class="wf-ic pl" title="plano">P</span><button class="wf-nome" ${bt}>${esc(x.rotulo)}</button>
      ${aprov ? `<span class="wf-ok" title="${esc(x.estado.toLowerCase())}">✓</span>` : ""}<span class="pequeno-txt">${info}</span>
      ${x.origem === "salvo" && x.chave && !aprov ? `<button class="pequeno perigo wf-lixo" data-wf-apagar="${esc(x.chave)}" data-rot="${esc(x.rotulo)}" title="apaga este plano salvo (vai para a lixeira; pede a senha)">🗑</button>` : ""}</div></li>`;
  };
  const imagem = (n) => {
    const abrir = n.caso ? `data-wf-caso="${esc(n.caso)}"` : n.pasta ? `data-wf-pasta="${esc(n.pasta)}"` : "disabled";
    const nome = [n.serie || (n.modalidade + (n.data ? " de " + dtc(n.data) : "")), n.serie && n.data ? dtc(n.data) : ""].filter(Boolean).join(" · ");
    const pls = n.planos.map(x => plano(x, n)).join("");
    const ss = n.estruturas ? `<li class="wf-no wf-ss"><div class="wf-linha"><span class="wf-ic ss" title="conjunto de estruturas">S</span>
        <span class="wf-nome">${esc(n.estruturas.nome)}</span>${n.estruturas.aprovadas ? `<span class="wf-ok" title="estruturas aprovadas">✓</span>` : ""}
        <span class="pequeno-txt">${n.estruturas.n != null ? n.estruturas.n + " estrutura(s)" : ""}</span></div>${pls ? `<ul>${pls}</ul>` : ""}</li>` : pls;
    return `<li class="wf-no wf-img${n.aberta ? " atual" : ""}"><div class="wf-linha" data-wf-no="${esc(n.chave)}">
      <span class="wf-ic img m-${esc(n.modalidade.toLowerCase())}" title="imagem (${esc(n.modalidade)})">${esc(n.modalidade)}</span>
      <button class="wf-nome" ${abrir} ${n.aberta ? "disabled" : ""} title="${n.aberta ? "imagem aberta" : "abre a imagem com as estruturas mais recentes, sem plano"}">${esc(nome)}</button>
      <span class="pequeno-txt">${n.cortes ? n.cortes + " cortes" : ""}${n.aberta ? " · aberta" : ""}</span>
      ${fundidas.has(n.chave) ? `<span class="wf-fus" title="imagem fundida (ligada pelo conector à direita)">⇄</span>` : ""}</div>
      ${ss ? `<ul>${ss}</ul>` : ""}</li>`;
  };
  const estudos = A.estudos.map(e => {
    const tit = e.uid === "?" ? "Planos sem imagem" : `Estudo ${esc(e.id || dtc(e.data) || "")}`;
    return `<details class="wf-est" data-wf-est="${esc(e.uid)}" ${fechados.has(e.uid) ? "" : "open"}><summary><span class="wf-pasta">▸</span><b>${tit}</b>
      <span class="pequeno-txt">${[esc(e.descricao || ""), e.id && e.data ? dtc(e.data) : ""].filter(Boolean).join(" · ")}</span></summary>
      <ul class="wf-arv">${e.imagens.map(imagem).join("")}</ul></details>`;
  }).join("");
  el.innerHTML = `<div class="wf-pac"><b>${esc(pac.nome || "(sem nome)")}</b> <span class="pequeno-txt">ID ${esc(pac.id || "—")}</span></div>
    ${estudos || '<p class="pequeno-txt">nenhuma imagem deste paciente na lista de casos</p>'}
    ${A.fusoes.length ? '<p class="pequeno-txt wf-leg"><span class="wf-fus">⇄</span> imagens fundidas, ligadas pelo conector à direita</p>' : ""}
    <svg class="wf-ligas" aria-hidden="true"></svg>`;
  const ligar = () => {
    // conector entre as imagens fundidas: um colchete à direita, de uma linha à outra
    const svg = el.querySelector(".wf-ligas"); if (!svg) return;
    const base = el.getBoundingClientRect(), W = el.clientWidth;
    svg.setAttribute("width", W); svg.setAttribute("height", el.scrollHeight); svg.setAttribute("viewBox", `0 0 ${W} ${el.scrollHeight}`);
    const y = (ch) => { const d = Array.from(el.querySelectorAll("[data-wf-no]")).find(x => x.dataset.wfNo === ch);
      if (!d || !d.offsetParent) return null; const q = d.getBoundingClientRect(); return q.top - base.top + el.scrollTop + q.height / 2; };
    svg.innerHTML = A.fusoes.map((f, i) => { const ya = y(f.a), yb = y(f.b); if (ya == null || yb == null) return "";
      const x = W - 5 - 7 * i, x0 = x - 9;
      return `<path d="M${x0},${ya} H${x - 3} Q${x},${ya} ${x},${ya + Math.sign(yb - ya) * 3} V${yb - Math.sign(yb - ya) * 3} Q${x},${yb} ${x - 3},${yb} H${x0}" />
        <path class="seta" d="M${x0 + 4},${ya - 3} L${x0},${ya} L${x0 + 4},${ya + 3}" /><path class="seta" d="M${x0 + 4},${yb - 3} L${x0},${yb} L${x0 + 4},${yb + 3}" />`; }).join("");
  };
  ligar();
  $$("#wf details.wf-est").forEach(d => d.addEventListener("toggle", () => {
    guardar("tps_wf_fechados", $$("#wf details.wf-est").filter(x => !x.open).map(x => x.dataset.wfEst)); ligar(); }));
  $$("#wf [data-wf-caso]").forEach(b => b.onclick = () => tentar(async () => abrirCaso(await api("POST", `/api/casos/${encodeURIComponent(b.dataset.wfCaso)}/abrir`, { voxel_mm: voxelPadrao() }, "Abrindo a TC…"))));
  $$("#wf [data-wf-pasta]").forEach(b => b.onclick = () => tentar(async () => abrirCaso(await api("POST", "/api/caso/ct", { pasta: b.dataset.wfPasta, voxel_mm: voxelPadrao() }, "Abrindo a TC…"))));
  $$("#wf [data-wf-auto]").forEach(b => b.onclick = () => tentar(async () => abrirCaso(await api("POST", `/api/casos/${encodeURIComponent(b.dataset.wfAuto)}/abrir`, { plano: b.dataset.plano }, "Abrindo o plano…"))));
  $$("#wf [data-wf-salvo]").forEach(b => b.onclick = () => tentar(async () => abrirCaso(await api("POST", "/api/caso/abrir", { arquivo: b.dataset.wfSalvo }, "Abrindo o plano…"))));
  $$("#wf [data-wf-trocar]").forEach(b => b.onclick = () => { $("#plano-sel").value = b.dataset.wfTrocar; $("#plano-sel").onchange(); });
  $$("#wf [data-pl-origem]").forEach(d => d.addEventListener("contextmenu", (ev) => { ev.preventDefault(); ev.stopPropagation(); menuPlano(ev, d.dataset); }));
  $$("#wf [data-wf-no]").forEach(d => d.addEventListener("contextmenu", (ev) => {
    ev.preventDefault(); ev.stopPropagation();
    const n = A.estudos.flatMap(e => e.imagens).find(x => x.chave === d.dataset.wfNo); if (!n || !n.pasta) return;
    const b = d.querySelector("button.wf-nome");
    menuContexto(ev, [
      { t: "Abrir a imagem", off: n.aberta, f: () => b.click() },
      { t: "Ver histórico…", f: () => tentar(() => janelaHistorico({ pasta: n.pasta }, `${n.modalidade} ${n.serie || ""}`.trim())) },
    ]);
  }));
  $$("#wf [data-wf-apagar]").forEach(b => b.onclick = () => tentar(async () => {
    const v = await modal("Apagar plano salvo", `<p>${esc(b.dataset.rot)}</p><p class="pequeno-txt">O arquivo vai para a lixeira da pasta de dados (recuperável) e sai da lista. Planos aprovados não são apagados.</p>
      <label>Senha<input name="senha" type="password"></label>`, { ok: "Apagar" });
    if (!v) return;
    await api("POST", "/api/planos/apagar", { chave: b.dataset.wfApagar, senha: v.senha }, "Apagando…");
    await desenharWorkflow(); aviso("Plano apagado (arquivo na lixeira)", true);
  }));
}

function abasArrastaveis(seletorCaixa, seletorAba, chave) {
  // Arrastar uma aba para mudar a ordem (ex.: Prescrição primeiro). A ordem fica guardada neste computador.
  const caixa = $(seletorCaixa); if (!caixa) return;
  const id = (b) => b.dataset.abae || b.dataset.aba || b.dataset.doca || b.dataset.abad;
  const abas = () => Array.from(caixa.querySelectorAll(seletorAba));
  const ordem = lerGuardado(chave);
  if (Array.isArray(ordem)) {
    const marco = Array.from(caixa.children).find(c => !c.matches(seletorAba));       // o que não é aba fica depois delas
    abas().sort((a, b) => { const ia = ordem.indexOf(id(a)), ib = ordem.indexOf(id(b)); return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib); })
      .forEach(b => caixa.insertBefore(b, marco || null));
  }
  let pego = null;
  abas().forEach(b => {
    b.draggable = true;
    b.addEventListener("dragstart", (ev) => { pego = b; b.classList.add("aba-arrastando"); ev.dataTransfer.effectAllowed = "move"; try { ev.dataTransfer.setData("text/plain", id(b)); } catch (e) { /* ok */ } });
    b.addEventListener("dragend", () => { b.classList.remove("aba-arrastando"); abas().forEach(x => x.classList.remove("aba-alvo")); pego = null; guardar(chave, abas().map(id)); });
    b.addEventListener("dragover", (ev) => { if (!pego || pego === b || pego.parentNode !== caixa) return; ev.preventDefault(); ev.dataTransfer.dropEffect = "move";
      abas().forEach(x => x.classList.toggle("aba-alvo", x === b)); });
    b.addEventListener("drop", (ev) => { if (!pego || pego === b || pego.parentNode !== caixa) return; ev.preventDefault();
      const r = b.getBoundingClientRect(), vertical = r.height > r.width * 1.2 && caixa.classList.contains("vertical");
      const depois = vertical ? ev.clientY > r.top + r.height / 2 : ev.clientX > r.left + r.width / 2;
      caixa.insertBefore(pego, depois ? b.nextSibling : b); });
  });
}

async function verAuditoria() {
  const a = await api("GET", "/api/auditoria");
  const us = await api("GET", "/api/usuarios");
  const v = a.verificacao;
  const html = `<p class="${v.integra ? "selo-ok" : "selo-falha"}">${v.integra ? "Trilha íntegra" : "TRILHA ADULTERADA no registro " + v.registro}
    (${v.verificados} registros conferidos pelo encadeamento de hashes)</p>
    <table><thead><tr><th>Quando</th><th>Usuário</th><th>Ação</th><th>Caso</th></tr></thead><tbody>
    ${a.registros.slice(0, 80).map(r => `<tr><td>${r.quando.replace("T", " ")}</td><td>${r.usuario || ""}</td><td>${r.acao}</td><td>${r.caso || ""}</td></tr>`).join("")}
    </tbody></table>
    <h3>Usuários</h3><table><tbody>${us.map(u => `<tr><td>${u.login}</td><td>${u.nome}</td><td>${E.info.papeis[u.papel]}</td><td>${u.ativo ? "ativo" : "inativo"}</td></tr>`).join("")}</tbody></table>
    <h3>Novo usuário (opcional)</h3><div class="linha2"><label>Login<input name="login"></label><label>Nome<input name="nome"></label></div>
    <div class="linha2"><label>Papel<select name="papel">${Object.entries(E.info.papeis).map(([k, n]) => `<option value="${k}">${n}</option>`).join("")}</select></label>
    <label>Senha inicial<input name="senha" type="password"></label></div>
    <label>Sua senha (para autorizar)<input name="senha_admin" type="password"></label>`;
  const r = await modal("Auditoria e usuários", html, { ok: "Criar usuário / fechar" });
  if (r && r.login) { await api("POST", "/api/usuarios", r); aviso(`Usuário ${r.login} criado`, true); }
}



// ------------------------------------------------------------------ ferramentas de contorno (corte axial)
E.k = { traco: null, poli: [], mouse: null };
function contornoAtivo() { return E.sid && $("#k-ativo").checked && $("#k-est").value; }
function janelaRevisao(rev, c = {}) {
  const sit = { ok: "✔ sem ajuste", corrigida: "✎ corrigida", atencao: "⚠ conferir" };
  const linhas = rev.map(r => `<tr class="rev-${r.situacao}"><td>${esc(r.estrutura)}</td><td>${sit[r.situacao]}${r.corrigida && r.atencao.length ? " · ⚠" : ""}</td>
    <td>${r.corrigida ? `<b>${esc(r.corrigida)}</b>: ${r.corrigidos.map(esc).join("; ")}` : ""}${r.corrigida && r.atencao.length ? "<br>" : ""}${r.atencao.length ? "Conferir: " + r.atencao.map(esc).join("; ") : ""}</td></tr>`).join("");
  const n = rev.filter(r => r.corrigida).length;
  const quem = c.revisao_por === "ia" ? `Revisão feita pela <b>IA olhando as imagens</b> (${esc(c.revisao_modelo || "")}); cada correção foi aplicada numa cópia e conferida por ela antes de virar estrutura.`
    : `Revisão feita por <b>regras fixas</b>${c.revisao_aviso ? ` — <span class="avisotxt">${esc(c.revisao_aviso)}</span>` : ""}.`;
  modal("Revisão automática dos delineamentos", `<p class="pequeno-txt">${quem}</p><p class="pequeno-txt">${n ? `${n} estrutura(s) precisaram de ajuste: a versão corrigida foi criada com <b>_IA</b> no fim do nome e a original ficou como estava. Compare as duas e apague a que não for usar.` : "Nenhuma estrutura precisou de ajuste automático."} A revisão não substitui a conferência de quem aprova.</p>
    <table class="tabela rev-tab"><thead><tr><th>Estrutura</th><th>Resultado</th><th>O que foi visto</th></tr></thead><tbody>${linhas}</tbody></table>`, { cancelar: false });
}
function ferramentaK() {
  const f = document.querySelector("input[name=k-f]:checked").value;
  if (E.k && E.k.alt) { if (f === "pincel") return "borracha"; if (f === "poligono") return "poligono-"; }   // Alt segurado apaga
  return f;
}
function mmAxial(ev) {
  const cv = $("#v-axial canvas"), r = cv.getBoundingClientRect();
  const T = transf("axial", r.width, r.height);
  return T.mm(ev.clientX - r.left, ev.clientY - r.top).map(v => Math.round(v * 10) / 10);
}
async function enviarContorno(corpo) {
  const desenha = (corpo.ferramenta === "pincel" || corpo.ferramenta === "poligono") && !corpo.apagar;
  const extra = desenha ? { evitar: Array.from($("#k-evitar").selectedOptions).map(o => o.value).filter(n => n !== $("#k-est").value),
    borda_hu: $("#k-borda").checked ? +$("#k-borda-hu").value : null } : {};
  const r = await api("POST", `/api/${E.sid}/contorno/editar`, { nome: $("#k-est").value, idx: E.idx.axial, ...extra, ...corpo });
  atualizar(r);
}
function iniciarContorno() {
  const cv = $("#v-axial canvas");
  $("#k-raio").oninput = () => { $("#k-raio-t").textContent = $("#k-raio").value; desenharCorte("axial"); };
  cv.addEventListener("mousedown", (ev) => {
    if (!contornoAtivo() || ev.button !== 0 || ev.shiftKey || E.modoVista) return;      // Shift+arrastar move a imagem
    E.k.alt = ev.altKey;
    const f = ferramentaK();
    if (f === "pincel" || f === "borracha") { E.k.traco = [mmAxial(ev)]; E.k.tracoApaga = f === "borracha"; E.k.tracoEnche = ev.ctrlKey || ev.metaKey; ev.preventDefault(); }
  });
  const alt = (ev) => {             // Alt segurado: o pincel vira borracha (e o polígono, polígono de apagar)
    if (ev.key !== "Alt" || !contornoAtivo()) return;
    ev.preventDefault();            // senão o Alt leva o foco para o menu da janela
    const v = ev.type === "keydown";
    if (E.k.alt !== v) { E.k.alt = v; desenharCorte("axial"); }
  };
  window.addEventListener("keydown", alt); window.addEventListener("keyup", alt);
  window.addEventListener("blur", () => { E.k.alt = false; });
  cv.addEventListener("mousemove", (ev) => {
    if (!contornoAtivo()) { if (E.k.mouse) { E.k.mouse = null; desenharCorte("axial"); } return; }
    E.k.mouse = mmAxial(ev); E.k.alt = ev.altKey;
    if (E.k.traco) { E.k.traco.push(E.k.mouse); if (ev.ctrlKey || ev.metaKey) E.k.tracoEnche = true; }
    desenharCorte("axial");
  });
  cv.addEventListener("mouseleave", () => { E.k.mouse = null; desenharCorte("axial"); });
  window.addEventListener("mouseup", () => {
    if (!E.k.traco) return;
    const pts = E.k.traco; E.k.traco = null;
    tentar(() => enviarContorno({ ferramenta: "pincel", pontos: pts, raio_mm: +$("#k-raio").value, apagar: !!E.k.tracoApaga,
      preencher: !!E.k.tracoEnche && !E.k.tracoApaga }));
  });
  cv.addEventListener("click", (ev) => {
    if (!contornoAtivo() || !ferramentaK().startsWith("poligono")) return;
    E.k.alt = ev.altKey; E.k.poli.push(mmAxial(ev)); desenharCorte("axial");
  });
  cv.addEventListener("dblclick", (ev) => {
    if (!contornoAtivo() || !ferramentaK().startsWith("poligono")) return;
    ev.preventDefault(); E.k.alt = ev.altKey;
    const pts = E.k.poli.slice(); E.k.poli = [];
    if (pts.length >= 3) tentar(() => enviarContorno({ ferramenta: "poligono", pontos: pts, apagar: ferramentaK() === "poligono-",
      preencher: (ev.ctrlKey || ev.metaKey) && ferramentaK() !== "poligono-" }));
    desenharCorte("axial");
  });
  window.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && E.k.poli.length) { E.k.poli = []; desenharCorte("axial"); } });
  $("#k-borda-hu").oninput = () => { $("#k-borda-t").textContent = $("#k-borda-hu").value; };
  // com pincel ou borracha: ↑ ↓ mudam o raio e Delete apaga a estrutura do corte
  window.addEventListener("keydown", (ev) => {
    if (!contornoAtivo() || !$("#modal").classList.contains("oculto")) return;
    if (["INPUT", "SELECT", "TEXTAREA"].includes(ev.target.tagName) && !(ev.target.type === "radio" || ev.target.type === "checkbox" || ev.target.type === "range")) return;
    const f = document.querySelector("input[name=k-f]:checked").value;
    if (f !== "pincel" && f !== "borracha") return;
    if (ev.key === "ArrowUp" || ev.key === "ArrowDown") {
      ev.preventDefault(); ev.stopImmediatePropagation();
      const c = $("#k-raio"); c.value = Math.max(+c.min, Math.min(+c.max, +c.value + (ev.key === "ArrowUp" ? 1 : -1))); c.oninput();
    } else if (ev.key === "Delete") {
      ev.preventDefault(); ev.stopImmediatePropagation();
      tentar(() => enviarContorno({ ferramenta: "limpar" }));
    }
  }, true);
  $("#b-k-nova").onclick = () => tentar(async () => {
    const nome = $("#k-nova").value.trim();
    const r = await api("POST", `/api/${E.sid}/contorno/nova`, { nome, tipo: nome.toUpperCase().startsWith("PTV") ? "PTV" : "ORGAN" });
    $("#k-nova").value = ""; atualizar(r); $("#k-est").value = nome; $("#k-ativo").checked = true;
  });
  $("#b-k-ant").onclick = () => tentar(() => enviarContorno({ ferramenta: "copiar", origem: E.idx.axial - 1 }));
  $("#b-k-seg").onclick = () => tentar(() => enviarContorno({ ferramenta: "copiar", origem: E.idx.axial + 1 }));
  $("#b-k-limpar").onclick = () => tentar(() => enviarContorno({ ferramenta: "limpar" }));
  $("#b-k-interp").onclick = () => tentar(async () => {
    const r = await api("POST", `/api/${E.sid}/contorno/interpolar`, { nome: $("#k-est").value }, "Interpolando…");
    atualizar(r); aviso(`${r.contorno.novos_cortes} corte(s) preenchido(s)`);
  });
  $("#b-k-desf").onclick = () => tentar(async () => atualizar(await api("POST", `/api/${E.sid}/contorno/desfazer`, {})));
  $("#b-k-corpo").onclick = () => tentar(() => janelaBody("BODY"));
  $("#b-rest-conj").onclick = () => tentar(() => janelaRestricoes(false, ""));
}
function desenharContornoPreview(g, T) {
  if (!contornoAtivo()) return;
  const f = ferramentaK();
  g.save(); g.strokeStyle = "#ffef5a"; g.lineWidth = 1.2;
  if ((f === "pincel" || f === "borracha") && E.k.mouse) {
    const [x, y] = T.px(...E.k.mouse), r = +$("#k-raio").value * T.s;
    g.setLineDash(f === "borracha" ? [3, 3] : []); g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI); g.stroke();
  }
  if (E.k.traco && E.k.traco.length > 1) {
    g.globalAlpha = 0.5; g.lineWidth = 2 * +$("#k-raio").value * T.s; g.lineCap = "round"; g.lineJoin = "round";
    g.strokeStyle = E.k.tracoApaga ? "#ff5050" : "#ffef5a"; g.beginPath();
    E.k.traco.forEach((p, i) => { const [x, y] = T.px(...p); i ? g.lineTo(x, y) : g.moveTo(x, y); }); g.stroke();
  }
  if (f.startsWith("poligono") && E.k.poli.length) {
    g.setLineDash([]); g.globalAlpha = 1; g.lineWidth = 1.2; g.beginPath();
    [...E.k.poli, ...(E.k.mouse ? [E.k.mouse] : [])].forEach((p, i) => { const [x, y] = T.px(...p); i ? g.lineTo(x, y) : g.moveTo(x, y); });
    g.stroke();
  }
  g.restore();
}

// ------------------------------------------------------------------ interface: menus, abas, barra, divisórias, W/L
const WL_PRESETS = [["Tecidos moles", 400, 40], ["Abdome / pelve", 350, 40], ["Mediastino", 350, 50], ["Pulmão", 1500, -600],
  ["Osso", 1800, 400], ["Cérebro", 80, 40], ["Cabeça e pescoço", 350, 60], ["Fígado", 160, 60], ["Mama / parede", 500, 20],
  ["Larga", 2000, 0]];
const ABAS_E = { caso: "sec-caso", otim: "sec-calc", iso: "sec-isodoses" };
const ABAS_DOCA = { plano: "presc", campos: "feixes" };     // prescrição e feixes ficam no painel de baixo
const COR_ABS = ["#00ffff", "#ff66ff", "#ffff66", "#7dff7d", "#ff9933", "#ffffff", "#a0a0ff"];
const esc = (t) => String(t ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const guardar = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* ok */ } };
const lerGuardado = (k) => { try { return JSON.parse(localStorage.getItem(k) || "null"); } catch (e) { return null; } };

function corAbs(v) {
  const l = (E.isoCfg.gy || []).slice().sort((a, b) => a - b), k = l.findIndex(x => Math.abs(x - v) < 1e-6);
  return COR_ABS[(k < 0 ? 0 : k) % COR_ABS.length];
}
// Preenchimento de uma estrutura: o que foi escolhido para ela (cortes e BEV separados) ou, sem escolha, o geral
// da barra (Estr.: contorno/sólido). Devolve a opacidade do preenchimento (0 = só o contorno).
function alfaEstrutura(nome, onde, corpo) {
  const pe = (E.estVisPor || {})[nome], v = pe && pe[onde];
  if (v && v.modo === "contorno") return 0;
  if (v && v.modo === "solido") return 1 - v.transp / 100;
  if (corpo) return 0;                                    // o corpo só é preenchido se pedido para ele
  return E.estVis && E.estVis.modo === "solido" ? 1 - E.estVis.transp / 100 : 0;
}
async function visualEstrutura(nome) {
  const pe = (E.estVisPor[nome] = E.estVisPor[nome] || {});
  const bloco = (k, rot) => { const v = pe[k] || { modo: "", transp: E.estVis.transp };
    return `<fieldset class="vis-est"><legend>${rot}</legend><div class="linha2">
      <label>Desenho<select data-vis="${k}:modo"><option value="" ${!v.modo ? "selected" : ""}>geral (da barra)</option>
        <option value="contorno" ${v.modo === "contorno" ? "selected" : ""}>contorno</option><option value="solido" ${v.modo === "solido" ? "selected" : ""}>sólido</option></select></label>
      <label>Transparência <span data-vis-t="${k}">${v.transp}%</span><input type="range" min="0" max="95" step="5" value="${v.transp}" data-vis="${k}:transp"></label></div></fieldset>`; };
  const est = (E.resumo.estruturas || []).find(e => e.nome === nome) || { cor: "128,128,128" };
  const trav = ((E.resumo.estruturas_aprovadas && E.resumo.estruturas_aprovadas.nomes) || []).includes(nome);
  const hex = "#" + String(est.cor).split(",").map(v => (+v).toString(16).padStart(2, "0")).join("");
  const ident = `<fieldset class="vis-est"><legend>Nome e cor</legend><div class="linha2">
      <label>Nome<input id="ve-nome" maxlength="64" value="${esc(nome)}" ${trav ? "disabled" : ""}></label>
      <label>Cor<input id="ve-cor" type="color" value="${hex}" ${trav ? "disabled" : ""}></label></div>
      ${trav ? `<p class="pequeno-txt">🔒 Estrutura aprovada: desaprove as estruturas para renomear ou trocar a cor.</p>`
        : `<div class="botoes"><button id="ve-aplicar" class="pequeno primario">Aplicar nome e cor</button><span id="ve-msg" class="pequeno-txt"></span></div>`}</fieldset>`;
  const pr = modal(`Estrutura ${nome}`, ident + bloco("corte", "Cortes (axial, coronal, sagital)") + bloco("bev", "BEV") +
    `<p class="pequeno-txt">Vale só para esta estrutura e fica guardado neste computador. "geral" segue o seletor Estr. da barra.</p>`, { ok: "Fechar", cancelar: false });
  $$("#modal-corpo [data-vis]").forEach(c => c.oninput = c.onchange = () => {
    const [k, campo] = c.dataset.vis.split(":");
    const v = (pe[k] = pe[k] || { modo: "", transp: E.estVis.transp });
    if (campo === "modo") v.modo = c.value; else { v.transp = +c.value; $(`#modal-corpo [data-vis-t="${k}"]`).textContent = v.transp + "%"; if (!v.modo) { v.modo = "solido"; $(`#modal-corpo [data-vis="${k}:modo"]`).value = "solido"; } }
    if (!v.modo) delete pe[k];
    guardar("tps_est_vis_por", E.estVisPor); desenharTudo();
  });
  let atual = nome;
  if ($("#ve-aplicar")) $("#ve-aplicar").onclick = async () => {
    const novo = $("#ve-nome").value.trim();
    try {
      const r2 = await api("POST", `/api/${E.sid}/estrutura/${encodeURIComponent(atual)}/editar`, { nome: novo, cor: $("#ve-cor").value });
      if (novo && novo !== atual) {                       // o que está guardado pelo nome acompanha
        if (E.estVisPor[atual]) { E.estVisPor[novo] = E.estVisPor[atual]; delete E.estVisPor[atual]; guardar("tps_est_vis_por", E.estVisPor); }
        if (E.ocultas.has(atual)) { E.ocultas.delete(atual); E.ocultas.add(novo); }
        (E.objetivos || []).forEach(o => { if (o.estrutura === atual) o.estrutura = novo; });
        for (const k of Object.keys(E.oarCfg || {})) if (k === atual) { E.oarCfg[novo] = E.oarCfg[atual]; delete E.oarCfg[atual]; }
        atual = novo; $("#modal-titulo").textContent = `Estrutura ${novo}`;
      }
      E.imgs = {}; atualizar(r2); if (typeof listarObjetivos === "function") listarObjetivos(); desenharTudo();
      $("#ve-msg").textContent = "aplicado";
    } catch (e) { $("#ve-msg").textContent = e.message; }
  };
  await pr;
  const pf = E.estVisPor[atual] || {};
  if (!Object.keys(pf).length) { delete E.estVisPor[atual]; guardar("tps_est_vis_por", E.estVisPor); }
  atualizar(E.resumo);
}
function abaDoca(id) { const b = $(`.doca-aba[data-doca=${id}]`); if (b) b.click(); }
function gavetaAprov(abrir) {
  const g = $("#gaveta-aprov"); g.classList.toggle("oculto", abrir === undefined ? !g.classList.contains("oculto") : !abrir);
  if (!g.classList.contains("oculto") && E.sid && typeof carregarChecklist === "function") tentar(carregarChecklist);
}
function abaEsquerda(id) {
  if (ABAS_DOCA[id]) return abaDoca(ABAS_DOCA[id]);
  if (id === "aprov") return gavetaAprov(true);
  if (!ABAS_E[id]) id = "caso";
  $$(".aba-e").forEach(b => b.classList.toggle("ativa", b.dataset.abae === id));
  $$(".aba-e-p").forEach(p => p.classList.toggle("oculto", p.id !== ABAS_E[id]));
  guardar("tps_aba_e", id);
  if (id === "iso" && typeof desenharPainelIso === "function" && E.sid) desenharPainelIso();
}
function abaDireita(id) { const b = $(`.aba-d[data-abad=${id}]`); if (b) b.click(); }

function ligarInterface() {
  // abas do painel esquerdo
  $$(".aba-e").forEach(b => b.onclick = () => abaEsquerda(b.dataset.abae));
  $$(".aba-d").forEach(b => { if (!b.title) b.title = b.textContent.trim(); });
  $("#cd-tipo").onchange = unidadesDaConsulta; $("#b-cd").onclick = () => tentar(async () => novaConsultaDeDose());
  $("#cd-val").onkeydown = (ev) => { if (ev.key === "Enter") $("#b-cd").click(); };
  abaEsquerda(lerGuardado("tps_aba_e") || "caso");
  abasArrastaveis(".abas-esq", ".aba-e", "tps_ordem_abas_esq"); abasArrastaveis("#sec-caso .abas", ".aba", "tps_ordem_abas_caso");
  abasArrastaveis(".doca-topo", ".doca-aba", "tps_ordem_abas_doca"); abasArrastaveis(".abas-dir", ".aba-d", "tps_ordem_abas_dir");
  ligarPaineis();
  // menus
  const fechar = () => $$(".menu").forEach(m => m.classList.remove("aberto"));
  $$(".menu-b").forEach(b => {
    b.onclick = (ev) => { ev.stopPropagation(); const m = b.parentElement, ab = m.classList.contains("aberto"); fechar(); if (!ab) m.classList.add("aberto"); };
    b.onmouseenter = () => { if ($(".menu.aberto") && !b.parentElement.classList.contains("aberto")) { fechar(); b.parentElement.classList.add("aberto"); } };
  });
  document.addEventListener("click", (ev) => { if (!ev.target.closest(".menu")) fechar(); });
  $$(".menu-l [data-acao]").forEach(b => b.onclick = () => { fechar(); tentar(() => acao(b.dataset.acao)); });
  $$(".menu-l button:not([data-acao])").forEach(b => b.addEventListener("click", fechar));
  // barra de ferramentas
  $("#b-calc-topo").onclick = () => $("#b-calc").click();
  $("#b-aprovar-topo").onclick = () => $("#b-aprovar").click();
  $("#b-exportar-topo").onclick = () => gavetaAprov();
  $("#gaveta-aprov-x").onclick = () => gavetaAprov(false);
  $("#b-plano-apagar").onclick = () => tentar(apagarPlanoAtual);
  $("#b-ia-instalar").onclick = () => tentar(janelaIA);
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "F5") { ev.preventDefault(); if (!$("#b-calc").disabled) $("#b-calc").click(); }
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") { ev.preventDefault(); if (!$("#b-salvar").disabled) $("#b-salvar").click(); }
    if (ev.key === "Escape") fechar();
  });
  // janela/nível
  $("#wl-preset").innerHTML = WL_PRESETS.map(([n, j, l]) => `<option value="${j},${l}">${n} (${j}/${l})</option>`).join("") +
    `<option value="" disabled>personalizado</option>`;
  $("#wl-preset").onchange = () => { const [j, l] = $("#wl-preset").value.split(",").map(Number); aplicarWL(j, l); };
  $("#wl-janela").oninput = () => aplicarWL(+$("#wl-janela").value, E.wl.nivel);
  $("#wl-brilho").oninput = () => aplicarWL(E.wl.janela, -$("#wl-brilho").value);
  for (const v of ["axial", "coronal", "sagital"]) {
    const cv = $(`#v-${v} canvas`);
    cv.addEventListener("contextmenu", (ev) => ev.preventDefault());
    cv.addEventListener("mousedown", (ev) => {
      if (ev.button !== 2) return;
      ev.preventDefault();
      const ini = { x: ev.clientX, y: ev.clientY, j: E.wl.janela, n: E.wl.nivel };
      let mexeu = false;
      const mover = (e) => {
        if (!mexeu && Math.hypot(e.clientX - ini.x, e.clientY - ini.y) < 4) return;
        mexeu = true; aplicarWL(Math.max(1, ini.j + (e.clientX - ini.x) * 4), ini.n + (e.clientY - ini.y) * 2);
      };
      const soltar = (e) => {
        window.removeEventListener("mousemove", mover); window.removeEventListener("mouseup", soltar);
        if (!mexeu) menuVista(v, e);            // clique direito sem arrastar: menu da vista
      };
      window.addEventListener("mousemove", mover); window.addEventListener("mouseup", soltar);
    });
  }
  mostrarWL();
  // isodoses
  $("#iso-ref").onchange = () => { E.isoCfg.ref = $("#iso-ref").value; salvarIso(); };
  $("#iso-uni").onchange = () => { E.isoCfg.unidade = $("#iso-uni").value; salvarIso(); };
  $("#b-iso-rel").onclick = () => tentar(async () => {
    const v = +String($("#iso-rel-novo").value).replace(",", "."); if (!(v > 0)) throw new Error("Informe a curva em %");
    const l = (E.isoCfg.niveis.length ? E.isoCfg.niveis : NIVEIS_PADRAO).filter(x => x !== v);
    E.isoCfg.niveis = [...l, v].sort((a, b) => a - b); $("#iso-rel-novo").value = ""; salvarIso();
  });
  $("#b-iso-padrao").onclick = () => { E.isoCfg.niveis = []; salvarIso(); };
  const addGy = (inp) => tentar(async () => {
    const v = +String($(inp).value).replace(",", "."); if (!(v > 0)) throw new Error("Informe a dose em Gy");
    E.isoCfg.gy = [...new Set([...(E.isoCfg.gy || []), Math.round(v * 100) / 100])].sort((a, b) => a - b);
    $(inp).value = ""; $("#t-iso").checked = true; salvarIso();
  });
  $("#b-iso-abs").onclick = () => addGy("#iso-abs-novo");
  $("#b-iso-gy-rapido").onclick = () => addGy("#iso-gy-rapido");
  $("#iso-gy-rapido").onkeydown = (ev) => { if (ev.key === "Enter") addGy("#iso-gy-rapido"); };
  // objetivos
  $("#obj-est-nova").onchange = () => { const n = $("#obj-est-nova").value; if (n) novoGrupo(n); };
  if ($("#obj-perfil")) $("#obj-perfil").onchange = () => tentar(() => aplicarPerfil($("#obj-perfil").value));
  $("#b-obj-limpar").onclick = () => { if ((E.objetivos || []).length && confirm("Apagar todos os objetivos?")) { E.objetivos = []; listarObjetivos(); } };
  $("#b-obj-prot").onclick = () => tentar(aplicarProtocolo);
  $("#b-obj-assist").onclick = () => tentar(() => assistente());
  ligarVisualizador();
  // layout: divisórias, troca e maximizar
  ligarLayout();
  atualizarBarra();
}

async function acao(a) {
  const [k, arg] = a.split(":");
  const clicar = (id) => { const b = $(id); if (b && !b.disabled) b.click(); };
  switch (k) {
    case "aba": abaEsquerda(arg); break;
    case "aba-d": abaDireita(arg); break;
    case "abrir-plano": abaEsquerda("caso"); $(".aba[data-aba=abrir]").click(); await listarPlanos(); break;
    case "apagar-salvos-antigo": abaEsquerda("caso"); $(".aba[data-aba=abrir]").click(); await listarPlanos();
      aviso("Escolha o plano na lista e clique em Apagar…", true); break;
    case "salvar": clicar("#b-salvar"); break;
    case "salvar-como": await salvarComo(); break;
    case "estender-ct": await estenderCt(); break;
    case "mar-ct": await reduzirArtefato(); break;
    case "apagar-plano": await apagarPlanoAtual(); break;
    case "relatorio": clicar("#b-relatorio"); break;
    case "rel-medico": clicar("#b-rel-medico"); break;
    case "checkfilm": clicar("#b-checkfilm"); break;
    case "sair": clicar("#b-sair"); break;
    case "copiar": clicar("#b-plano-copiar"); break;
    case "remover": clicar("#b-plano-rem"); break;
    case "calcular": clicar("#b-calc"); break;
    case "aprovar": clicar("#b-aprovar"); break;
    case "ia": await janelaIA(); break;
    case "claude": await janelaClaude(); break;
    case "copiloto": abrirCopiloto(); break;
    case "aprovar-est": await aprovarEstruturas(); break;
    case "casos": await janelaCasos(); break;
    case "combinar-est": await janelaCombinar(); break;
    case "pacientes": await janelaPacientes(); break;
    case "fechar-paciente": await fecharPaciente(); break;
    case "tarefas": await janelaTarefas(); break;
    case "nova-janela": await novaJanela(); break;
    case "auto": await planoAutomatico(arg); break;
    case "automacao": await janelaAutomacao(); break;
    case "assistente": abaEsquerda("otim"); await assistente(); break;
    case "qa": abaEsquerda("aprov"); $("#sec-qa").open = true; break;
    case "auditoria": clicar("#b-auditoria"); break;
    case "lay": definirLayout(arg); break;
    case "wash": $("#t-wash").checked = !$("#t-wash").checked; if ($("#t-wash-topo")) $("#t-wash-topo").checked = $("#t-wash").checked; desenharTudo(); break;
    case "paineis": $("main").classList.toggle("sem-paineis"); setTimeout(desenharTudo, 40); break;
    case "fixar-todos": for (const k of Object.keys(PAINEIS)) fixarPainel(k, true); break;
    case "soltar-todos": for (const k of Object.keys(PAINEIS)) fixarPainel(k, false); break;
    case "rede": await janelaRede(); break;
    case "sobre": await modal("Sobre o TPS", `<p>TPS ${esc(E.info.versao)} — planejamento de radioterapia (3D, IMRT, VMAT; collapsed cone e
      Monte Carlo).</p><p class="avisotxt">Versão em desenvolvimento: não usar para tratar pacientes.</p>
      <p class="pequeno-txt">Pasta de dados: ${esc(E.info.home || "")}</p>`, { cancelar: false }); break;
    case "atalhos": await modal("Atalhos", `<ul class="assist-lista">
      <li><b>F5</b> calcular / otimizar · <b>Ctrl+S</b> salvar</li>
      <li><b>Roda do mouse</b>, <b>↑ ↓</b> ou <b>Page Up / Page Down</b> mudam o corte · <b>Ctrl + roda</b> aproxima</li>
      <li><b>Ctrl + arrastar</b> (ou botão direito + arrastar) na imagem: ←→ contraste, ↑↓ brilho · <b>Shift + arrastar</b> move a imagem</li>
      <li><b>Contorno</b> (pincel ou borracha): <b>↑ ↓</b> mudam o raio · <b>Alt</b> apaga · <b>Ctrl</b> preenche o que for desenhado oco · <b>Delete</b> apaga a estrutura do corte</li>
      <li><b>BEV</b>: <b>Ctrl + clique</b> seleciona lâminas, <b>Shift + clique</b> o bloco; arrastar uma move todas; botão direito ajusta as selecionadas a uma estrutura</li>
      <li><b>F9</b> esconde/mostra os painéis laterais</li>
      <li><b>Arrastar o título</b> de uma vista sobre outra troca as duas; <b>duplo clique</b> no título maximiza</li>
      <li><b>Divisórias</b> (linhas entre os painéis e as vistas): arraste para mudar o tamanho</li>
      <li><b>Shift + clique</b> no corte com normalização por ponto: usa a cruz como ponto</li></ul>`, { cancelar: false }); break;
    default: break;
  }
}

function atualizarBarra() {
  const r = E.resumo, p = r && r.plano;
  $("#b-calc-topo").disabled = $("#b-calc").disabled;
  $("#b-calc-topo").textContent = "▶ " + $("#b-calc").textContent;
  $("#b-aprovar-topo").disabled = $("#b-aprovar").disabled;
  $("#b-exportar-topo").disabled = !p;
  $("#b-plano-apagar").disabled = !p || p.estado !== "RASCUNHO";
  $$("[data-precisa]").forEach(b => {
    const q = b.dataset.precisa;
    b.disabled = q === "caso" ? !r : q === "plano" ? !p : q === "dose" ? !(p && r.dose_atualizada) : !(p && p.campos.length);
  });
  $("#b-fechar-pac").disabled = !r;
  $("#b-auto-3d").disabled = $("#b-auto-vmat").disabled = !(r && r.tipo === "ct");
  if (r) listarObjetivos();
}

// ---- janela/nível
function mostrarWL() {
  const { janela, nivel } = E.wl;
  $("#wl-janela").value = janela; $("#wl-brilho").value = -nivel;
  $("#wl-txt").textContent = `J ${Math.round(janela)} / N ${Math.round(nivel)}`;
  const p = WL_PRESETS.find(([, j, l]) => j === Math.round(janela) && l === Math.round(nivel));
  $("#wl-preset").value = p ? `${p[1]},${p[2]}` : "";
}
function aplicarWL(j, n) {
  E.wl = { janela: Math.round(Math.max(1, j)), nivel: Math.round(n) };
  mostrarWL(); guardar("tps_wl", E.wl);
  clearTimeout(E.wlT);
  E.wlT = setTimeout(() => { E.imgs = {}; carregarCortes(); }, 90);
}

// ---- isodoses
function salvarIso() {
  guardar("tps_iso", E.isoCfg); E.sobre = {}; carregarSobre(); desenharPainelIso();
}
function desenharPainelIso() {
  const c = E.isoCfg;
  $("#iso-ref").value = c.ref || "rx"; $("#iso-uni").value = c.unidade || "pct";
  const rel = c.niveis && c.niveis.length ? c.niveis : NIVEIS_PADRAO, ref = E.isoRef;
  $("#iso-rel").innerHTML = rel.map(v => `<span class="iso-chip"><i style="background:${corIso(v)}"></i>${v}%` +
    (ref && ref.cem_gy ? `<small class="pequeno-txt">${f1(v * ref.cem_gy / 100, 1)} Gy</small>` : "") +
    `<button data-rem-rel="${v}" title="tirar">×</button></span>`).join("");
  $("#iso-abs").innerHTML = (c.gy || []).map(v => `<span class="iso-chip"><i class="tracejado" style="border-color:${corAbs(v)}"></i>${v} Gy` +
    (ref && ref.cem_gy ? `<small class="pequeno-txt">${f1(v / ref.cem_gy * 100, 1)}%</small>` : "") +
    `<button data-rem-abs="${v}" title="tirar">×</button></span>`).join("") || `<span class="pequeno-txt">nenhuma</span>`;
  $$("[data-rem-rel]").forEach(b => b.onclick = () => { E.isoCfg.niveis = rel.filter(x => x !== +b.dataset.remRel); salvarIso(); });
  $$("[data-rem-abs]").forEach(b => b.onclick = () => { E.isoCfg.gy = c.gy.filter(x => x !== +b.dataset.remAbs); salvarIso(); });
  $("#iso-info").textContent = ref ? `Máximo atual: ${f1(ref.dmax_gy, 2)} Gy (${f1(ref.dmax_gy / ref.rx_gy * 100, 1)}% da prescrição) · 100% = ${f1(ref.cem_gy, 2)} Gy` : "";
}

// ---- objetivos agrupados por estrutura
const TIPOS_OBJ = { alvo: "alvo (uniforme)", min: "mínimo ≥", max: "máximo ≤", media: "média ≤", dvh: "DVH: V(Gy) ≤ vol%",
  dvh_min: "DVH: V(Gy) ≥ vol%", serial: "serial: EUD(k) ≤", paralelo: "paralelo: ≤ v% acima" };
// vocabulário do sistema escolhido (planejar como no Monaco / Eclipse): mesmos objetivos, nomes do sistema
const TIPOS_PERFIL = {
  tps: TIPOS_OBJ,
  monaco: { alvo: "Target Penalty", min: "Quadratic Underdose", max: "Quadratic Overdose / Maximum Dose", media: "Serial k=1 (média)",
    dvh: "Overdose DVH", dvh_min: "Underdose DVH", serial: "Serial (EUD, k)", paralelo: "Parallel" },
  eclipse: { alvo: "Lower + Upper (alvo)", min: "Lower (100%)", max: "Upper (0% = máx)", media: "Mean", dvh: "Upper (V%)",
    dvh_min: "Lower (V%)", serial: "Upper gEUD (a)", paralelo: "Upper (paralelo)" } };
const perfilAtual = () => ($("#obj-perfil") && $("#obj-perfil").value) || "tps";
async function aplicarPerfil(perfil, padroes = true) {
  if (!E.perfis) E.perfis = await api("GET", "/api/perfis");
  const pf = E.perfis[perfil] || {};
  if ($("#obj-perfil")) $("#obj-perfil").value = perfil;
  const o = pf.otimizacao || {};
  if (padroes) {
    const por = { niveis: "#im-niveis", um_min: "#im-ummin", area_min_cm2: "#im-area", peso_nto: "#im-nto" };
    for (const [k, sel] of Object.entries(por)) if (o[k] != null && $(sel)) $(sel).value = o[k];
    if (o.forma_segmentos != null && $("#im-forma")) $("#im-forma").checked = !!o.forma_segmentos;
  }
  const th = $("#tab-objetivos thead th:nth-child(4)");
  if (th) { th.textContent = perfil === "eclipse" ? "Prior." : "Peso"; th.title = perfil === "eclipse" ? "prioridade do Eclipse (0–1000; 100 = peso 1)" : "peso relativo"; }
  if ($("#obj-perfil-info")) $("#obj-perfil-info").textContent = perfil === "tps" ? "" :
    `${pf.rotulo}: objetivos com os nomes do ${pf.sistema}, padrões de sequenciamento dele e, na exportação, a ficha de objetivos ` +
    (perfil === "eclipse" ? "(modelo XML + tabela) e o RT Plan nas convenções do Eclipse." : "(funções de custo) e o RT Plan nas convenções do Monaco.");
  listarObjetivos();
}
const eAlvoNome = (n) => /^(PTV|CTV|GTV|ITV)/i.test(n || "");
function doseDoNome(n) {
  const m = /(\d+(?:[.,]\d+)?)/.exec((n || "").replace(/^(PTV|CTV|GTV|ITV)/i, ""));
  if (!m) return null;
  let v = +m[1].replace(",", "."); if (v >= 1000) v /= 100;
  return v >= 10 && v <= 90 ? v : null;
}
function listarObjetivos() {
  if (!E.resumo) return;
  const objs = E.objetivos || [], ests = E.resumo.estruturas || [];
  const cor = (n) => { const e = ests.find(x => x.nome === n); return e ? `rgb(${e.cor})` : "#666"; };
  const pos = {}; objs.forEach((o, k) => { if (!(o.estrutura in pos)) pos[o.estrutura] = k; });
  const doseAlvo = (n) => Math.max(0, ...objs.filter(o => o.estrutura === n && o.tipo === "alvo").map(o => +String(o.dose_gy).replace(",", ".") || 0));
  const grupos = Object.keys(pos).sort((a, b) => (doseAlvo(b) - doseAlvo(a)) || (pos[a] - pos[b]));
  $("#tab-objetivos tbody").innerHTML = grupos.map(n => {
    const linhas = objs.map((o, k) => [o, k]).filter(([o]) => o.estrutura === n);
    const da = doseAlvo(n);
    return `<tr class="grupo"><td colspan="6"><span class="cor" style="background:${cor(n)}"></span>${esc(n)}` +
      (da ? `<span class="alvo-tag">alvo ${f1(da, 2)} Gy</span>` : "") + (ests.some(e => e.nome === n) ? "" : ` <span class="falha">(não existe)</span>`) +
      `<button data-rem-g="${esc(n)}" title="tirar a estrutura e os objetivos dela">×</button><button data-add-g="${esc(n)}" title="mais um objetivo nesta estrutura">+ objetivo</button></td></tr>` +
      linhas.map(([o, k]) => `<tr class="obj" data-k="${k}" title="${esc(o.origem ? "de: " + o.origem : "")}">
      <td><select data-c="tipo">${Object.entries(TIPOS_PERFIL[perfilAtual()] || TIPOS_OBJ).map(([v, t]) => `<option value="${v}" ${v === o.tipo ? "selected" : ""}>${t}</option>`).join("")}</select></td>
      <td><input data-c="dose_gy" value="${o.dose_gy ?? ""}"></td>
      <td><input data-c="volume_pct" value="${o.volume_pct ?? (o.tipo === "serial" ? 8 : "")}" ${["dvh", "dvh_min", "paralelo", "serial"].includes(o.tipo) ? "" : "disabled"}></td>
      <td>${perfilAtual() === "eclipse"
        ? `<input data-c="prioridade" type="number" min="0" max="1000" step="10" value="${Math.round((o.peso ?? 1) * 100)}">`
        : `<input data-c="peso" type="number" min="0.1" step="0.5" value="${o.peso ?? 1}">`}</td>
      <td><input data-c="restrito" type="checkbox" ${o.restrito ? "checked" : ""} ${o.tipo === "alvo" ? "disabled" : ""}></td>
      <td><button class="pequeno" data-rem-obj="${k}">×</button></td></tr>`).join("");
  }).join("") || `<tr><td colspan="6" class="pequeno-txt" style="text-align:left">Sem objetivos: escolha um protocolo, use o assistente ou acrescente as estruturas abaixo.</td></tr>`;
  $$("#tab-objetivos [data-c]").forEach(i => i.onchange = () => {
    const k = +i.closest("tr").dataset.k;
    if (i.dataset.c === "prioridade") E.objetivos[k].peso = Math.max(0, +i.value || 0) / 100;
    else E.objetivos[k][i.dataset.c] = i.type === "checkbox" ? i.checked : i.value;
    if (i.dataset.c === "tipo") { if (i.value === "serial" && !E.objetivos[k].volume_pct) E.objetivos[k].volume_pct = 8;
      if (i.value === "dvh_min" && !E.objetivos[k].volume_pct) E.objetivos[k].volume_pct = 95; listarObjetivos(); }
    if (i.dataset.c === "dose_gy" && E.objetivos[k].tipo === "alvo") listarObjetivos();
  });
  $$("[data-rem-obj]").forEach(b => b.onclick = () => { E.objetivos.splice(+b.dataset.remObj, 1); listarObjetivos(); });
  $$("[data-rem-g]").forEach(b => b.onclick = () => { E.objetivos = objs.filter(o => o.estrutura !== b.dataset.remG); listarObjetivos(); });
  $$("[data-add-g]").forEach(b => b.onclick = () => {
    const n = b.dataset.addG, da = doseAlvo(n);
    E.objetivos.push(da ? { estrutura: n, tipo: "max", dose_gy: Math.round(da * 1.07 * 100) / 100, volume_pct: "", peso: 1 }
      : { estrutura: n, tipo: "dvh", dose_gy: "", volume_pct: "", peso: 1 });
    listarObjetivos();
  });
  const livres = ests.filter(e => e.tipo !== "BOLUS" && !(e.nome in pos)).map(e => e.nome);
  livres.sort((a, b) => (eAlvoNome(b) - eAlvoNome(a)) || a.localeCompare(b));
  $("#obj-est-nova").innerHTML = `<option value="">+ estrutura…</option>` + livres.map(n => `<option>${esc(n)}</option>`).join("");
}
function novoGrupo(n) {
  const p = E.resumo.plano, rx = p && p.prescricao;
  E.objetivos = E.objetivos || [];
  if (eAlvoNome(n)) {
    const d = (rx && rx.estrutura_alvo === n) ? rx.dose_total_gy : (doseDoNome(n) || (rx ? rx.dose_total_gy : ""));
    E.objetivos.push({ estrutura: n, tipo: "alvo", dose_gy: d, volume_pct: "", peso: 5 });
  } else E.objetivos.push({ estrutura: n, tipo: "max", dose_gy: "", volume_pct: "", peso: 1 });
  listarObjetivos();
}

// ---- protocolo do sítio e assistente do caso
async function carregarSitios() {
  try {
    E.sitios = await api("GET", "/api/objetivos_sitio");
    $("#obj-sitio").innerHTML = `<option value="">Protocolo do sítio…</option>` +
      E.sitios.map(s => `<option value="${s.id}" title="${esc(s.fonte)}">${esc(s.nome)}${s.clinica ? " (clínica)" : ""}</option>`).join("");
  } catch (e) { /* sem protocolos */ }
}
async function aplicarProtocolo() {
  const sitio = $("#obj-sitio").value;
  if (!sitio) throw new Error("Escolha o protocolo do sítio");
  if ((E.objetivos || []).length && !confirm("Substituir os objetivos atuais pelos do protocolo?")) return;
  const r = await api("POST", `/api/${E.sid}/imrt/assistente`, { sitio, aplicar: true }, "Montando os objetivos do protocolo…");
  E.objetivos = r.objetivos;
  if (r.criar.length) atualizar(await api("GET", `/api/${E.sid}`)); else listarObjetivos();
  const falta = r.faltando.map(f => f.tg).join(", ");
  aviso(`${r.sitio_nome}: ${r.objetivos.length} objetivos` + (falta ? ` · faltam: ${falta}` : "") +
    (r.avisos.length ? ` · ${r.avisos[0]}` : "") + " — revise os valores", !r.avisos.length);
}
async function assistente(textoIni) {
  if (!E.resumo || !E.resumo.plano) throw new Error("Crie o plano primeiro");
  const v = await modal("Assistente do caso", `<p class="pequeno-txt">Descreva o caso como para um colega: sítio, estadiamento, cirurgia,
    doses e frações, boost integrado, lado. O assistente lê também a TC e as estruturas (alvos e doses pelos nomes, lado do
    alvo, órgãos perto do alvo e os que faltam) e escolhe os objetivos pelo protocolo do sítio. São regras explicadas, não
    uma IA generativa: confira tudo.</p>
    <label>Descrição<textarea name="texto" rows="4" placeholder="ex.: colo do útero IIB, 45 Gy em 25 frações na pelve com boost integrado de 55 Gy nos linfonodos">${esc(textoIni ?? E.assistTexto ?? "")}</textarea></label>
    <label>Protocolo<select name="sitio"><option value="">automático (pela descrição e pela anatomia)</option>
      ${(E.sitios || []).map(s => `<option value="${s.id}">${esc(s.nome)}</option>`).join("")}</select></label>
    <label>Quem propõe<select name="motor">
      ${E.claude && E.claude.ativo ? `<option value="auto">IA (nuvem; se falhar, as regras)</option>` : ""}
      <option value="regras">Regras do TPS (sem internet)</option></select></label>
    <div class="pequeno-txt">${E.claude && E.claude.ativo ? `Com a IA (${esc(E.claude.modelo)}) sai da clínica só um resumo anônimo: nomes,
      volumes e distâncias das estruturas, a prescrição e a descrição acima (sem o nome e o ID do paciente). Nunca a TC.`
      : `A IA não está configurada: Ferramentas › Assistente de IA.`}</div>`, { ok: "Analisar" });
  E.assistTexto = v.texto;
  const tp = acompanharProgresso();
  let r;
  try { r = await api("POST", `/api/${E.sid}/imrt/assistente`, { texto: v.texto, sitio: v.sitio || null, motor: v.motor || "regras" },
    v.motor === "auto" ? "A IA está analisando o caso…" : "Analisando a TC e as estruturas…"); } finally { clearInterval(tp); }
  const faltIA = r.faltando.filter(f => f.ia_disponivel).map(f => f.ia);
  const p = r.parametros || {};
  const tabela = r.objetivos.map(o => `<tr><td>${esc(o.estrutura)}</td><td>${TIPOS_OBJ[o.tipo] || o.tipo}</td><td>${o.dose_gy}</td>` +
    `<td>${o.volume_pct ?? ""}</td><td class="pequeno-txt">${esc(o.origem || "")}</td></tr>`).join("");
  const html = `<p><b>${esc(r.sitio_nome || "Sítio não reconhecido")}</b>${r.fonte ? ` <span class="pequeno-txt">(${esc(r.fonte)})</span>` : ""}</p>
    <p class="pequeno-txt">${r.motor === "claude" ? `Proposta do ${esc(r.modelo)} em ${r.tempo_s} s (${r.uso_tokens.entrada + r.uso_tokens.saida} tokens), conferida pelas regras do TPS.` : "Proposta pelas regras do TPS."}</p>
    ${r.avisos.length ? `<ul class="assist-lista avisotxt">${r.avisos.map(a => `<li>${esc(a)}</li>`).join("")}</ul>` : ""}
    <h3>O que o assistente concluiu</h3><ul class="assist-lista">${r.explicacao.map(a => `<li>${esc(a)}</li>`).join("")}</ul>
    ${r.faltando.length ? `<h3>Órgãos que faltam</h3><div class="pequeno-txt">${r.faltando.map(f => esc(f.tg)).join(", ")}</div>
      ${faltIA.length ? `<button id="b-assist-ia" class="pequeno">Contornar por IA (${faltIA.length}) e analisar de novo</button>` :
        `<div class="pequeno-txt">Contorne-os (ou instale o contorno por IA em Ferramentas) para entrarem nos objetivos.</div>`}` : ""}
    <h3>Objetivos propostos (${r.objetivos.length})</h3>
    <table><thead><tr><th>Estrutura</th><th>Tipo</th><th>Gy</th><th>V%</th><th>de onde vem</th></tr></thead><tbody>${tabela}</tbody></table>
    ${p.inicio != null ? `<label>Arcos<select name="arcos"><option value="sim">usar ${p.arcos} arcos ${p.inicio}°→${p.fim}° ${esc(p.sentido || "CW")}</option>
      <option value="nao">manter os arcos do formulário</option></select></label>` : `<input type="hidden" name="arcos" value="nao">`}`;
  E.assistIA = null;
  $("#modal .caixa").classList.add("larga");
  const pr = modal("Assistente: proposta", html, { ok: r.objetivos.length ? "Aplicar objetivos" : "Fechar" });
  const bia = $("#b-assist-ia");
  if (bia) bia.onclick = () => { E.assistIA = faltIA; $("#modal-cancelar").click(); };
  let ok;
  try { ok = await pr; } catch (e) {
    $("#modal .caixa").classList.remove("larga");
    if (!E.assistIA) throw e;
    const s = await api("POST", `/api/${E.sid}/contorno/ia`, { orgaos: E.assistIA }, "Segmentando com IA (1–5 min por grupo na CPU)…");
    atualizar(s); aviso("Criado por IA: " + s.contorno.criadas.join(", ") + " — revise", true);
    return assistente(v.texto);
  }
  $("#modal .caixa").classList.remove("larga");
  if (!r.objetivos.length) return;
  const r2 = await api("POST", `/api/${E.sid}/imrt/assistente`, { texto: v.texto, aplicar: true,
    proposta: { objetivos: r.objetivos, criar: r.criar, motor: r.motor } }, "Aplicando…");
  E.objetivos = r2.objetivos;
  if ($("#o-tecnica").value === "3D") { $("#o-tecnica").value = "VMAT"; $("#o-tecnica").onchange(); }
  if (ok.arcos === "sim" && p.inicio != null) {
    $("#vm-n").value = String(p.arcos); $("#vm-ini").value = p.inicio; $("#vm-fim").value = p.fim; $("#vm-sent").value = p.sentido || "CW";
    aviso("Arcos ajustados no formulário: clique em Criar arcos", true);
  }
  if (r2.criar.length) atualizar(await api("GET", `/api/${E.sid}`)); else listarObjetivos();
  abaEsquerda("otim");
}

// ---- redução de artefato metálico (rajadas claras e escuras em volta de prótese, obturação, clipe…)
async function reduzirArtefato() {
  const r0 = E.resumo; if (!r0 || !r0.ct) throw new Error("Abra uma TC primeiro");
  if (r0.tipo !== "ct") throw new Error("Só em TC de paciente");
  let lim = 2500;
  let M = await api("GET", `/api/${E.sid}/ct/metal?limiar=${lim}`);
  if (M.aplicada && !M.aplicada.erro) {
    const v = await modal("Artefato de metal — já reduzido", `<p>Esta TC já está com o artefato reduzido em <b>${M.aplicada.cortes} corte(s)</b>
      (z de ${M.aplicada.z_min.toFixed(0)} a ${M.aplicada.z_max.toFixed(0)} mm, metal ≥ ${M.aplicada.limiar_hu.toFixed(0)} HU).</p>
      <p class="pequeno-txt">Desfazer devolve a imagem original (os arquivos DICOM nunca foram alterados). Só sem plano na sessão.</p>`, { ok: "Desfazer a redução" });
    if (!v) return;
    const r = await api("POST", `/api/${E.sid}/ct/mar`, { desfazer: true }, "Voltando à TC original…");
    E.imgs = {}; atualizar(r); carregarCortes(); aviso("TC original de volta", true); return;
  }
  // regiões com metal ao longo de z: o usuário escolhe quais corrigir (a que está na tela já vem marcada)
  const aqui = E.idx.axial;
  const lista = (m) => !m.grupos.length ? `<p class="avisotxt">Nenhum metal acima deste limiar (o máximo da TC é ${m.hu_max.toFixed(0)} HU).</p>`
    : m.grupos.map((g, i) => { const tem = aqui >= g.de && aqui <= g.ate;
      return `<label class="rc-item"><input type="checkbox" data-mar-g="${i}" ${tem ? "checked" : ""}>
        <span><b>cortes ${g.de + 1} a ${g.ate + 1}</b> <span class="pequeno-txt">(z de ${g.z_min.toFixed(0)} a ${g.z_max.toFixed(0)} mm · ${g.cortes} corte(s) com metal · ${g.volume_cc} cm³)</span>
        ${tem ? ' <span class="rc-selo ok">corte na tela</span>' : ""} <button type="button" class="pequeno" data-mar-ver="${Math.round((g.de + g.ate) / 2)}">ver</button></span></label>`; }).join("");
  const pr = modal("Reduzir artefato de metal na TC", `<p class="pequeno-txt">Tira as rajadas claras e escuras que saem do metal (prótese, porta de expansor, clipe), corte a corte.
      O metal em si fica como está: atribua a densidade dele pela estrutura. A imagem corrigida é uma <b>aproximação</b> (não há os dados brutos do tomógrafo):
      confira os cortes depois. A TC original (DICOM) não é alterada e dá para desfazer.</p>
    <label title="o que estiver acima deste valor é tratado como metal. TC comum satura em 3071 HU; com escala estendida o metal passa disso" style="max-width:220px">Metal a partir de (HU)<input name="limiar" id="mar-lim" type="number" min="500" max="30000" step="100" value="${lim}"></label>
    <p class="pequeno-txt" style="margin-bottom:4px"><b>Onde corrigir</b> — marque só onde há rajada. <b>Dentes</b> (esmalte, coroas, obturações) passam do limiar como metal,
      e corrigir a arcada costuma <b>piorar</b> a imagem: deixe desmarcado, a não ser que o artefato ali atrapalhe.</p>
    <div class="rc-lista" id="mar-grupos" style="max-height:34vh">${lista(M)}</div>
    <p class="pequeno-txt">Use antes de criar o plano. Leva de 1 a 3 segundos por corte.</p>`, { ok: "Reduzir" });
  const ligar = () => $$("#mar-grupos [data-mar-ver]").forEach(b => b.onclick = (ev) => { ev.preventDefault(); E.idx.axial = +b.dataset.marVer; carregarCorte("axial"); });
  ligar();
  $("#mar-lim").onchange = () => tentar(async () => { M = await api("GET", `/api/${E.sid}/ct/metal?limiar=${+$("#mar-lim").value || 2500}`); $("#mar-grupos").innerHTML = lista(M); ligar(); });
  const v = await pr; if (!v) return;
  lim = +v.limiar || 2500;
  const marcados = $$("#mar-grupos [data-mar-g]").filter(c => c.checked).map(c => M.grupos[+c.dataset.marG]);
  if (!marcados.length) throw new Error("Marque pelo menos uma região para corrigir");
  const cortes = marcados.flatMap(g => g.indices);
  const r = await api("POST", `/api/${E.sid}/ct/mar`, { limiar: lim, cortes }, `Reduzindo o artefato de metal em ${cortes.length} corte(s)…`);
  E.imgs = {}; atualizar(r);
  E.idx.axial = cortes[Math.floor(cortes.length / 2)];
  carregarCortes();
  aviso(`Artefato reduzido em ${r.mar.cortes} corte(s) (mudança média de ${r.mar.mudanca_media_hu} HU neles). Confira a imagem; para voltar, Ferramentas › Reduzir artefato de metal › Desfazer.`, true);
}

// ---- estender a TC repetindo o último corte de cada extremidade
async function estenderCt() {
  const r0 = E.resumo; if (!r0 || !r0.ct) throw new Error("Abra uma TC primeiro");
  if (r0.tipo !== "ct") throw new Error("Só em TC de paciente");
  const n = r0.ct.z[2], dz = n > 1 ? Math.abs(r0.ct.z[1] - r0.ct.z[0]) / (n - 1) : 0;
  const v = await modal("Estender a TC", `<p class="pequeno-txt">Acrescenta cortes repetindo o último corte daquela extremidade, na mesma grade e
    no mesmo passo${dz ? ` (${dz.toFixed(1)} mm por corte)` : ""}. O contorno externo acompanha; os outros contornos não mudam.
    A TC tem ${n} cortes. Use antes de criar o plano.</p>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px"><label>Cortes no sentido da cabeça<input name="cabeca" type="number" min="0" max="150" step="1" value="0"></label>
    <label>Cortes no sentido dos pés<input name="pes" type="number" min="0" max="150" step="1" value="0"></label></div>
    <p class="pequeno-txt">Os cortes novos ficam gravados na pasta do caso, marcados como estendidos (cópia), e são imagem repetida,
    não anatomia real: servem para o cálculo não tratar como ar o que é paciente.</p>`, { ok: "Estender" });
  if (!v) return;
  const cab = Math.round(+v.cabeca || 0), pes = Math.round(+v.pes || 0);
  if (cab <= 0 && pes <= 0) throw new Error("Informe quantos cortes acrescentar");
  const r = await api("POST", `/api/${E.sid}/ct/estender`, { cabeca: cab, pes }, "Estendendo a TC…");
  E.imgs = {}; E.sobre = {}; E.bev = null;
  E.idx.axial = Math.min(r.ct.z[2] - 1, E.idx.axial + pes);        // fica no mesmo corte anatômico
  atualizar(r); carregarCortes();
  aviso(`TC estendida: agora ${r.ct.z[2]} cortes`, true);
}

// ---- plano: salvar como, e o menu do botão direito (abrir, renomear, copiar, excluir)
async function salvarComo() {
  const p = E.resumo && E.resumo.plano;
  if (!p) throw new Error("Nenhum plano aberto");
  const v = await modal("Salvar como", `<label>Nome da cópia<input name="rotulo" maxlength="16" value="${esc((p.rotulo + "_2").slice(0, 16))}"></label>
    <div class="pequeno-txt">Grava uma cópia deste plano com outro nome (rascunho, sem a aprovação) e passa a trabalhar nela.
    O plano ${esc(p.rotulo)} continua como está.</div>`, { ok: "Salvar cópia" });
  if (!v) return;
  const r = await api("POST", `/api/${E.sid}/plano/copiar`, { rotulo: v.rotulo, salvar: true }, "Salvando a cópia…");
  E.campoSel = null; atualizar(r); preencherPrescricao(r); await listarPlanos();
  aviso(`Cópia salva como ${v.rotulo}`, true);
}
async function trazerPlano(d) {
  // deixa o plano do item (da sessão, salvo ou automático) como o plano atual
  const atual = E.resumo && E.resumo.plano && E.resumo.plano.rotulo;
  if (d.plOrigem === "sessao") {
    if (d.plRot === atual) return;
    const r = await api("POST", `/api/${E.sid}/plano/trocar`, { rotulo: d.plRot }, "Trocando de plano…");
    E.campoSel = null; atualizar(r); preencherPrescricao(r);
  } else if (d.plOrigem === "salvo") abrirCaso(await api("POST", "/api/caso/abrir", { arquivo: d.plArq }, "Abrindo o plano…"));
  else abrirCaso(await api("POST", `/api/casos/${encodeURIComponent(d.plCaso)}/abrir`, { plano: d.plRot }, "Abrindo o plano…"));
}
function menuPlano(ev, d) {
  const atual = E.resumo && E.resumo.plano && E.resumo.plano.rotulo;
  const rasc = !d.plEstado || d.plEstado === "RASCUNHO";
  menuContexto(ev, [
    { t: "Abrir", off: d.plOrigem === "sessao" && d.plRot === atual, f: () => trazerPlano(d) },
    "-",
    { t: "Renomear…", off: !rasc, f: async () => {
      const v = await modal(`Renomear o plano ${d.plRot}`, `<label>Novo nome<input name="rotulo" maxlength="16" value="${esc(d.plRot)}"></label>
        <div class="pequeno-txt">Se o plano já estava salvo, o arquivo passa a ter o nome novo.</div>`, { ok: "Renomear" });
      if (!v || !v.rotulo.trim() || v.rotulo.trim() === d.plRot) return;
      await trazerPlano(d);
      const r = await api("POST", `/api/${E.sid}/plano/renomear`, { rotulo: v.rotulo.trim() }, "Renomeando…");
      atualizar(r); preencherPrescricao(r); await listarPlanos(); aviso(`Plano renomeado para ${v.rotulo.trim()}`, true);
    } },
    { t: "Ver histórico…", f: () => tentar(() => janelaHistorico({ plano: d.plRot, arquivo: d.plArq || "" }, `plano ${d.plRot}`)) },
    { t: "Copiar…", f: async () => {
      const v = await modal(`Copiar o plano ${d.plRot}`, `<label>Nome da cópia<input name="rotulo" maxlength="16" value="${esc((d.plRot + "_2").slice(0, 16))}"></label>
        <label class="linha"><input type="checkbox" name="salvar" checked> já salvar a cópia</label>
        <div class="pequeno-txt">A cópia é um rascunho com os mesmos campos, prescrição e opções (sem a aprovação).</div>`, { ok: "Copiar" });
      if (!v) return;
      await trazerPlano(d);
      const r = await api("POST", `/api/${E.sid}/plano/copiar`, { rotulo: v.rotulo, salvar: !!v.salvar }, "Copiando…");
      E.campoSel = null; atualizar(r); preencherPrescricao(r); await listarPlanos(); aviso(`Plano copiado como ${v.rotulo}`, true);
    } },
    "-",
    { t: rasc ? "Excluir…" : "Excluir (plano aprovado: desaprove antes)", off: !rasc || (d.plOrigem === "salvo" && !d.plChave) || d.plOrigem === "auto", f: async () => {
      const v = await modal(`Excluir o plano ${d.plRot}`, `<p class="pequeno-txt">O plano sai da lista e o arquivo salvo, se houver, vai para a lixeira
        da pasta de dados (recuperável). A ação fica na auditoria.</p><label>Senha<input name="senha" type="password"></label>`, { ok: "Excluir" });
      if (!v) return;
      if (d.plOrigem === "sessao") {
        const r = await api("POST", `/api/${E.sid}/plano/apagar`, { rotulo: d.plRot, senha: v.senha }, "Excluindo…");
        E.campoSel = null; atualizar(r); preencherPrescricao(r);
      } else await api("POST", "/api/planos/apagar", { chave: d.plChave, senha: v.senha }, "Excluindo…");
      await listarPlanos(); aviso(`Plano ${d.plRot} excluído`, true);
    } },
  ]);
}

// ---- apagar planos
async function apagarPlanoAtual() {
  const p = E.resumo && E.resumo.plano;
  if (!p) throw new Error("Nenhum plano aberto");
  if (p.estado !== "RASCUNHO") throw new Error("Plano aprovado: desaprove antes (fica na auditoria) e então apague");
  const v = await modal(`Apagar o plano ${p.rotulo}`, `<p>O plano sai desta sessão e o arquivo salvo, se houver, vai para a
    lixeira da pasta de dados (<code>planos/lixeira</code>), de onde pode ser recuperado. A ação fica na auditoria.</p>
    <label>Senha<input name="senha" type="password"></label>`, { ok: "Apagar" });
  const r = await api("POST", `/api/${E.sid}/plano/apagar`, { rotulo: p.rotulo, senha: v.senha }, "Apagando…");
  E.campoSel = null; E.objetivos = [];
  atualizar(r); preencherPrescricao(r); await listarPlanos();
  aviso(`Plano ${p.rotulo} apagado (arquivo na lixeira)`, true);
}

// ---- contorno por IA: instalação e estado
async function janelaIA() {
  let e = await api("GET", "/api/ia/instalacao");
  const estadoTxt = () => e.segmentacao.disponivel ? `<span class="ok">instalado</span> — ${esc(e.segmentacao.executavel)}`
    : `<span class="avisotxt">não instalado</span>`;
  const pr = modal("Segmentação automática de órgãos", `<p>Estado: <span id="ia-st">${estadoTxt()}</span></p>
    <p class="pequeno-txt">A rede roda neste computador (servidor do TPS), num ambiente Python próprio em <code>${esc(e.destino)}</code>.
    Precisa de internet uma vez (~2 GB)${e.plataforma === "win32" ? " e do Python 3.11–3.14 (recomendado 3.12) do python.org (marque “Add to PATH”)" : ""}.
    Com placa NVIDIA, a versão GPU segmenta em segundos; na CPU, 1–5 min por grupo de órgãos.</p>
    <label>Sua senha (físico/administrador)<input id="ia-senha" type="password"></label>
    <div class="botoes"><button id="b-ia-cpu" class="primario">Instalar (CPU)</button><button id="b-ia-gpu">Instalar (GPU NVIDIA)</button></div>
    <label>Ou usar uma instalação já existente (caminho do executável)
      <span class="linha-inline"><input id="ia-exe" placeholder="C:\\…\\segmentador.exe"><button id="b-ia-apontar" class="pequeno">Usar</button></span></label>
    <label>Rodar a segmentação na<select id="ia-disp">
      <option value="auto">automático (placa de vídeo NVIDIA se houver, senão CPU)</option>
      <option value="gpu">placa de vídeo (GPU NVIDIA / CUDA)</option><option value="cpu">CPU</option></select></label>
    <div class="pequeno-txt">O cálculo de dose roda sempre na CPU (todos os núcleos); a GPU só acelera a segmentação, se instalada a versão GPU.</div>
    <div class="pequeno-txt" id="ia-rodando"></div>
    <pre class="log" id="ia-log">${esc((e.log || []).join("\n")) || "—"}</pre>`, { ok: "Fechar", cancelar: false });
  $("#modal .caixa").classList.add("larga");
  const mostrar = () => {
    $("#ia-st").innerHTML = estadoTxt();
    $("#ia-log").textContent = (e.log || []).join("\n") || "—";
    $("#ia-log").scrollTop = 1e9;
    $("#ia-rodando").innerHTML = e.rodando ? `Instalando desde ${esc(e.inicio)}… (pode fechar esta janela; continua em segundo plano)`
      : (e.fim ? `Última instalação terminou em ${esc(e.fim)} (código ${e.codigo}${e.codigo === 0 ? ", ok" : ", veja o registro"})` : "");
    $("#b-ia-cpu").disabled = $("#b-ia-gpu").disabled = !!e.rodando;
  };
  const instalar = (gpu) => tentar(async () => {
    e = await api("POST", "/api/ia/instalar", { gpu, senha: $("#ia-senha").value }); mostrar();
  });
  $("#ia-disp").value = (e.segmentacao && e.segmentacao.dispositivo) || "auto";
  $("#ia-disp").onchange = () => tentar(async () => { await api("POST", "/api/ia/dispositivo", { dispositivo: $("#ia-disp").value }); aviso("Preferência gravada", true); });
  $("#b-ia-cpu").onclick = () => instalar(false);
  $("#b-ia-gpu").onclick = () => instalar(true);
  $("#b-ia-apontar").onclick = () => tentar(async () => {
    e = await api("POST", "/api/ia/apontar", { executavel: $("#ia-exe").value, senha: $("#ia-senha").value }); mostrar();
    aviso("Segmentação automática configurada", true);
  });
  mostrar();
  const t = setInterval(async () => { try { e = await api("GET", "/api/ia/instalacao"); if ($("#ia-log")) mostrar(); } catch (x) { /* ok */ } }, 3000);
  try { await pr; } finally {
    clearInterval(t); $("#modal .caixa").classList.remove("larga");
    E.info.ia = e.segmentacao; mostrarIA();
  }
}

// ---- layout: divisórias arrastáveis, troca de vistas, maximizar
function ligarLayout() {
  const lay = lerGuardado("tps_layout") || {};
  const main = $("main"), centro = $("#centro");
  for (const [k, v] of Object.entries(lay.vars || {})) (k.startsWith("--l-") ? main : k === "--doca" ? $("#meio") : centro).style.setProperty(k, v);
  if (lay.doca_recolhida) $("#doca").classList.add("recolhida");
  if (lay.slots) for (const [id, s] of Object.entries(lay.slots)) { const el = $("#" + id); if (el) el.dataset.slot = s; }
  if (lay.modo) centro.className = "lay-" + lay.modo;
  const salvar = () => {
    const vars = {};
    for (const k of ["--l-esq", "--l-dir"]) { const v = main.style.getPropertyValue(k); if (v) vars[k] = v; }
    for (const k of ["--c1", "--c2", "--c3", "--r1", "--r2"]) { const v = centro.style.getPropertyValue(k); if (v) vars[k] = v; }
    const vd = $("#meio").style.getPropertyValue("--doca"); if (vd) vars["--doca"] = vd;
    const slots = Object.fromEntries($$("#centro .vista").map(v => [v.id, v.dataset.slot]));
    guardar("tps_layout", { vars, slots, modo: (centro.className.match(/lay-(\w+)/) || [])[1] || "padrao",
      doca_recolhida: $("#doca").classList.contains("recolhida") });
  };
  E.salvarLayout = salvar;
  $$(".doca-aba").forEach(b => b.onclick = () => {
    $$(".doca-aba").forEach(x => x.classList.toggle("ativa", x === b));
    for (const k of ["campos", "feixes", "presc", "avisos"]) $("#doca-" + k).classList.toggle("oculto", b.dataset.doca !== k);
    $("#doca").classList.remove("recolhida"); salvar();
  });
  $("#doca-min").onclick = () => { $("#doca").classList.toggle("recolhida"); salvar(); setTimeout(desenharTudo, 30); };
  $$(".divisor").forEach(d => d.addEventListener("mousedown", (ev) => {
    ev.preventDefault();
    const tipo = d.dataset.div; d.classList.add("ativo"); document.body.classList.add("arrastando");
    const rm = main.getBoundingClientRect(), rc = centro.getBoundingClientRect();
    const mover = (e) => {
      if (tipo === "esq") main.style.setProperty("--l-esq", Math.max(230, Math.min(e.clientX - rm.left, rm.width * 0.6)) + "px");
      else if (tipo === "dir") main.style.setProperty("--l-dir", Math.max(230, Math.min(rm.right - e.clientX, rm.width * 0.6)) + "px");
      else if (tipo === "c1") centro.style.setProperty("--c1", Math.max(120, Math.min(e.clientX - rc.left - 4, rc.width - 140)) + "px");
      else if (tipo === "c2") {
        const c = $("#centro [data-slot=C]").getBoundingClientRect();
        centro.style.setProperty("--c2", Math.max(80, Math.min(e.clientX - c.left, rc.right - c.left - 90)) + "px");
        centro.style.setProperty("--c3", "1fr");
      } else if (tipo === "doca") {
        const rmeio = $("#meio").getBoundingClientRect();
        $("#meio").style.setProperty("--doca", Math.max(60, Math.min(rmeio.bottom - e.clientY, rmeio.height - 200)) + "px");
        $("#doca").classList.remove("recolhida");
      } else if (tipo === "r1") {
        centro.style.setProperty("--r1", Math.max(80, Math.min(e.clientY - rc.top - 4, rc.height - 90)) + "px");
        centro.style.setProperty("--r2", "1fr");
      }
    };
    const soltar = () => {
      d.classList.remove("ativo"); document.body.classList.remove("arrastando");
      window.removeEventListener("mousemove", mover); window.removeEventListener("mouseup", soltar); salvar(); desenharTudo();
    };
    window.addEventListener("mousemove", mover); window.addEventListener("mouseup", soltar);
  }));
  // arrastar o título de uma vista sobre outra troca as duas; duplo clique maximiza
  $$("#centro .vista").forEach(v => {
    const topo = v.querySelector(".vista-topo");
    topo.addEventListener("dblclick", (ev) => {
      if (ev.target.closest("select,input,button,label")) return;
      const max = !v.classList.contains("max");
      $$("#centro .vista").forEach(x => x.classList.remove("max"));
      v.classList.toggle("max", max); centro.classList.toggle("tem-max", max);
    });
    topo.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 || ev.target.closest("select,input,button,label")) return;
      ev.preventDefault();
      let alvo = null;
      const mover = (e) => {
        const el = document.elementFromPoint(e.clientX, e.clientY), w = el && el.closest("#centro .vista");
        alvo = w && w !== v ? w : null;
        $$("#centro .vista").forEach(x => x.classList.toggle("alvo-troca", x === alvo));
      };
      const soltar = () => {
        window.removeEventListener("mousemove", mover); window.removeEventListener("mouseup", soltar);
        $$("#centro .vista").forEach(x => x.classList.remove("alvo-troca"));
        if (alvo) { const s = v.dataset.slot; v.dataset.slot = alvo.dataset.slot; alvo.dataset.slot = s; salvar(); desenharTudo(); }
      };
      window.addEventListener("mousemove", mover); window.addEventListener("mouseup", soltar);
    });
  });
  // redesenha quando o tamanho de uma vista muda
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => {
      if (E.rafRedim) return;
      E.rafRedim = requestAnimationFrame(() => { E.rafRedim = null; if (E.resumo) desenharTudo(); });
    });
    $$("#centro .vista canvas").forEach(c => ro.observe(c));
  }
}
// ---- painéis laterais e de baixo: fixos, ou escondidos na borda (abrem ao passar o mouse e fecham ao sair)
const PAINEIS = { esq: { el: "#esquerda", abas: ".abas-esq .aba-e", barra: ".abas-esq", nome: "painel da esquerda" },
  dir: { el: "#direita", abas: ".abas-dir .aba-d", barra: ".abas-dir", nome: "painel da direita" },
  doca: { el: "#doca", abas: ".doca-topo .doca-aba", barra: ".doca-topo", nome: "painel de baixo" } };
function fixarPainel(k, fixo) {
  const P = PAINEIS[k], el = $(P.el);
  E.fixos = E.fixos || { esq: true, dir: true, doca: true };
  E.fixos[k] = !!fixo; guardar("tps_paineis_fixos", E.fixos);
  const cx = el.querySelector("label.fixar input"); if (cx) cx.checked = !!fixo;
  el.classList.toggle("auto", !fixo); el.classList.remove("aberto");
  if (k === "doca") { $("#meio").classList.toggle("auto-doca", !fixo); if (!fixo) el.classList.remove("recolhida"); }
  else $("main").classList.toggle("auto-" + k, !fixo);
  if (k !== "doca") {                                  // a tira com os nomes das abas
    let tira = el.querySelector(".tira");
    if (!tira) { tira = document.createElement("div"); tira.className = "tira"; el.prepend(tira); }
    tira.innerHTML = $$(P.abas).map((b, i) => `<button data-tira="${i}" class="${b.classList.contains("ativa") ? "ativa" : ""}">${esc(b.textContent.trim())}</button>`).join("");
    tira.querySelectorAll("button").forEach(b => b.onclick = () => { el.classList.add("aberto"); $$(P.abas)[+b.dataset.tira].click(); });
  }
  setTimeout(desenharTudo, 60);
}
function ligarPaineis() {
  E.fixos = Object.assign({ esq: true, dir: true, doca: true }, lerGuardado("tps_paineis_fixos") || {});
  for (const [k, P] of Object.entries(PAINEIS)) {
    const el = $(P.el), barra = $(P.barra);
    const lb = document.createElement("label"); lb.className = "fixar";
    lb.title = `marcado: o ${P.nome} fica sempre aberto. Desmarcado: ele se esconde na borda e abre quando o mouse passa por cima`;
    lb.innerHTML = `<input type="checkbox" checked> fixo`;
    if (k === "doca") barra.insertBefore(lb, $("#doca-min")); else barra.appendChild(lb);
    lb.querySelector("input").onchange = (ev) => { fixarPainel(k, ev.target.checked); if (!ev.target.checked) el.classList.add("aberto"); };
    let fecha = null;
    const abrir = () => { clearTimeout(fecha); if (el.classList.contains("auto") && !el.classList.contains("aberto")) { el.classList.add("aberto"); } };
    const fechar = () => {
      if (!el.classList.contains("auto")) return;
      clearTimeout(fecha);
      fecha = setTimeout(() => {
        const f = document.activeElement;                    // lista de um <select> aberta, digitando num campo: espera
        if (f && el.contains(f) && ["SELECT", "INPUT", "TEXTAREA"].includes(f.tagName) && f.type !== "checkbox" && f.type !== "radio" && f.type !== "range") { fechar(); return; }
        if (el.matches(":hover")) return;
        el.classList.remove("aberto");
      }, 450);
    };
    el.addEventListener("mouseenter", abrir); el.addEventListener("mouseleave", fechar);
    el.addEventListener("click", abrir, true);
    if (!E.fixos[k]) fixarPainel(k, false);
  }
  document.addEventListener("keydown", (ev) => { if (ev.key === "F9") { ev.preventDefault(); $("main").classList.toggle("sem-paineis"); setTimeout(desenharTudo, 40); } });
}
// ---- acesso pela rede: o TPS deste computador aberto no navegador dos outros
async function janelaRede() {
  const R = await api("GET", "/api/rede");
  const end = R.enderecos.length ? R.enderecos.map(e => `<code>${esc(e)}</code>`).join(" &nbsp; ") : "(nenhum endereço de rede encontrado neste computador)";
  const pv = modal("Acesso pela rede", `<p class="pequeno-txt">Com o acesso ligado, os outros computadores da rede abrem o TPS <b>no navegador</b> (Edge ou Chrome), pelo endereço
      deste computador. Cada pessoa entra com o seu usuário e a sua senha; os dados e os cálculos ficam neste computador, que precisa estar ligado com o TPS aberto.</p>
    <p>Agora: <b>${R.servindo_na_rede ? "ligado" : "desligado"}</b>${R.reiniciar ? ' <span class="avisotxt">(a mudança vale depois de fechar e abrir o TPS)</span>' : ""}<br>
      Endereço${R.enderecos.length > 1 ? "s" : ""} para os outros computadores: ${end}<br><span class="pequeno-txt">Computador: ${esc(R.computador)} · porta ${R.porta}</span>
      ${R.porta_trocada ? `<br><span class="avisotxt">A porta ${R.porta_configurada} estava ocupada (outro TPS aberto?) e este abriu na ${R.porta}: use o endereço acima, com :${R.porta}.</span>` : ""}</p>
    <div id="rede-fw" class="pequeno-txt">Verificando o firewall do Windows…</div>
    <label class="check"><input type="checkbox" name="ativo" ${R.configurado ? "checked" : ""}> aceitar outros computadores da rede</label>
    <div class="linha2"><label title="a porta do endereço; só mude se a 8770 estiver ocupada">Porta<input name="porta" type="number" min="1024" max="65535" value="${R.porta_configurada}"></label>
      <label>Sua senha (físico ou administrador)<input name="senha" type="password"></label></div>
    <p class="pequeno-txt"><b>Se o outro computador não abrir:</b> (1) confira acima se está "ligado" — depois de marcar, é preciso fechar e abrir o TPS;
      (2) no outro computador digite o endereço inteiro, com <code>http://</code> e a porta; (3) veja o aviso do firewall acima; (4) os dois precisam estar na mesma rede
      (teste <code>ping ${esc((R.enderecos[0] || "").replace(/^http:\/\/|:\d+$/g, "") || "endereço")}</code> no outro).</p>
    <p class="pequeno-txt">A conexão é HTTP dentro da rede da clínica, sem
      criptografia: não exponha este endereço para fora da rede. Pelo navegador, as pastas são as <b>deste</b> computador (o botão de escolher pasta não aparece: digite o caminho).
      A configuração inicial e esta tela só funcionam aqui, no computador do TPS.</p>`, { ok: "Gravar" });
  firewallDaRede(false);
  const v = await pv;
  if (!v) return;
  const r = await api("POST", "/api/rede", { ativo: !!v.ativo, porta: +v.porta || 8770, senha: v.senha });
  aviso(r.reiniciar ? `Acesso pela rede ${r.configurado ? "ligado" : "desligado"}: feche e abra o TPS para valer.` : "Acesso pela rede: sem mudança.", true);
}
async function firewallDaRede(liberar) {
  const el = $("#rede-fw"); if (!el) return;
  try {
    const r = await api(liberar ? "POST" : "GET", "/api/rede/firewall"), f = r.firewall;
    if (!$("#rede-fw")) return;
    if (!r.windows) { el.textContent = ""; return; }
    if (!f) { el.innerHTML = "Não foi possível consultar o firewall do Windows."; return; }
    const redes = f.redes.length ? `Rede deste computador no Windows: <b>${esc(f.redes.join(", "))}</b>. ` : "";
    el.innerHTML = f.liberado ? `${redes}Firewall: <b>liberado</b> para o TPS.`
      : `<span class="avisotxt">${redes}Firewall: <b>não liberado</b> — ${esc(f.problemas.join("; "))}.</span>
         <button type="button" class="b-mini" id="rede-fw-b">Liberar no firewall</button> <span>(o Windows vai pedir a confirmação de administrador)</span>`;
    const b = $("#rede-fw-b"); if (b) b.onclick = () => { el.textContent = "Aguardando a confirmação do Windows…"; firewallDaRede(true); };
  } catch (e) { if ($("#rede-fw")) el.textContent = "Firewall: " + e.message; }
}
async function janelaHistorico(q, titulo) {
  const H = await api("GET", `/api/${E.sid}/historico?` + Object.entries(q).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&"));
  const dt = (t) => esc(String(t || "").replace("T", " ").slice(0, 16));
  const quem = (x, rot) => `<div class="hist-res"><span>${rot}</span><b>${x ? esc(x.usuario || "—") : "—"}</b><span class="pequeno-txt">${x ? dt(x.quando) : ""}</span></div>`;
  await modal(`Histórico — ${esc(titulo)}`, `<div class="hist-topo">${quem(H.criado, H.tipo === "plano" ? "Criado por" : "Aberto pela 1ª vez por")}
      ${quem(H.ultima_edicao, "Última edição")}${quem(H.aprovado, H.tipo === "plano" ? "Aprovado por" : "Estruturas aprovadas por")}</div>
    ${H.itens.length ? `<div class="hist-lista"><table class="tabela"><thead><tr><th>Quando</th><th>Quem</th><th>O quê</th><th></th></tr></thead><tbody>
      ${H.itens.map(x => `<tr><td>${dt(x.quando)}</td><td>${esc(x.usuario)}</td><td>${esc(x.texto)}</td><td class="pequeno-txt">${esc(x.detalhe)}</td></tr>`).join("")}</tbody></table></div>`
      : '<p class="pequeno-txt">Nenhum registro na trilha de auditoria para este item.</p>'}
    <p class="pequeno-txt">${H.total} registro(s) da trilha de auditoria deste computador. Nos registros anteriores a esta versão, o plano de cada ação é deduzido pela sequência da sessão.</p>`,
    { cancelar: false, ok: "Fechar" });
}
function definirLayout(modo) {
  const main = $("main"), centro = $("#centro");
  $$("#centro .vista").forEach(x => x.classList.remove("max")); centro.classList.remove("tem-max");
  if (modo === "reset") {
    for (const k of ["--l-esq", "--l-dir"]) main.style.removeProperty(k);
    for (const k of ["--c1", "--c2", "--c3", "--r1", "--r2"]) centro.style.removeProperty(k);
    for (const [id, s] of [["v-axial", "A"], ["v-bev", "B"], ["v-coronal", "C"], ["v-sagital", "D"]]) $("#" + id).dataset.slot = s;
    main.classList.remove("sem-paineis");
    modo = "padrao";
  } else for (const k of ["--c1", "--c2", "--c3"]) centro.style.removeProperty(k);
  centro.className = "lay-" + modo;
  if (E.salvarLayout) E.salvarLayout();
  setTimeout(desenharTudo, 30);
}

window.addEventListener("error", (ev) => { try { aviso("Erro na tela: " + ev.message); } catch (x) { /* ok */ } });
iniciar().catch(e => aviso(e.message));

// ---- assistente com Claude: chave da API e modelo
async function janelaClaude() {
  let e = await api("GET", "/api/claude");
  const pr = modal("Assistente de IA", `<p>Estado: <span id="cl-st"></span></p>
    <p class="pequeno-txt">O assistente de objetivos e o copiloto usam um serviço de IA pela internet. Sai da clínica só um
    <b>resumo anônimo</b> calculado pelo TPS — nomes, volumes, distâncias e sobreposições das estruturas, a prescrição,
    a dose por estrutura se houver, e a descrição digitada (o nome e o ID do paciente são apagados). Nunca a TC, as
    imagens ou os contornos (a exceção é a opção de revisão dos contornos, abaixo, se você ligar). Cada consulta fica registrada na pasta <code>ia</code> dos dados (o que foi enviado e
    o que voltou). A chave fica na pasta de dados do servidor e não volta para a tela.</p>
    <label>Chave da API do serviço de IA<input id="cl-chave" type="password" placeholder="sk-ant-…  (vazio = manter a atual)"></label>
    <div class="linha2">
      <label>Modelo<select id="cl-modelo">${Object.entries(e.modelos).map(([k, t]) => `<option value="${k}" ${k === e.modelo ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></label>
      <label class="check"><input type="checkbox" id="cl-ativo" ${e.ativo || !e.configurado ? "checked" : ""}> usar a IA no assistente e no copiloto</label>
    </div>
    <label class="check"><input type="checkbox" id="cl-imagens" ${e.revisao_imagens ? "checked" : ""}> revisão dos contornos pela IA: enviar recortes da TC</label>
    <p class="pequeno-txt">Só para a <b>revisão dos delineamentos</b> depois da segmentação automática: com esta opção ligada, saem da clínica
    <b>recortes da TC em volta de cada órgão, com o contorno desenhado</b>, e os nomes das estruturas — sem nome, ID ou qualquer
    dado do cabeçalho. Desligada, a revisão é feita só por regras, no próprio computador. As imagens enviadas ficam guardadas
    na pasta <code>ia</code> dos dados.</p>
    <label>Sua senha (físico/administrador)<input id="cl-senha" type="password"></label>
    <div class="botoes"><button id="b-cl-salvar" class="primario">Salvar</button><button id="b-cl-testar">Testar a conexão</button>
      <button id="b-cl-apagar" class="perigo">Apagar a chave</button></div>
    <div id="cl-res" class="pequeno-txt"></div>`, { ok: "Fechar", cancelar: false });
  const mostrar = () => {
    $("#cl-st").innerHTML = e.configurado ? `<span class="ok">configurado</span> (chave …${esc(e.chave_final)}${e.da_variavel ? ", da variável de ambiente" : ""}) · ${esc(e.modelo)} · ${e.ativo ? "em uso" : "desligado"}`
      : `<span class="avisotxt">sem chave</span>`;
    $("#b-cl-testar").disabled = !e.configurado; $("#b-cl-apagar").disabled = !e.configurado || e.da_variavel;
  };
  mostrar();
  $("#b-cl-salvar").onclick = () => tentar(async () => {
    e = await api("POST", "/api/claude", { chave: $("#cl-chave").value, modelo: $("#cl-modelo").value, ativo: $("#cl-ativo").checked,
      revisao_imagens: $("#cl-imagens").checked, senha: $("#cl-senha").value });
    $("#cl-chave").value = ""; mostrar(); aviso("Assistente de IA configurado", true);
  });
  $("#b-cl-testar").onclick = () => tentar(async () => {
    $("#cl-res").textContent = "Testando…";
    try { const t = await api("POST", "/api/claude/testar", {}); $("#cl-res").innerHTML = `<span class="ok">Conectou</span>: ${esc(t.modelo)} respondeu "${esc(t.resposta)}" em ${t.tempo_s} s`; }
    catch (x) { $("#cl-res").innerHTML = `<span class="falha">${esc(x.message)}</span>`; }
  });
  $("#b-cl-apagar").onclick = () => tentar(async () => {
    e = await api("POST", "/api/claude", { apagar_chave: true, senha: $("#cl-senha").value }); mostrar();
  });
  $("#modal .caixa").classList.add("larga");
  try { await pr; } finally { $("#modal .caixa").classList.remove("larga"); E.claude = e; }
}

// ---- complexidade do plano e CQ só por cálculo
async function janelaCQ() {
  const r = await api("GET", `/api/${E.sid}/cq_calculo`);
  const linhas = r.itens.map(i => `<tr><td>${esc(i.nome)}</td><td>${i.valor == null ? "—" : f1(i.valor, 2) + " " + esc(i.unidade)}</td>` +
    `<td>${esc(i.limite)}</td><td class="${i.ok ? "ok" : "falha"}">${i.ok ? "✔" : "✘"}</td></tr>`).join("");
  $("#modal .caixa").classList.add("larga");
  try {
    await modal("Complexidade e CQ por cálculo", `<p><b class="${r.elegivel ? "ok" : "avisotxt"}">${r.elegivel ?
      "Dentro dos critérios para CQ só por cálculo independente" : "Fora dos critérios: CQ por medida antes do 1º tratamento"}</b></p>
      ${r.confirmado ? "" : `<p class="avisotxt pequeno-txt">Critérios da literatura, ainda não confirmados pela física da clínica
        (${esc(r.criterios_arquivo)}). A decisão de dispensar a medida é do protocolo da clínica.</p>`}
      <table><thead><tr><th>Critério</th><th>Plano</th><th>Limite</th><th></th></tr></thead><tbody>${linhas}</tbody></table>
      <p class="pequeno-txt">MCS: McNiven 2010 (1 = campo aberto). Conferência independente: a maior diferença entre o cálculo do
      TPS e a conferência de UM (inclui a composta dos arcos). Para mudar os limites, copie o arquivo para a pasta de dados.</p>`,
      { ok: "Fechar", cancelar: false });
  } finally { $("#modal .caixa").classList.remove("larga"); }
}

// ---- copiloto do plano (Claude com as ferramentas do TPS)
function abrirCopiloto() {
  $("#copiloto").classList.remove("oculto");
  setTimeout(() => $("#cp-txt").focus(), 30);
}
function cpMsg(html, cls) {
  const d = document.createElement("div"); d.className = "cp-msg " + cls; d.innerHTML = html;
  $("#cp-msgs").appendChild(d); $("#cp-msgs").scrollTop = $("#cp-msgs").scrollHeight; return d;
}
const AVAL = { aceitavel: "Aceitável", melhorar: "Pode melhorar", refazer: "Refazer" };
async function enviarCopiloto(texto, novo = false) {
  texto = (texto || "").trim();
  if (!texto) return;
  if (!E.sid) { aviso("Abra um caso primeiro"); return; }
  cpMsg(esc(texto), "cp-eu");
  $("#cp-txt").value = "";
  const t = acompanharProgresso();
  let r;
  novo = novo || !!E.cpNovo; E.cpNovo = false;
  try { r = await api("POST", `/api/${E.sid}/copiloto`, { texto, novo }, "Copiloto trabalhando…"); }
  catch (e) { cpMsg(`<span class="falha">${esc(e.message)}</span>`, "cp-ia"); return; }
  finally { clearInterval(t); }
  let h = esc(r.resposta || "(sem texto)");
  const pa = r.parecer;
  if (pa) h += `<div class="cp-parecer ${esc(pa.aval || "")}"><b>Parecer: ${esc(AVAL[pa.aval] || pa.aval || "")}</b> — ${esc(pa.resumo || "")}` +
    (pa.pontos && pa.pontos.length ? `<ul>${pa.pontos.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : "") +
    (pa.sugestoes && pa.sugestoes.length ? `<b>Sugestões</b><ol>${pa.sugestoes.map(x => `<li>${esc(x)}</li>`).join("")}</ol>` : "") + `</div>`;
  if (r.acoes && r.acoes.length) h += `<div class="cp-acoes">Alterações feitas: ${r.acoes.length} (no histórico do plano) — use Desfazer para voltar.</div>`;
  cpMsg(h, "cp-ia");
  if (r.resumo) { atualizar(r.resumo); if (typeof desenharTudo === "function") desenharTudo(); }
  if (r.acoes && r.acoes.length && E.resumo && E.resumo.plano && E.resumo.plano.objetivos_imrt) { /* objetivos novos vêm no próximo listar */ }
}
document.addEventListener("DOMContentLoaded", () => {
  if (!$("#copiloto")) return;
  $("#cp-fechar").onclick = () => $("#copiloto").classList.add("oculto");
  { const cp = $("#copiloto"); cp.dataset.guardar = "1"; restaurarJanela(cp); arrastavel(cp, cp.querySelector(".cp-topo"));
    new ResizeObserver(() => { if (!cp.classList.contains("oculto")) guardarJanela(cp); }).observe(cp); }
  $("#cp-enviar").onclick = () => enviarCopiloto($("#cp-txt").value);
  $("#cp-txt").onkeydown = (ev) => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); enviarCopiloto($("#cp-txt").value); } };
  $("#cp-novo").onclick = () => { $("#cp-msgs").innerHTML = ""; E.cpNovo = true; cpMsg("Conversa nova.", "cp-ia"); };
  $("#cp-desf").onclick = () => tentar(async () => { const r = await api("POST", `/api/${E.sid}/copiloto/desfazer`, undefined, "Desfazendo…");
    atualizar(r); if (typeof desenharTudo === "function") desenharTudo(); cpMsg("Plano de volta ao estado anterior ao último pedido.", "cp-ia"); });
  $$("#copiloto [data-cp]").forEach(b => b.onclick = () => enviarCopiloto(b.dataset.cp));
  document.addEventListener("keydown", (ev) => { if (ev.ctrlKey && (ev.key === "k" || ev.key === "K")) { ev.preventDefault(); abrirCopiloto(); } });
});

// ---- fusão com outra TC (rígida/deformável)
function mostrarFusao(r) {
  const q = r.qualidade, reg = r.registro;
  $("#fu-info").innerHTML = !r.carregada ? "Sem TC secundária." :
    `${esc(r.pasta.split(/[\\/]/).pop())}: ${r.cortes} cortes, ${r.voxel_mm.join(" × ")} mm` + (r.mesmo_referencial ? " · mesmo referencial" : "") +
    (reg ? `<br>Registro ${reg.deformavel ? "deformável" : "rígido"}: rotação ${reg.rotacao_graus.join("/")}°, translação ${reg.translacao_mm.join("/")} mm` +
      (reg.deformavel ? ` · deslocamento médio ${reg.metricas.desloc_medio_mm} mm (máx. ${reg.metricas.desloc_max_mm}) · jacobiano ${reg.metricas.jacobiano_min}–${reg.metricas.jacobiano_max}` : "") : "") +
    (q ? `<br>Correlação ${q.antes.ncc} → <b>${q.depois.ncc}</b> · erro médio ${q.antes.mae_hu} → <b>${q.depois.mae_hu}</b> HU` : "") +
    ((r.avisos || []).length ? `<br><span class="falha">${r.avisos.map(esc).join("<br>")}</span>` : "");
  $("#fu-est").innerHTML = (r.estruturas || []).map(n => `<option>${esc(n)}</option>`).join("");
}
function recarregarFusao() { E.fusaoV = (E.fusaoV || 0) + 1; E.ultImg = {}; carregarCortes(); }
document.addEventListener("DOMContentLoaded", () => {
  if (!$("#sec-fusao")) return;
  E.fusaoAlfa = 0.5;
  $("#b-fu-carregar").onclick = () => tentar(async () => {
    mostrarFusao(await api("POST", `/api/${E.sid}/fusao/carregar`, { pasta: $("#fu-pasta").value.trim() }, "Lendo a TC secundária…"));
    recarregarFusao();
  });
  $("#b-fu-reg").onclick = () => tentar(async () => {
    const t = acompanharProgresso();
    try { mostrarFusao(await api("POST", `/api/${E.sid}/fusao/registrar`, { modo: $("#fu-modo").value, sigma_campo_mm: +$("#fu-sigma").value },
      "Registrando as TCs (pode levar 1–3 min)…")); } finally { clearInterval(t); }
    if (!$("#fu-ver").value) $("#fu-ver").value = "xadrez";
    E.fusaoVer = $("#fu-ver").value; recarregarFusao();
  });
  $("#fu-ver").onchange = () => { E.fusaoVer = $("#fu-ver").value; recarregarFusao(); };
  $("#fu-alfa").onchange = () => { E.fusaoAlfa = +$("#fu-alfa").value; if (E.fusaoVer === "mistura") recarregarFusao(); };
  $("#b-fu-prop").onclick = () => tentar(async () => {
    const nomes = Array.from($("#fu-est").selectedOptions).map(o => o.value);
    const r = await api("POST", `/api/${E.sid}/fusao/propagar`, { nomes }, "Propagando estruturas…");
    atualizar(r.resumo); if (typeof desenharTudo === "function") desenharTudo();
    aviso(`${r.propagadas.length} estrutura(s) propagada(s): ` + r.propagadas.map(p => `${p.nome} (${p.volume_secundaria_cc} → ${p.volume_principal_cc} cm³)`).join(", ") +
      ((r.avisos || []).length ? " · " + r.avisos.join("; ") : "") + " — revise os contornos.", true);
  });
});

// ---- automação: casos recebidos, configuração e aprovação das estruturas
function mostrarAprovEst(r) {
  if (!$("#est-aprov-txt")) return;
  const ca = r && r.caso_auto, ap = (r && r.estruturas_aprovadas) || (ca && ca.estruturas_aprovadas);
  $("#est-aprov-txt").innerHTML = ap ? `<span class="ok">Estruturas aprovadas</span> por ${esc(ap.por)} em ${esc((ap.quando || "").replace("T", " ").slice(0, 16))}`
    : (ca ? `Caso ${esc(ca.id)} · ${esc(ca.estado || "")}` : "");
  $("#b-est-aprovar").disabled = !(r && r.tipo === "ct") || !!ap;
  $("#b-est-desaprovar").classList.toggle("oculto", !ap);
  if ($("#b-aprovar-est-topo")) {
    $("#b-aprovar-est-topo").disabled = !(r && r.tipo === "ct");
    $("#b-aprovar-est-topo").classList.toggle("feito", !!ap);
    $("#b-aprovar-est-topo").textContent = ap ? "✔ Estruturas aprovadas" : "✔ Estruturas";
  }
}
async function desaprovarEstruturas() {
  const v = await modal("Desaprovar estruturas", `<p>As estruturas voltam a poder ser alteradas e apagadas. Fica registrado quem desaprovou,
    quando e o motivo (o RTSTRUCT aprovado é guardado no caso). Depois de alterar, aprove de novo.</p>
    <label>Motivo<input name="motivo" maxlength="300" placeholder="ex.: corrigir reto nos cortes inferiores"></label>
    <label>Sua senha (médico/físico)<input name="senha" type="password"></label>`, { ok: "Desaprovar" });
  if (!v) return;
  if (!v.motivo.trim()) throw new Error("Informe o motivo");
  const r = await api("POST", `/api/${E.sid}/estruturas/desaprovar`, { senha: v.senha, motivo: v.motivo.trim() }, "Desaprovando…");
  atualizar(r.resumo); aviso("Estruturas desaprovadas: já podem ser alteradas", true);
}
async function aprovarEstruturas() {
  const ptvs = ((E.resumo && E.resumo.estruturas) || []).map(e => e.nome).filter(n => /^PTV.*@\s*\d+/i.test(n));
  const v = await modal("Aprovar estruturas", `<p>${ptvs.length ? `Alvos com prescrição: <b>${ptvs.map(esc).join(", ")}</b>`
    : `<span class="avisotxt">Nenhum PTV com a prescrição no nome</span> (ex.: <code>PTVPelve45@25</code> = 45 Gy em 25 frações): o plano automático não será disparado.`}</p>
    <p class="pequeno-txt">Grava o RTSTRUCT aprovado no caso. Com o plano automático ligado (Ferramentas › Automação), um plano por grupo de PTVs
    é feito em segundo plano, com o nome do PTV, e fica aguardando o físico em Arquivo › Casos recebidos.</p>
    <label>Sua senha (médico/físico)<input name="senha" type="password"></label>`, { ok: "Aprovar" });
  const r = await api("POST", `/api/${E.sid}/estruturas/aprovar`, { senha: v.senha }, "Aprovando as estruturas…");
  atualizar(r.resumo);
  aviso(r.plano_na_fila ? `Estruturas aprovadas. Plano automático na fila (${r.ptvs.map(p => p.nome).join(", ")}): acompanhe em ⏳ Tarefas.` : (r.aviso || "Estruturas aprovadas."), !r.aviso);
  atualizarTarefas();
}
// ---- pacientes, TC repetida, fechar, plano automático na sessão, tarefas em segundo plano
async function carregarTC(r, enviada) {
  if (!r.ja_existe) return abrirCaso(r);
  const n = (r.casos || []).length, planos = (r.casos || []).flatMap(c => c.planos || []);
  let escolha = null;
  const pr = modal("Paciente já está no sistema", `<p><b>${esc(r.paciente || "")}</b> <span class="pequeno-txt">${esc(r.paciente_id || "")}</span> já tem
    ${n} TC${n === 1 ? "" : "s"} no sistema${planos.length ? ` e ${planos.length} plano(s): ${planos.map(esc).join(", ")}` : ""}.
    ${r.mesma_serie ? `<br><span class="avisotxt">Esta mesma série de TC já foi carregada (caso ${esc(r.mesma_serie)}).</span>` : ""}</p>
    <div class="botoes"><button id="tc-existente" class="primario">Abrir o que já existe</button>
      <button id="tc-nova">Carregar como outra TC deste paciente</button></div>
    <p class="pequeno-txt">Como outra TC, ela fica no mesmo paciente (Pacientes…), junto com as TCs e os planos anteriores.</p>`, { ok: "Cancelar", cancelar: false });
  const fechar = () => $("#modal-ok").click();
  $("#tc-existente").onclick = () => { escolha = "existente"; fechar(); };
  $("#tc-nova").onclick = () => { escolha = "nova"; fechar(); };
  await pr;
  if (escolha === "existente") {
    const cid = r.mesma_serie || (r.casos[0] || {}).id;
    return abrirCaso(await api("POST", `/api/casos/${encodeURIComponent(cid)}/abrir`, { voxel_mm: voxelPadrao() }, "Abrindo o paciente…"));
  }
  if (escolha === "nova") return abrirCaso(await api("POST", "/api/caso/ct",
    { pasta: r.pasta, registrar: true, confirmado: true, mover: !!enviada, voxel_mm: voxelPadrao() }, "Lendo CT e estruturas…"));
}
async function fecharPaciente() {
  if (!E.sid) return;
  await modal("Fechar paciente", `<p>Fechar ${esc((E.resumo && E.resumo.paciente && E.resumo.paciente.nome) || "o paciente")}?</p>
    <p class="pequeno-txt">O que não foi salvo (💾 Salvar) se perde. Planos salvos e TCs continuam em Pacientes….</p>`, { ok: "Fechar paciente" });
  try { await api("DELETE", `/api/${E.sid}`); } catch (e) { /* a sessão já tinha saído */ }
  location.reload();
}
async function janelaPacientes() {
  // 1º passo: só a lista de pacientes (ID e nome). 2º passo: o que abrir daquele paciente (TC ou plano).
  const lista = await api("GET", "/api/pacientes");
  const data = (t) => esc(String(t || "").replace("T", " ").slice(0, 16));
  const dtc = (d) => /^\d{8}$/.test(d || "") ? d.slice(6) + "/" + d.slice(4, 6) + "/" + d.slice(0, 4) : (d || "");
  const linhas = lista.map((p, k) => `<tr class="pac-linha" data-k="${k}" data-pac="${esc((p.nome + " " + p.id).toLowerCase())}">
    <td>${esc(p.id || "sem ID")}</td><td><b>${esc(p.nome || "(sem nome)")}</b></td><td class="pequeno-txt">${data(p.atualizado)}</td></tr>`).join("");
  const pr = modal("Pacientes", `<div id="pac-lista"><div class="linha-inline"><input id="pac-busca" placeholder="buscar por nome ou ID">
      <button id="pac-nova" class="pequeno" title="carregar uma TC nova (pasta com CT e RTSTRUCT)">＋ Carregar nova TC…</button></div>
    ${lista.length ? `<table class="tabela-casos tabela-pac"><thead><tr><th>ID</th><th>Nome</th><th>Última alteração</th></tr></thead><tbody>${linhas}</tbody></table>`
      : "<p>Nenhum paciente ainda. Carregue uma TC (pasta com CT e RTSTRUCT).</p>"}</div><div id="pac-itens" class="oculto"></div>`, { ok: "Fechar", cancelar: false });
  const fechar = () => { $("#modal-ok").click(); };
  $("#pac-busca").oninput = () => { const q = $("#pac-busca").value.trim().toLowerCase();
    $$("#modal-corpo tr[data-pac]").forEach(tr => tr.classList.toggle("oculto", !!q && !tr.dataset.pac.includes(q))); };
  $("#pac-nova").onclick = () => { fechar(); abaEsquerda("caso"); $(".aba[data-aba=ct]").click(); };
  const itens = (p) => {
    const tcs = p.tcs.map(t => `<div class="pac-item"><button data-abrir-caso="${esc(t.caso)}" title="abre a imagem com as estruturas mais recentes, sem plano">Abrir TC de ${esc(dtc(t.data_tc) || "data desconhecida")}</button>
        <span class="pequeno-txt">${t.cortes ? t.cortes + " cortes · " : ""}${esc(t.estado || "")}${t.estruturas_aprovadas ? " · estruturas aprovadas" : ""}</span>
        <button class="pequeno perigo" data-apagar-tc="${esc(t.caso)}" title="tira esta TC do sistema, com as estruturas e os planos dela (vai para a lixeira; pede a senha)">Apagar TC…</button></div>`).join("");
    const planos = p.tcs.flatMap(t => t.planos.map(x => `<div class="pac-item"><button data-abrir-plano="${esc(t.caso)}" data-plano="${esc(x.rotulo)}" ${x.arquivo ? "" : "disabled"}>${esc(x.rotulo)}</button>
        <span class="pequeno-txt">automático · ${esc(x.tecnica || "")} · ${esc(x.estado || "")} · TC de ${esc(dtc(t.data_tc))}</span></div>`))
      .concat(p.planos_salvos.map(x => `<div class="pac-item"><button data-abrir-salvo="${esc(x.arquivo)}">${esc(x.rotulo)}</button>
        <span class="pequeno-txt">${esc(x.estado || "")} · salvo em ${data(x.atualizado)}</span></div>`)).join("");
    $("#pac-itens").innerHTML = `<div class="linha-inline"><button id="pac-voltar" class="pequeno">← Pacientes</button>
        <b>${esc(p.nome || "(sem nome)")}</b> <span class="pequeno-txt">ID ${esc(p.id || "—")}</span>
        <button id="pac-apagar" class="pequeno perigo" style="margin-left:auto" title="apaga todas as TCs e todos os planos deste paciente (vai para a lixeira; pede a senha)">Apagar paciente…</button></div>
      <h4>Imagens</h4>${tcs || '<p class="pequeno-txt">sem TC no sistema</p>'}
      <h4>Planos</h4>${planos || '<p class="pequeno-txt">nenhum plano ainda</p>'}`;
    $("#pac-lista").classList.add("oculto"); $("#pac-itens").classList.remove("oculto");
    $("#pac-voltar").onclick = () => { $("#pac-itens").classList.add("oculto"); $("#pac-lista").classList.remove("oculto"); };
    const apagar = (titulo, texto, url, corpo) => tentar(async () => {
      fechar();                                             // o pedido de senha usa a mesma janela
      const v = await modal(titulo, `<p>${texto}</p><p class="pequeno-txt">Vai tudo para a lixeira da pasta de dados (recuperável à mão). Planos aprovados
        impedem a exclusão: desaprove antes. Se os arquivos continuarem na pasta de entrada, a automação não os traz de volta sozinha.</p>
        <label>Senha<input name="senha" type="password"></label>`, { ok: "Apagar" });
      const r = await api("POST", url, { ...corpo, senha: v.senha }, "Apagando…");
      aviso(`Apagado: ${r.casos.length} TC(s) e ${r.planos.length} plano(s) salvo(s) (na lixeira)`, true);
      await listarPlanos(); janelaPacientes();
    });
    $("#pac-apagar").onclick = () => apagar("Apagar paciente", `Apagar <b>${esc(p.nome || p.id)}</b> (ID ${esc(p.id || "—")}): ${p.tcs.length} TC(s) e todos os planos dele?`,
      "/api/pacientes/apagar", { id: p.id, nome: p.nome });
    $$("#pac-itens [data-apagar-tc]").forEach(b => b.onclick = () => { const t = p.tcs.find(x => x.caso === b.dataset.apagarTc);
      apagar("Apagar TC", `Apagar a TC de ${esc(dtc(t.data_tc) || "data desconhecida")} de <b>${esc(p.nome || p.id)}</b>, com as estruturas e ${t.planos.length} plano(s) automático(s)?`,
        `/api/casos/${encodeURIComponent(t.caso)}/apagar`, {}); });
    $$("#pac-itens [data-abrir-caso]").forEach(b => b.onclick = () => tentar(async () => {
      const r = await api("POST", `/api/casos/${encodeURIComponent(b.dataset.abrirCaso)}/abrir`, { voxel_mm: voxelPadrao() }, "Abrindo a TC…"); fechar(); await abrirCaso(r); }));
    $$("#pac-itens [data-abrir-plano]").forEach(b => b.onclick = () => tentar(async () => {
      const r = await api("POST", `/api/casos/${encodeURIComponent(b.dataset.abrirPlano)}/abrir`, { plano: b.dataset.plano }, "Abrindo o plano…"); fechar(); await abrirCaso(r); }));
    $$("#pac-itens [data-abrir-salvo]").forEach(b => b.onclick = () => tentar(async () => {
      const r = await api("POST", "/api/caso/abrir", { arquivo: b.dataset.abrirSalvo }, "Abrindo o plano…"); fechar(); await abrirCaso(r); }));
  };
  $$("#modal-corpo tr.pac-linha").forEach(tr => tr.onclick = () => itens(lista[+tr.dataset.k]));
  await pr;
}
async function planoAutomatico(tec) {
  const r = E.resumo;
  if (!r || r.tipo !== "ct") throw new Error("Abra um paciente (TC com estruturas)");
  const ests = (r.estruturas || []).filter(e => !/^(EXTERNAL|BOLUS)$/i.test(e.tipo) && e.volume_cc > 0);
  const rx = r.plano && r.plano.prescricao;
  const noNome = (n) => { const m = /@\s*(\d+)\s*$/.exec(n), d = /(\d+(?:[.,]\d+)?)\s*(?:c?gy)?\s*@/i.exec(n);
    return m && d ? { dose: +d[1].replace(",", ".") >= 100 ? +d[1] / 100 : +d[1].replace(",", "."), fx: +m[1] } : null; };
  const padrao = (rx && rx.estrutura_alvo) || (ests.find(e => /^PTV.*@/i.test(e.nome)) || ests.find(e => /^PTV/i.test(e.nome)) || ests[0] || {}).nome;
  const pn = noNome(padrao || "") || {};
  const usados = new Set((r.planos_sessao || []).map(p => p.rotulo).concat(r.plano ? [r.plano.rotulo] : []));
  const nomeLivre = (b) => { let n = b.slice(0, 16); for (let k = 2; usados.has(n) && k < 99; k++) n = `${b.slice(0, 13)}_${k}`; return n; };
  const pr = modal(`Planejar ${tec} automático`, `<p class="pequeno-txt">${tec === "3D" ? "Aplica o modelo do sítio e faz até 3 tentativas (subcampos em todos os campos, proteção dos órgãos que passarem do limite)."
      : "Cria o arco, os objetivos do sítio e otimiza (método padrão), com até 3 tentativas."} Não depende da aprovação das estruturas. O plano entra nesta sessão como rascunho, com a dose, para você avaliar.</p>
    <label>Alvo<select name="alvo">${ests.map(e => `<option ${e.nome === padrao ? "selected" : ""}>${esc(e.nome)}</option>`).join("")}</select></label>
    <div class="linha2"><label>Dose total (Gy)<input name="dose" type="number" step="0.1" value="${(rx && rx.dose_total_gy) || pn.dose || 50}"></label>
      <label>Frações<input name="fx" type="number" step="1" value="${(rx && rx.fracoes) || pn.fx || 25}"></label></div>
    <label>Nome do plano<input name="rotulo" maxlength="16" value="${esc(nomeLivre((padrao || "PLANO").slice(0, 13) + "_" + (tec === "3D" ? "3D" : "VM")))}"></label>
    <label>Sítio<select name="sitio"><option value="">automático (pelo nome do alvo e do exame)</option>
      ${["prostata", "reto", "pelve_ginecologica", "mama", "pulmao", "esofago", "encefalo", "cabeca_pescoco"].map(x => `<option>${x}</option>`).join("")}</select></label>
    ${tec === "3D" ? "" : `<label>Em mama, se não der para poupar os dois, poupar mais<select name="prioridade">
      <option value="mama_contra">a mama contralateral</option><option value="pulmao">o pulmão do lado tratado</option></select>
      <span class="pequeno-txt">Só vale para VMAT de mama. O plano tenta poupar os dois; a escolha decide qual cede primeiro.</span></label>`}`, { ok: "Planejar" });
  let nomeMexido = false; $("#modal-corpo [name=rotulo]").oninput = () => { nomeMexido = true; };
  $("#modal-corpo [name=alvo]").addEventListener("change", (ev) => { if (!nomeMexido) $("#modal-corpo [name=rotulo]").value = nomeLivre(ev.target.value.slice(0, 13) + "_" + (tec === "3D" ? "3D" : "VM")); });
  $("#modal-corpo [name=alvo]").onchange = (ev) => { const q = noNome(ev.target.value); if (q) { $("#modal-corpo [name=dose]").value = q.dose; $("#modal-corpo [name=fx]").value = q.fx; } };
  const v = await pr;
  if (!v) return;
  if (!(+v.dose > 0) || !(+v.fx > 0)) throw new Error("Informe a dose e as frações");
  if (!v.rotulo.trim()) throw new Error("Dê um nome ao plano");
  if (usados.has(v.rotulo.trim())) throw new Error(`Já existe um plano chamado ${v.rotulo.trim()}: escolha outro nome`);
  const t = acompanharProgresso();
  let res;
  try { res = await api("POST", `/api/${E.sid}/plano_automatico`, { tecnica: tec, alvo: v.alvo, dose_total: +v.dose, fracoes: +v.fx, sitio: v.sitio || null, rotulo: v.rotulo.trim(), prioridade: v.prioridade || null },
    `Plano ${tec} automático (pode levar vários minutos)…`); } finally { clearInterval(t); }
  E.campoSel = null; E.dvh = null; E.sobre = {};
  atualizar(res.resumo); preencherPrescricao(E.resumo); desenharTudo(); abaEsquerda("campos");
  const h = (res.tentativas || []).filter(x => x.penalidade != null);
  aviso(`Plano ${res.rotulo} pronto (sítio ${res.sitio}; tentativa ${res.escolhida || 1} de ${h.length || 1}). Avalie antes de aprovar.`, true);
}
const TAREFA = { contornar: "Contorno automático", planejar: "Plano automático" };
async function atualizarTarefas() {
  if (!E.token) return;
  try {
    const t = await fetch("/api/tarefas", { headers: { "X-Token": E.token } }).then(x => x.ok ? x.json() : null);
    if (!t) return;
    const n = (t.atual ? 1 : 0) + (t.fila || []).length;
    $("#b-tarefas").textContent = n ? `⏳ Tarefas (${n})` : "⏳ Tarefas";
    $("#b-tarefas").classList.toggle("feito", !!n);
    return t;
  } catch (e) { /* servidor ocupado: tenta de novo depois */ }
}
async function janelaTarefas() {
  const corpo = (t) => {
    const a = t.atual, quem = (x) => `${esc(x.paciente || "")} <span class="pequeno-txt">${esc(x.paciente_id || "")} · ${esc(x.caso || "")}</span>`;
    return `<h4>Em andamento</h4>${a ? `<div class="tarefa"><b>${TAREFA[a.tipo] || esc(a.tipo)}</b>${a.detalhe ? ` (${esc(a.detalhe)})` : ""} — ${quem(a)}
        <div class="pequeno-txt">desde ${esc(String(a.inicio || "").slice(11, 16))}${a.progresso ? " · " + esc(a.progresso) : ""}</div>
        <button class="pequeno perigo" id="tf-cancelar" ${a.cancelando ? "disabled" : ""}>${a.cancelando ? "Cancelando…" : "Cancelar"}</button></div>` : '<p class="pequeno-txt">Nada rodando em segundo plano.</p>'}
      <h4>Na fila (${t.fila.length})</h4>${t.fila.map(f => `<div class="tarefa">${TAREFA[f.tipo] || esc(f.tipo)}${f.opcoes && f.opcoes.tecnicas ? ` (${f.opcoes.tecnicas.map(esc).join(", ")})` : ""} — ${quem(f)}
        <button class="pequeno" data-tf-caso="${esc(f.caso)}" data-tf-tipo="${esc(f.tipo)}">Tirar da fila</button></div>`).join("") || '<p class="pequeno-txt">Fila vazia.</p>'}
      ${t.ultimo_erro ? `<p class="avisotxt">Último erro: ${esc(t.ultimo_erro)}</p>` : ""}
      <details><summary>Registro</summary><pre class="pequeno-txt">${(t.log || []).slice().reverse().map(esc).join("\n")}</pre></details>`;
  };
  const ligar = () => {
    if ($("#tf-cancelar")) $("#tf-cancelar").onclick = () => tentar(async () => { desenhar(await api("POST", "/api/tarefas/cancelar", { atual: true })); aviso("Cancelamento pedido: a tarefa para na próxima etapa", true); });
    $$("#modal-corpo [data-tf-caso]").forEach(b => b.onclick = () => tentar(async () => desenhar(await api("POST", "/api/tarefas/cancelar", { caso: b.dataset.tfCaso, tipo: b.dataset.tfTipo }))));
  };
  const desenhar = (t) => { const ab = $("#modal-corpo details") && $("#modal-corpo details").open; $("#modal-corpo").innerHTML = corpo(t); if (ab) $("#modal-corpo details").open = true; ligar(); };
  const pr = modal("Tarefas em segundo plano", corpo(await api("GET", "/api/tarefas")), { ok: "Fechar", cancelar: false });
  ligar();
  const tm = setInterval(async () => { const t = await atualizarTarefas(); if (t && !$("#modal").classList.contains("oculto") && $("#modal-titulo").textContent === "Tarefas em segundo plano") desenhar(t); }, 3000);
  try { await pr; } finally { clearInterval(tm); }
}
async function janelaCombinar() {
  // Como no Monaco: escolhe as estruturas à esquerda, soma / subtrai / intercepta para a lista da direita (na ordem),
  // dá a margem de cada uma e cria. A janela fica aberta para criar outras em seguida.
  if (!E.sid || !E.resumo || !E.resumo.ct) throw new Error("Abra um paciente primeiro");
  const DIRS = [["superior", "Superior"], ["inferior", "Inferior"], ["esquerda", "Esquerda"], ["direita", "Direita"], ["anterior", "Anterior"], ["posterior", "Posterior"]];
  const SINAL = { add: ["+", "#4caf50", "soma"], sub: ["−", "#ef5350", "subtrai"], int: ["∩", "#42a5f5", "intercepta"] };
  let itens = [], sel = -1;
  const pr = modal("Nova estrutura — combinar", `<div class="comb">
    <div class="comb-topo"><label>Nome da estrutura nova<input id="cb-nome" list="cb-nomes" placeholder="ex.: _BEXIGA EVAL"><datalist id="cb-nomes"></datalist></label>
      <label class="check" title="refaz uma estrutura derivada que já existe com esse nome"><input type="checkbox" id="cb-subst"> substituir se já existir</label></div>
    <div class="comb-meio">
      <div class="comb-col"><div class="pequeno-txt">Estruturas (Ctrl ou Shift para várias)</div><select id="cb-lista" multiple size="13"></select></div>
      <div class="comb-botoes"><button id="cb-add" title="soma ao resultado">＋ Somar</button><button id="cb-sub" title="tira do resultado">− Subtrair</button>
        <button id="cb-int" title="fica só o que está nas duas">∩ Interseção</button><hr><button id="cb-rem">Remover</button><button id="cb-limpar">Limpar</button>
        <button id="cb-cima" title="a ordem importa: as operações são feitas de cima para baixo">▲</button><button id="cb-baixo">▼</button></div>
      <div class="comb-col"><div class="pequeno-txt">Operações, na ordem (clique para dar a margem)</div><div id="cb-itens" class="comb-itens"></div>
        <fieldset id="cb-margem"><legend>Margem da estrutura selecionada (mm; negativa contrai)</legend>
          <label class="check"><input type="checkbox" id="cb-uni" checked> margem uniforme</label>
          <div class="comb-dirs">${DIRS.map(([k, n]) => `<label>${n}<input type="number" data-cb="${k}" value="0" step="0.5" min="-50" max="50"></label>`).join("")}</div>
          <button id="cb-todas" class="pequeno" title="copia esta margem para todas as estruturas da lista">Aplicar a todas</button></fieldset></div>
    </div>
    <div class="comb-pe"><label class="check" title="tira o que sair do corpo, deixando essa distância da pele"><input type="checkbox" id="cb-pele"> recortar na superfície do paciente, a</label>
      <input id="cb-pele-mm" type="number" value="0" min="0" max="20" step="0.5" style="width:70px"> mm da pele
      <button id="cb-criar" class="primario" style="margin-left:auto">Criar</button></div>
    <div id="cb-msg" class="pequeno-txt"></div></div>`, { ok: "Fechar", cancelar: false });
  $("#modal .caixa").classList.add("larga");
  const nomes = () => (E.resumo.estruturas || []).map(e => e.nome);
  const lista = () => { $("#cb-lista").innerHTML = nomes().map(n => `<option>${esc(n)}</option>`).join(""); $("#cb-nomes").innerHTML = nomes().map(n => `<option value="${esc(n)}">`).join(""); };
  const txtM = (m) => { const v = DIRS.map(([k]) => +m[k] || 0); return v.every(x => x === v[0]) ? (v[0] ? ` · margem ${v[0]} mm` : "") : ` · margens ${v.join("/")} mm`; };
  const desenhar = () => {
    $("#cb-itens").innerHTML = itens.map((it, k) => `<div class="comb-item ${k === sel ? "sel" : ""}" data-k="${k}"><b style="color:${SINAL[it.op][1]}">${SINAL[it.op][0]}</b> ${esc(it.estrutura)}<span class="pequeno-txt">${txtM(it.margens)}</span></div>`).join("")
      || `<div class="pequeno-txt" style="padding:8px">Escolha estruturas à esquerda e clique em Somar.</div>`;
    $$("#cb-itens [data-k]").forEach(d => d.onclick = () => { sel = +d.dataset.k; desenhar(); });
    const it = itens[sel];
    $("#cb-margem").disabled = !it;
    if (it) { const v = DIRS.map(([k]) => +it.margens[k] || 0); $("#cb-uni").checked = v.every(x => x === v[0]);
      $$("[data-cb]").forEach(i => { i.value = it.margens[i.dataset.cb] || 0; i.disabled = $("#cb-uni").checked && i.dataset.cb !== "superior"; }); }
  };
  const por = (op) => { const es = [...$("#cb-lista").selectedOptions].map(o => o.value);
    if (!es.length) { $("#cb-msg").textContent = "Escolha uma ou mais estruturas na lista da esquerda."; return; }
    for (const n of es) itens.push({ estrutura: n, op: itens.length ? op : "add", margens: Object.fromEntries(DIRS.map(([k]) => [k, 0])) });
    if (!itens.length || (op !== "add" && itens.length === es.length)) $("#cb-msg").textContent = "A primeira da lista é sempre somada.";
    sel = itens.length - 1; desenhar(); };
  $("#cb-add").onclick = () => por("add"); $("#cb-sub").onclick = () => por("sub"); $("#cb-int").onclick = () => por("int");
  $("#cb-rem").onclick = () => { if (sel >= 0) { itens.splice(sel, 1); if (itens[0]) itens[0].op = "add"; sel = Math.min(sel, itens.length - 1); desenhar(); } };
  $("#cb-limpar").onclick = () => { itens = []; sel = -1; desenhar(); };
  const mover = (d) => { const j = sel + d; if (sel < 0 || j < 0 || j >= itens.length) return; [itens[sel], itens[j]] = [itens[j], itens[sel]]; if (itens[0].op !== "add") { $("#cb-msg").textContent = "A primeira da lista é sempre somada."; itens[0].op = "add"; } sel = j; desenhar(); };
  $("#cb-cima").onclick = () => mover(-1); $("#cb-baixo").onclick = () => mover(1);
  const lerM = () => { const it = itens[sel]; if (!it) return;
    if ($("#cb-uni").checked) { const v = +$('[data-cb="superior"]').value || 0; DIRS.forEach(([k]) => it.margens[k] = v); }
    else $$("[data-cb]").forEach(i => it.margens[i.dataset.cb] = +i.value || 0);
    desenhar(); };
  $$("[data-cb]").forEach(i => i.onchange = lerM); $("#cb-uni").onchange = lerM;
  $("#cb-todas").onclick = () => { const it = itens[sel]; if (it) { itens.forEach(o => o.margens = { ...it.margens }); desenhar(); } };
  $("#cb-criar").onclick = () => tentar(async () => {
    const nome = $("#cb-nome").value.trim();
    if (!nome) throw new Error("Dê um nome à estrutura nova");
    if (!itens.length) throw new Error("A lista de operações está vazia");
    const r = await api("POST", `/api/${E.sid}/estrutura`, { nome, operacao: "composta", itens, substituir: $("#cb-subst").checked,
      recortar_pele_mm: $("#cb-pele").checked ? (+$("#cb-pele-mm").value || 0) : null }, "Criando estrutura…");
    atualizar(r); lista();
    const e = (r.estruturas || []).find(x => x.nome === nome);
    $("#cb-msg").textContent = `Criada: ${nome}${e && e.volume_cc != null ? ` (${e.volume_cc} cm³)` : ""}. Pode montar a próxima.`;
    $("#cb-nome").value = "";
  });
  lista(); desenhar();
  try { await pr; } finally { $("#modal .caixa").classList.remove("larga"); }
}
async function janelaCasos(aba) {
  // Duas listas de trabalho: "Recebidos" (chegaram pela automação e ninguém abriu ainda) e "Em andamento" (já
  // importados: em que fase estão). Com um plano aprovado o caso sai daqui e fica só em Pacientes.
  const todos = await api("GET", "/api/casos");
  const rec = todos.filter(c => c.lista === "recebidos"), and = todos.filter(c => c.lista === "andamento");
  aba = aba || (rec.length || !and.length ? "recebidos" : "andamento");
  const lista = aba === "recebidos" ? rec : and;
  const quando = (t) => esc(String(t || "").replace("T", " ").slice(0, 16));
  const linhas = lista.map(c => `<tr><td>${esc(c.paciente || "")}<div class="pequeno-txt">${esc(c.paciente_id || "")} · ${esc(c.id)}</div></td>
    <td><b>${esc(c.estado || "")}</b>${c.sitio ? `<div class="pequeno-txt">sítio: ${esc(c.sitio)}</div>` : ""}
      <div class="pequeno-txt">${aba === "andamento" && c.importado ? `importado por ${esc(c.importado.por || "")} em ${quando(c.importado.quando)} · ` : ""}atualizado ${quando(c.atualizado)}</div></td>
    <td>${(c.ptvs || []).map(esc).join("<br>")}</td>
    <td>${(c.planos || []).map(p => `<div><button class="pequeno" data-abrir-plano="${esc(c.id)}" data-plano="${esc(p.rotulo)}" ${p.arquivo ? "" : "disabled"}>${esc(p.rotulo)}</button>
      <span class="pequeno-txt">${esc(p.tecnica || "")} · ${esc(p.estado || "")}${p.hi != null ? ` · HI ${p.hi}` : ""}${p.v95 != null ? ` · V95 ${p.v95}%` : ""}${(p.tentativas || []).length ? ` · tentativa ${p.escolhida || "?"}/${p.tentativas.length}` : ""}${p.parecer && p.parecer.aval ? ` · IA: ${esc(AVAL[p.parecer.aval] || p.parecer.aval)}` : ""}</span>
      ${p.parecer && p.parecer.resumo ? `<div class="pequeno-txt">${esc(p.parecer.resumo)}</div>` : ""}</div>`).join("")}</td>
    <td><button class="pequeno ${aba === "recebidos" ? "primario" : ""}" data-abrir-caso="${esc(c.id)}" title="abre a TC com as estruturas mais recentes${aba === "recebidos" ? "; o caso passa para Em andamento" : ""}">${aba === "recebidos" ? "Importar (abrir TC)" : "Abrir TC"}</button>
      <button class="pequeno" data-etapa="contornar" data-caso="${esc(c.id)}" title="refaz o contorno automático">Recontornar</button>
      <button class="pequeno" data-etapa="planejar" data-caso="${esc(c.id)}" title="faz os planos que faltam">Planejar</button>
      <button class="pequeno" data-etapa="planejar" data-tec="3D" data-caso="${esc(c.id)}" title="faz (ou refaz) só o plano 3D automático, em segundo plano">3D auto</button>
      <button class="pequeno" data-etapa="planejar" data-tec="VMAT" data-caso="${esc(c.id)}" title="faz (ou refaz) só o plano VMAT automático, em segundo plano">VMAT auto</button></td></tr>`).join("");
  const vazio = aba === "recebidos"
    ? `<p>Nenhum caso esperando importação. As TCs que chegam pela automação (pasta de entrada ou receptor DICOM) aparecem aqui até alguém abrir.</p>`
    : `<p>Nenhum caso em andamento. Um caso entra aqui quando é importado e sai quando um plano é aprovado (continua em Pacientes).</p>`;
  const pr = modal("Casos", `<div class="abas-casos"><button class="pequeno ${aba === "recebidos" ? "ligado" : ""}" data-aba-casos="recebidos">Recebidos (${rec.length})</button>
      <button class="pequeno ${aba === "andamento" ? "ligado" : ""}" data-aba-casos="andamento">Em andamento (${and.length})</button>
      <span class="pequeno-txt">plano aprovado: o caso sai destas listas e fica em Pacientes</span></div>
    ${lista.length ? `<table class="tabela-casos"><thead><tr><th>Paciente</th><th>${aba === "andamento" ? "Fase" : "Estado"}</th><th>PTVs</th><th>Planos</th><th></th></tr></thead>
    <tbody>${linhas}</tbody></table>` : vazio}`, { ok: "Fechar", cancelar: false });
  $("#modal .caixa").classList.add("larga");
  const fechar = () => { $("#modal-ok").click(); };
  let outra = null;
  $$("[data-aba-casos]").forEach(b => b.onclick = () => { outra = b.dataset.abaCasos; fechar(); });
  $$("[data-abrir-caso]").forEach(b => b.onclick = () => tentar(async () => {
    const r = await api("POST", `/api/casos/${encodeURIComponent(b.dataset.abrirCaso)}/abrir`, { voxel_mm: voxelPadrao() }, "Abrindo o caso…"); fechar(); await abrirCaso(r); }));
  $$("[data-abrir-plano]").forEach(b => b.onclick = () => tentar(async () => {
    const r = await api("POST", `/api/casos/${encodeURIComponent(b.dataset.abrirPlano)}/abrir`, { plano: b.dataset.plano }, "Abrindo o plano…"); fechar(); await abrirCaso(r); }));
  $$("[data-etapa]").forEach(b => b.onclick = () => tentar(async () => {
    await api("POST", `/api/casos/${encodeURIComponent(b.dataset.caso)}/${b.dataset.etapa}`, b.dataset.tec ? { tecnicas: [b.dataset.tec], forcar: true } : {});
    aviso("Na fila: acompanhe em ⏳ Tarefas", true); atualizarTarefas(); }));
  try { await pr; } finally { $("#modal .caixa").classList.remove("larga"); }
  if (outra) return janelaCasos(outra);
}
async function janelaAutomacao() {
  const e = await api("GET", "/api/automacao"), c = e.config, pl = c.plano, ts = pl.tecnica_por_sitio || {};
  const opT = (v) => ["3D", "IMRT", "VMAT"].map(t => `<option ${t === v ? "selected" : ""}>${t}</option>`).join("");
  const sitios = ["mama", "encefalo", "prostata", "reto", "pelve_ginecologica", "pulmao", "esofago", "cabeca_pescoco"];
  const maqs = ((E.info && E.info.maquinas) || []).map(m => `<option value="${esc(m.id)}" ${m.id === pl.maquina ? "selected" : ""}>${esc(m.nome)}</option>`).join("");
  const pr = modal("Automação", `<p class="pequeno-txt">TC chega → BODY e órgãos automáticos → o médico desenha os PTVs com a prescrição no nome
    (<code>PTVPelve45@25</code>) e aprova → plano pronto para o físico (nada é aprovado nem exportado sozinho).
    Estado: ${e.rodando ? '<span class="ok">ligada</span>' : "desligada"}${e.atual ? ` · trabalhando: ${esc(e.atual)}` : ""}${e.fila ? ` · fila ${e.fila}` : ""}</p>
    <label class="check"><input type="checkbox" id="au-ativo" ${c.ativo ? "checked" : ""}> Ligar a automação</label>
    <label>Pasta de entrada (onde as TCs chegam)<input id="au-pasta" value="${esc(c.pasta_entrada || "")}" placeholder="C:\\TPS\\entrada"></label>
    <div class="linha2"><label>Esperar sem arquivos novos (s)<input id="au-estab" type="number" value="${c.estabilizar_s}"></label>
      <label>Olhar a pasta a cada (s)<input id="au-int" type="number" value="${c.intervalo_s}"></label></div>
    <div class="linha2"><label class="check"><input type="checkbox" id="au-rec" ${c.receptor_dicom.ativo ? "checked" : ""}> Receptor DICOM do TPS</label>
      <label>Porta<input id="au-porta" type="number" value="${c.receptor_dicom.porta}"></label><label>AE<input id="au-ae" value="${esc(c.receptor_dicom.ae)}"></label></div>
    <h3>Contorno automático</h3>
    <div class="linha2"><label class="check"><input type="checkbox" id="au-cont" ${c.contorno.ativo ? "checked" : ""}> Contornar ao receber</label>
      <label class="check"><input type="checkbox" id="au-ia" ${c.contorno.ia ? "checked" : ""}> Órgãos por segmentação automática</label>
      <label>Suavizar (mm)<input id="au-suave" type="number" step="0.5" value="${c.contorno.suavizar_mm}"></label></div>
    <h3>Plano automático</h3>
    <div class="linha2"><label class="check"><input type="checkbox" id="au-plano" ${pl.ativo ? "checked" : ""}> Fazer o plano</label>
      <label>Gatilho<select id="au-gat"><option value="aprovacao" ${pl.gatilho === "aprovacao" ? "selected" : ""}>aprovação das estruturas</option>
        <option value="ptv" ${pl.gatilho === "ptv" ? "selected" : ""}>PTV com prescrição no nome</option></select></label></div>
    <div class="linha2"><label>Máquina<select id="au-maq">${maqs}</select></label><label>Técnica padrão<select id="au-tec">${opT(pl.tecnica_padrao)}</select></label>
      <label>Objetivos<select id="au-motor"><option value="auto" ${pl.motor === "auto" ? "selected" : ""}>IA (cai nas regras)</option>
        <option value="regras" ${pl.motor === "regras" ? "selected" : ""}>Regras</option><option value="claude" ${pl.motor === "claude" ? "selected" : ""}>Só IA</option></select></label>
      <label>Planejar como<select id="au-perfil">${["tps", "monaco", "eclipse"].map(x => `<option ${x === pl.perfil ? "selected" : ""}>${x}</option>`).join("")}</select></label></div>
    <div class="linha2"><span>Fazer um plano de cada:</span>${["3D", "IMRT", "VMAT"].map(t => `<label class="check"><input type="checkbox" data-var="${t}"
      ${(pl.variantes || []).includes(t) ? "checked" : ""}> ${t}</label>`).join("")}
      <label title="1ª tentativa simples; as seguintes corrigem cobertura, ponto quente e órgãos que passaram do limite; fica a melhor">Tentativas<select id="au-tent">
        ${[1, 2, 3].map(n => `<option ${n === (pl.tentativas || 3) ? "selected" : ""}>${n}</option>`).join("")}</select></label></div>
    <div class="pequeno-txt">Sem nenhuma marcada: uma técnica só, pela tabela por sítio abaixo. Mama: tangentes (3D) ou arcos parciais (VMAT); PTV de FSC/axila no mesmo grupo recebe campo AP direto (e PA se precisar), com junção mono-isocêntrica.</div>
    <div class="linha2">${sitios.map(st => `<label>${st.replace("_", " ")}<select data-sit="${st}"><option value="">padrão</option>${opT(ts[st] || "")}</select></label>`).join("")}</div>
    <label class="check"><input type="checkbox" id="au-parecer" ${pl.parecer_claude ? "checked" : ""}> Parecer da IA no plano pronto (só avalia)</label>
    <label>Sua senha (físico/administrador)<input id="au-senha" type="password"></label>
    <pre class="log">${esc((e.log || []).join("\n")) || "—"}</pre>`, { ok: "Salvar" });
  $("#modal .caixa").classList.add("larga");
  $$("#modal [data-sit] option[value='']").forEach(o => { if (!ts[o.parentElement.dataset.sit]) o.selected = true; });
  try { await pr; } catch (x) { $("#modal .caixa").classList.remove("larga"); return; }
  $("#modal .caixa").classList.remove("larga");
  const por = {}; $$("#modal [data-sit]").forEach(sel => { if (sel.value) por[sel.dataset.sit] = sel.value; });
  const corpo = { senha: $("#au-senha").value, ativo: $("#au-ativo").checked, pasta_entrada: $("#au-pasta").value.trim(),
    estabilizar_s: +$("#au-estab").value, intervalo_s: +$("#au-int").value,
    receptor_dicom: { ativo: $("#au-rec").checked, porta: +$("#au-porta").value, ae: $("#au-ae").value },
    contorno: { ativo: $("#au-cont").checked, ia: $("#au-ia").checked, suavizar_mm: +$("#au-suave").value },
    plano: { ativo: $("#au-plano").checked, gatilho: $("#au-gat").value, maquina: $("#au-maq").value, tecnica_padrao: $("#au-tec").value,
      motor: $("#au-motor").value, perfil: $("#au-perfil").value, parecer_claude: $("#au-parecer").checked, tecnica_por_sitio: por,
      variantes: $$("#modal [data-var]").filter(x => x.checked).map(x => x.dataset.var), tentativas: +$("#au-tent").value } };
  await api("POST", "/api/automacao", corpo, "Salvando…");
  aviso(corpo.ativo ? "Automação ligada" : "Configuração salva", true);
}
document.addEventListener("DOMContentLoaded", () => {
  if ($("#b-est-aprovar")) $("#b-est-aprovar").onclick = () => tentar(aprovarEstruturas);
  if ($("#b-aprovar-est-topo")) $("#b-aprovar-est-topo").onclick = () => tentar(() =>
    (E.resumo && E.resumo.estruturas_aprovadas) ? desaprovarEstruturas() : aprovarEstruturas());
  if ($("#b-est-desaprovar")) $("#b-est-desaprovar").onclick = () => tentar(desaprovarEstruturas);
  if ($("#t-wash-topo")) $("#t-wash-topo").onchange = () => { $("#t-wash").checked = $("#t-wash-topo").checked; desenharTudo(); };
});

// ---- BODY automático com VOI (caixa de busca): a borda posterior corta o colchão/mesa; suavização tira o zigue-zague
async function janelaBody(nome) {
  const lim = { limiar: -350 };
  E.voi = await api("POST", `/api/${E.sid}/contorno/corpo_voi`, lim, "Procurando o corpo…");
  desenharTudo();
  const n = (k, i) => `<input type="number" step="1" data-voi="${k}${i}" value="${E.voi[k][i]}">`;
  const pr = modal("BODY automático — VOI", `<p class="pequeno-txt">A caixa amarela (VOI) limita onde o corpo é procurado.
    Ajuste a borda <b>posterior</b> (y máx.) para cortar o colchão/mesa; os cortes continuam navegáveis com a janela aberta.</p>
    <div class="linha2"><label>x mín. (D)${n("x", 0)}</label><label>x máx. (E)${n("x", 1)}</label></div>
    <div class="linha2"><label>y mín. (anterior)${n("y", 0)}</label><label>y máx. (posterior — mesa)${n("y", 1)}</label></div>
    <div class="linha2"><label>z mín. (inferior)${n("z", 0)}</label><label>z máx. (superior)${n("z", 1)}</label></div>
    <div class="linha2"><label>Limiar (HU)<input name="limiar" type="number" value="-350" step="10"></label>
      <label>Suavizar (mm)<input name="suavizar_mm" type="number" value="2" min="0" max="6" step="0.5"></label>
      <label>Nome<input name="nome" value="${esc(nome)}"></label></div>`, { ok: "Contornar" });
  $("#modal").classList.add("lado");
  $$("[data-voi]").forEach(i => i.oninput = () => { const k = i.dataset.voi; E.voi[k[0]][+k[1]] = +i.value; desenharTudo(); });
  let v;
  try { v = await pr; } finally { $("#modal").classList.remove("lado"); }
  const voi = E.voi; E.voi = null;
  try {
    const r = await api("POST", `/api/${E.sid}/contorno/corpo`, { nome: v.nome || "BODY", limiar: +v.limiar, voi, suavizar_mm: +v.suavizar_mm },
      "Contornando o corpo…");
    atualizar(r); aviso(`${v.nome || "BODY"} criado em todos os cortes do VOI — revise`, true);
  } finally { desenharTudo(); }
}

// ------------------------------------------------------------------ visualizador: zoom, pan, régua, cursor de HU, menu
function zoomVista(v, f, ev) {
  E.vz = E.vz || {};
  const Z = E.vz[v] = E.vz[v] || { z: 1, ph: 0, pv: 0 };
  const r = $(`#v-${v} canvas`).getBoundingClientRect();
  const p = ev ? [ev.clientX - r.left, ev.clientY - r.top] : [r.width / 2, r.height / 2];
  const antes = transf(v, r.width, r.height).mm(...p);
  Z.z = Math.max(0.5, Math.min(16, Z.z * f));
  const depois = transf(v, r.width, r.height).mm(...p);
  Z.ph += antes[0] - depois[0]; Z.pv += antes[1] - depois[1];
  desenharCorte(v);
}
function zoomZero(v) {
  E.vz = E.vz || {};
  for (const k of v ? [v] : Object.keys(VISTAS)) E.vz[k] = { z: 1, ph: 0, pv: 0 };
  for (const k of v ? [v] : Object.keys(VISTAS)) desenharCorte(k);
}
function centralizarEm(v, hv) {                         // põe o ponto (h, v em mm) no centro da vista
  E.vz = E.vz || {};
  const Z = E.vz[v] = E.vz[v] || { z: 1, ph: 0, pv: 0 };
  const V = VISTAS[v], eh = eixo(V.h), ev = eixo(V.v);
  Z.ph = hv[0] - (eh.a + eh.b) / 2; Z.pv = hv[1] - (ev.a + ev.b) / 2;
  desenharCorte(v);
}
function mmDoEvento(v, ev) {
  const r = $(`#v-${v} canvas`).getBoundingClientRect();
  return transf(v, r.width, r.height).mm(ev.clientX - r.left, ev.clientY - r.top);
}
function xyzDoEvento(v, ev) {
  const [a, b] = mmDoEvento(v, ev), V = VISTAS[v], k = { x: 0, y: 1, z: 2 }, c = [0, 0, 0];
  c[k[V.h]] = a; c[k[V.v]] = b; c[k[EIXO_IDX[v]]] = posDoIdx(v, E.idx[v]);
  return c.map(x => Math.round(x * 10) / 10);
}
function maximizarVista(v) {
  const el = $(`#v-${v}`), centro = $("#centro"), max = !el.classList.contains("max");
  $$("#centro .vista").forEach(x => x.classList.remove("max"));
  el.classList.toggle("max", max); centro.classList.toggle("tem-max", max);
  setTimeout(desenharTudo, 30);
}
function modoVista(m) {
  E.modoVista = E.modoVista === m ? null : m;
  $("#b-regua").classList.toggle("ligado", E.modoVista === "regua");
  for (const v of Object.keys(VISTAS)) {
    const cv = $(`#v-${v} canvas`);
    cv.classList.toggle("mao", E.modoVista === "pan"); cv.classList.toggle("mira", E.modoVista === "regua");
  }
}
function alternarCursorHU(lig) {
  E.cursorHU = lig ?? !E.cursorHU;
  $("#b-hu").classList.toggle("ligado", E.cursorHU);
  if (!E.cursorHU) $$("#centro .vista").forEach(x => x.classList.remove("com-leitura"));
}
function desenharRegua(g, T, vista) {
  const R = E.regua;
  if (!R || R.vista !== vista) return;
  const [x0, y0] = T.px(...R.a), [x1, y1] = T.px(...R.b), d = Math.hypot(R.b[0] - R.a[0], R.b[1] - R.a[1]);
  const outro = R.idx !== E.idx[vista];
  g.save(); g.strokeStyle = outro ? "rgba(255,170,0,.45)" : "#ffaa00"; g.lineWidth = 1.6;
  g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke();
  for (const [x, y] of [[x0, y0], [x1, y1]]) { g.beginPath(); g.arc(x, y, 3, 0, 2 * Math.PI); g.stroke(); }
  const txt = `${d.toFixed(1)} mm` + (outro ? " (outro corte)" : "");
  g.font = "bold 12px system-ui"; const tw = g.measureText(txt).width, mx = (x0 + x1) / 2 + 8, my = (y0 + y1) / 2 - 8;
  g.fillStyle = "rgba(0,0,0,.65)"; g.fillRect(mx - 3, my - 12, tw + 6, 16);
  g.fillStyle = "#ffaa00"; g.fillText(txt, mx, my); g.restore();
}
function leituraDiv(v) {
  let d = $(`#v-${v} .leitura`);
  if (!d) { d = document.createElement("div"); d.className = "leitura"; $(`#v-${v}`).appendChild(d); }
  return d;
}
async function lerCursor(v, xyz) {
  if (E.cursorOcupado) { E.cursorFila = [v, xyz]; return; }
  E.cursorOcupado = true;
  try {
    const r = await api("GET", `/api/${E.sid}/ponto?x=${xyz[0]}&y=${xyz[1]}&z=${xyz[2]}`);
    const el = $(`#v-${v}`); el.classList.add("com-leitura");
    const p = [];
    if (r.hu != null) p.push(`HU ${Math.round(r.hu)}`);
    if (r.densidade != null) p.push(`ρe ${(+r.densidade).toFixed(3)}`);
    if (r.dose_gy != null) p.push(`${(+r.dose_gy).toFixed(2)} Gy` + (r.dose_pct != null ? ` (${(+r.dose_pct).toFixed(1)}%)` : ""));
    if (!p.length) p.push("fora do CT");
    leituraDiv(v).textContent = `${p.join(" · ")}   [${xyz.map(c => (c / 10).toFixed(1)).join(", ")} cm]`;
  } catch (e) { /* leitura opcional */ }
  E.cursorOcupado = false;
  if (E.cursorFila) { const [a, b] = E.cursorFila; E.cursorFila = null; if (E.cursorHU) lerCursor(a, b); }
}
async function medirAqui(xyz) {
  const r = await api("GET", `/api/${E.sid}/ponto?x=${xyz[0]}&y=${xyz[1]}&z=${xyz[2]}`);
  aviso(`(${xyz.map(c => (c / 10).toFixed(1)).join(", ")}) cm: HU ${r.hu != null ? Math.round(r.hu) : "—"}, ρe ${r.densidade != null ? (+r.densidade).toFixed(3) : "—"}` +
    (r.dose_gy != null ? `, dose ${(+r.dose_gy).toFixed(2)} Gy` : ""));
}
function menuContexto(ev, itens) {
  let m = $("#menu-ctx");
  if (!m) {
    m = document.createElement("div"); m.id = "menu-ctx"; document.body.appendChild(m);
    document.addEventListener("mousedown", (e) => { if (!e.target.closest("#menu-ctx")) m.classList.remove("aberto"); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") m.classList.remove("aberto"); });
  }
  m.innerHTML = "";
  for (const it of itens) {
    if (it === "-") { m.appendChild(document.createElement("hr")); continue; }
    const b = document.createElement("button");
    b.innerHTML = `<span class="${it.marcado ? "marcado" : ""}">${esc(it.t)}</span>${it.k ? `<kbd>${esc(it.k)}</kbd>` : ""}`;
    b.disabled = !!it.off;
    b.onclick = () => { m.classList.remove("aberto"); tentar(async () => it.f()); };
    m.appendChild(b);
  }
  m.classList.add("aberto");
  const r = m.getBoundingClientRect();
  m.style.left = Math.min(ev.clientX, window.innerWidth - r.width - 6) + "px";
  m.style.top = Math.min(ev.clientY, window.innerHeight - r.height - 6) + "px";
}
function menuVista(v, ev) {
  if (!E.resumo || !E.resumo.ct) return;
  const xyz = xyzDoEvento(v, ev), hv = mmDoEvento(v, ev), Z = (E.vz && E.vz[v]) || { z: 1 };
  const temPlano = !!(E.resumo.plano), max = $(`#v-${v}`).classList.contains("max");
  menuContexto(ev, [
    { t: "Aproximar (zoom +)", k: "Ctrl+roda", f: () => zoomVista(v, 1.4, ev) },
    { t: "Afastar (zoom −)", k: "Ctrl+roda", f: () => zoomVista(v, 1 / 1.4, ev) },
    { t: `Restaurar zoom (${Math.round(Z.z * 100)}%)`, f: () => zoomZero(v) },
    { t: "Restaurar todas as vistas", f: () => zoomZero() },
    { t: "Centralizar aqui", f: () => centralizarEm(v, hv) },
    { t: "Mover (pan)", k: "Shift+arrastar", marcado: E.modoVista === "pan", f: () => modoVista("pan") },
    { t: max ? "Restaurar layout" : "Maximizar esta vista", k: "duplo clique no título", f: () => maximizarVista(v) },
    "-",
    { t: "Cruz aqui (3 vistas)", f: () => { irPara(xyz); doseCruz(); } },
    { t: "Ir para o isocentro", off: !E.resumo.isocentro, f: () => irParaIso() },
    { t: "Régua", marcado: E.modoVista === "regua", f: () => modoVista("regua") },
    { t: "Apagar régua", off: !E.regua, f: () => { E.regua = null; desenharTudo(); } },
    { t: "Cursor de HU / densidade / dose", marcado: !!E.cursorHU, f: () => alternarCursorHU() },
    { t: "HU e densidade deste ponto", f: () => medirAqui(xyz) },
    "-",
    { t: "Isocentro do plano aqui", off: !temPlano, f: () => isocentroEm(xyz) },
    { t: "Referência (marcas / BB) aqui", f: () => referenciaEm(xyz) },
  ]);
}
function irParaIso() {
  const iso = E.resumo && E.resumo.isocentro;
  if (!iso) throw new Error("Sem isocentro: crie o plano");
  irPara(iso); doseCruz();
  for (const v of Object.keys(VISTAS)) { const Z = E.vz && E.vz[v]; if (Z && Z.z > 1) { const V = VISTAS[v], k = { x: 0, y: 1, z: 2 }; centralizarEm(v, [iso[k[V.h]], iso[k[V.v]]]); } }
}
async function isocentroEm(xyz) {
  if (!confirm(`Mover o isocentro do plano para (${xyz.map(c => (c / 10).toFixed(1)).join(", ")}) cm?\nCampos conformados são refeitos; a dose precisa ser recalculada.`)) return;
  atualizar(await api("POST", `/api/${E.sid}/isocentro`, { xyz }, "Movendo o isocentro…"));
}
async function referenciaEm(xyz) {
  const r = await api("POST", `/api/${E.sid}/referencia`, { xyz });
  atualizar(r.resumo); mostrarDeslocamentos();
}
function ligarVisualizador() {
  for (const v of Object.keys(VISTAS)) {
    const cv = $(`#v-${v} canvas`);
    cv.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 || !E.resumo || !E.resumo.ct) return;
      const pan = ev.shiftKey || E.modoVista === "pan", reg = !pan && E.modoVista === "regua";
      if (!pan && !reg && (ev.ctrlKey || ev.metaKey) && !(v === "axial" && contornoAtivo())) {
        // Ctrl+arrastar: brilho e contraste (horizontal = janela, vertical = nível), como o botão direito
        ev.preventDefault(); ev.stopImmediatePropagation();
        const ini = { x: ev.clientX, y: ev.clientY, j: E.wl.janela, n: E.wl.nivel };
        const mover = (e) => aplicarWL(Math.max(1, ini.j + (e.clientX - ini.x) * 4), ini.n + (e.clientY - ini.y) * 2);
        const soltar = (e) => { window.removeEventListener("mousemove", mover); window.removeEventListener("mouseup", soltar);
          if (Math.hypot(e.clientX - ini.x, e.clientY - ini.y) > 3) E.semClique = true; };
        window.addEventListener("mousemove", mover); window.addEventListener("mouseup", soltar);
        return;
      }
      const L = !pan && !reg && !(v === "axial" && contornoAtivo()) ? linhaRefPerto(v, ev) : null;
      if (L) {                                  // arrastar a linha: o outro corte acompanha
        ev.preventDefault(); ev.stopImmediatePropagation();
        let pend = false;
        const mover = (e) => {
          const mm = mmDoEvento(v, e), i = idxDaPos(L.outra, L.horizontal ? mm[1] : mm[0]);
          if (i === E.idx[L.outra]) return;
          E.idx[L.outra] = i; desenharCorte(v);
          if (!pend) { pend = true; requestAnimationFrame(() => { pend = false; carregarCorte(L.outra); }); }
        };
        const soltar = () => { window.removeEventListener("mousemove", mover); window.removeEventListener("mouseup", soltar); E.semClique = true; carregarCorte(L.outra); };
        window.addEventListener("mousemove", mover); window.addEventListener("mouseup", soltar);
        return;
      }
      if (!pan && !reg) return;
      ev.preventDefault(); ev.stopImmediatePropagation();
      const mm0 = mmDoEvento(v, ev), p0 = [ev.clientX, ev.clientY];
      if (reg) E.regua = { vista: v, idx: E.idx[v], a: mm0, b: mm0 };
      const mover = (e) => {
        if (reg) { E.regua.b = mmDoEvento(v, e); desenharCorte(v); return; }
        E.vz = E.vz || {}; const Z = E.vz[v] = E.vz[v] || { z: 1, ph: 0, pv: 0 };
        const mm1 = mmDoEvento(v, e); Z.ph += mm0[0] - mm1[0]; Z.pv += mm0[1] - mm1[1]; desenharCorte(v);
      };
      const soltar = (e) => {
        window.removeEventListener("mousemove", mover); window.removeEventListener("mouseup", soltar);
        if (reg || Math.hypot(e.clientX - p0[0], e.clientY - p0[1]) > 3) E.semClique = true;
      };
      window.addEventListener("mousemove", mover); window.addEventListener("mouseup", soltar);
    }, true);
    cv.addEventListener("mousemove", (ev) => { if (E.cursorHU && E.sid && E.resumo && E.resumo.ct) lerCursor(v, xyzDoEvento(v, ev));
      if (!ev.buttons && E.resumo && E.resumo.ct) { const L = E.modoVista || (v === "axial" && contornoAtivo()) ? null : linhaRefPerto(v, ev); cv.style.cursor = L ? (L.horizontal ? "ns-resize" : "ew-resize") : ""; } });
    cv.addEventListener("mouseleave", () => $(`#v-${v}`).classList.remove("com-leitura"));
  }
  $("#b-regua").onclick = () => modoVista("regua");
  $("#b-hu").onclick = () => alternarCursorHU();
  $("#b-ir-iso").onclick = () => tentar(async () => irParaIso());
  $("#b-zoom-0").onclick = () => zoomZero();
  $("#t-feixes").onchange = () => desenharTudo();
  E.estVis = lerGuardado("tps_est_vis") || { modo: "contorno", transp: 60 };
  E.estVisPor = lerGuardado("tps_est_vis_por") || {};
  $("#est-modo").value = E.estVis.modo; $("#est-transp").value = E.estVis.transp; $("#est-transp-t").textContent = E.estVis.transp + "%";
  $("#est-transp-l").classList.toggle("oculto", E.estVis.modo !== "solido");
  $("#est-modo").onchange = () => {
    E.estVis.modo = $("#est-modo").value; $("#est-transp-l").classList.toggle("oculto", E.estVis.modo !== "solido");
    guardar("tps_est_vis", E.estVis); desenharTudo();
  };
  $("#est-transp").oninput = () => {
    E.estVis.transp = +$("#est-transp").value; $("#est-transp-t").textContent = E.estVis.transp + "%";
    guardar("tps_est_vis", E.estVis); desenharTudo();
  };
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    if (E.regua) { E.regua = null; desenharTudo(); }
    if (E.modoVista) modoVista(E.modoVista);
  });
}

async function infoEstrutura(nome) {
  const i = await api("GET", `/api/${E.sid}/estrutura_info/${encodeURIComponent(nome)}`);
  const cm = (v) => (v / 10).toFixed(1), f = (v, d = 1) => v == null ? "—" : (+v).toFixed(d);
  const da = i.densidade_atribuida;
  const datxt = da == null ? "do CT" : (typeof da === "object" ? `${da.valor} (preencher)` : `${da} (forçar)`);
  await modal(`Estrutura ${nome}`, `<table class="tabela-info">
    <tr><td>Volume</td><td><b>${f(i.volume_cc, 2)} cc</b></td></tr>
    <tr><td>Centro (x, y, z)</td><td>${i.centro_mm.map(cm).join(", ")} cm</td></tr>
    <tr><td>Extensão</td><td>x ${cm(i.min_mm[0])} a ${cm(i.max_mm[0])} · y ${cm(i.min_mm[1])} a ${cm(i.max_mm[1])} · z ${cm(i.min_mm[2])} a ${cm(i.max_mm[2])} cm</td></tr>
    <tr><td>HU médio ± dp</td><td><b>${f(i.hu_medio, 0)}</b> ± ${f(i.hu_dp, 0)} (mín ${f(i.hu_min, 0)}, máx ${f(i.hu_max, 0)})</td></tr>
    <tr><td>Densidade eletrônica média</td><td><b>${f(i.densidade_media, 3)}</b> (usada no cálculo)</td></tr>
    <tr><td>Densidade atribuída</td><td>${esc(datxt)}</td></tr></table>`, { ok: "Fechar", cancelar: false });
}

function mostrarDeslocamentos() {
  const d = E.resumo && E.resumo.deslocamentos, el = $("#desloc-txt");
  if (!el) return;
  if (!d) { el.innerHTML = E.resumo && E.resumo.plano ? "Sem referência: use a cruz sobre as marcas ou “achar marcadores”." : ""; return; }
  el.innerHTML = `<b>Da referência ao isocentro:</b><br>${esc(d.lateral)}<br>${esc(d.vertical)}<br>${esc(d.longitudinal)}`;
}

// ------------------------------------------------------------------ vista 3D (three.js, carregado só quando abre)
async function vista3d() {
  if (!E.sid) return;
  let J = $("#j3d");
  if (!J) {
    J = document.createElement("div"); J.id = "j3d"; J.className = "janela-flut";
    J.innerHTML = `<div class="jf-topo"><b>Vista 3D</b><span class="pequeno-txt">arraste: girar · Shift/botão direito: mover · roda: zoom</span>
      <span class="jf-vistas"><button class="pequeno" data-v3="ant">Ant</button><button class="pequeno" data-v3="post">Post</button>
      <button class="pequeno" data-v3="dir">Dir</button><button class="pequeno" data-v3="esq">Esq</button><button class="pequeno" data-v3="sup">Sup</button></span>
      <label class="check"><input type="checkbox" id="j3d-campos" checked> campos</label>
      <button class="pequeno" id="j3d-fechar">✕</button></div>
      <div class="jf-corpo"><div id="j3d-lista"></div><div id="j3d-tela"></div></div>`;
    document.body.appendChild(J);
    $("#j3d-fechar").onclick = () => { J.classList.add("oculto"); if (E.v3 && E.v3.parar) E.v3.parar(); };
    arrastavel(J, J.querySelector(".jf-topo"));
  }
  J.classList.remove("oculto");
  const cena = await api("GET", `/api/${E.sid}/cena3d`, undefined, "Montando a vista 3D…");
  const THREE = await import("/estatico/three.module.min.js");
  if (E.v3 && E.v3.parar) E.v3.parar();
  const tela = $("#j3d-tela"); tela.innerHTML = "";
  const ren = new THREE.WebGLRenderer({ antialias: true }); ren.setPixelRatio(window.devicePixelRatio || 1);
  tela.appendChild(ren.domElement);
  const sc = new THREE.Scene(); sc.background = new THREE.Color(0x07090c);
  const cam = new THREE.PerspectiveCamera(35, 1, 5, 20000);
  sc.add(new THREE.AmbientLight(0xffffff, 0.55));
  const luz = new THREE.DirectionalLight(0xffffff, 0.9); sc.add(luz);
  const P = ([x, y, z]) => new THREE.Vector3(x, z, -y);      // paciente (x esq, y post, z sup) → three (y para cima)
  const alvo = P(cena.isocentro || [0, 0, 0]);
  const grupoEst = new THREE.Group(), grupoCampos = new THREE.Group(); sc.add(grupoEst); sc.add(grupoCampos);
  const malhas = {};
  const ehCorpo = (e) => e.tipo === "EXTERNAL" || /^(body|external|corpo|externo)$/i.test(e.nome);
  async function carregar(e) {
    if (malhas[e.nome]) return;
    malhas[e.nome] = "…";
    const m = await api("GET", `/api/${E.sid}/malha/${encodeURIComponent(e.nome)}?passo=${ehCorpo(e) ? 6 : 3}`);
    const geo = new THREE.BufferGeometry();
    const v = new Float32Array(m.v.length);
    for (let i = 0; i < m.v.length; i += 3) { v[i] = m.v[i]; v[i + 1] = m.v[i + 2]; v[i + 2] = -m.v[i + 1]; }
    geo.setAttribute("position", new THREE.BufferAttribute(v, 3)); geo.setIndex(m.f); geo.computeVertexNormals();
    const [r, g, b] = e.cor.map(c => c / 255);
    const mat = new THREE.MeshLambertMaterial({ color: new THREE.Color(r, g, b), transparent: true,
      opacity: ehCorpo(e) ? 0.18 : 0.85, depthWrite: !ehCorpo(e), side: THREE.DoubleSide });
    const me = new THREE.Mesh(geo, mat); me.renderOrder = ehCorpo(e) ? 2 : 1;
    malhas[e.nome] = me; grupoEst.add(me); pedir();
  }
  $("#j3d-lista").innerHTML = cena.estruturas.map(e => `<label class="check"><input type="checkbox" data-e3="${esc(e.nome)}"
    ${E.ocultas.has(e.nome) ? "" : "checked"}><span class="cor" style="background:rgb(${e.cor})"></span>${esc(e.nome)}</label>`).join("");
  $$("[data-e3]").forEach(c => c.onchange = () => tentar(async () => {
    const e = cena.estruturas.find(q => q.nome === c.dataset.e3);
    if (c.checked) { if (malhas[e.nome] && malhas[e.nome] !== "…") malhas[e.nome].visible = true; else await carregar(e); }
    else if (malhas[e.nome] && malhas[e.nome] !== "…") malhas[e.nome].visible = false;
    pedir();
  }));
  // campos: pirâmide da fonte até 30% além do isocentro, com a abertura no plano do isocentro
  for (const c of cena.campos) {
    const f = P(c.fonte), cor = c.nome === E.campoSel ? 0xffd84d : 0x6ec6ff;
    const ab = c.abertura.map(P), pts = [];
    for (const q of [ab[0], ab[Math.floor(ab.length / 4)], ab[Math.floor(ab.length / 2)], ab[Math.floor(3 * ab.length / 4)]]) {
      pts.push(f, f.clone().add(q.clone().sub(f).multiplyScalar(1.3)));
    }
    const lin = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: cor, transparent: true, opacity: 0.55 }));
    const contorno = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(ab), new THREE.LineBasicMaterial({ color: cor }));
    const eixo = new THREE.Line(new THREE.BufferGeometry().setFromPoints([f, alvo]), new THREE.LineDashedMaterial({ color: 0xffffff, dashSize: 20, gapSize: 12 }));
    eixo.computeLineDistances();
    grupoCampos.add(lin, contorno, eixo);
  }
  { const iso = new THREE.Mesh(new THREE.SphereGeometry(4, 16, 12), new THREE.MeshBasicMaterial({ color: 0xff4d4d })); iso.position.copy(alvo); sc.add(iso); }
  $("#j3d-campos").onchange = () => { grupoCampos.visible = $("#j3d-campos").checked; pedir(); };
  // câmera orbital simples em volta do isocentro
  const ct = E.resumo.ct, diag = ct ? Math.hypot(ct.x[1] - ct.x[0], ct.y[1] - ct.y[0], ct.z[1] - ct.z[0]) : 600;
  const O = { teta: 0, fi: 0.15, dist: Math.max(250, diag * 1.9), alvo: alvo.clone() };
  const posicionar = () => {
    const d = O.dist, x = d * Math.cos(O.fi) * Math.sin(O.teta), y = d * Math.sin(O.fi), z = d * Math.cos(O.fi) * Math.cos(O.teta);
    cam.position.set(O.alvo.x + x, O.alvo.y + y, O.alvo.z + z); cam.lookAt(O.alvo); luz.position.copy(cam.position);
  };
  const VIS = { ant: [0, 0], post: [Math.PI, 0], esq: [Math.PI / 2, 0], dir: [-Math.PI / 2, 0], sup: [0, Math.PI / 2 - 0.01] };
  $$("[data-v3]").forEach(b => b.onclick = () => { [O.teta, O.fi] = VIS[b.dataset.v3]; pedir(); });
  const el = ren.domElement;
  el.addEventListener("contextmenu", (ev) => ev.preventDefault());
  el.addEventListener("mousedown", (ev) => {
    const ini = { x: ev.clientX, y: ev.clientY, t: O.teta, f: O.fi, a: O.alvo.clone() }, mover = ev.button === 2 || ev.shiftKey;
    const mv = (e) => {
      const dx = e.clientX - ini.x, dy = e.clientY - ini.y;
      if (mover) {
        const k = O.dist / 900, dir = new THREE.Vector3(), up = cam.up.clone();
        cam.getWorldDirection(dir); const dirx = new THREE.Vector3().crossVectors(dir, up).normalize(), upv = new THREE.Vector3().crossVectors(dirx, dir).normalize();
        O.alvo.copy(ini.a).addScaledVector(dirx, -dx * k).addScaledVector(upv, dy * k);
      } else { O.teta = ini.t - dx * 0.008; O.fi = Math.max(-1.55, Math.min(1.55, ini.f + dy * 0.008)); }
      pedir();
    };
    const up = () => { window.removeEventListener("mousemove", mv); window.removeEventListener("mouseup", up); };
    window.addEventListener("mousemove", mv); window.addEventListener("mouseup", up);
  });
  el.addEventListener("wheel", (ev) => { ev.preventDefault(); O.dist = Math.max(80, Math.min(8000, O.dist * (ev.deltaY > 0 ? 1.12 : 1 / 1.12))); pedir(); }, { passive: false });
  let pendente = false, ativo = true;
  function pedir() { if (!pendente && ativo) { pendente = true; requestAnimationFrame(desenhar); } }
  function desenhar() {
    pendente = false;
    const r = tela.getBoundingClientRect();
    if (r.width < 10 || r.height < 10) return;
    ren.setSize(r.width, r.height, false); el.style.width = r.width + "px"; el.style.height = r.height + "px";
    cam.aspect = r.width / r.height; cam.updateProjectionMatrix(); posicionar(); ren.render(sc, cam);
  }
  const ro = new ResizeObserver(pedir); ro.observe(tela);
  E.v3 = { parar: () => { ativo = false; ro.disconnect(); ren.dispose(); } };
  pedir();
  for (const e of cena.estruturas) if (!E.ocultas.has(e.nome)) await carregar(e);
}
function arrastavel(janela, alca) {
  alca.addEventListener("mousedown", (ev) => {
    if (ev.target.closest("button,input,select,label,textarea")) return;
    ev.preventDefault();
    const r = janela.getBoundingClientRect(), dx = ev.clientX - r.left, dy = ev.clientY - r.top;
    const mv = (e) => {
      janela.style.left = Math.max(0, Math.min(window.innerWidth - 80, e.clientX - dx)) + "px";
      janela.style.top = Math.max(0, Math.min(window.innerHeight - 40, e.clientY - dy)) + "px";
      janela.style.right = "auto"; janela.style.bottom = "auto";
    };
    const up = () => { window.removeEventListener("mousemove", mv); window.removeEventListener("mouseup", up); if (janela.dataset.guardar) guardarJanela(janela); };
    window.addEventListener("mousemove", mv); window.addEventListener("mouseup", up);
  });
}
function guardarJanela(j) {
  const r = j.getBoundingClientRect();
  guardar("tps_jan_" + j.id, { left: r.left, top: r.top, width: r.width, height: r.height });
}
function restaurarJanela(j) {
  const g = lerGuardado("tps_jan_" + j.id);
  if (!g) return;
  Object.assign(j.style, { left: Math.min(g.left, window.innerWidth - 120) + "px", top: Math.min(g.top, window.innerHeight - 60) + "px",
    width: g.width + "px", height: g.height + "px", right: "auto", bottom: "auto" });
}
