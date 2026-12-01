const state = {
  parsedProcessos: [],
  parsedItens: [],
  estruturado: false,
  job: null,
  config: null,
};

const $ = (id) => document.getElementById(id);

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.erro || `Erro HTTP ${res.status}`);
  }
  return data;
}

// --- Tabs ---
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

// --- Sessão ---
function renderSession(info) {
  const pill = $("session-pill");
  const banner = $("auth-banner");
  const bannerText = $("auth-banner-text");
  const btnConfirm = $("btn-auth-confirm");

  if (info.auth_busy) {
    pill.className = "pill pill-warn";
    pill.textContent = "Autenticando no PBdoc...";
    banner.classList.remove("hidden");
    bannerText.textContent = info.auth_message || "Autenticando no PBdoc...";
    if (info.auth_mode === "manual") {
      btnConfirm.classList.remove("hidden");
    } else {
      btnConfirm.classList.add("hidden");
    }
    return;
  }

  if (info.auth_message && !info.has_session) {
    banner.classList.remove("hidden");
    bannerText.textContent = info.auth_message;
    btnConfirm.classList.add("hidden");
  } else {
    banner.classList.add("hidden");
  }

  if (info.has_session) {
    pill.className = "pill pill-ok";
    pill.textContent = `Sessão salva (${info.session_updated})`;
  } else if (info.has_env_credentials) {
    pill.className = "pill pill-warn";
    pill.textContent = "Sem sessão salva (.env pronto)";
  } else {
    pill.className = "pill pill-neutral";
    pill.textContent = "Não autenticado";
  }
}

$("btn-auth-confirm").addEventListener("click", async () => {
  await api("/api/auth/confirm", { method: "POST", body: "{}" });
});

$("btn-auth-cancel").addEventListener("click", async () => {
  await api("/api/auth/cancel", { method: "POST", body: "{}" });
  $("auth-banner").classList.add("hidden");
});

$("btn-login-manual").addEventListener("click", async () => {
  try {
    await api("/api/auth/manual", { method: "POST", body: "{}" });
  } catch (e) {
    alert(e.message);
  }
});

$("btn-login-modal").addEventListener("click", () => $("modal-login").classList.remove("hidden"));
$("btn-close-modal").addEventListener("click", () => $("modal-login").classList.add("hidden"));

$("btn-submit-auto-login").addEventListener("click", async () => {
  try {
    await api("/api/auth/auto", {
      method: "POST",
      body: JSON.stringify({
        username: $("login-user").value.trim(),
        password: $("login-pass").value,
      }),
    });
    $("modal-login").classList.add("hidden");
  } catch (e) {
    alert(e.message);
  }
});

$("btn-clear-session").addEventListener("click", async () => {
  const res = await api("/api/auth/clear", { method: "POST", body: "{}" });
  renderSession(res.session);
});

// --- Parser de lista ---
let parseTimer = null;
async function parseTextarea() {
  const texto = $("processos-input").value;
  if (!texto.trim()) {
    state.parsedProcessos = [];
    state.parsedItens = [];
    state.estruturado = false;
    renderParseResult(null);
    return;
  }
  try {
    const res = await api("/api/parse", {
      method: "POST",
      body: JSON.stringify({ texto }),
    });
    state.parsedProcessos = res.processos || [];
    state.parsedItens = res.itens || [];
    state.estruturado = false;
    renderParseResult(res);
  } catch (e) {
    $("parse-summary").textContent = e.message;
  }
}

function renderSheetPreview() {
  const box = $("sheet-box");
  const manualBox = $("manual-text-box");
  const preview = $("sheet-preview");

  if (!state.estruturado || !state.parsedItens.length) {
    box.classList.add("hidden");
    manualBox.classList.remove("hidden");
    return;
  }

  box.classList.remove("hidden");
  manualBox.classList.add("hidden");
  $("sheet-title").textContent = `Planilha estruturada (${state.parsedItens.length} registro(s))`;

  const amostra = state.parsedItens.slice(0, 6);
  preview.innerHTML = amostra
    .map((it, idx) => `<div class="sheet-preview-row">${idx + 1}. ${escapeHtml(it.nome_arquivo)}</div>`)
    .join("") + (state.parsedItens.length > 6 ? `<div class="muted mt-12">... e mais ${state.parsedItens.length - 6} arquivo(s)</div>` : "");
}

function renderParseResult(res) {
  const chips = $("parse-chips");
  if (!res) {
    $("parse-summary").textContent = "Cole números ou importe sua planilha";
    chips.innerHTML = "";
    renderSheetPreview();
    return;
  }
  $("parse-summary").textContent = `${res.total_validos} processo(s) prontos`;
  chips.innerHTML = `
    <span class="chip chip-ok">${res.total_validos} válidos</span>
    ${res.estruturado ? `<span class="chip chip-ok">Colunas AP/NE/Credor/Histórico</span>` : ""}
    ${res.duplicados ? `<span class="chip chip-warn">${res.duplicados} duplicados removidos</span>` : ""}
    ${res.total_ignorados ? `<span class="chip">${res.total_ignorados} linhas ignoradas</span>` : ""}
  `;
  renderSheetPreview();
}

$("processos-input").addEventListener("input", () => {
  clearTimeout(parseTimer);
  parseTimer = setTimeout(parseTextarea, 300);
});

$("btn-limpar-lista").addEventListener("click", () => {
  $("processos-input").value = "";
  state.parsedProcessos = [];
  state.parsedItens = [];
  state.estruturado = false;
  renderParseResult(null);
});

$("btn-clear-sheet").addEventListener("click", () => {
  state.estruturado = false;
  state.parsedItens = [];
  $("processos-input").value = state.parsedProcessos.join("\n");
  renderSheetPreview();
});

let tplTimer = null;
$("opt-template").addEventListener("input", () => {
  if (!state.estruturado || !state.parsedItens.length) return;
  clearTimeout(tplTimer);
  tplTimer = setTimeout(async () => {
    try {
      const res = await api("/api/parse", {
        method: "POST",
        body: JSON.stringify({
          itens: state.parsedItens,
          template: $("opt-template").value,
        }),
      });
      state.parsedItens = res.itens || [];
      renderSheetPreview();
    } catch (e) {
      console.error(e);
    }
  }, 250);
});

// Drag & drop + upload
const dropzone = $("dropzone");
const fileInput = $("file-input");

$("btn-pick-file").addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  if (fileInput.files?.[0]) handleFileUpload(fileInput.files[0]);
  fileInput.value = "";
});

dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("dragover");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  if (e.dataTransfer.files?.[0]) handleFileUpload(e.dataTransfer.files[0]);
});

async function handleFileUpload(file) {
  const reader = new FileReader();
  reader.onload = async () => {
    const base64 = reader.result.split(",")[1];
    try {
      const res = await api("/api/parse", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          file_base64: base64,
          template: $("opt-template").value,
        }),
      });
      state.parsedProcessos = res.processos || [];
      state.parsedItens = res.itens || [];
      state.estruturado = Boolean(res.estruturado);
      $("processos-input").value = state.parsedProcessos.join("\n");
      if (state.estruturado) {
        $("opt-pasta-unica").checked = true;
      }
      renderParseResult(res);
    } catch (e) {
      alert(e.message);
    }
  };
  reader.readAsDataURL(file);
}

// --- Controles de lote ---
$("btn-start").addEventListener("click", async () => {
  if (!state.parsedProcessos.length && !state.parsedItens.length) {
    await parseTextarea();
  }
  if (!state.parsedProcessos.length && !state.parsedItens.length) {
    alert("Informe ao menos um número de processo válido.");
    return;
  }
  try {
    const res = await api("/api/jobs/start", {
      method: "POST",
      body: JSON.stringify({
        processos: state.parsedProcessos,
        itens: state.estruturado ? state.parsedItens : null,
        pular_existentes: $("opt-pular").checked,
        pasta_unica: $("opt-pasta-unica").checked,
        comprimir_max_mb: $("opt-comprimir").checked ? parseFloat($("opt-max-mb").value || "10") : 0,
        organizar_por: $("opt-organizar").value,
        headless: !$("opt-visible").checked,
        delay: parseFloat($("opt-delay").value || "1.5"),
      }),
    });
    renderJob(res.job);
  } catch (e) {
    alert(e.message);
  }
});

$("btn-cancel").addEventListener("click", async () => {
  await api("/api/jobs/cancel", { method: "POST", body: "{}" });
});

$("btn-retry-errors").addEventListener("click", async () => {
  try {
    const res = await api("/api/jobs/retry-errors", {
      method: "POST",
      body: JSON.stringify({ headless: !$("opt-visible").checked }),
    });
    renderJob(res.job);
  } catch (e) {
    alert(e.message);
  }
});

$("btn-open-folder").addEventListener("click", async () => {
  try {
    await api("/api/open-folder", { method: "POST", body: "{}" });
  } catch (e) {
    alert(e.message);
  }
});

// --- Renderização do Job ---
function renderJob(job) {
  state.job = job;
  if (!job) return;

  const running = job.status === "executando" || job.status === "aguardando";
  $("btn-start").disabled = running;
  $("btn-cancel").disabled = !running;
  $("btn-retry-errors").disabled = running || (job.counts?.erro || 0) === 0;

  const csvBtn = $("btn-download-csv");
  if (job.relatorio_csv) {
    csvBtn.classList.remove("disabled");
  } else {
    csvBtn.classList.add("disabled");
  }

  const xlsxBtn = $("btn-download-xlsx");
  if (job.relatorio_xlsx) {
    xlsxBtn.classList.remove("disabled");
  } else {
    xlsxBtn.classList.add("disabled");
  }

  $("stat-concluido").textContent = job.counts?.concluido || 0;
  $("stat-pulado").textContent = job.counts?.pulado || 0;
  $("stat-erro").textContent = job.counts?.erro || 0;
  $("stat-pendente").textContent = (job.counts?.pendente || 0) + (job.counts?.baixando || 0);

  $("progress-bar").style.width = `${job.progresso || 0}%`;
  $("progress-label").textContent = `${job.progresso || 0}%`;
  $("job-message").textContent = job.mensagem || `Status: ${job.status}`;

  renderItemsTable();
}

function renderItemsTable() {
  const tbody = $("items-tbody");
  const job = state.job;
  if (!job || !job.itens?.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">Nenhum lote iniciado ainda.</td></tr>';
    return;
  }

  const q = $("filter-search").value.trim().toLowerCase();
  const st = $("filter-status").value;

  const filtered = job.itens.filter((item) => {
    if (st && item.status !== st) return false;
    if (q) {
      const hay = `${item.numero} ${item.orgao} ${item.ap} ${item.ne} ${item.credor} ${item.historico} ${item.nome_arquivo} ${item.erro} ${item.assunto}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">Nenhum item corresponde ao filtro.</td></tr>';
    return;
  }

  tbody.innerHTML = filtered
    .map((item) => {
      let sizeText = "—";
      if (item.tamanho_bytes) {
        const mb = item.tamanho_bytes / (1024 * 1024);
        sizeText = mb >= 1 ? `${mb.toFixed(2)} MB` : `${(item.tamanho_bytes / 1024).toFixed(1)} KB`;
        if (item.comprimido && item.tamanho_original_bytes > item.tamanho_bytes) {
          const origMb = (item.tamanho_original_bytes / (1024 * 1024)).toFixed(2);
          sizeText += ` <span class="muted">(era ${origMb} MB)</span>`;
        }
      }
      const nome = item.nome_arquivo || (item.arquivo ? item.arquivo.split(/[\\/]/).pop() : "");
      const detail = item.erro || nome || item.assunto || "—";
      const sub = item.ap || item.ne ? `<div class="muted">AP ${escapeHtml(item.ap || "—")} • NE ${escapeHtml(item.ne || "—")}</div>` : "";
      return `
        <tr>
          <td><strong>${escapeHtml(item.numero)}</strong>${sub}</td>
          <td><span class="badge badge-${item.status}">${item.status}</span></td>
          <td>${escapeHtml(item.orgao || item.credor || "—")}</td>
          <td>${sizeText}</td>
          <td>${escapeHtml(detail)}</td>
        </tr>
      `;
    })
    .join("");
}

$("filter-search").addEventListener("input", renderItemsTable);
$("filter-status").addEventListener("change", renderItemsTable);

// --- Logs ---
function appendLog(entry) {
  const box = $("log-box");
  const div = document.createElement("div");
  div.className = `log-line log-${entry.level || "info"}`;
  div.innerHTML = `<span class="log-time">[${escapeHtml(entry.time)}]</span>${escapeHtml(entry.message)}`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

// --- Compressor de PDFs existentes ---
$("btn-run-compress").addEventListener("click", async () => {
  const maxMb = parseFloat($("comp-max-mb").value || "10");
  $("compress-result").textContent = "Comprimindo PDFs acima do limite (pode levar alguns segundos)...";
  $("btn-run-compress").disabled = true;
  try {
    const res = await api("/api/compress", {
      method: "POST",
      body: JSON.stringify({ max_mb: maxMb, somente_se_maior: true }),
    });
    const econMb = (res.bytes_economizados / (1024 * 1024)).toFixed(2);
    $("compress-result").textContent =
      `Concluído: ${res.analisados} analisado(s), ${res.comprimidos} comprimido(s), ` +
      `${econMb} MB economizados${res.acima_limite ? ` (${res.acima_limite} ainda acima de ${maxMb} MB)` : ""}.`;
  } catch (e) {
    $("compress-result").textContent = `Erro: ${e.message}`;
  } finally {
    $("btn-run-compress").disabled = false;
  }
});

// --- Organizador ---
$("btn-run-organize").addEventListener("click", async () => {
  const criterio = $("org-criterio").value;
  $("organize-result").textContent = "Organizando...";
  try {
    const res = await api("/api/organize", {
      method: "POST",
      body: JSON.stringify({ criterio }),
    });
    $("organize-result").textContent = `Concluído: ${res.movidos} arquivo(s) movidos, ${res.erros} erro(s).`;
  } catch (e) {
    $("organize-result").textContent = `Erro: ${e.message}`;
  }
});

// --- Configurações ---
async function loadConfigForm() {
  const cfg = await api("/api/config");
  state.config = cfg;
  $("cfg-download-dir").value = cfg.pbd.download_dir || "downloads";
  $("cfg-login-url").value = cfg.pbd.login_url || "";
  $("cfg-exibir-url").value = cfg.pbd.exibir_url_template || "";
  $("cfg-pdf-url").value = cfg.pbd.pdf_url_template || "";
  $("cfg-sel-ver-completo").value = cfg.pbd.selectors?.ver_completo || "";
  $("cfg-sel-botao-pdf").value = cfg.pbd.selectors?.botao_pdf || "";
  $("cfg-timeout").value = cfg.pbd.download?.timeout || 45000;
  $("cfg-retries").value = cfg.pbd.download?.max_retries || 3;
  $("opt-delay").value = cfg.pbd.download?.delay_between_requests ?? 1.5;
}

$("btn-save-config").addEventListener("click", async () => {
  if (!state.config) return;
  const updated = structuredClone(state.config);
  updated.pbd.download_dir = $("cfg-download-dir").value.trim() || "downloads";
  updated.pbd.login_url = $("cfg-login-url").value.trim();
  updated.pbd.exibir_url_template = $("cfg-exibir-url").value.trim();
  updated.pbd.pdf_url_template = $("cfg-pdf-url").value.trim();
  updated.pbd.selectors.ver_completo = $("cfg-sel-ver-completo").value.trim();
  updated.pbd.selectors.botao_pdf = $("cfg-sel-botao-pdf").value.trim();
  updated.pbd.download.timeout = parseInt($("cfg-timeout").value || "45000", 10);
  updated.pbd.download.max_retries = parseInt($("cfg-retries").value || "3", 10);

  try {
    await api("/api/config", { method: "POST", body: JSON.stringify(updated) });
    $("config-result").textContent = "Configurações salvas com sucesso!";
  } catch (e) {
    $("config-result").textContent = `Erro: ${e.message}`;
  }
});

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

// --- Inicialização + SSE ---
async function init() {
  const status = await api("/api/status");
  renderSession(status.session);
  if (status.job) renderJob(status.job);
  (status.logs || []).forEach(appendLog);
  await loadConfigForm();

  const ev = new EventSource("/api/events");
  ev.addEventListener("log", (e) => appendLog(JSON.parse(e.data)));
  ev.addEventListener("job_update", (e) => renderJob(JSON.parse(e.data)));
  ev.addEventListener("session_update", (e) => renderSession(JSON.parse(e.data)));
}

init().catch((err) => console.error(err));
