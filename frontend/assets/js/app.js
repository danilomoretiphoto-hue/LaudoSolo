/* LaudoSolo — gestão de estado, câmera e renderização reativa do DOM (JS puro). */
(() => {
  'use strict';

  // ------------------------------------------------------------------ //
  // Configuração
  // ------------------------------------------------------------------ //
  const queryApi = new URLSearchParams(window.location.search).get('api');
  const API_BASE = String(
    window.AGRO_API_BASE ?? queryApi ?? (
      window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1' || window.location.protocol === 'file:'
        ? 'http://localhost:8000'
        : 'https://laudosolo-backend-152532833481.southamerica-east1.run.app'
    )
  ).replace(/\/$/, '');
  const API = `${API_BASE}/api/v1`;
  const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;
  const GEMINI_UPLOAD_TIMEOUT_MS = 200000;
  const OLLAMA_UPLOAD_TIMEOUT_MS = 600000;
  const HEALTH_INTERVAL_MS = 30000;

  const STEPS = [
    { titulo: 'Triagem documental', detalhe: 'Verificando se é um laudo analítico de solo e descartando certificados (PAQLF) e ensaios geoquímicos.' },
    { titulo: 'Leitura multimodal', detalhe: 'Extraindo metadados, talhões, profundidades e tabelas de nutrientes.' },
    { titulo: 'Normalização de unidades', detalhe: 'mmolc ÷ 10 → cmolc/dm³ · K mg/dm³ ÷ 391 · M.O. dag/kg × 10 · método de P preservado.' },
    { titulo: 'Motor estequiométrico', detalhe: 'Recalculando SB, CTC, V% e m% e auditando divergências acima de 5%.' },
    { titulo: 'Textura e prescrição', detalhe: 'Inferindo textura, calagem, gessagem, equilíbrio Ca/Mg/K e adubação por talhão.' },
    { titulo: 'Catálogo comercial', detalhe: 'Associando princípios ativos a produtos equivalentes do mercado brasileiro.' },
  ];

  const SEVERIDADE = {
    critico: {
      rotulo: 'Crítico',
      pill: 'bg-red-500/15 text-red-300 ring-1 ring-inset ring-red-400/50',
      barra: 'bg-red-500',
      borda: 'border-red-500/40',
    },
    atencao: {
      rotulo: 'Atenção',
      pill: 'bg-amber-400/15 text-amber-300 ring-1 ring-inset ring-amber-300/50',
      barra: 'bg-amber-400',
      borda: 'border-amber-400/40',
    },
    equilibrado: {
      rotulo: 'Equilibrado',
      pill: 'bg-emerald-500/15 text-emerald-300 ring-1 ring-inset ring-emerald-400/50',
      barra: 'bg-emerald-500',
      borda: 'border-emerald-500/40',
    },
    indeterminado: {
      rotulo: 'Indeterminado',
      pill: 'bg-slate-700/40 text-slate-200 ring-1 ring-inset ring-slate-500/60',
      barra: 'bg-slate-500',
      borda: 'border-slate-700',
    },
  };

  const METODOS_P = {
    resina: 'Resina (IAC/SP)',
    mehlich1: 'Mehlich-1 (Cerrado/Embrapa)',
    bray_olsen: 'Bray/Olsen',
    desconhecido: 'Método não identificado',
  };

  const NIVEL_P = {
    muito_baixo: 'bg-red-500/15 text-red-300',
    baixo: 'bg-amber-400/15 text-amber-300',
    medio: 'bg-yellow-300/15 text-yellow-200',
    adequado: 'bg-emerald-500/15 text-emerald-300',
    alto: 'bg-emerald-500/15 text-emerald-300',
    muito_alto: 'bg-sky-400/15 text-sky-300',
    indeterminado: 'bg-slate-700/40 text-slate-200',
  };

  const ICONES_PRESCRICAO = {
    calagem: '🪨',
    gessagem: '⛏️',
    potassio: '🧂',
    fosforo: '🌱',
  };

  // ------------------------------------------------------------------ //
  // Utilitários
  // ------------------------------------------------------------------ //
  const $ = (id) => document.getElementById(id);

  const esc = (valor) =>
    String(valor ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const nf = (valor, casas = 2) =>
    valor === null || valor === undefined || Number.isNaN(Number(valor))
      ? '—'
      : Number(valor).toLocaleString('pt-BR', { minimumFractionDigits: casas, maximumFractionDigits: casas });

  const zonaV = (v) => (v === null || v === undefined ? 'indeterminado' : v < 50 ? 'critico' : v < 70 ? 'atencao' : 'equilibrado');

  // ------------------------------------------------------------------ //
  // Estado reativo
  // ------------------------------------------------------------------ //
  const state = {
    view: 'upload', // upload | processing | results
    file: null,
    laudo: null,
    erro: null, // { tipo: 'erro' | 'aviso', titulo, mensagem, detalhes }
    filtro: 'todos',
    stepIndex: 0,
    processingTitle: 'Analisando o laudo…',
    provider: 'gemini',
    areasTalhoes: {},
    health: { estado: 'verificando' },
  };

  let stepTimer = null;
  let abortController = null;

  function setState(patch) {
    Object.assign(state, patch);
    render();
  }

  // ------------------------------------------------------------------ //
  // Renderização
  // ------------------------------------------------------------------ //
  function render() {
    $('view-upload').classList.toggle('hidden', state.view !== 'upload');
    $('view-processing').classList.toggle('hidden', state.view !== 'processing');
    $('view-results').classList.toggle('hidden', state.view !== 'results');
    renderStatus();
    renderError();
    if (state.view === 'processing') renderProcessing();
    if (state.view === 'results' && state.laudo) renderResults();
  }

  function renderStatus() {
    const { estado } = state.health;
    const cores = {
      online: ['bg-emerald-400', 'text-emerald-400', false],
      parcial: ['bg-amber-400', 'text-amber-400', false],
      offline: ['bg-red-500', 'text-red-500', true],
      verificando: ['bg-slate-500', 'text-slate-500', true],
    }[estado] || ['bg-slate-500', 'text-slate-500', true];
    const dot = $('status-dot');
    dot.className = `status-dot inline-block h-2.5 w-2.5 rounded-full ${cores[0]} ${cores[1]} ${cores[2] ? 'is-offline' : ''}`;
    $('status-text').textContent = estado === 'offline' ? 'Sistema offline' : (state.provider === 'ollama' ? 'Sistema online local' : 'Sistema online');
    const provSelect = $('provider-select');
    if (provSelect) provSelect.value = state.provider;
    const engineLabel = $('engine-label');
    if (engineLabel) engineLabel.textContent = 'Visão Computacional';
  }

  function renderError() {
    const el = $('error-banner');
    const erro = state.erro;
    if (!erro) {
      el.classList.add('hidden');
      el.innerHTML = '';
      return;
    }
    const aviso = erro.tipo === 'aviso';
    const estilo = aviso
      ? 'border-amber-400/50 bg-amber-400/10 text-amber-100'
      : 'border-red-500/50 bg-red-500/10 text-red-100';
    const detalhes = erro.detalhes ? `<p class="mt-1 text-sm opacity-90">${esc(erro.detalhes)}</p>` : '';
    el.classList.remove('hidden');
    el.innerHTML = `
      <div class="fade-up flex items-start gap-3 rounded-2xl border ${estilo} p-4">
        <span class="text-xl leading-none" aria-hidden="true">${aviso ? '⚠️' : '⛔'}</span>
        <div class="min-w-0 flex-1">
          <p class="font-extrabold">${esc(erro.titulo)}</p>
          <p class="mt-0.5 text-sm font-medium">${esc(erro.mensagem)}</p>
          ${detalhes}
        </div>
        <button id="btn-dismiss-error" type="button" class="rounded-lg px-2 py-1 text-lg font-bold hover:bg-white/10" aria-label="Fechar aviso">×</button>
      </div>`;
  }

  function renderProcessing() {
    $('titulo-processando').textContent = state.processingTitle;
    $('processing-file').textContent = state.file ? state.file.name : '';
    const total = STEPS.length;
    const progresso = Math.min(94, 8 + (state.stepIndex / total) * 88);
    $('progress-bar').style.width = `${progresso}%`;
    $('processing-steps').innerHTML = STEPS.map((passo, i) => {
      const estado = i < state.stepIndex ? 'is-done' : i === state.stepIndex ? 'is-active' : 'is-pending';
      const marca =
        i < state.stepIndex
          ? '<span class="flex h-7 w-7 items-center justify-center rounded-full bg-emerald-500 text-sm font-black text-slate-950">✓</span>'
          : i === state.stepIndex
          ? '<span class="flex h-7 w-7 items-center justify-center rounded-full border-2 border-emerald-400 text-sm font-black text-emerald-300"><span class="h-2.5 w-2.5 animate-pulse rounded-full bg-emerald-400"></span></span>'
          : `<span class="flex h-7 w-7 items-center justify-center rounded-full border border-slate-600 text-xs font-bold text-slate-300">${i + 1}</span>`;
      return `
        <li class="step-item ${estado} flex items-start gap-3">
          ${marca}
          <div>
            <p class="font-bold text-slate-100">${esc(passo.titulo)}</p>
            <p class="text-sm text-slate-300">${esc(passo.detalhe)}</p>
          </div>
        </li>`;
    }).join('');
  }

  function renderResults() {
    const laudo = state.laudo;
    $('meta-header').innerHTML = renderMetadados(laudo);
    $('kpi-panel').innerHTML = renderKpis(laudo);
    $('global-warnings').innerHTML = renderAvisosGlobais(laudo);
    renderResumoCompras(laudo);
    renderFiltros(laudo);
    renderGrid(laudo);
  }

  function listarTalhoes(laudo) {
    return [...new Set((laudo.talhoes || []).map((talhao) => talhao.talhao))];
  }

  function calcularItensCompra(laudo) {
    const itens = new Map();
    (laudo.talhoes || []).forEach((talhao) => {
      const area = Number(state.areasTalhoes[talhao.talhao]);
      if (!Number.isFinite(area) || area <= 0) return;

      (talhao.prescricoes || []).forEach((prescricao) => {
        const dose = Number(prescricao.dose_valor);
        if (!Number.isFinite(dose) || dose <= 0) return;
        const principio = prescricao.principio_ativo || {};
        const unidadeTotal = prescricao.dose_unidade === 't/ha'
          ? 't'
          : prescricao.dose_unidade === 'kg/ha'
            ? 'kg'
            : prescricao.dose_unidade.replace(/\/ha$/, '');
        const chave = `${principio.id || prescricao.titulo}|${unidadeTotal}`;
        if (!itens.has(chave)) {
          itens.set(chave, {
            nome: principio.nome || prescricao.titulo,
            categoria: principio.categoria || prescricao.tipo,
            unidade: unidadeTotal,
            total: 0,
            produtos: principio.produtos || [],
            detalhes: [],
          });
        }
        const item = itens.get(chave);
        item.total += dose * area;
        item.detalhes.push({
          talhao: talhao.talhao,
          profundidade: talhao.profundidade_rotulo,
          dose,
          doseUnidade: prescricao.dose_unidade,
          area,
          total: dose * area,
        });
      });
    });
    return [...itens.values()].sort((a, b) => a.nome.localeCompare(b.nome, 'pt-BR'));
  }

  function renderResumoCompras(laudo) {
    const talhoes = listarTalhoes(laudo);
    $('purchase-area-fields').innerHTML = talhoes.length
      ? talhoes.map((talhao) => `
          <label class="block rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-sm font-semibold text-slate-200">
            Área do talhão ${esc(talhao)} (ha)
            <input type="number" min="0.01" step="any" inputmode="decimal" data-area-talhao="${esc(talhao)}"
              value="${esc(state.areasTalhoes[talhao] || '')}" placeholder="Ex.: 12,5"
              class="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2.5 text-base text-slate-100 focus:border-emerald-500 focus:outline-none">
          </label>`).join('')
      : '<p class="text-sm text-slate-300">Nenhum talhão disponível para calcular áreas.</p>';
    renderTotaisCompras(laudo);
  }

  function renderTotaisCompras(laudo) {
    const talhoes = listarTalhoes(laudo);
    const pendentes = talhoes.filter((talhao) => {
      const area = Number(state.areasTalhoes[talhao]);
      return !Number.isFinite(area) || area <= 0;
    });
    const completo = talhoes.length > 0 && pendentes.length === 0;
    const botao = $('btn-export-receituario');
    botao.disabled = !completo;
    $('purchase-validation').textContent = completo
      ? 'Áreas informadas. Quantidades calculadas para os hectares indicados.'
      : `Informe uma área maior que zero para cada talhão${pendentes.length ? ` (${pendentes.length} pendente(s))` : ''} antes de exportar.`;

    const itens = calcularItensCompra(laudo);
    if (!itens.length) {
      $('purchase-totals').innerHTML = '<p class="text-sm text-slate-300">Preencha as áreas para visualizar as quantidades recomendadas. Se o laudo não exigir intervenções, não há insumos corretivos para comprar.</p>';
      return;
    }

    const notaParcial = completo ? '' : '<p class="mb-3 text-xs font-semibold text-amber-200">Prévia parcial: os totais abaixo consideram somente os talhões com área preenchida.</p>';
    $('purchase-totals').innerHTML = `
      ${notaParcial}
      <div class="space-y-4">
        ${itens.map((item) => `
          <article class="rounded-2xl border border-slate-800 bg-slate-950/50 p-4">
            <div class="flex flex-wrap items-baseline justify-between gap-2">
              <div>
                <p class="text-xs font-bold uppercase tracking-wider text-slate-300">${esc(item.categoria)}</p>
                <h4 class="mt-1 text-lg font-extrabold text-slate-50">${esc(item.nome)}</h4>
              </div>
              <p class="tabular text-2xl font-extrabold text-emerald-300">${nf(item.total, item.unidade === 't' ? 2 : 1)} ${esc(item.unidade)}</p>
            </div>
            ${item.produtos.length ? `<p class="mt-2 text-sm text-slate-300">Produtos equivalentes (escolha uma alternativa): ${item.produtos.map((produto) => esc(produto.nome)).join(' · ')}</p>` : ''}
            <ul class="mt-3 space-y-1 border-t border-slate-800 pt-3 text-sm text-slate-200">
              ${item.detalhes.map((detalhe) => `<li class="flex flex-wrap justify-between gap-x-4 gap-y-1"><span>Talhão ${esc(detalhe.talhao)} · ${esc(detalhe.profundidade)} · ${nf(detalhe.area, 2)} ha × ${nf(detalhe.dose, detalhe.doseUnidade === 't/ha' ? 2 : 1)} ${esc(detalhe.doseUnidade)}</span><strong>${nf(detalhe.total, item.unidade === 't' ? 2 : 1)} ${esc(item.unidade)}</strong></li>`).join('')}
            </ul>
          </article>`).join('')}
      </div>`;
  }

  function montarReceituarioImprimivel(laudo) {
    const metadados = laudo.metadados || {};
    const itens = calcularItensCompra(laudo);
    const areas = listarTalhoes(laudo).map((talhao) => ({
      talhao,
      area: Number(state.areasTalhoes[talhao]),
    }));
    $('print-receituario').innerHTML = `
      <header class="print-report-header">
        <p>LaudoSolo · Receituário de insumos</p>
        <h1>Resumo de compra por talhão</h1>
        <p>Fazenda: ${esc(metadados.nome_fazenda || '—')} · Cliente: ${esc(metadados.cliente_proprietario || '—')}</p>
        <p>Localidade: ${esc(metadados.localidade || '—')} · Laudo: ${esc(metadados.protocolo || laudo.report_id)}</p>
        <p>Gerado em ${new Date().toLocaleDateString('pt-BR')} · Áreas informadas pelo usuário</p>
      </header>
      <h2>Áreas consideradas</h2>
      <table><thead><tr><th>Talhão</th><th>Área</th></tr></thead><tbody>
        ${areas.map((item) => `<tr><td>${esc(item.talhao)}</td><td>${nf(item.area, 2)} ha</td></tr>`).join('')}
      </tbody></table>
      <h2>Quantidades totais recomendadas</h2>
      ${itens.length ? itens.map((item) => `
        <article class="print-product">
          <h3>${esc(item.nome)} — ${nf(item.total, item.unidade === 't' ? 2 : 1)} ${esc(item.unidade)}</h3>
          <p>Categoria: ${esc(item.categoria)}</p>
          ${item.produtos.length ? `<p>Produtos comerciais equivalentes (escolha apenas uma alternativa): ${item.produtos.map((produto) => esc(produto.nome)).join('; ')}</p>` : ''}
          <table><thead><tr><th>Talhão</th><th>Camada</th><th>Dose</th><th>Área</th><th>Quantidade</th></tr></thead><tbody>
            ${item.detalhes.map((detalhe) => `<tr><td>${esc(detalhe.talhao)}</td><td>${esc(detalhe.profundidade)}</td><td>${nf(detalhe.dose, detalhe.doseUnidade === 't/ha' ? 2 : 1)} ${esc(detalhe.doseUnidade)}</td><td>${nf(detalhe.area, 2)} ha</td><td>${nf(detalhe.total, item.unidade === 't' ? 2 : 1)} ${esc(item.unidade)}</td></tr>`).join('')}
          </tbody></table>
        </article>`).join('') : '<p>Não há insumos corretivos prescritos para este laudo.</p>'}
      <p class="print-report-note">As quantidades são estimativas calculadas pela dose por hectare multiplicada pela área informada. Produtos comerciais equivalentes são alternativas, não devem ser somados. Recomendações orientativas: valide o receituário com um Engenheiro Agrônomo antes da compra e aplicação.</p>`;
  }

  function campoMeta(rotulo, valor, destaque = false) {
    return `
      <div class="min-w-0">
        <dt class="text-xs font-bold uppercase tracking-wider text-slate-300">${esc(rotulo)}</dt>
        <dd class="mt-1 truncate ${destaque ? 'text-lg font-extrabold text-slate-50' : 'text-base font-semibold text-slate-100'}" title="${esc(valor || '')}">${esc(valor || '—')}</dd>
      </div>`;
  }

  function renderMetadados(laudo) {
    const m = laudo.metadados || {};
    return `
      <div class="fade-up rounded-3xl border border-slate-800 bg-slate-900/70 p-5 sm:p-6">
        <dl class="grid grid-cols-2 gap-x-6 gap-y-5 lg:grid-cols-4">
          ${campoMeta('Fazenda', m.nome_fazenda, true)}
          ${campoMeta('Localidade', m.localidade, true)}
          ${campoMeta('Laboratório', m.laboratorio, true)}
          ${campoMeta('Protocolo', m.protocolo, true)}
        </dl>
        <dl class="mt-5 grid grid-cols-2 gap-x-6 gap-y-4 border-t border-slate-800 pt-5 lg:grid-cols-4">
          ${campoMeta('Cliente', m.cliente_proprietario)}
          ${campoMeta('Emissão', m.data_emissao)}
          ${campoMeta('Método de P', METODOS_P[laudo.metodo_fosforo] || laudo.metodo_fosforo)}
          ${campoMeta('Arquivo', laudo.arquivo_nome)}
        </dl>
        <p class="mt-4 text-xs text-slate-300">
          Relatório <span class="font-mono text-slate-200">${esc(laudo.report_id.slice(0, 8))}</span> ·
          Gerado por Visão Computacional · processado em ${nf(laudo.tempo_processamento_s, 1)} s ·
          V₂ = ${nf(laudo.parametros.v2_percent, 0)}% · PRNT = ${nf(laudo.parametros.prnt_percent, 0)}%
        </p>
      </div>`;
  }

  function cartaoKpi({ id, rotulo, valor, sufixo = '', cor, sub, extra = '' }) {
    return `
      <article id="${id}" class="fade-up rounded-3xl border border-slate-800 bg-slate-900/70 p-5 sm:p-6">
        <h3 class="text-xs font-bold uppercase tracking-wider text-slate-300">${esc(rotulo)}</h3>
        <p class="tabular mt-3 text-4xl font-extrabold tracking-tight sm:text-5xl ${cor}">${valor}<span class="ml-1 text-lg font-bold text-slate-300">${esc(sufixo)}</span></p>
        ${extra}
        <p class="mt-3 text-sm text-slate-300">${esc(sub)}</p>
      </article>`;
  }

  function renderKpis(laudo) {
    const ind = laudo.indicadores;
    const v = ind.media_v_percent;
    const zona = zonaV(v);
    const corTexto = { critico: 'text-red-400', atencao: 'text-amber-300', equilibrado: 'text-emerald-400', indeterminado: 'text-slate-200' }[zona];
    const barra = `
      <div class="mt-4 h-2.5 w-full overflow-hidden rounded-full bg-slate-800" role="img" aria-label="V% médio ${nf(v, 1)} de 100">
        <div class="h-full rounded-full ${SEVERIDADE[zona].barra}" style="width:${Math.max(0, Math.min(100, v ?? 0))}%"></div>
      </div>`;

    const criticos = ind.talhoes_criticos;
    const corCriticos = criticos > 0 ? 'text-red-400' : 'text-emerald-400';

    const linhasP = ind.media_fosforo.length
      ? ind.media_fosforo
          .map(
            (m) => `
          <li class="flex items-baseline justify-between gap-3 border-t border-slate-800 pt-2 first:border-t-0 first:pt-0">
            <span class="text-sm font-semibold text-slate-200">${esc(METODOS_P[m.metodo] || m.metodo)} <span class="text-slate-300">(n=${m.amostras})</span></span>
            <span class="tabular text-lg font-extrabold text-emerald-300">${nf(m.media_mg_dm3, 1)} <span class="text-xs font-bold text-slate-300">mg/dm³</span></span>
          </li>`
          )
          .join('')
      : '<li class="text-sm text-slate-300">P não informado no laudo.</li>';

    const cartaoP = `
      <article id="kpi-fosforo" class="fade-up rounded-3xl border border-slate-800 bg-slate-900/70 p-5 sm:p-6">
        <h3 class="text-xs font-bold uppercase tracking-wider text-slate-300">Média de fósforo (P)</h3>
        <ul class="mt-4 space-y-2">${linhasP}</ul>
        <p class="mt-3 text-sm text-slate-300">Média agrupada por método de extração — Resina e Mehlich-1 não se misturam.</p>
      </article>`;

    return [
      cartaoKpi({
        id: 'kpi-v',
        rotulo: 'V% médio da fazenda',
        valor: nf(v, 1),
        sufixo: '%',
        cor: corTexto,
        extra: barra,
        sub: `Camadas superficiais · meta V₂ = ${nf(laudo.parametros.v2_percent, 0)}%`,
      }),
      cartaoKpi({
        id: 'kpi-criticos',
        rotulo: 'Talhões críticos',
        valor: `${criticos}`,
        sufixo: `/ ${ind.total_talhoes}`,
        cor: corCriticos,
        sub: 'Zona crítica: V% < 50% — intervenção urgente.',
      }),
      cartaoP,
    ].join('');
  }

  function renderAvisosGlobais(laudo) {
    const avisos = laudo.avisos || [];
    if (!avisos.length) return '';
    return `
      <details id="global-warnings-details" class="rounded-2xl border border-amber-400/40 bg-amber-400/10">
        <summary class="flex items-center justify-between gap-3 px-5 py-3.5 text-sm font-bold text-amber-100">
          <span>⚠️ Avisos de leitura e normalização (${avisos.length})</span>
          <svg class="chevron h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
        </summary>
        <ul class="list-disc space-y-1.5 border-t border-amber-400/30 px-9 py-4 text-sm text-amber-50">
          ${avisos.map((a) => `<li>${esc(a)}</li>`).join('')}
        </ul>
      </details>`;
  }

  function renderFiltros(laudo) {
    const contagem = { todos: laudo.talhoes.length, critico: 0, atencao: 0, equilibrado: 0, indeterminado: 0 };
    laudo.talhoes.forEach((t) => { contagem[t.severidade] = (contagem[t.severidade] || 0) + 1; });
    const opcoes = [['todos', 'Todos'], ['critico', 'Crítico'], ['atencao', 'Atenção'], ['equilibrado', 'Equilibrado']];
    $('severity-filter').innerHTML = opcoes
      .map(([chave, rotulo]) => {
        const ativo = state.filtro === chave;
        return `<button id="filter-${chave}" type="button" data-filter="${chave}" aria-pressed="${ativo}"
          class="rounded-full px-4 py-2 text-sm font-bold transition ${ativo ? 'bg-emerald-500 text-slate-950' : 'border border-slate-700 bg-slate-900 text-slate-100 hover:border-emerald-500/60'}">
          ${rotulo} <span class="${ativo ? 'text-slate-800' : 'text-slate-300'}">${contagem[chave] || 0}</span></button>`;
      })
      .join('');
  }

  function renderGrid(laudo) {
    const lista = laudo.talhoes
      .map((t, i) => ({ t, i }))
      .filter(({ t }) => state.filtro === 'todos' || t.severidade === state.filtro);
    $('talhao-count').textContent = `(${lista.length} de ${laudo.talhoes.length})`;
    $('talhao-grid').innerHTML = lista.length
      ? lista.map(({ t, i }) => renderTalhao(t, i)).join('')
      : '<p class="col-span-full rounded-2xl border border-slate-800 bg-slate-900/60 p-8 text-center text-slate-300">Nenhum talhão nesta categoria.</p>';
  }

  function caixaValor(rotulo, valor, sufixo, cor = 'text-slate-50') {
    return `
      <div class="rounded-2xl border border-slate-800 bg-slate-950/70 px-3 py-3 text-center">
        <p class="text-xs font-bold uppercase tracking-wider text-slate-300">${esc(rotulo)}</p>
        <p class="tabular mt-1 text-2xl font-extrabold ${cor}">${valor}<span class="ml-0.5 text-xs font-bold text-slate-300">${esc(sufixo)}</span></p>
      </div>`;
  }

  function miniDado(rotulo, valor) {
    return `<div class="flex items-baseline justify-between gap-2"><dt class="text-slate-300">${esc(rotulo)}</dt><dd class="tabular font-bold text-slate-100">${valor}</dd></div>`;
  }

  function chipStatus(texto, bom) {
    const cor = bom === true ? 'bg-emerald-500/15 text-emerald-300' : bom === false ? 'bg-amber-400/15 text-amber-300' : 'bg-slate-700/40 text-slate-200';
    return `<span class="rounded-md px-2 py-0.5 text-xs font-bold ${cor}">${esc(texto)}</span>`;
  }

  function renderEquilibrio(eq) {
    if (!eq) return '';
    const itens = [];
    if (eq.relacao_ca_mg !== null) itens.push(`<span class="text-slate-300">Ca/Mg</span> <b>${nf(eq.relacao_ca_mg, 1)}:1</b> ${chipStatus(eq.status_ca_mg, eq.status_ca_mg === 'ideal')}`);
    if (eq.relacao_mg_k !== null) itens.push(`<span class="text-slate-300">Mg/K</span> <b>${nf(eq.relacao_mg_k, 1)}:1</b> ${chipStatus(eq.status_mg_k, eq.status_mg_k === 'ideal')}`);
    if (eq.saturacao_k_percent !== null) itens.push(`<span class="text-slate-300">%K</span> <b>${nf(eq.saturacao_k_percent, 1)}%</b> ${chipStatus(eq.status_k, eq.status_k === 'adequada')}`);
    if (!itens.length) return '';
    return `<div class="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-slate-100">${itens.map((i) => `<span class="inline-flex items-center gap-1.5">${i}</span>`).join('')}</div>`;
  }

  function renderPrescricoes(t) {
    if (!t.prescricoes.length) {
      const msg = t.severidade === 'indeterminado'
        ? 'Dados insuficientes para prescrever (V% ou CTC indisponíveis).'
        : 'Sem intervenções corretivas necessárias para esta camada.';
      return `<p class="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm font-semibold text-emerald-200">${msg}</p>`;
    }
    return `<ul class="space-y-2.5">${t.prescricoes
      .map(
        (p) => `
      <li class="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
        <div class="flex items-start gap-3">
          <span class="mt-0.5 text-xl leading-none" aria-hidden="true">${ICONES_PRESCRICAO[p.tipo] || '•'}</span>
          <div class="min-w-0">
            <p class="text-xs font-bold uppercase tracking-wider text-slate-300">${esc(p.titulo)}${p.prioridade === 'alta' ? ' · <span class="text-red-300">prioridade alta</span>' : ''}</p>
            <p class="mt-0.5 text-lg font-extrabold leading-snug text-emerald-300">${esc(p.dose_texto)}</p>
            ${p.detalhe ? `<p class="mt-1 text-xs text-slate-300">${esc(p.detalhe)}</p>` : ''}
            <p class="mt-1.5 text-sm text-slate-200">${esc(p.justificativa)}</p>
          </div>
        </div>
      </li>`
      )
      .join('')}</ul>`;
  }

  function renderPrincipio(p, idx, i) {
    const pa = p.principio_ativo;
    if (!pa) return '';
    const teores = Object.entries(pa.teores || {})
      .map(([k, v]) => `<span class="rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-xs font-bold text-slate-100">${esc(k)} ${esc(v)}</span>`)
      .join(' ');
    const produtos = pa.produtos
      .map(
        (prod) => `
        <li class="rounded-xl border border-slate-800 bg-slate-900 px-3.5 py-3">
          <p class="font-bold text-slate-50">${esc(prod.nome)}</p>
          <p class="text-sm text-slate-300">${esc(prod.fabricante)}</p>
        </li>`
      )
      .join('');
    return `
      <section class="rounded-xl border border-slate-800 bg-slate-950/60 p-4" aria-labelledby="pa-${i}-${idx}">
        <p class="text-xs font-bold uppercase tracking-wider text-emerald-300">${esc(p.titulo)} · ${esc(pa.categoria)}</p>
        <h4 id="pa-${i}-${idx}" class="mt-1 text-base font-extrabold text-slate-50">${esc(pa.nome_quimico)}${pa.formula ? ` <span class="font-mono text-sm font-semibold text-slate-300">(${esc(pa.formula)})</span>` : ''}</h4>
        <p class="mt-1 text-sm text-slate-200">${esc(pa.indicacao)}</p>
        <p class="mt-2 text-sm font-semibold text-slate-100">Especificação: <span class="text-emerald-300">${esc(pa.especificacao_tecnica)}</span></p>
        <div class="mt-2 flex flex-wrap gap-1.5">${teores}</div>
        <p class="mt-4 text-xs font-bold uppercase tracking-wider text-slate-300">Produtos comerciais equivalentes</p>
        <ul class="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">${produtos}</ul>
      </section>`;
  }

  function renderTalhao(t, i) {
    const sev = SEVERIDADE[t.severidade] || SEVERIDADE.indeterminado;
    const b = t.balanco;
    const a = t.amostra;
    const corV = { critico: 'text-red-400', atencao: 'text-amber-300', equilibrado: 'text-emerald-400', indeterminado: 'text-slate-100' }[t.severidade];
    const inconsistencia = b.inconsistencia_calculo
      ? `<div class="mt-3 rounded-xl border border-amber-400/50 bg-amber-400/10 p-3 text-sm text-amber-100">
           <p class="font-extrabold">⚠️ inconsistencia_calculo = true</p>
           <ul class="mt-1 list-disc space-y-0.5 pl-5">${b.detalhes_inconsistencia.map((d) => `<li>${esc(d)}</li>`).join('')}</ul>
         </div>`
      : '';
    const fosforo = t.fosforo;
    const chipP = fosforo.nivel !== 'indeterminado'
      ? `<span class="rounded-md px-2 py-0.5 text-xs font-bold ${NIVEL_P[fosforo.nivel] || NIVEL_P.indeterminado}" title="${esc(fosforo.tabela_referencia || '')}">${esc(fosforo.nivel_rotulo)}</span>`
      : '';
    const outrosAvisos = (t.avisos || []).filter((av) => !b.detalhes_inconsistencia.includes(av));
    const avisos = outrosAvisos.length
      ? `<ul class="mt-3 space-y-1 text-xs text-slate-300">${outrosAvisos.map((av) => `<li>• ${esc(av)}</li>`).join('')}</ul>`
      : '';
    const principios = t.prescricoes.map((p, idx) => renderPrincipio(p, idx, i)).join('');
    const expansivel = principios
      ? `<details id="detalhes-talhao-${i}" class="mt-4 rounded-xl border border-slate-800 bg-slate-900/60">
           <summary id="toggle-produtos-${i}" class="flex items-center justify-between gap-3 px-4 py-3.5 text-sm font-extrabold text-slate-100">
             <span>Princípio ativo e produtos equivalentes</span>
             <svg class="chevron h-5 w-5 text-emerald-300" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
           </summary>
           <div class="space-y-3 border-t border-slate-800 p-3">${principios}</div>
         </details>`
      : '';

    return `
      <article id="talhao-${i}" class="talhao-card fade-up relative overflow-hidden rounded-3xl border ${sev.borda} bg-slate-900/70 p-5" style="animation-delay:${Math.min(i, 8) * 40}ms">
        <span class="absolute inset-y-0 left-0 w-1.5 ${sev.barra}" aria-hidden="true"></span>
        <header class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <p class="text-xs font-bold uppercase tracking-wider text-slate-300">Talhão</p>
            <h4 class="truncate text-3xl font-extrabold tracking-tight text-slate-50" title="${esc(t.talhao)}">${esc(t.talhao)}</h4>
          </div>
          <span class="shrink-0 rounded-full px-3 py-1.5 text-sm font-extrabold ${sev.pill}" title="${esc(t.zona_risco)}">${sev.rotulo}</span>
        </header>

        <div class="mt-3 flex flex-wrap gap-2 text-sm">
          <span class="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 font-bold text-slate-100">📏 ${esc(t.profundidade_rotulo)}${t.camada_superficial ? '' : ' · subsuperfície'}</span>
          <span class="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 font-bold text-slate-100" title="${esc(t.textura.solo_provavel || t.textura.observacao || '')}">🧱 ${esc(t.textura.classe)}</span>
        </div>
        ${t.textura.solo_provavel || t.textura.observacao ? `<p class="mt-2 text-xs text-slate-300">${esc(t.textura.solo_provavel || t.textura.observacao)}</p>` : ''}

        <div class="mt-4 grid grid-cols-3 gap-2.5">
          ${caixaValor('SB', nf(b.sb_cmolc, 2), 'cmolc')}
          ${caixaValor('CTC', nf(b.ctc_cmolc, 2), 'cmolc')}
          ${caixaValor('V%', nf(b.v_percent, 1), '%', corV)}
        </div>

        <dl class="mt-3 grid grid-cols-2 gap-x-5 gap-y-1.5 text-sm">
          ${miniDado('m%', `${nf(b.m_percent, 1)}%`)}
          ${miniDado('pH CaCl₂', nf(a.ph_cacl2, 1))}
          ${miniDado('M.O.', `${nf(a.mo_g_dm3, 0)} g/dm³`)}
          ${miniDado('P', `${nf(a.p_mg_dm3, 1)} mg/dm³ ${chipP}`)}
        </dl>
        ${renderEquilibrio(t.equilibrio)}
        ${inconsistencia}

        <h5 class="mb-2.5 mt-5 text-xs font-bold uppercase tracking-wider text-slate-300">Prescrições técnicas</h5>
        ${renderPrescricoes(t)}
        ${expansivel}
        ${avisos}
      </article>`;
  }

  // ------------------------------------------------------------------ //
  // Ações
  // ------------------------------------------------------------------ //
  function startSteps() {
    stopSteps();
    state.stepIndex = 0;
    stepTimer = window.setInterval(() => {
      if (state.view !== 'processing') return stopSteps();
      if (state.stepIndex < STEPS.length - 1) setState({ stepIndex: state.stepIndex + 1 });
    }, 3800);
  }

  function stopSteps() {
    if (stepTimer) {
      window.clearInterval(stepTimer);
      stepTimer = null;
    }
  }

  function validarArquivo(file) {
    const nome = (file.name || '').toLowerCase();
    const ok = file.type === 'application/pdf' || file.type.startsWith('image/') || /\.(pdf|jpe?g|png|webp|heic|heif)$/.test(nome);
    if (!ok) return 'Formato não suportado. Envie PDF, JPEG, PNG, WEBP ou HEIC.';
    if (file.size === 0) return 'O arquivo selecionado está vazio.';
    if (file.size > MAX_UPLOAD_BYTES) return `O arquivo (${nf(file.size / 1048576, 1)} MB) excede o limite de 20 MB.`;
    return null;
  }

  async function lerJson(resp) {
    try {
      return await resp.json();
    } catch (_) {
      return null;
    }
  }

  function montarErro(status, corpo) {
    const e = corpo && corpo.erro ? corpo.erro : null;
    const codigo = e ? e.codigo : 'ERRO_HTTP';
    const mensagem = e ? e.mensagem : `O servidor respondeu com HTTP ${status}.`;
    if (codigo === 'DOCUMENTO_NAO_AGRONOMICO') {
      return {
        tipo: 'aviso',
        titulo: 'Documento ignorado — não é um laudo de fertilidade do solo',
        mensagem,
        detalhes: 'Certificados (ex.: PAQLF/Embrapa) e ensaios geoquímicos são arquivados em storage/ignorados/.',
      };
    }
    const titulos = {
      ARQUIVO_INVALIDO: 'Formato de arquivo não suportado',
      ARQUIVO_CORROMPIDO: 'Arquivo ilegível ou corrompido',
      ARQUIVO_MUITO_GRANDE: 'Arquivo acima do limite',
      CONFIGURACAO_AUSENTE: 'Servidor sem chave do Gemini',
      EXTRATOR_INDISPONIVEL: 'Ollama local indisponível',
      FALHA_NA_EXTRACAO: 'Falha na leitura do laudo',
      PARAMETROS_INVALIDOS: 'Parâmetros inválidos',
      REQUISICAO_INVALIDA: 'Requisição inválida',
    };
    return { tipo: 'erro', titulo: titulos[codigo] || 'Não foi possível processar o laudo', mensagem, detalhes: codigo };
  }

  async function enviarArquivo(file) {
    const problema = validarArquivo(file);
    if (problema) {
      setState({ view: 'upload', erro: { tipo: 'erro', titulo: 'Arquivo inválido', mensagem: problema } });
      return;
    }
    const v2 = parseFloat($('param-v2').value);
    const prnt = parseFloat($('param-prnt').value);
    if (!(v2 > 0 && v2 <= 100) || !(prnt > 0 && prnt <= 100)) {
      setState({ view: 'upload', erro: { tipo: 'erro', titulo: 'Parâmetros de calagem inválidos', mensagem: 'V₂ e PRNT devem estar entre 1 e 100.' } });
      $('advanced-params').open = true;
      return;
    }

    const form = new FormData();
    form.append('arquivo', file, file.name || 'laudo');
    form.append('v2', String(v2));
    form.append('prnt', String(prnt));
    form.append('provider', state.provider);

    abortController = new AbortController();
    const uploadTimeout = state.provider === 'ollama' ? OLLAMA_UPLOAD_TIMEOUT_MS : GEMINI_UPLOAD_TIMEOUT_MS;
    const timeout = window.setTimeout(() => abortController.abort(), uploadTimeout);
    setState({ view: 'processing', file, erro: null, processingTitle: 'Analisando o laudo…' });
    startSteps();
    window.scrollTo({ top: 0, behavior: 'smooth' });

    try {
      const resp = await fetch(`${API}/laudos/upload`, { method: 'POST', body: form, signal: abortController.signal });
      const corpo = await lerJson(resp);
      if (!resp.ok || !corpo || !corpo.laudo) throw { http: resp.status, corpo };
      mostrarResultado(corpo.laudo);
    } catch (falha) {
      stopSteps();
      let erro;
      if (falha && falha.http !== undefined) erro = montarErro(falha.http, falha.corpo);
      else if (falha && falha.name === 'AbortError')
        erro = { tipo: 'erro', titulo: 'Tempo esgotado', mensagem: 'O servidor demorou demais para responder. Tente novamente com uma imagem mais leve.' };
      else
        erro = { tipo: 'erro', titulo: 'Sem conexão com o servidor', mensagem: 'Verifique sua conexão e se o backend está em execução.', detalhes: String(falha && falha.message ? falha.message : falha) };
      setState({ view: 'upload', erro });
    } finally {
      window.clearTimeout(timeout);
      abortController = null;
    }
  }

  function mostrarResultado(laudo) {
    stopSteps();
    history.replaceState(null, '', `#laudo=${laudo.report_id}`);
    setState({ view: 'results', laudo, erro: null, filtro: 'todos', areasTalhoes: {} });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async function carregarLaudo(reportId) {
    setState({ view: 'processing', file: null, erro: null, processingTitle: 'Carregando diagnóstico salvo…', stepIndex: STEPS.length - 1 });
    try {
      const resp = await fetch(`${API}/laudos/${encodeURIComponent(reportId)}`);
      const corpo = await lerJson(resp);
      if (!resp.ok || !corpo) throw { http: resp.status, corpo };
      mostrarResultado(corpo);
    } catch (falha) {
      history.replaceState(null, '', window.location.pathname + window.location.search);
      const erro = falha && falha.http !== undefined
        ? montarErro(falha.http, falha.corpo)
        : { tipo: 'erro', titulo: 'Sem conexão com o servidor', mensagem: 'Não foi possível carregar o laudo salvo.' };
      setState({ view: 'upload', erro });
    }
  }

  function novoLaudo() {
    history.replaceState(null, '', window.location.pathname + window.location.search);
    ['input-camera', 'input-file'].forEach((id) => { $(id).value = ''; });
    setState({ view: 'upload', laudo: null, file: null, erro: null, filtro: 'todos', areasTalhoes: {} });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function exportarReceituario() {
    const laudo = state.laudo;
    if (!laudo) return;
    const talhaoPendente = listarTalhoes(laudo).find((talhao) => {
      const area = Number(state.areasTalhoes[talhao]);
      return !Number.isFinite(area) || area <= 0;
    });
    if (talhaoPendente) {
      $('purchase-validation').textContent = `Informe uma área maior que zero para o talhão ${talhaoPendente} antes de exportar.`;
      Array.from($('purchase-area-fields').querySelectorAll('[data-area-talhao]'))
        .find((campo) => campo.dataset.areaTalhao === talhaoPendente)
        ?.focus();
      return;
    }

    montarReceituarioImprimivel(laudo);
    const limparModoImpressao = () => document.body.classList.remove('printing-receituario');
    window.addEventListener('afterprint', limparModoImpressao, { once: true });
    document.body.classList.add('printing-receituario');
    window.print();
  }

  async function verificarSaude() {
    const provider = state.provider;
    try {
      const ctrl = new AbortController();
      const t = window.setTimeout(() => ctrl.abort(), 6000);
      const resp = await fetch(`${API_BASE}/health`, { signal: ctrl.signal, cache: 'no-store' });
      window.clearTimeout(t);
      const dados = await lerJson(resp);
      if (!resp.ok || !dados) throw new Error('health');
      if (provider !== state.provider) return;
      const disponivel = provider === 'ollama' ? dados.ollama_disponivel : dados.gemini_configurado;
      setState({ health: { estado: disponivel ? 'online' : 'parcial' } });
    } catch (_) {
      if (provider === state.provider) setState({ health: { estado: 'offline' } });
    }
  }

  // ------------------------------------------------------------------ //
  // Eventos
  // ------------------------------------------------------------------ //
  function onFiles(lista) {
    const file = lista && lista[0];
    if (file) enviarArquivo(file);
  }

  function bind() {
    const provSelect = $('provider-select');
    if (provSelect) {
      provSelect.addEventListener('change', (event) => {
        const provider = event.target.value;
        if (provider !== 'gemini' && provider !== 'ollama') return;
        setState({ provider, health: { estado: 'verificando' } });
        verificarSaude();
      });
    }
    $('btn-camera').addEventListener('click', () => $('input-camera').click());
    $('btn-file').addEventListener('click', () => $('input-file').click());
    $('input-camera').addEventListener('change', (e) => onFiles(e.target.files));
    $('input-file').addEventListener('change', (e) => onFiles(e.target.files));
    $('purchase-area-fields').addEventListener('input', (event) => {
      const campo = event.target.closest('[data-area-talhao]');
      if (!campo) return;
      state.areasTalhoes[campo.dataset.areaTalhao] = campo.value;
      if (state.laudo) renderTotaisCompras(state.laudo);
    });
    $('btn-export-receituario').addEventListener('click', exportarReceituario);

    const zona = $('dropzone');
    ['dragenter', 'dragover'].forEach((nome) =>
      zona.addEventListener(nome, (e) => {
        e.preventDefault();
        zona.classList.add('is-dragover');
      })
    );
    ['dragleave', 'drop'].forEach((nome) =>
      zona.addEventListener(nome, (e) => {
        e.preventDefault();
        zona.classList.remove('is-dragover');
      })
    );
    zona.addEventListener('drop', (e) => onFiles(e.dataTransfer && e.dataTransfer.files));
    // Evita que soltar um arquivo fora da zona navegue para o arquivo.
    window.addEventListener('dragover', (e) => e.preventDefault());
    window.addEventListener('drop', (e) => e.preventDefault());

    $('btn-new').addEventListener('click', novoLaudo);
    $('btn-copy-link').addEventListener('click', async () => {
      const botao = $('btn-copy-link');
      try {
        await navigator.clipboard.writeText(window.location.href);
        botao.textContent = 'Link copiado ✓';
      } catch (_) {
        botao.textContent = 'Copie pela barra de endereço';
      }
      window.setTimeout(() => { botao.textContent = 'Copiar link'; }, 2200);
    });

    $('severity-filter').addEventListener('click', (e) => {
      const alvo = e.target.closest('[data-filter]');
      if (alvo) setState({ filtro: alvo.dataset.filter });
    });
    $('error-banner').addEventListener('click', (e) => {
      if (e.target.closest('#btn-dismiss-error')) setState({ erro: null });
    });
  }

  function iniciarAbertura() {
    const tela = $('intro-screen');
    const video = $('intro-video');
    const pular = $('intro-skip');
    const encerrar = () => {
      video.pause();
      tela.classList.add('is-hidden');
    };

    pular.addEventListener('click', encerrar, { once: true });
    video.addEventListener('ended', encerrar, { once: true });
    video.addEventListener('error', encerrar, { once: true });

    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      pular.textContent = 'Entrar no sistema';
      return;
    }

    video.play().catch(() => {
      pular.textContent = 'Entrar no sistema';
    });
  }

  function init() {
    iniciarAbertura();
    bind();
    render();
    verificarSaude();
    window.setInterval(verificarSaude, HEALTH_INTERVAL_MS);
    const correspondencia = window.location.hash.match(/^#laudo=([0-9a-f]{32})$/);
    if (correspondencia) carregarLaudo(correspondencia[1]);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
