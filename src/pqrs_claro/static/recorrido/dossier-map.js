import {esc} from './views.js';

const positive = n => Number.isSafeInteger(n) && n > 0;
const hidden = item => item?.stale || item?.status === 'stale' || item?.scope_revoked || item?.scope_reduced;
const usableId = id => typeof id === 'string' && id.trim() && id !== '.' && id !== '..';

function lines(ref) {
  if (!positive(ref?.line_start)) return '';
  return positive(ref.line_end) && ref.line_end > ref.line_start
    ? ' · líneas ' + ref.line_start + '–' + ref.line_end : ' · línea ' + ref.line_start;
}

function original(url, label, ref) {
  const page = positive(ref?.page) ? ref.page : null;
  return `<a target="_blank" rel="noopener" href="${esc(url)}${page ? '#page=' + page : ''}">${esc(label)}${page ? ' · pág. ' + page + lines(ref) : ''} ↗</a>`;
}

function group(key, label, rows) {
  if (!rows.length) return '';
  return `<details class="sources doc-references" data-redaction-disclosure="map-${key}"><summary>${label} (${rows.length})</summary><ul>${rows.map(row => `<li>${row}</li>`).join('')}</ul></details>`;
}

// Solo referencias al inventario vigente. Las pistas nunca se añaden al
// borrador, a los controles de evidencia ni a los formularios de cierre.
export function dossierMap(detail, caseId = detail.case_id, requests = detail.requests || []) {
  const map = detail.document_map;
  if (!map || !usableId(caseId) || hidden(detail) || hidden(map) ||
      (map.case_id && map.case_id !== caseId) || (detail.case_id && detail.case_id !== caseId) ||
      requests.some(hidden) || detail.results?.some(hidden) || map.documents?.some(hidden)) return '';
  const docs = new Map((map.documents || []).filter(d => usableId(d.source_id)).map(d => [d.source_id, d]));
  const missing = [...new Set((map.unmatched || []).filter(positive))];
  if (!docs.size && !missing.length && !map.alerts?.length) return '';
  const encoded = encodeURIComponent(caseId);
  const link = (id, ref, label) => {
    const d = docs.get(id);
    if (!d) return '';
    const title = d.title || 'Documento';
    const prefix = positive(d.annex) && !/^anexo\s+\d+\b/i.test(title) ? 'Anexo ' + d.annex + ' · ' : '';
    return original('/api/sources/' + encodeURIComponent(id) + '/original?case_id=' + encoded,
      label || prefix + title, ref);
  };
  const alerts = (map.alerts || []).map(alert => {
    const locations = (alert.locations || []).filter(r => docs.has(r.source_id));
    if (locations.length !== alert.locations?.length) return '';
    const references = (alert.references || []).filter(r => r && !alert.message?.includes(r));
    return `<div class="gap"><strong>Requiere cotejo humano</strong>${esc(alert.message)}${references.length ? ' · ' + references.map(esc).join(' / ') : ''}<ul>${locations.map(ref => `<li>${ref.role ? esc(ref.role) + ' · ' : ''}${link(ref.source_id, ref)}</li>`).join('')}</ul></div>`;
  }).join('');
  const inventory = [...docs.values()].map(d => {
    const pages = (d.review_pages || []).filter(positive);
    const state = d.status === 'unread' ? 'Sin lectura' : d.status === 'readable' && !pages.length ? 'Lectura disponible' : 'Revisar lectura';
    return link(d.source_id) + ' · ' + state + (pages.length ? ' · ' + pages.map(page =>
      link(d.source_id, {page}, 'Ver')).join(', ') : '');
  });
  const declared = (map.declared || []).filter(ref => positive(ref.annex)).map(ref =>
    original('/api/cases/' + encoded + '/original', 'Anexo ' + ref.annex, ref) +
    (missing.includes(ref.annex) ? ' · Sin vincular en el inventario' : ''));
  const links = (map.links || []).filter(r => docs.has(r.source_id) && docs.has(r.target_id)).map(r =>
    link(r.source_id, r) + (r.reference ? ' · ' + esc(r.kind || '') + ' ' + esc(r.reference) : '') +
    ' → ' + link(r.target_id, {page:r.target_page, line_start:r.target_line}));
  const positions = new Map(requests.map((r, i) => [r.id, i + 1]));
  const related = [];
  for (const row of map.requests || []) {
    const index = positions.get(row.request_id);
    const pins = new Map((row.locations || []).map(pin => [pin.source_id, pin]));
    const ids = [...new Set(row.source_ids || [])].filter(id => docs.has(id));
    const thematic = id => pins.get(id)?.kind === 'tema';
    const files = ids.sort((a, b) => Number(thematic(a)) - Number(thematic(b))).map(id => {
      const pin = pins.get(id);
      if (!pin) return link(id);
      const kind = pin.kind === 'tema' ? 'Coincidencia temática' : 'Referencia explícita · ' + esc(pin.kind);
      return kind + ' · ' + esc(pin.reference) + ' · ' + link(id, pin);
    });
    if (index && files.length) {
      const note = ids.every(thematic) ? ' · Solo coincidencias temáticas' : '';
      related.push(group('request-' + index, 'Petición ' + index + note, files));
    }
  }
  return `<section class="panel dossier-map" aria-label="Cotejo documental">
    <div class="section-head"><h3>Mapa documental del expediente</h3></div>
    <div class="panel-body">
      ${alerts}
      ${missing.length ? `<p><strong>Anexos sin vincular en el inventario</strong> · ${missing.join(', ')}</p>` : ''}
      <p class="exp-muted">Los vínculos orientan el cotejo de los originales. Por sí solos no acreditan hechos ni entrega de documentos.</p>
      ${group('documents', 'Documentos del expediente', inventory)}
      ${group('declared', 'Anexos enumerados en la petición', declared)}
      ${group('links', 'Relaciones entre documentos', links)}
      ${group('requests', 'Pistas por petición', related)}
    </div></section>`;
}
