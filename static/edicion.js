// Corazas, alarmas para varios equipos (reglas), ajustes de las alarmas inteligentes y filas de las tablas.
// Se carga antes del script principal de index.html: aquí solo hay funciones y estado propio.

let configVer = null, CONFIG = { reglas: [], incluidas: [], tablas: {} }, configError = '';
let CORAZAS = null, corazasError = '', corazasEn = 0;

async function cargarConfig(redibujar = true) {
  try {
    const r = await fetch('/api/config', { cache: 'no-store' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || 'Error ' + r.status);
    const antes = CONFIG.tablas;
    configVer = d.v; configError = '';
    CONFIG = { reglas: d.reglas || [], incluidas: d.incluidas || [], tablas: d.tablas || {} };
    // Las tablas que cambiaron vuelven a su selección de filas compartida
    Object.keys(visibleVarsByTag).forEach(t => {
      const T = t.toUpperCase();
      if (JSON.stringify(antes[T]) !== JSON.stringify(CONFIG.tablas[T])) delete visibleVarsByTag[t];
    });
    if (redibujar && ['tabla', 'resumen', 'reglas'].includes(viewMode) && !(MODO_MOVIL && mvPantalla !== 'resumen')) renderCurrentView();
  } catch (e) { configError = e.message; if (viewMode === 'reglas') renderReglas(); }
}
async function enviarConfig(body, url = '/api/config') {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Clave-Edicion': edicionClave }, body: JSON.stringify({ ...body, nombre: edicionNombre }) });
  const d = await r.json().catch(() => ({}));
  if (r.status === 401 || r.status === 503) { salirEdicion(); throw new Error((d.detail || 'Clave incorrecta') + '. Vuelve a entrar al modo edición.'); }
  if (!r.ok) throw new Error(d.detail || 'No se pudo guardar.');
  return d;
}

// ===== Corazas =====
const CORAZA_AVISO_DIAS = 7;
async function cargarCorazas() {
  if (Date.now() - corazasEn < 10 * 60000 && CORAZAS) return;
  try {
    const r = await fetch('/api/corazas', { cache: 'no-store' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || 'Error ' + r.status);
    CORAZAS = d.corazas || []; corazasError = ''; corazasEn = Date.now();
  } catch (e) { corazasError = e.message; }
  const b = document.getElementById('btnCorazas'), n = corazasPorCambiar().length;
  if (b) { b.classList.toggle('con-alarmas', corazasPorCambiar().some(c => c.dias <= 2)); btnTexto(b, n ? `Corazas (${n})` : 'Corazas'); }
  if (viewMode === 'corazas') renderCorazas();
  renderMovil();
}
function fechaDia(txt) { const [a, m, d] = String(txt).split('-').map(Number); return new Date(a, m - 1, d); }
function diasDesdeHoy(txt) { const h = new Date(); return Math.round((fechaDia(txt) - new Date(h.getFullYear(), h.getMonth(), h.getDate())) / 86400000); }
function fechaCorta(txt) { return txt ? String(txt).split('-').reverse().join('-') : '—'; }
function listaCorazas() {
  return (CORAZAS || []).map(c => ({ ...c, dias: c.cambio_proyectado ? diasDesdeHoy(c.cambio_proyectado) : null }))
    .sort((a, b) => (a.dias ?? 999) - (b.dias ?? 999));
}
function corazasPorCambiar() { return listaCorazas().filter(c => c.dias != null && c.dias <= CORAZA_AVISO_DIAS); }
function textoDias(d) { return d == null ? '—' : d < 0 ? `vencido hace ${-d} día${d === -1 ? '' : 's'}` : d === 0 ? 'hoy' : d === 1 ? 'mañana' : `en ${d} días`; }
function claseDias(d) { return d == null ? '' : d <= 2 ? 'cz-crit' : d <= CORAZA_AVISO_DIAS ? 'cz-warn' : ''; }
function notaLecturaCorazas() {
  const f = (CORAZAS || []).map(c => c.fecha_lectura).sort();
  if (!f.length) return '';
  const u = f[f.length - 1], edad = -diasDesdeHoy(u);
  return `Última lectura: ${fechaCorta(u)}` + (edad > 3 ? ` (hace ${edad} días: las fechas proyectadas pueden haber cambiado)` : '');
}
function renderCorazas() {
  cargarCorazas();
  const l = listaCorazas(), prox = corazasPorCambiar();
  let h = `<div class="card"><h2>Desgaste de corazas</h2><div class="pa-bar"><button type="button" class="pa-volver" onclick="setView('tabla')">← Volver al panel principal</button>
    <span style="color:var(--muted);">${notaLecturaCorazas()}</span></div>`;
  if (corazasError) h += `<p style="color:#b91c1c;">No se pudo cargar: ${escHtml(corazasError)}</p>`;
  if (!CORAZAS) return setMainHTML(h + (corazasError ? '' : '<p>Cargando…</p>') + '</div>');
  if (!l.length) return setMainHTML(h + '<p>Todavía no hay lecturas cargadas.</p></div>');
  if (prox.length) h += `<div class="ed-aviso"><b>Cambio proyectado en ${CORAZA_AVISO_DIAS} días o menos:</b> ${prox.map(c => `${escHtml(c.equipo)} (${textoDias(c.dias)})`).join(', ')}.</div>`;
  h += `<table class="hours-table ed-tabla" style="table-layout:auto;"><thead><tr><th>Chancador</th><th>Cambio proyectado</th><th class="num">Remanente</th><th>Inicio del ciclo</th><th class="num">Días de uso</th><th class="num">Tonelaje por mm</th></tr></thead><tbody>`
    + l.map(c => `<tr><td><b>${escHtml(c.equipo)}</b></td><td class="${claseDias(c.dias)}">${fechaCorta(c.cambio_proyectado)}<div class="pa-sub" style="text-align:left;">${textoDias(c.dias)}</div></td>
      <td class="num">${Math.round(c.remanente_mm)} mm</td><td>${fechaCorta(c.inicio_ciclo)}</td><td class="num">${c.dias_ciclo}</td>
      <td class="num">${c.ton_por_mm != null ? Math.round(c.ton_por_mm).toLocaleString('es-CL') + ' t/mm' : '—'}</td></tr>`).join('')
    + `</tbody></table><p style="color:var(--muted);font-size:0.8rem;">Datos del reporte Power BI «Histórico desgaste manto chancado», copiados a mano: no se actualizan solos. La fecha proyectada es la del reporte.</p></div>`;
  setMainHTML(h);
}
function mvHtmlCorazas() {
  if (!CORAZAS || !CORAZAS.length) return '';
  const prox = corazasPorCambiar();
  let h = `<section class="mv-sec"><button type="button" class="mv-sec-head" onclick="mvToggle('corazas')"><span>${mvAbierto.corazas ? '▼' : '▶'} Corazas por cambiar</span>
    <span class="mv-cuenta ${prox.some(c => c.dias <= 2) ? 'crit' : prox.length ? 'warn' : 'ok'}">${prox.length}</span></button>`;
  if (!mvAbierto.corazas) return h + '</section>';
  h += `<p class="mv-nota">${notaLecturaCorazas()}</p>` + listaCorazas().map(c => `<div class="mv-senal ${c.dias != null && c.dias <= 2 ? 'crit' : 'warn'}"${c.dias == null || c.dias > CORAZA_AVISO_DIAS ? ' style="background:#f8fafc;border-color:#cbd5e1;"' : ''}><div><b>${escHtml(c.equipo)}</b> · ${fechaCorta(c.cambio_proyectado)} (${textoDias(c.dias)})</div>
      <div class="mv-al-sub">Remanente ${Math.round(c.remanente_mm)} mm · ${c.dias_ciclo} días de uso</div></div>`).join('');
  return h + '</section>';
}

// ===== Cintas =====
let CINTAS = null, cintasError = '', cintasEn = 0;
const MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];
async function cargarCintas() {
  if (Date.now() - cintasEn < 10 * 60000 && CINTAS) return;
  try {
    const r = await fetch('/api/cintas', { cache: 'no-store' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || 'Error ' + r.status);
    CINTAS = d.cintas || []; cintasError = ''; cintasEn = Date.now();
  } catch (e) { cintasError = e.message; }
  const n = listaCintas().filter(c => c.falta != null && c.falta <= 0).length, b = document.getElementById('btnCintas');
  if (b) btnTexto(b, n ? `Cintas (${n})` : 'Cintas');
  if (viewMode === 'cintas') renderCintas();
  renderMovil();
}
// Meses entre el mes de una fecha y el mes actual (0 = este mes, 1 = el próximo)
function mesesDesdeHoy(txt) { const d = fechaDia(txt), h = new Date(); return (d.getFullYear() - h.getFullYear()) * 12 + d.getMonth() - h.getMonth(); }
function mesTexto(txt) { const d = fechaDia(txt); return `${MESES[d.getMonth()]} ${d.getFullYear()}`; }
function listaCintas() {
  return (CINTAS || []).map(c => ({ ...c, falta: c.mes_cambio ? mesesDesdeHoy(c.mes_cambio) : null,
    exceso: c.meses_uso != null && c.frecuencia_meses != null && c.meses_uso > c.frecuencia_meses ? c.meses_uso - c.frecuencia_meses : 0 }))
    .sort((a, b) => (a.falta ?? 0.5) - (b.falta ?? 0.5) || b.exceso - a.exceso || a.equipo.localeCompare(b.equipo));
}
function textoFaltaCinta(c) {
  if (c.falta == null) return 'el reporte no trae fecha';
  return c.falta < 0 ? `hace ${-c.falta} mes${c.falta === -1 ? '' : 'es'}: confirmar si se cambió` : c.falta === 0 ? 'este mes' : c.falta === 1 ? 'el próximo mes' : `en ${c.falta} meses`;
}
function claseCinta(c) { return c.falta == null ? 'cz-warn' : c.falta <= 0 ? 'cz-crit' : c.falta === 1 ? 'cz-warn' : ''; }
function notaCintas() {
  if (!CINTAS || !CINTAS.length) return '';
  const r = CINTAS.map(c => c.actualizado_reporte).sort()[0], m = CINTAS[0].mes_ref;
  return `Reporte del ${fechaCorta(r)}, meses de uso a ${mesTexto(m)}` + (mesesDesdeHoy(m) < 0 ? ' (falta actualizar este mes)' : '');
}
function renderCintas() {
  cargarCintas();
  const l = listaCintas();
  let h = `<div class="card"><h2>Plan de cambio de cintas</h2><div class="pa-bar"><button type="button" class="pa-volver" onclick="setView('tabla')">← Volver al panel principal</button>
    <span style="color:var(--muted);">${notaCintas()}</span></div>`;
  if (cintasError) h += `<p style="color:#b91c1c;">No se pudo cargar: ${escHtml(cintasError)}</p>`;
  if (!CINTAS) return setMainHTML(h + (cintasError ? '' : '<p>Cargando…</p>') + '</div>');
  if (!l.length) return setMainHTML(h + '<p>Todavía no hay plan cargado.</p></div>');
  const nombres = x => x.map(c => escHtml(c.equipo)).join(', '), hoy = l.filter(c => c.falta != null && c.falta <= 0), prox = l.filter(c => c.falta === 1), pas = l.filter(c => c.exceso);
  h += `<div class="ed-aviso">${hoy.length ? `<div><b>Cambio este mes:</b> ${nombres(hoy)}</div>` : ''}${prox.length ? `<div><b>El próximo mes:</b> ${nombres(prox)}</div>` : ''}${pas.length ? `<div><b>Con más uso que su frecuencia:</b> ${nombres(pas)}</div>` : ''}</div>
    <table class="hours-table ed-tabla" style="table-layout:auto;"><thead><tr><th>Cinta</th><th>Cambio planificado</th><th class="num">Meses de uso</th><th class="num">Frecuencia</th><th class="num">Horas del cambio</th></tr></thead><tbody>`
    + l.map(c => `<tr><td style="white-space:nowrap;"><b>${escHtml(c.equipo)}</b></td><td class="${claseCinta(c)}">${c.mes_cambio ? mesTexto(c.mes_cambio) : 'Sin fecha'}<div class="pa-sub" style="text-align:left;">${textoFaltaCinta(c)}${c.marcado_en_mes && c.falta > 0 ? ` · el reporte también marca un cambio en ${mesTexto(c.mes_ref)}` : ''}</div></td>
      <td class="num ${c.exceso ? 'cz-warn' : ''}">${c.meses_uso ?? '—'}${c.exceso ? `<div class="pa-sub">${c.exceso} más</div>` : ''}</td><td class="num">${c.frecuencia_meses ?? '—'} meses</td>
      <td class="num">${c.horas_cambio != null ? fmtValor(c.horas_cambio) + ' h' : '—'}</td></tr>`).join('')
    + `</tbody></table><p style="color:var(--muted);font-size:0.8rem;">Copiado de los reportes Power BI «Proyección cambio cinta» y «Estándares»: no se actualiza solo. El plan es por mes, no por día, y no indica si el cambio ya se hizo.</p></div>`;
  setMainHTML(h);
}
function mvHtmlCintas() {
  if (!CINTAS || !CINTAS.length) return '';
  const l = listaCintas().filter(c => c.falta == null || c.falta <= 1 || c.exceso), n = l.filter(c => c.falta != null && c.falta <= 0).length;
  let h = `<section class="mv-sec"><button type="button" class="mv-sec-head" onclick="mvToggle('cintas')"><span>${mvAbierto.cintas ? '▼' : '▶'} Cintas por cambiar este mes</span>
    <span class="mv-cuenta ${n ? 'warn' : 'ok'}">${n}</span></button>`;
  if (!mvAbierto.cintas) return h + '</section>';
  h += `<p class="mv-nota">Este mes, el próximo y las pasadas de frecuencia. ${notaCintas()}</p>` + l.map(c => `<div class="mv-senal ${c.falta != null && c.falta <= 0 ? 'crit' : 'warn'}"><div><b>${escHtml(c.equipo)}</b> · ${c.mes_cambio ? mesTexto(c.mes_cambio) : 'sin fecha'}</div>
      <div class="mv-al-sub">${c.meses_uso} meses de uso, frecuencia ${c.frecuencia_meses}${c.horas_cambio != null ? ` · cambio de ${fmtValor(c.horas_cambio)} h` : ''}</div></div>`).join('');
  return h + '</section>';
}

// ===== Polines =====
let POLINES = null, polinesError = '', polinesEn = 0;
async function cargarPolines() {
  if (Date.now() - polinesEn < 10 * 60000 && POLINES) return;
  try {
    const r = await fetch('/api/polines', { cache: 'no-store' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || 'Error ' + r.status);
    POLINES = d; polinesError = ''; polinesEn = Date.now();
  } catch (e) { polinesError = e.message; }
  const b = document.getElementById('btnPolines'), n = POLINES ? (POLINES.criticos || []).length : 0;
  if (b) btnTexto(b, n ? `Polines (${n})` : 'Polines');
  if (viewMode === 'polines') renderPolines();
  renderMovil();
}
const POL_POS = { LD: 'lado derecho', LI: 'lado izquierdo', CC: 'central', COLLER: 'coller', ESTAC: 'estación completa' };
// Correas con polines críticos, de más a menos: [{equipo, area, filas, est: [{donde, pos: [...]}]}]
function polinesPorCorrea() {
  const por = {};
  (POLINES.criticos || []).forEach(f => { (por[f.equipo] = por[f.equipo] || { equipo: f.equipo, area: f.area, filas: [] }).filas.push(f); });
  return Object.values(por).map(g => {
    const est = {};
    g.filas.forEach(f => {
      const k = (f.mesa || '') + '|' + f.estacion;
      (est[k] = est[k] || { mesa: f.mesa, n: Number(f.estacion), donde: `${f.mesa ? (/^\d+$/.test(f.mesa) ? 'mesa ' : '') + f.mesa.toLowerCase() + ', ' : ''}est. ${f.estacion}`, pos: [], alta: false }).pos.push(f.posicion);
      if (f.criticidad === 'ALTA') est[k].alta = true;
    });
    return { ...g, est: Object.values(est).sort((a, b) => String(a.mesa || '').localeCompare(String(b.mesa || ''), 'es', { numeric: true }) || a.n - b.n) };
  }).sort((a, b) => b.filas.length - a.filas.length || a.equipo.localeCompare(b.equipo));
}
function notaPolines() {
  if (!POLINES || !POLINES.semana) return '';
  const edad = -diasDesdeHoy(POLINES.emitido);
  return `Semana ${POLINES.semana} de ${POLINES.anio}, emitido el ${fechaCorta(POLINES.emitido)}` + (edad > 10 ? ` (hace ${edad} días: falta cargar el de esta semana)` : '');
}
function chipsPolines(g) {
  return `<div class="pol-chips">${g.est.map(e => `<span class="pol-chip${e.alta ? ' alta' : ''}" title="${escHtml(e.pos.map(p => POL_POS[p] || p).join(', '))}">${escHtml(e.donde)} <b>${escHtml(e.pos.join('+'))}</b></span>`).join('')}</div>`;
}
const POL_LEYENDA = 'LD y LI: lado derecho e izquierdo · CC: central · ESTAC: estación completa · En rojo, criticidad alta.';
function renderPolines() {
  cargarPolines();
  let h = `<div class="card"><h2>Monitoreo de polines</h2><div class="pa-bar"><button type="button" class="pa-volver" onclick="setView('tabla')">← Volver al panel principal</button>
    <span style="color:var(--muted);">${notaPolines()}</span></div>`;
  if (polinesError) h += `<p style="color:#b91c1c;">No se pudo cargar: ${escHtml(polinesError)}</p>`;
  if (!POLINES) return setMainHTML(h + (polinesError ? '' : '<p>Cargando…</p>') + '</div>');
  if (!POLINES.semana) return setMainHTML(h + '<p>Todavía no hay reportes cargados.</p></div>');
  const z = [...POLINES.zonas].sort((a, b) => b.con_falla / b.cantidad - a.con_falla / a.cantidad), s = k => z.reduce((t, x) => t + (x[k] || 0), 0);
  const crit = a => POLINES.criticos.filter(f => f.area === a).length, num = v => Number(v).toLocaleString('es-CL'), pct = (a, b) => fmtValor(a / b * 100) + ' %';
  const fila = (n, x, c) => `<tr><td><b>${escHtml(n)}</b></td><td class="num">${num(x.cantidad)}</td><td class="num">${num(x.con_falla)}</td><td class="num">${pct(x.con_falla, x.cantidad)}</td><td class="num">${c || '—'}</td><td class="num">${x.agregados}</td><td class="num">${x.normalizados}</td></tr>`;
  const tot = { cantidad: s('cantidad'), con_falla: s('con_falla'), agregados: s('agregados'), normalizados: s('normalizados') };
  h += `<h3 style="margin:10px 0 4px;">Críticos (P1) por correa: ${POLINES.criticos.length}</h3><p style="color:var(--muted);font-size:0.8rem;margin:0 0 6px;">${POL_LEYENDA}</p>
    <table class="hours-table ed-tabla" style="table-layout:auto;"><thead><tr><th>Correa</th><th class="num">P1</th><th>Estaciones</th></tr></thead><tbody>`
    + polinesPorCorrea().map(g => `<tr><td style="white-space:nowrap;"><b>${escHtml(g.equipo)}</b><div class="pa-sub" style="text-align:left;">${escHtml(g.area)}</div></td><td class="num">${g.filas.length}</td><td>${chipsPolines(g)}</td></tr>`).join('')
    + `</tbody></table><h3 style="margin:20px 0 4px;">Resumen por zona</h3>
    <table class="hours-table ed-tabla" style="table-layout:auto;"><thead><tr><th>Zona</th><th class="num">Polines</th><th class="num">Con falla</th><th class="num">% con falla</th><th class="num">P1</th><th class="num">Nuevos</th><th class="num">Normalizados</th></tr></thead><tbody>`
    + z.map(x => fila(x.zona, x, crit(x.zona))).join('') + fila('Total', tot, POLINES.criticos.length)
    + `</tbody></table><p style="color:var(--muted);font-size:0.8rem;">Copiado del reporte semanal de Power BI y de su PDF de prioridad 1: no se actualiza solo. «Nuevos» y «Normalizados» son respecto de la semana anterior. Los P1 son los del PDF; el tablero puede mostrar una cantidad distinta.</p></div>`;
  setMainHTML(h);
}
function mvHtmlPolines() {
  if (!POLINES || !POLINES.semana) return '';
  let h = `<section class="mv-sec"><button type="button" class="mv-sec-head" onclick="mvToggle('polines')"><span>${mvAbierto.polines ? '▼' : '▶'} Polines críticos</span>
    <span class="mv-cuenta ${POLINES.criticos.length ? 'warn' : 'ok'}">${POLINES.criticos.length}</span></button>`;
  if (!mvAbierto.polines) return h + '</section>';
  return h + `<p class="mv-nota">${notaPolines()}. ${POL_LEYENDA}</p>` + polinesPorCorrea().map(g => `<div class="mv-senal warn"><div><b>${escHtml(g.equipo)}</b> · ${g.filas.length} P1</div>${chipsPolines(g)}</div>`).join('') + '</section>';
}

// ===== Variables equivalentes entre equipos =====
// Las descripciones cambian de un equipo a otro («Pres dif filtro sist lubric» / «Presion Diferencial Filtro sist.
// lubricación»): se quitan los códigos de equipo y se completan las abreviaturas para que calcen.
const RG_SINON = { pres: 'presion', dif: 'diferencial', temp: 'temperatura', temperaturas: 'temperatura', excentr: 'excentrica', lubric: 'lubricacion', sist: '', sistema: '',
  chancador: '', correa: '', alimentador: '', mtr: 'motor', tk: 'tanque', estanque: 'tanque', carga: 'corriente', principal: '', sensor: '', monitoreo: '', de: '', del: '', la: '', el: '', en: '', mineral: '', m1: 'motor 1', m2: 'motor 2',
  m3: 'motor 3', pesometro: 'tonelaje', boggie: 'boguie' };
function rgClave(desc) {
  return normalizar(desc).replace(/\[[^\]]*\]/g, ' ').replace(/^s?2[02]0\s*[:\-]/, ' ')
    .replace(/\b\d{3}-?[a-z]{2}-?\d{2,3}[a-z]?\b/g, ' ').replace(/\b(cv|cr|fe|sn|ad|tb|wit|tit|sit|pit)-?\d{2,6}\b/g, ' ')
    .replace(/(motor|reductor)\s*(\d)\b/g, '$1 $2').replace(/[^a-z0-9 ]/g, ' ')
    .split(/\s+/).map(p => p in RG_SINON ? RG_SINON[p] : p).filter(Boolean).join(' ').trim();
}
let _rgEquipos = null;
// Equipos con sus señales: [{id, nombre, grupo, motor, sensores: [{tag, clave, nombre, uni, cat}]}]
function rgEquipos() {
  if (_rgEquipos) return _rgEquipos;
  _rgEquipos = [];
  AREAS.forEach(a => a.grupos.forEach(([g, ids]) => ids.forEach(id => {
    const e = EQUIPOS.find(x => x.id === id);
    if (!e || e.grupo || e.grupoPlanta || e.grupoRipios || e.grupoHumeda || e.humeda || _rgEquipos.some(x => x.id === id)) return;
    const sens = [];
    Object.values(construirStructure(e)).forEach(c => c.sensors.forEach(s => {
      if (/calculado/i.test(s.desc) || /:DIF_/i.test(s.tag) || (UMBRALES[s.tag] || {}).activacion) return;
      const m = (s.desc || '').match(/\[([^\]]*)\]\s*$/), clave = rgClave(s.desc);
      if (!clave) return;
      const cat = normalizar(c.label).split(/[ /]/)[0];
      if (cat === 'estado') return;
      sens.push({ tag: s.tag, clave, nombre: clave.charAt(0).toUpperCase() + clave.slice(1), uni: m ? m[1].replace('º', '°') : '', cat, catNombre: c.label.split(' / ')[0] });
    }));
    if (sens.length) _rgEquipos.push({ id, nombre: e.harnero ? e.label.replace(/^(\d+)(SN)(\d+)$/, '$1-$2-$3') : e.label, grupo: g || a.label, motor: corrienteEquipo(sens[0].tag), sensores: sens });
  })));
  return _rgEquipos;
}
// Variables de los equipos elegidos, con cuántos la tienen. «cat:» = cualquier sensor de esa categoría
function rgVariables(ids) {
  const eqs = rgEquipos().filter(e => ids.includes(e.id)), out = {};
  eqs.forEach(e => {
    const vistas = new Set();
    const sumar = (k, nombre, uni, grupo) => {
      if (vistas.has(k)) return;
      vistas.add(k);
      (out[k] = out[k] || { clave: k, nombre, uni, grupo, n: 0 }).n++;
    };
    ['temperaturas', 'vibraciones'].forEach(cat => {
      const s = e.sensores.filter(x => x.cat === cat);
      if (s.length > 1) sumar('cat:' + cat, `Cualquier sensor: ${s[0].catNombre.toLowerCase()}`, s[0].uni, 0);
    });
    e.sensores.forEach(s => sumar(s.clave, s.nombre, s.uni, 1));
  });
  return Object.values(out).sort((a, b) => a.grupo - b.grupo || b.n - a.n || a.nombre.localeCompare(b.nombre));
}
function rgTags(eq, clave) {
  if (clave.startsWith('tag:')) return [clave.slice(4)];
  return clave.startsWith('cat:') ? eq.sensores.filter(s => s.cat === clave.slice(4)).map(s => s.tag) : eq.sensores.filter(s => s.clave === clave).map(s => s.tag);
}

// Todas las señales de la página, para elegir una por su tag: [{tag, desc, uni, eqId, eqNombre, texto}]
let _rgIndice = null;
function rgIndice() {
  if (_rgIndice) return _rgIndice;
  const por = {};
  [...EQUIPOS].sort((a, b) => esGrupoEq(a) - esGrupoEq(b)).forEach(e => Object.values(construirStructure(e)).forEach(c => c.sensors.forEach(s => {
    const n = normTag(s.tag);
    if (por[n] || /calculado/i.test(s.desc) || /:DIF_/i.test(s.tag)) return;
    const m = (s.desc || '').match(/\[([^\]]*)\]\s*$/), propio = rgEquipos().find(x => x.id === e.id);
    const eqNombre = propio ? propio.nombre : esGrupoEq(e) ? c.label : e.label;
    por[n] = { tag: s.tag, desc: (s.desc || s.short || '').replace(/\s*\[[^\]]*\]\s*$/, ''), uni: m ? m[1].replace('º', '°') : '', eqId: propio ? e.id : null, eqNombre,
      texto: normalizar(`${s.tag} ${s.tag.replace(/[^A-Za-z0-9]/g, '')} ${s.desc} ${eqNombre} ${eqNombre.replace(/-/g, '')}`) };
  })));
  return _rgIndice = Object.values(por);
}
function esGrupoEq(e) { return e.grupo || e.grupoPlanta || e.grupoRipios || e.grupoHumeda ? 1 : 0; }
function rgSenal(tag) { const n = normTag(tag); return rgIndice().find(x => normTag(x.tag) === n); }
// La variable de una condición: común a los equipos, o una señal fija («tag:…»)
function rgVarInfo(clave, vars) {
  if (!clave.startsWith('tag:')) return vars.find(v => v.clave === clave);
  const x = rgSenal(clave.slice(4)) || { tag: clave.slice(4), desc: '', uni: '', eqNombre: '' };
  return { clave, nombre: `${x.eqNombre ? x.eqNombre + ' ' : ''}${x.desc || x.tag}`.slice(0, 100), uni: x.uni, n: rg.equipos.length, tag: x.tag };
}

// ===== Alarmas inteligentes: lista, editor y ajustes =====
const RG_OPS = { '>': 'mayor que', '<': 'menor que', sube: 'sube más de (vs. hora previa)', baja: 'baja más de (vs. hora previa)' };
function rgTextoCond(c) {
  return `${escHtml(c.variable)} ${c.op === '>' ? '>' : c.op === '<' ? '<' : escHtml(RG_OPS[c.op])} ${numTxt(c.valor)}${c.unidad ? ' ' + escHtml(c.unidad) : ''}${c.cuantos > 1 ? ` en ${c.cuantos} sensores a la vez` : ''}`;
}
function segTxt(s) { s = Math.round(s); return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; }
function durTxt(s) { return [s >= 60 ? `${Math.floor(s / 60)} min` : '', s % 60 ? `${s % 60} s` : ''].filter(Boolean).join(' '); }
// «mm:ss» a segundos; un número solo son minutos. NaN si no se entiende
function segLeer(txt) {
  const t = String(txt).trim();
  if (/^\d{1,3}$/.test(t)) return Number(t) * 60;
  const m = t.match(/^(\d{1,3}):(\d{1,2})$/);
  return m && Number(m[2]) < 60 ? Number(m[1]) * 60 + Number(m[2]) : NaN;
}
function segAjustar(el) { const s = segLeer(el.value); if (!isNaN(s)) el.value = segTxt(s); }
function segRegla(r) { return r.segundos ?? (r.minutos ?? 5) * 60; }
function numTxt(v) { return v == null ? '' : String(v).replace('.', ','); }
function numLeer(txt) { const t = String(txt).trim().replace(',', '.'); return t === '' ? NaN : Number(t); }
function renderReglas() {
  let h = `<div class="card"><h2>Alarmas inteligentes</h2><div class="pa-bar"><button type="button" class="pa-volver" onclick="setView('tabla')">← Volver al panel principal</button>
    ${modoEdicion ? `<button type="button" onclick="rgEditar('')">+ Nueva alarma</button>` : edicionDisponible ? `<button type="button" onclick="botonEdicion()">🔒 Entrar a edición para crear o cambiar</button>` : ''}</div>`;
  if (configError) h += `<p style="color:#b91c1c;">No se pudo cargar: ${escHtml(configError)}</p>`;
  h += `<h3 style="margin:10px 0 4px;">Creadas en la página</h3>`;
  if (!CONFIG.reglas.length) h += `<p style="color:var(--muted);">Aún no hay. Una alarma combina una o más variables y se aplica con el mismo criterio a todos los equipos que elijas.</p>`;
  else h += `<table class="hours-table ed-tabla" style="table-layout:auto;"><thead><tr><th>Alarma</th><th>Criterio</th><th>Equipos</th><th>Ahora</th>${modoEdicion ? '<th></th>' : ''}</tr></thead><tbody>` + CONFIG.reglas.map(r => {
    const n = alarmasGlobal.filter(a => a.intel && a.intel.regla === r.id).length;
    return `<tr><td><b>${escHtml(r.nombre)}</b><div class="pa-sub" style="text-align:left;">${r.nivel === 'crit' ? 'Crítica' : 'Alerta'}${r.activa ? '' : ' · <b>pausada</b>'} · ${escHtml(r.editado_por)}, ${horaActualizado(new Date(r.editado_en))}</div></td>
      <td>${r.condiciones.map(rgTextoCond).join(r.logica === 'todas' ? ' <b>y</b> ' : ' <b>o</b> ')}<div class="pa-sub" style="text-align:left;">por ${segTxt(segRegla(r))} (mm:ss)${r.solo_operando ? ', con el equipo operando' : ''}${r.reemplaza ? '<br>Reemplaza la alarma H (o L) de estas señales' : ''}</div></td>
      <td title="${escHtml(r.equipos.map(e => e.nombre).join(', '))}">${r.equipos.length <= 4 ? escHtml(r.equipos.map(e => e.nombre).join(', ')) : `${r.equipos.length} equipos`}</td>
      <td class="${n ? (r.nivel === 'crit' ? 'cz-crit' : 'cz-warn') : ''}">${!r.activa ? '—' : n ? `${n} en alarma` : 'Sin alarmas'}</td>
      ${modoEdicion ? `<td style="white-space:nowrap;"><button type="button" onclick="rgEditar('${r.id}')">Editar</button> <button type="button" onclick="rgPausar('${r.id}', this)">${r.activa ? 'Pausar' : 'Activar'}</button> <button type="button" style="background:#b91c1c;" onclick="rgBorrar('${r.id}', this)">Eliminar</button></td>` : ''}</tr>`;
  }).join('') + `</tbody></table>`;
  const vivas = CONFIG.incluidas.filter(x => x.activa), fuera = CONFIG.incluidas.filter(x => !x.activa);
  const quien = x => x.editado_por ? `<div class="pa-sub" style="text-align:left;">${x.activa ? 'Editada' : 'Eliminada'} por ${escHtml(x.editado_por)}, ${horaActualizado(new Date(x.editado_en))}</div>` : '';
  h += `<h3 style="margin:20px 0 4px;">Incluidas en la página</h3>
    <table class="hours-table ed-tabla" style="table-layout:auto;"><thead><tr><th>Alarma</th><th>Valores</th><th>Equipos</th><th>Ahora</th>${modoEdicion ? '<th></th>' : ''}</tr></thead><tbody>` + vivas.map(x => {
    const de = alarmasGlobal.filter(a => a.intel && a.intel.tipo === x.tipo), n = de.length;
    const vals = x.parametros.length > 4 ? `${x.parametros.length} valores${x.parametros.some(p => p.valor !== p.original) ? ' (con cambios)' : ''}`
      : x.parametros.map(p => `${escHtml(p.nombre)}: <b>${numTxt(p.valor)}</b> ${escHtml(p.unidad)}${p.valor !== p.original ? ` <span style="color:var(--muted);">(original ${numTxt(p.original)})</span>` : ''}`).join('<br>');
    const nEq = x.equipos.length - x.sin_equipos.length, sin = x.equipos.filter(e => x.sin_equipos.includes(e.id)).map(e => e.nombre).join(', ');
    return `<tr><td><b>${escHtml(x.titulo)}</b><div class="pa-sub" style="text-align:left;">${escHtml(x.detalle)}</div>${quien(x)}</td>
      <td>${vals || '<span style="color:var(--muted);">—</span>'}${x.nivel ? `<div>Nivel: <b>${x.nivel === 'crit' ? 'siempre crítica' : 'siempre alerta'}</b></div>` : ''}</td>
      <td>${x.equipos.length ? `${nEq}${sin ? ` de ${x.equipos.length}<div class="pa-sub" style="text-align:left;">sin ${escHtml(sin)}</div>` : ''}` : 'Primario'}</td>
      <td class="${n ? (de.some(a => a.st === 'crit') ? 'cz-crit' : 'cz-warn') : ''}">${n ? `${n} en alarma` : 'Sin alarmas'}</td>
      ${modoEdicion ? `<td style="white-space:nowrap;"><button type="button" onclick="inEditar('${x.tipo}')">Editar</button> <button type="button" style="background:#b91c1c;" onclick="inBorrar('${x.tipo}', this)">Eliminar</button></td>` : ''}</tr>`;
  }).join('') + `</tbody></table>`;
  if (fuera.length) h += `<h3 style="margin:20px 0 4px;">Eliminadas (${fuera.length})</h3><p style="color:var(--muted);font-size:0.85rem;margin:0 0 6px;">No avisan en ningún computador ni celular.</p>
    <table class="hours-table ed-tabla" style="table-layout:auto;"><tbody>` + fuera.map(x => `<tr><td><b>${escHtml(x.titulo)}</b>${quien(x)}</td>${modoEdicion ? `<td style="white-space:nowrap;"><button type="button" onclick="inRestaurar('${x.tipo}', this)">Restaurar</button></td>` : ''}</tr>`).join('') + `</tbody></table>`;
  setMainHTML(h + '</div>');
}
// ----- Alarmas incluidas en la página -----
function inDatos(x, cambios) {
  return { activa: x.activa, nivel: x.nivel, sin_equipos: x.sin_equipos, parametros: Object.fromEntries(x.parametros.map(p => [p.clave, p.valor])), ...cambios };
}
async function inBorrar(tipo, btn) {
  const x = CONFIG.incluidas.find(y => y.tipo === tipo);
  if (!x || !confirm(`¿Eliminar «${x.titulo}»?\n\nDejará de avisar para todos, en todos sus equipos. Se puede restaurar desde esta misma página.`)) return;
  btn.disabled = true;
  try { await enviarConfig({ tipo: 'incluida', clave: tipo, datos: inDatos(x, { activa: false }) }); capToast('Alarma eliminada'); } catch (e) { alert(e.message); }
  await cargarConfig(); cargarAlarmasGlobal();
}
async function inRestaurar(tipo, btn) {
  const x = CONFIG.incluidas.find(y => y.tipo === tipo);
  btn.disabled = true;
  try { await enviarConfig({ tipo: 'incluida', clave: tipo, datos: inDatos(x, { activa: true }) }); capToast('Alarma restaurada'); } catch (e) { alert(e.message); }
  await cargarConfig(); cargarAlarmasGlobal();
}
function inEditar(tipo) {
  if (!modoEdicion) { botonEdicion(); return; }
  const x = CONFIG.incluidas.find(y => y.tipo === tipo), m = document.createElement('div');
  m.className = 'lim-modal rg-modal'; m.id = 'inModal';
  m.innerHTML = `<div><h3>${escHtml(x.titulo)}</h3><p style="margin:0;">${escHtml(x.detalle)}.</p>
    ${x.parametros.length ? `<h4>Valores</h4>` + x.parametros.map((p, i) => `<div class="rg-fila"><label><input type="text" inputmode="decimal" id="inPar${i}" value="${numTxt(p.valor)}"> ${escHtml(p.unidad)} · ${escHtml(p.nombre)}</label>
      <span class="pa-sub">original ${numTxt(p.original)}, entre ${numTxt(p.min)} y ${numTxt(p.max)}</span></div>`).join('') : `<h4>Valores</h4><p style="margin:0;">Su criterio es fijo${/límite/.test(x.detalle) ? ': cambia los límites en la lista de sensores' : ''}.</p>`}
    <h4>Nivel</h4><select id="inNivel"><option value="">Según la gravedad (original)</option><option value="warn" ${x.nivel === 'warn' ? 'selected' : ''}>Siempre alerta</option><option value="crit" ${x.nivel === 'crit' ? 'selected' : ''}>Siempre crítica</option></select>
    ${x.equipos.length > 1 ? `<h4>Equipos donde avisa</h4><div class="rg-eqs">${x.equipos.map((e, i) => `<label><input type="checkbox" id="inEq${i}" ${x.sin_equipos.includes(e.id) ? '' : 'checked'}>${escHtml(e.nombre)}</label>`).join('')}</div>` : ''}
    <div id="inMsg"></div>
    <div class="lim-acc" style="margin-top:12px;"><button type="button" id="inGuardar" onclick="inGuardar('${tipo}')">Guardar cambios</button>
      ${x.editado_por ? `<button type="button" class="sec" onclick="inGuardar('${tipo}', true)">Volver al original</button>` : ''}
      <button type="button" class="sec" onclick="document.getElementById('inModal').remove()">Cancelar</button></div></div>`;
  document.body.appendChild(m);
}
async function inGuardar(tipo, original) {
  const x = CONFIG.incluidas.find(y => y.tipo === tipo), v = id => document.getElementById(id);
  const msg = t => { if (v('inMsg')) v('inMsg').innerHTML = `<div class="lim-info err" style="font-size:0.85rem;">${escHtml(t)}</div>`; };
  try {
    let body = { tipo: 'incluida', clave: tipo, borrar: true };
    if (!original) {
      const parametros = {};
      x.parametros.forEach((p, i) => { const n = numLeer(v('inPar' + i).value); if (isNaN(n)) throw new Error(`${p.nombre}: escribe un número.`); parametros[p.clave] = n; });
      body = { tipo: 'incluida', clave: tipo, datos: inDatos(x, { parametros, nivel: v('inNivel').value, sin_equipos: x.equipos.length > 1 ? x.equipos.filter((e, i) => !v('inEq' + i).checked).map(e => e.id) : [] }) };
    }
    v('inGuardar').disabled = true;
    await enviarConfig(body);
  } catch (e) { if (!modoEdicion) { v('inModal').remove(); alert(e.message); return; } msg(e.message); v('inGuardar').disabled = false; return; }
  v('inModal').remove();
  capToast(original ? 'Volvió al original' : 'Alarma guardada');
  await cargarConfig(); cargarAlarmasGlobal();
}
async function rgPausar(id, btn) {
  const r = CONFIG.reglas.find(x => x.id === id);
  if (!r) return;
  btn.disabled = true;
  try { await enviarConfig({ tipo: 'regla', clave: id, datos: { ...r, activa: !r.activa } }); } catch (e) { alert(e.message); }
  await cargarConfig();
}
async function rgBorrar(id, btn) {
  const r = CONFIG.reglas.find(x => x.id === id);
  if (!r || !confirm(`¿Eliminar la alarma «${r.nombre}» de ${r.equipos.length} equipo${r.equipos.length === 1 ? '' : 's'}?`)) return;
  btn.disabled = true;
  try { await enviarConfig({ tipo: 'regla', clave: id, borrar: true }); } catch (e) { alert(e.message); }
  await cargarConfig();
}

let rg = null;   // borrador en el editor
function rgEditar(id) {
  if (!modoEdicion) { botonEdicion(); return; }
  const r = CONFIG.reglas.find(x => x.id === id);
  rg = r ? { id, nombre: r.nombre, nivel: r.nivel, logica: r.logica, tiempo: segTxt(segRegla(r)), reemplaza: !!r.reemplaza, solo_operando: r.solo_operando, partida: segTxt(r.partida_seg ?? (r.partida_min ?? 5) * 60), activa: r.activa,
    equipos: r.equipos.map(e => e.id), condiciones: r.condiciones.map((c, i) => ({ ...c, clave: rgClaveGuardada(r, i), valor: numTxt(c.valor) })) }
    : { id: '', nombre: '', nivel: 'warn', logica: 'todas', tiempo: '05:00', reemplaza: false, solo_operando: true, partida: '05:00', activa: true, equipos: [], condiciones: [{ clave: '', op: '>', valor: '', cuantos: 1 }] };
  const m = document.createElement('div');
  m.className = 'lim-modal rg-modal'; m.id = 'rgModal';
  document.body.appendChild(m);
  rgPintar();
}
// Al editar: la variable se reconoce por las señales guardadas
function rgClaveGuardada(r, i) {
  if (r.condiciones[i].fija) { const t = (r.equipos.find(e => e.tags[i].length) || { tags: {} }).tags[i]; return t ? 'tag:' + t[0] : ''; }
  for (const e of r.equipos) {
    const eq = rgEquipos().find(x => x.id === e.id), ts = e.tags[i] || [];
    if (!eq || !ts.length) continue;
    const T = new Set(ts.map(t => t.toUpperCase()));
    for (const c of ['temperaturas', 'vibraciones']) {
      const x = rgTags(eq, 'cat:' + c);
      if (x.length > 1 && x.length === T.size && x.every(t => T.has(t.toUpperCase()))) return 'cat:' + c;
    }
    const s = eq.sensores.find(x => T.has(x.tag.toUpperCase()));
    if (s) return s.clave;
  }
  return '';
}
function rgLeerForm() {
  const v = id => document.getElementById(id);
  if (!v('rgNombre')) return;
  rg.nombre = v('rgNombre').value; rg.nivel = v('rgNivel').value; rg.logica = v('rgLogica').value;
  rg.tiempo = v('rgMin').value; rg.solo_operando = v('rgOper').checked; rg.reemplaza = v('rgReem').checked; rg.partida = v('rgPart').value;
  rg.condiciones.forEach((c, i) => {
    c.op = v('rgOp' + i).value; c.valor = v('rgVal' + i).value;
    c.cuantos = v('rgCu' + i) ? v('rgCu' + i).value : 1;
  });
}
function rgPintar(resultado = '') {
  const m = document.getElementById('rgModal');
  const caja = m.querySelector('.rg-eqs'), sc = caja ? caja.scrollTop : 0, scm = m.firstElementChild ? m.firstElementChild.scrollTop : 0;
  const grupos = [...new Set(rgEquipos().map(e => e.grupo))];
  const vars = rgVariables(rg.equipos), nEq = rg.equipos.length;
  const htmlEqs = grupos.map((g, gi) => {
    const es = rgEquipos().filter(e => e.grupo === g), todos = es.every(e => rg.equipos.includes(e.id));
    return `<div class="g"><b>${escHtml(g)}${es.length > 1 ? ` <button type="button" class="link-btn" onclick="rgGrupo(${gi}, ${!todos})">${todos ? 'quitar todos' : 'todos'}</button>` : ''}</b>
      ${es.map(e => `<label><input type="checkbox" ${rg.equipos.includes(e.id) ? 'checked' : ''} onchange="rgEquipo('${e.id}', this.checked)">${escHtml(e.nombre)}</label>`).join('')}</div>`;
  }).join('');
  const htmlConds = rg.condiciones.map((c, i) => {
    const x = c.clave ? rgVarInfo(c.clave, vars) : null;
    const faltan = x && !x.tag && x.n < nEq ? rgEquipos().filter(e => rg.equipos.includes(e.id) && !rgTags(e, c.clave).length).map(e => e.nombre) : [];
    return `<div class="rg-cond"><div class="rg-bus"><input type="text" id="rgBus${i}" autocomplete="off" value="${escHtml(x ? x.nombre + (x.uni ? ` [${x.uni}]` : '') : '')}" placeholder="🔍 Busca una variable o un tag…"
        onfocus="this.select();rgBuscar(${i}, '')" oninput="rgBuscar(${i}, this.value)" onkeydown="rgTecla(event, ${i})" onblur="setTimeout(() => rgCerrarBusca(${i}), 150)"><div class="rg-res" id="rgRes${i}" onmousedown="event.preventDefault()"></div></div>
      <select id="rgOp${i}">${Object.entries(RG_OPS).map(([k, t]) => `<option value="${escHtml(k)}" ${k === c.op ? 'selected' : ''}>${escHtml(t)}</option>`).join('')}</select>
      <input type="text" inputmode="decimal" id="rgVal${i}" value="${escHtml(c.valor)}" placeholder="${x && x.uni ? escHtml(x.uni) : 'valor'}">
      ${rg.condiciones.length > 1 ? `<button type="button" class="ed-quitar" title="Quitar condición" style="margin:0;" onclick="rgQuitarCond(${i})">✕</button>` : '<span></span>'}
      ${x && x.tag ? `<div class="cob">Señal fija: <b>${escHtml(x.tag)}</b>${nEq > 1 ? ', la misma para todos los equipos elegidos' : ''}</div>` : ''}
      ${faltan.length ? `<div class="cob">No la tienen: ${escHtml(faltan.join(', '))}.${rg.logica === 'todas' ? ' En esos equipos la alarma no se evaluará.' : ''}</div>` : ''}
      ${c.clave.startsWith('cat:') ? `<div class="cob rg-fila">Sensores que deben cumplir a la vez: <input type="text" inputmode="numeric" id="rgCu${i}" value="${escHtml(c.cuantos)}"></div>` : ''}</div>`;
  }).join('');
  m.innerHTML = `<div><h3>${rg.id ? 'Editar alarma' : 'Nueva alarma para varios equipos'}</h3>
    <label>Nombre<input type="text" id="rgNombre" maxlength="80" value="${escHtml(rg.nombre)}" placeholder="Ej. Motor de harnero con vibración y temperatura altas"></label>
    <h4>1. Equipos (${nEq})</h4><div class="rg-eqs">${htmlEqs}</div>
    <h4>2. Criterio</h4>
    <div class="rg-fila"><label>Se cumplen <select id="rgLogica" onchange="rgLeerForm();rgPintar()"><option value="todas" ${rg.logica === 'todas' ? 'selected' : ''}>todas las condiciones a la vez</option><option value="alguna" ${rg.logica === 'alguna' ? 'selected' : ''}>al menos una condición</option></select></label></div>
    ${htmlConds}
    ${rg.condiciones.length < 6 ? `<button type="button" class="link-btn" onclick="rgAgregarCond()">+ Agregar condición</button>` : ''}
    <div class="rg-fila" style="margin-top:8px;"><label>Se mantiene por <input type="text" id="rgMin" value="${escHtml(rg.tiempo)}" placeholder="mm:ss" maxlength="6" onchange="segAjustar(this)"> (mm:ss, desde 00:05)</label>
      <label>Nivel <select id="rgNivel"><option value="warn" ${rg.nivel === 'warn' ? 'selected' : ''}>Alerta</option><option value="crit" ${rg.nivel === 'crit' ? 'selected' : ''}>Crítica</option></select></label></div>
    <div class="rg-fila"><label><input type="checkbox" id="rgOper" ${rg.solo_operando ? 'checked' : ''}>Solo con el equipo operando</label>
      <label>sin contar los primeros <input type="text" id="rgPart" value="${escHtml(rg.partida)}" placeholder="mm:ss" maxlength="6" onchange="segAjustar(this);if (rg.reemplaza) { rgLeerForm(); rgPintar(); }"> (mm:ss) tras partir</label></div>
    <div class="rg-fila"><label><input type="checkbox" id="rgReem" ${rg.reemplaza ? 'checked' : ''} onchange="rgLeerForm();rgPintar()">Reemplaza la alarma H de estos sensores (HH sigue avisando)</label></div>
    ${rg.reemplaza ? rgNotaReemplazo() : ''}
    <div id="rgMsg">${resultado}</div>
    <div class="lim-acc" style="margin-top:12px;"><button type="button" id="rgGuardar" onclick="rgEnviar(false)">${rg.id ? 'Guardar cambios' : 'Crear alarma'}</button>
      <button type="button" class="sec" id="rgProbar" onclick="rgEnviar(true)">Probar con las últimas 12 h</button>
      <button type="button" class="sec" onclick="rgCerrar()">Cancelar</button></div></div>`;
  m.querySelector('.rg-eqs').scrollTop = sc; m.firstElementChild.scrollTop = resultado ? m.firstElementChild.scrollHeight : scm;
}
// Resultados del buscador: variables comunes a los equipos elegidos y señales por tag o descripción
function rgBuscar(i, txt) {
  const caja = document.getElementById('rgRes' + i);
  if (!caja || !rg) return;
  const pal = normalizar(txt).split(/\s+/).filter(Boolean), calza = t => pal.every(p => t.includes(p)), nEq = rg.equipos.length;
  const op = (clave, izq, der) => `<button type="button" class="rg-op" data-clave="${escHtml(clave)}" onclick="rgElegir(${i}, this.dataset.clave)"><span>${izq}</span><small>${der}</small></button>`;
  const comunes = rgVariables(rg.equipos).filter(v => calza(normalizar(v.nombre + ' ' + v.uni)));
  let h = '';
  if (comunes.length) h += `<div class="rg-tit">En los equipos elegidos</div>` + comunes.slice(0, pal.length ? 15 : 60).map(v => op(v.clave, escHtml(v.nombre) + (v.uni ? ` [${escHtml(v.uni)}]` : ''), nEq > 1 ? `${v.n} de ${nEq} equipos` : '')).join('');
  if (pal.length) {
    const sen = rgIndice().filter(x => calza(x.texto)).sort((a, b) => rg.equipos.includes(b.eqId) - rg.equipos.includes(a.eqId));
    if (sen.length) h += `<div class="rg-tit">Señales por tag${sen.length > 40 ? ` (40 de ${sen.length}: escribe más para acotar)` : ''}</div>` + sen.slice(0, 40).map(x => op('tag:' + x.tag, `<b>${escHtml(x.tag)}</b> ${escHtml(x.desc)}${x.uni ? ` [${escHtml(x.uni)}]` : ''}`, escHtml(x.eqNombre))).join('');
    if (!h) h = `<div class="rg-tit">Ninguna variable ni señal de la página calza con «${escHtml(txt)}».</div>`;
  } else h += `<div class="rg-tit">Escribe para buscar cualquier señal de la página por tag, nombre o equipo.</div>`;
  caja.innerHTML = h; caja.style.display = 'block';
  caja.scrollIntoView({ block: 'nearest' });   // que no quede cortada por el borde de la ventana
}
function rgCerrarBusca(i) {
  const caja = document.getElementById('rgRes' + i), el = document.getElementById('rgBus' + i);
  if (!caja || !rg || document.activeElement === el) return;
  caja.style.display = 'none';
  const c = rg.condiciones[i], x = c && c.clave ? rgVarInfo(c.clave, rgVariables(rg.equipos)) : null;
  el.value = x ? x.nombre + (x.uni ? ` [${x.uni}]` : '') : '';   // lo escrito sin elegir no cuenta
}
function rgTecla(ev, i) {
  if (ev.key === 'Escape') { ev.target.blur(); return; }
  if (ev.key !== 'Enter') return;
  ev.preventDefault();
  const ops = document.querySelectorAll(`#rgRes${i} .rg-op`);
  if (ops.length) rgElegir(i, ops[0].dataset.clave);
}
function rgElegir(i, clave) {
  rgLeerForm();
  rg.condiciones[i].clave = clave;
  if (clave.startsWith('tag:') && !rg.equipos.length) { const x = rgSenal(clave.slice(4)); if (x && x.eqId) rg.equipos = [x.eqId]; }
  rgPintar();
  const v = document.getElementById('rgVal' + i);
  if (v) v.focus({ preventScroll: true });
}
function rgCerrar() { const m = document.getElementById('rgModal'); if (m) m.remove(); rg = null; }
function rgEquipo(id, si) { rgLeerForm(); rg.equipos = si ? [...rg.equipos, id] : rg.equipos.filter(x => x !== id); rgPintar(); }
function rgGrupo(gi, si) {
  rgLeerForm();
  const g = [...new Set(rgEquipos().map(e => e.grupo))][gi], ids = rgEquipos().filter(e => e.grupo === g).map(e => e.id);
  rg.equipos = rg.equipos.filter(x => !ids.includes(x)).concat(si ? ids : []);
  rgPintar();
}
// Qué deja de avisar al marcar «Reemplaza la alarma H», con los límites vigentes de cada sensor
function rgNotaReemplazo() {
  const eqs = rgEquipos().filter(e => rg.equipos.includes(e.id)), con = [], sinFuerte = [], altos = [];
  let nada = true;
  rg.condiciones.forEach(c => {
    if (!c.clave || (c.op !== '>' && c.op !== '<')) return;
    const sube = c.op === '>', val = numLeer(c.valor);
    eqs.forEach(e => rgTags(e, c.clave).forEach(t => {
      const u = UMBRALES[tagReal(t)] || UMBRALES[t] || {}, lim = sube ? u.alarma_alta : u.alarma_baja, fuerte = sube ? u.alarma_alta_alta || u.trip : u.alarma_bajo_bajo;
      if (lim == null) return;
      nada = false; con.push(t);
      const n = `${e.nombre} ${t.split(':').pop()}`;
      if (!fuerte) sinFuerte.push(n);
      if (!isNaN(val) && (sube ? val > lim : val < lim)) altos.push(`${n} (${sube ? 'H' : 'L'} ${numTxt(lim)})`);
    }));
  });
  const lista = l => escHtml(l.slice(0, 6).join(', ')) + (l.length > 6 ? ` y ${l.length - 6} más` : '');
  if (nada) return `<div class="lim-info" style="font-size:0.82rem;">Los sensores elegidos no tienen límite H (o L): no hay nada que reemplazar.</div>`;
  const notas = [`Deja de avisar el límite H (o L) de ${con.length} sensor${con.length === 1 ? '' : 'es'}. Las tablas siguen marcando el valor en color.`];
  if (sinFuerte.length) notas.push(`<b>Sin HH (o LL):</b> ${lista(sinFuerte)}. Un golpe más corto que el tiempo mínimo no avisará, por alto que sea.`);
  if (altos.length) notas.push(`<b>El valor del criterio pasa el límite actual:</b> ${lista(altos)}. Entre ambos valores no habrá aviso.`);
  if (rg.solo_operando && segLeer(rg.partida) > 60) notas.push(`En los primeros ${escHtml(rg.partida)} (mm:ss) tras partir el equipo solo avisará el HH (o LL).`);
  if ((rg.logica === 'todas' && rg.condiciones.length > 1) || rg.condiciones.some(c => (numLeer(c.cuantos) || 1) > 1)) notas.push('Un sensor sobre su H no avisará si no se cumple el resto del criterio.');
  return `<div class="lim-info" style="font-size:0.82rem;">${notas.join('<br>')}</div>`;
}
function rgAgregarCond() { rgLeerForm(); rg.condiciones.push({ clave: '', op: '>', valor: '', cuantos: 1 }); rgPintar(); }
function rgQuitarCond(i) { rgLeerForm(); rg.condiciones.splice(i, 1); rgPintar(); }
function rgDatos() {
  rgLeerForm();
  if (!rg.equipos.length) throw new Error('Elige al menos un equipo.');
  const vars = rgVariables(rg.equipos);
  const condiciones = rg.condiciones.map((c, i) => {
    const x = c.clave ? rgVarInfo(c.clave, vars) : null;
    if (!x) throw new Error(`Condición ${i + 1}: elige una variable o señal.`);
    if (isNaN(numLeer(c.valor))) throw new Error(`Condición ${i + 1}: escribe el valor.`);
    return { variable: x.nombre, unidad: x.uni, op: c.op, valor: numLeer(c.valor), cuantos: c.clave.startsWith('cat:') ? numLeer(c.cuantos) || 1 : 1, fija: !!x.tag };
  });
  const segundos = segLeer(rg.tiempo), partida_seg = segLeer(rg.partida);
  if (isNaN(segundos)) throw new Error('Tiempo mínimo: escríbelo como mm:ss, por ejemplo 00:30.');
  if (rg.solo_operando && isNaN(partida_seg)) throw new Error('Tiempo tras partir: escríbelo como mm:ss, por ejemplo 05:00.');
  return { nombre: rg.nombre, nivel: rg.nivel, logica: rg.logica, segundos, reemplaza: rg.reemplaza, solo_operando: rg.solo_operando, partida_seg: partida_seg || 0, activa: rg.activa, condiciones,
    equipos: rgEquipos().filter(e => rg.equipos.includes(e.id)).map(e => ({ id: e.id, nombre: e.nombre, motor: e.motor, tags: rg.condiciones.map(c => rgTags(e, c.clave)) })) };
}
async function rgEnviar(probar) {
  const msg = (t, cls) => { const el = document.getElementById('rgMsg'); if (el) el.innerHTML = `<div class="lim-info ${cls || ''}" style="font-size:0.85rem;">${escHtml(t)}</div>`; };
  let datos;
  try { datos = rgDatos(); if (probar && !datos.nombre.trim()) datos.nombre = 'Prueba'; } catch (e) { msg(e.message, 'err'); return; }
  ['rgGuardar', 'rgProbar'].forEach(i => { document.getElementById(i).disabled = true; });
  msg(probar ? 'Revisando las últimas 12 h…' : 'Guardando…');
  try {
    if (probar) {
      const d = await enviarConfig({ datos }, '/api/reglas/probar'), es = d.equipos || [];
      const con = es.filter(e => e.veces), sin = es.filter(e => e.sin_datos);
      rgPintar(`<div class="ed-aviso" style="margin:10px 0 0;background:#f1f5f9;color:#1e293b;"><b>${con.length ? `Habría avisado en ${con.length} de ${es.length} equipos` : 'No habría avisado en ningún equipo'}</b> en las últimas 12 h.
        ${con.map(e => `<div>${escHtml(e.nombre)}: ${e.veces} ${e.veces === 1 ? 'vez' : 'veces'}, ${durTxt(e.segundos)}${e.veces > 1 ? ' en total' : ''}${e.activa ? ', activa ahora' : ''}</div>`).join('')}
        ${sin.length ? `<div style="color:#b45309;">Sin datos para evaluar: ${escHtml(sin.map(e => e.nombre).join(', '))}</div>` : ''}</div>`);
      return;
    }
    await enviarConfig({ tipo: 'regla', clave: rg.id, datos });
    rgCerrar();
    capToast('Alarma guardada. Aparece en el panel cuando se cumpla el criterio.');
    await cargarConfig();
    return;
  } catch (e) { if (!modoEdicion) { rgCerrar(); alert(e.message); return; } msg(e.message, 'err'); }
  ['rgGuardar', 'rgProbar'].forEach(i => { const b = document.getElementById(i); if (b) b.disabled = false; });
}
// Fila del panel de alarmas de una alarma creada en la página
function filaRegla(a) {
  const x = a.intel, u = x.unidad ? ' ' + escHtml(x.unidad) : '';
  const color = a.st === 'crit' ? 'background:#FFC7CE;color:#9C0006;' : 'background:#FFEB9C;color:#9C5700;';
  const clave = a.tag + '@' + x.tipo, abierto = alarmaIntAbierta[clave] !== false ? 'open' : '';
  return `<td style="${color}font-weight:700;text-align:left;white-space:nowrap;" title="Alarma creada en la página">${ICO_INTELIGENTE} Inteligente</td>
    <td style="text-align:left;font-weight:600;">${escHtml(x.nombre)}</td>
    <td style="text-align:left;white-space:normal;"><b>${escHtml(x.titulo)}</b><div class="pa-sub" style="text-align:left;">${escHtml(x.duracion_txt)}${x.activo ? ', sigue activa' : ''}${x.n_eventos > 1 ? ` · ${x.n_eventos} veces en ~12 h` : ''}</div></td>
    <td style="${color}font-weight:600;">${fmtValor(x.valor)}${u}<div class="pa-sub">desde ${horaCorta(x.inicio)}</div></td>
    <td>${x.activo ? 'Activa' : 'Terminó'}<div class="pa-sub">${horaCorta(x.fin)}</div></td>
    <td title="${escHtml((x.criterios || []).join(x.logica === 'todas' ? ' y ' : ' o '))}">${escHtml(x.limite_nombre || '')}${(x.criterios || []).length > 1 ? `<div class="pa-sub">${x.logica === 'todas' ? 'y' : 'o'} ${x.criterios.length - 1} más</div>` : ''}</td>
    <td class="fb-celda">${botonesFeedbackAlarma(a)}</td></tr>
    <tr><td colspan="7" style="text-align:left;white-space:normal;background:#fffbeb;"><details ${abierto} ontoggle="alarmaIntAbierta['${jsStr(clave)}']=this.open" onclick="event.stopPropagation()">
      <summary style="cursor:pointer;">${escHtml(x.texto)}</summary><div>${graficoAnilloRebote(x)}</div></details></td>`;
}

// ===== Filas de las tablas (compartidas por todos) =====
function configTabla(tag) { return CONFIG.tablas[String(tag).toUpperCase()]; }
function filasConExtras(tag, fields) {
  const extra = ((configTabla(tag) || {}).extra || []).map(x => [x.campo, x.nombre, x]);
  return extra.length ? fields.concat(extra) : fields;
}
function horasDeTag(tag) {
  const n = normTag(tag), out = {};
  currentData.forEach(r => { if (normTag(r.tag) === n) out[r.fecha + '_' + r.hora] = r; });
  return out;
}
function botonQuitarFila(tag, label, extra) {
  if (!modoEdicion || MODO_MOVIL) return '';
  return `<button type="button" class="ed-quitar" title="Quitar esta fila para todos" onclick="event.stopPropagation();tablaQuitar('${escHtml(jsStr(tag))}','${escHtml(jsStr(label))}',${extra ? `'${escHtml(jsStr(extra.tag + '|' + extra.campo))}'` : 'null'})">✕</button>`;
}
function filaAgregar(tag, fields, cols) {
  if (!modoEdicion || MODO_MOVIL) return '';
  const T = String(tag).toUpperCase(), cfg = configTabla(tag) || {}, hay = new Set(fields.map(f => f[1]));
  const propias = getFieldsForTag(tag).filter(([, l]) => !hay.has(l));
  const usadas = new Set((cfg.extra || []).map(x => x.tag.toUpperCase() + '|' + x.campo));
  const otras = Object.values(STRUCTURE).flatMap(c => c.sensors).filter(s => s.tag.toUpperCase() !== T).map(s => {
    const ops = getFieldsForTag(s.tag).filter(([campo]) => !usadas.has(s.tag.toUpperCase() + '|' + campo));
    return ops.length ? `<optgroup label="${escHtml(s.short + ' · ' + s.desc)}">${ops.map(([campo, l]) => `<option value="${escHtml(s.tag + '|' + campo + '|' + s.short + ' · ' + l)}">${escHtml(s.short + ' · ' + l)}</option>`).join('')}</optgroup>` : '';
  }).join('');
  return `<tr class="ed-agregar"><td colspan="${cols}" style="text-align:left;background:#eef6fc;"><select class="ed-sel" onclick="event.stopPropagation()" onchange="tablaAgregar('${escHtml(jsStr(tag))}', this.value)">
      <option value="">+ Agregar fila…</option>${propias.length ? `<optgroup label="Variables de esta señal">${propias.map(([, l]) => `<option value="${escHtml('=' + l)}">${escHtml(l)}</option>`).join('')}</optgroup>` : ''}${otras}</select>
    ${configTabla(tag) ? `<button type="button" class="link-btn" onclick="tablaOriginal('${escHtml(jsStr(tag))}')">Volver a la tabla original</button>` : ''}</td></tr>`;
}
function tablaCopia(tag) { const c = configTabla(tag) || {}; return { ocultas: [...(c.ocultas || [])], extra: [...(c.extra || [])] }; }
async function tablaGuardar(tag, datos) {
  const vacia = datos && !datos.ocultas.length && !datos.extra.length;
  try { await enviarConfig(datos && !vacia ? { tipo: 'tabla', clave: tag, datos } : { tipo: 'tabla', clave: tag, borrar: true }); }
  catch (e) { alert(e.message); return; }
  Object.keys(visibleVarsByTag).forEach(k => { if (k.toUpperCase() === String(tag).toUpperCase()) delete visibleVarsByTag[k]; });
  await cargarConfig();
}
function tablaQuitar(tag, label, extra) {
  const c = tablaCopia(tag);
  if (extra) c.extra = c.extra.filter(x => x.tag + '|' + x.campo !== extra);
  else if (!c.ocultas.includes(label)) c.ocultas.push(label);
  return tablaGuardar(tag, c);
}
function tablaAgregar(tag, v) {
  if (!v) return;
  const c = tablaCopia(tag);
  if (v[0] === '=') {
    const l = v.slice(1);
    c.ocultas = c.ocultas.filter(x => x !== l);
    const vis = ensureVisibleVars(tag);   // pudo estar oculta solo en este navegador (menú ▼)
    if (!(configTabla(tag) || { ocultas: [] }).ocultas.includes(l)) { vis.add(l); renderCurrentView(); return; }
  } else {
    const [t, campo, ...n] = v.split('|');
    c.extra.push({ tag: t, campo, nombre: n.join('|') });
  }
  return tablaGuardar(tag, c);
}
function tablaOriginal(tag) { if (confirm('¿Volver a la tabla original de esta señal, para todos?')) tablaGuardar(tag, null); }
