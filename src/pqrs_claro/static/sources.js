import { el, button, dateLabel, textLines } from "./ui.js";
import { createVerifications } from "./verifications.js";
import { requestSecopPanel } from "./recorrido/secop-lookups.js";
import { fieldCoverageNote } from "./recorrido/source-analysis-feedback.js";
import { watchSourceScope, announceScopeReduction, syncLegacySelection } from "./source-scope.js";

function driveUrl(value) {
  try {
    const parsed = new URL(value);
    return parsed.protocol === "https:" && ["drive.google.com", "docs.google.com"].includes(parsed.hostname) ? parsed.href : null;
  } catch { return null; }
}
function driveLink(url, label = "Abrir en Drive ↗") {
  return el("a", { href: url, target: "_blank", rel: "noopener noreferrer", className: "small-link" }, label);
}

const categories = {
  national_norm: "Normativa nacional",
  institutional_norm: "Normativa institucional",
  case_evidence: "Soporte del expediente",
  previous_response: "Oficio anterior · Referencia de estilo",
  historical_response: "Respuesta histórica",
  historical_petition: "Petición histórica",
  historical_attachment: "Soporte histórico",
  archive_only: "Archivo conservado · Sin uso como evidencia",
};
const manualCategories = new Set(["national_norm", "institutional_norm", "case_evidence", "previous_response"]);
const isHistorical = (source) => Boolean(source.collection_id) || ["historical_response", "historical_petition", "historical_attachment", "archive_only"].includes(source.category);
const historicalGroups = (source) => source.historical_groups?.length ? source.historical_groups : source.historical_group ? [source.historical_group] : [];
const normalizeSearch = (value) => String(value || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase("es");
const documentStatuses = { draft: "Borrador", issued: "Expedido según el registro", unknown: "Estado de emisión por comprobar" };
const extractionStatuses = { ready: "Texto disponible", partial: "Lectura parcial", pending: "Lectura pendiente", unsupported: "Formato sin lectura automática" };
const verificationStatuses = { reported_by_user: "Verificación informada por el usuario", documented: "Verificación documentada", pending: "Verificación pendiente" };
const supportRoles = { antecedent: "Antecedente histórico · Requiere contraste con este caso", historical_evidence: "Evidencia histórica · No acredita por sí sola hechos actuales" };
const collectionReading = (collection) => collection.extraction_counts ? el("span", { className: "small muted collection-reading" },
  `${collection.extraction_counts.ready || 0} con texto disponible · ${collection.extraction_counts.partial || 0} con lectura parcial. `,
  `${collection.extraction_counts.pending || 0} con lectura pendiente · ${collection.extraction_counts.unsupported || 0} sin índice textual.`) : null;
const validityLabels = {
  unknown: "Vigencia por comprobar",
  current: "Vigencia revisada",
  superseded: "Reemplazada o sin vigencia",
  not_applicable: "No requiere vigencia normativa",
};
const evidenceLabels = {
  support_found: "Respaldo encontrado",
  confirmation_pending: "Confirmación pendiente",
  document_missing: "Documento faltante",
  analysis_error: "Error de análisis",
};
const evidenceHints = {
  support_found: "Hay pasajes pertinentes disponibles para responder.",
  confirmation_pending: "Hay una comprobación concreta o una búsqueda por completar.",
  document_missing: "El documento identificado no se encontró en el catálogo local consultado.",
  analysis_error: "No se pudo completar la lectura o el análisis.",
};
function evidenceStates(result) {
  if (!result) return [];
  if (result.evidence_states?.length)
    return [...new Set(result.evidence_states)].filter(code => evidenceLabels[code]);
  // Un mapa antiguo no acredita una búsqueda suficiente ni permite inferir ausencia.
  const states = [];
  if (result.supports?.some(source => source.category !== "historical_petition")) states.push("support_found");
  if (result.status === "error") states.push("analysis_error");
  else if (result.missing?.length || !states.length) states.push("confirmation_pending");
  return states;
}
function stateBadge(code, count) {
  return el("span", { className: `source-tag evidence-state-${code}`, title: evidenceHints[code] },
    count === undefined ? evidenceLabels[code] : `${count} · ${evidenceLabels[code]}`);
}
const textOf = (value) =>
  typeof value === "string"
    ? value
    : value?.description || value?.message || "";
const field = (label, control, hint) =>
  el(
    "label",
    { className: "field" },
    el("span", {}, label),
    control,
    hint ? el("p", { className: "field-hint" }, hint) : null,
  );
const smallButton = (label, action, type = "secondary", attrs = {}) =>
  button(label, action, type, {
    className: `button button-${type} button-small`,
    ...attrs,
  });
const location = (item) =>
  `${item.location_kind === "section" ? "Sección" : "Página"} ${item.page ?? item.number}`;

/** Fuentes mantiene su carga y búsqueda independientes de la identificación. */
export function createSources({
  api,
  notify,
  getCase,
  render,
  openLibrary,
  closeLibrary,
  uploadEvidence = null,
  onScopeReduced = () => {},
}) {
  const state = {
    caseId: null,
    sources: [],
    mapping: null,
    loaded: false,
    loading: false,
    error: null,
    busy: false,
    poll: null,
    selected: null,
    loadToken: 0,
    scopeVersion: 0,
    collections: [], linkedCollections: [], legacyCollectionGroups: [],
    collectionsError: null, collectionPickerOpen: false,
    archiveText: "", archiveGroup: "", archiveCollection: "", archivePage: 1,
  };
  const context = () =>
    state.caseId ? `?case_id=${encodeURIComponent(state.caseId)}` : "";
  const sourceUrl = (id, suffix = "") =>
    `/api/sources/${encodeURIComponent(id)}${suffix}${context()}`;
  const verifications = createVerifications({
    api, notify, getCase, render, showSource,
    getMapping: () => state.mapping,
    onChanged: async () => {
      await search();
      await load({ quiet: true });
    },
  });

  function discardScope(caseId) {
    if (state.caseId !== caseId) { onScopeReduced(caseId); return; }
    state.scopeVersion++;
    state.loadToken++;
    clearTimeout(state.poll);
    state.mapping = null;
    state.sources = [];
    state.linkedCollections = [];
    state.loaded = false;
    verifications.reset();
    document.querySelectorAll("dialog[data-case-source]").forEach(modal => modal.close());
    onScopeReduced(caseId);
    render();
  }
  const scopeWatch = watchSourceScope(caseId => {
    discardScope(caseId);
    if (state.caseId === caseId) void load({ quiet: true });
  }, {
    getCaseId: () => getCase()?.id || null,
    read: id => api(`/api/cases/${encodeURIComponent(id)}/source-collections`),
  });

  async function load({ quiet = false } = {}) {
    const token = ++state.loadToken;
    const current = getCase();
    state.caseId = current?.id || null;
    state.loading = !quiet;
    state.error = null;
    if (!quiet) render();
    if (current) await scopeWatch.beforeRead(current.id);
    if (token !== state.loadToken) return;
    const results = await Promise.allSettled([
      api(`/api/sources${context()}`),
      current?.status === "confirmed"
        ? api(`/api/cases/${encodeURIComponent(current.id)}/sources`)
        : Promise.resolve(null),
      api(`/api/source-collections${context()}`),
      verifications.load({ quiet: true }),
    ]);
    if (token !== state.loadToken || state.caseId !== (getCase()?.id || null))
      return;
    state.loading = false;
    state.loaded = true;
    if (results[0].status === "fulfilled")
      state.sources = (results[0].value.sources || []).filter(
        (source) => source.is_latest !== false,
      );
    else state.error = results[0].reason.message;
    if (results[1].status === "fulfilled") state.mapping = results[1].value;
    else state.error = results[1].reason.message;
    if (results[2].status === "fulfilled") {
      state.collections = results[2].value.collections || [];
      state.legacyCollectionGroups = results[2].value.legacy_collection_groups || [];
      state.linkedCollections = results[2].value.linked_collection_ids || [];
      state.collectionsError = null;
    } else state.collectionsError = results[2].reason.message;
    render();
    schedule();
  }

  function setCase(current) {
    if (state.caseId !== (current?.id || null)) {
      clearTimeout(state.poll);
      state.loadToken++;
      state.caseId = current?.id || null;
      state.sources = [];
      state.mapping = null;
      state.loaded = false;
      state.selected = null;
      state.error = null;
      state.linkedCollections = [];
      state.legacyCollectionGroups = [];
      state.collections = [];
      state.collectionPickerOpen = false;
      verifications.reset();
    }
  }
  function schedule() {
    clearTimeout(state.poll);
    if (state.mapping?.status !== "running") return;
    state.poll = setTimeout(async () => {
      const caseId = state.caseId;
      const scope = state.scopeVersion;
      try {
        const mapping = await api(
          `/api/cases/${encodeURIComponent(caseId)}/sources`,
        );
        if (caseId !== state.caseId || scope !== state.scopeVersion) return;
        state.mapping = mapping;
        state.error = null;
        render();
      } catch (error) {
        if (caseId !== state.caseId || scope !== state.scopeVersion) return;
        state.error = `${error.message} El último resultado sigue guardado.`;
        render();
      }
      schedule();
    }, 1800);
  }
  async function action(task) {
    if (state.busy) return;
    state.busy = true;
    render();
    try {
      await task();
    } catch (error) {
      notify(error.message, "error");
    } finally {
      state.busy = false;
      render();
    }
  }

  async function search() {
    await action(async () => {
      const current = getCase();
      const scope = state.scopeVersion;
      const result = await api(
        `/api/cases/${encodeURIComponent(current.id)}/sources/search`,
        {
          method: "POST",
          body: JSON.stringify({ version: current.version }),
        },
      );
      if (current.id !== state.caseId || scope !== state.scopeVersion) return;
      state.mapping = result.mapping || result;
      if (!state.mapping.status) await load({ quiet: true });
      schedule();
    });
  }
  async function example() {
    await action(async () => {
      await api(
        `/api/cases/${encodeURIComponent(getCase().id)}/sources/example`,
        { method: "POST", body: "{}" },
      );
      await load({ quiet: true });
      notify(
        "Fuentes ficticias cargadas para practicar. El ejemplo deja pendiente el acta solicitada para que puedas reconocer ese faltante.",
      );
    });
  }

  function storageNote() {
    return el(
      "div",
      { className: "storage-note" },
      el("span", { className: "connection-dot", "aria-hidden": "true" }),
      el(
        "p",
        {},
        el("strong", {}, "Biblioteca local"),
        state.sources.some((source) => source.aliases?.some((alias) => alias.drive_url))
          ? " · Originales y versiones en este equipo. Las copias de Drive se actualizan manualmente."
          : " · Originales y versiones en este equipo. Drive no está conectado.",
      ),
    );
  }
  function libraryView() {
    const current = getCase();
    const common = state.sources.filter((source) => !source.case_id && !isHistorical(source));
    const scoped = state.sources.filter(
      (source) => source.case_id === current?.id && !isHistorical(source),
    );
    const view = el(
      "section",
      { className: "library-view", "aria-labelledby": "library-heading" },
      el(
        "div",
        { className: "library-heading" },
        el(
          "div",
          {},
          el(
            "h2",
            { id: "library-heading" },
            "Documentos que ayudan a responder",
          ),
          el(
            "p",
            { className: "muted" },
            "Conserva el original, registra de dónde viene y revisa su estado antes de usarlo.",
          ),
        ),
        button(
          current ? "Volver al expediente" : "Volver a nueva petición",
          closeLibrary,
          "secondary",
        ),
      ),
      storageNote(),
      current
        ? el(
            "p",
            { className: "library-context" },
            "Expediente seleccionado: ",
            el(
              "strong",
              {},
              current.identification?.subject || current.filename,
            ),
          )
        : null,
      el(
        "div",
        { className: "library-actions" },
        button("＋ Agregar fuente", () => uploadDialog(), "primary", {
          disabled: state.busy || state.loading,
        }),
        smallButton("Actualizar lista", () => load(), "quiet", {
          disabled: state.loading,
        }),
      ),
      state.error
        ? el("p", { className: "warning-box", role: "alert" }, state.error)
        : null,
    );
    if (state.loading) {
      view.append(
        el(
          "div",
          { className: "source-loading", role: "status", "aria-busy": "true" },
          "Cargando la biblioteca…",
        ),
      );
      return view;
    }
    if (!state.sources.length)
      view.append(
        el(
          "div",
          { className: "panel source-empty" },
          el("h3", {}, "Tu biblioteca está lista para comenzar"),
          el(
            "p",
            {},
            "Agrega un PDF, DOCX, TXT o imagen. Las normas y los oficios anteriores pueden ser compartidos; los soportes del caso quedan dentro de su expediente.",
          ),
        ),
      );
    if (common.length)
      view.append(
        sourceGroup(
          "Fuentes compartidas",
          "Normas y referencias disponibles para todos los expedientes.",
          common,
        ),
      );
    if (current)
      view.append(
        sourceGroup(
          "Fuentes de este expediente",
          "Disponibles solamente cuando trabajas en este caso.",
          scoped,
        ),
      );
    if (state.collections.length || state.sources.some(isHistorical)) view.append(archiveView());
    if (state.collectionsError) view.append(el("p", { className: "warning-box", role: "status" }, "No pudimos cargar el alcance de las colecciones históricas. ", state.collectionsError));
    if (!current)
      view.append(
        el(
          "p",
          { className: "muted small" },
          "Selecciona un expediente para consultar o cargar sus soportes particulares.",
        ),
      );
    return view;
  }
  function sourceGroup(title, description, sources) {
    return el(
      "section",
      { className: "library-group" },
      el("h3", {}, title),
      el("p", { className: "muted small" }, description),
      sources.length
        ? el("div", { className: "library-list" }, sources.map(sourceRow))
        : el(
            "p",
            { className: "source-empty-small" },
            "Todavía no hay documentos en este grupo.",
          ),
    );
  }
  function sourceRow(source) {
    return el(
      "article",
      { className: "library-row" },
      el(
        "div",
        { className: "library-source-info" },
        el("h4", {}, source.title),
        el(
          "p",
          { className: "small muted" },
          `${categories[source.category] || source.category} · Versión ${source.version} · ${source.filename}`,
        ),
        el("p", { className: "source-origin" }, "Procedencia: ", source.origin),
        isHistorical(source) ? historicalBadges(source) : reviewBadges(source),
        isHistorical(source) ? el("p", { className: "small muted" }, historicalGroups(source).join(" · ")) : null,
      ),
      el(
        "div",
        { className: "button-group" },
        smallButton("Ver documento", () => showSource(source.id)),
        !isHistorical(source) ? smallButton("Nueva versión", () => uploadDialog(source), "quiet", {
          disabled: state.busy,
        }) : null,
      ),
    );
  }
  function historicalBadges(source) {
    return el("div", { className: "source-badges" },
      el("span", { className: `source-tag ${source.document_status === "draft" ? "pending" : ""}` }, documentStatuses[source.document_status] || "Estado de emisión por comprobar"),
      el("span", { className: `source-tag ${source.extraction_status === "ready" ? "" : "pending"}` }, extractionStatuses[source.extraction_status] || "Lectura por comprobar"),
      el("span", { className: `source-tag ${source.verification_status === "documented" ? "reviewed" : "pending"}` }, verificationStatuses[source.verification_status] || "Verificación pendiente"));
  }

  function archiveView() {
    const archived = state.sources.filter(isHistorical);
    const groups = [...new Set(archived.flatMap(historicalGroups))].sort((a, b) => a.localeCompare(b, "es"));
    const wrapper = el("section", { className: "library-group archive-library", "aria-labelledby": "archive-heading" },
      el("h3", { id: "archive-heading" }, "Archivo histórico"),
      el("p", { className: "muted small" }, "Consulta antecedentes conservados por grupo o expediente. Para usarlos en una búsqueda debes vincular su colección desde «Antecedentes para consultar» en el expediente confirmado."),
      el("div", { className: "archive-collections" }, state.collections.map((collection) => el("div", {},
        el("strong", {}, collection.title),
        el("p", { className: "small muted" }, `${collection.source_count ?? 0} documentos · ${collection.group_count ?? 0} grupos`),
        collectionReading(collection),
        collection.description ? el("p", { className: "small" }, collection.description) : null,
        collection.verification_note ? el("p", { className: "small muted" }, collection.verification_note) : null))),
    );
    const rows = el("div", { className: "library-list archive-results" });
    const count = el("p", { className: "small muted", role: "status", "aria-live": "polite", tabindex: "-1" });
    const pagination = el("div", { className: "archive-pagination" });
    const update = () => {
      const query = normalizeSearch(state.archiveText);
      const filtered = archived.filter((source) => (!state.archiveCollection || source.collection_id === state.archiveCollection)
        && (!state.archiveGroup || historicalGroups(source).includes(state.archiveGroup))
        && (!query || normalizeSearch([source.title, source.filename, ...(source.radicados || []), ...(source.office_numbers || []), ...historicalGroups(source)].join(" ")).includes(query)));
      const pageCount = Math.max(1, Math.ceil(filtered.length / 20));
      state.archivePage = Math.min(state.archivePage, pageCount);
      const start = (state.archivePage - 1) * 20;
      count.textContent = filtered.length ? `${filtered.length} documentos encontrados · Mostrando ${start + 1}–${Math.min(start + 20, filtered.length)}` : "No hay documentos que coincidan con estos filtros.";
      rows.replaceChildren(...filtered.slice(start, start + 20).map(sourceRow));
      pagination.replaceChildren(
        smallButton("Anterior", () => { state.archivePage--; update(); count.focus({ preventScroll: true }); }, "secondary", { disabled: state.archivePage <= 1 }),
        el("span", { className: "small muted" }, `Página ${state.archivePage} de ${pageCount}`),
        smallButton("Siguiente", () => { state.archivePage++; update(); count.focus({ preventScroll: true }); }, "secondary", { disabled: state.archivePage >= pageCount }));
    };
    const search = el("input", { type: "search", value: state.archiveText, placeholder: "Nombre, radicado o número de oficio", onInput: (event) => { state.archiveText = event.target.value; state.archivePage = 1; update(); } });
    const groupSelect = el("select", { onChange: (event) => { state.archiveGroup = event.target.value; state.archivePage = 1; update(); } },
      el("option", { value: "" }, "Todos los grupos"), groups.map((group) => el("option", { value: group }, group)));
    groupSelect.value = state.archiveGroup;
    const collectionSelect = el("select", { onChange: (event) => { state.archiveCollection = event.target.value; state.archivePage = 1; update(); } },
      el("option", { value: "" }, "Todas las colecciones"), state.collections.map((collection) => el("option", { value: collection.id }, collection.title)));
    collectionSelect.value = state.archiveCollection;
    wrapper.append(el("div", { className: "archive-filters" }, field("Buscar en el archivo", search), field("Grupo o expediente histórico", groupSelect),
      state.collections.length > 1 ? field("Colección", collectionSelect) : null), count, rows, pagination);
    update();
    return wrapper;
  }

  function collectionPicker() {
    if (!state.collections.length && !state.collectionsError) return null;
    const selected = new Set(state.linkedCollections);
    const current = getCase();
    const form = el("form", { className: "collection-form" });
    const status = el("p", { className: "form-status", role: "status", "aria-live": "polite" });
    const save = el("button", { type: "submit", className: "button button-secondary button-small", disabled: true }, "Guardar antecedentes seleccionados");
    let busy = false;
    const updateSave = () => { save.disabled = busy || (selected.size === state.linkedCollections.length && state.linkedCollections.every((id) => selected.has(id))); };
    form.append(el("p", { className: "small muted" }, "Elige las colecciones que quieres consultar para este expediente y guarda la selección. Sus respuestas describen casos anteriores y deben contrastarse con los hechos actuales."));
    if (state.collectionsError) form.append(el("p", { className: "warning-box" }, state.collectionsError));
    if (state.legacyCollectionGroups?.length) form.append(el("p", { className: "small muted" },
      "En este expediente histórico cada colección y sus archivos se autorizan o retiran juntos."));
    form.append(...state.collections.map((collection) => {
      const checkbox = el("input", { type: "checkbox", name: "collection", value: collection.id,
        checked: selected.has(collection.id), disabled: state.mapping?.status === "running",
        onChange: (event) => {
          syncLegacySelection(form, event.target, state.legacyCollectionGroups);
          selected.clear();
          for (const item of form.querySelectorAll('input[name="collection"]:checked')) selected.add(item.value);
          updateSave();
        } });
      return el("label", { className: "collection-choice" }, checkbox,
        el("span", {}, el("strong", {}, collection.title || collection.name || collection.id), el("span", { className: "small muted" }, `${collection.source_count ?? 0} documentos · ${collection.group_count ?? 0} grupos`),
          collectionReading(collection),
          collection.description ? el("span", { className: "small" }, collection.description) : null,
          collection.verification_note ? el("span", { className: "small muted" }, collection.verification_note) : null));
    }), status, save);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || save.disabled) return;
      busy = true;
      form.querySelectorAll("input,button").forEach((control) => { control.disabled = true; });
      status.textContent = "Guardando los antecedentes seleccionados…";
      try {
        const saved = await api(`/api/cases/${encodeURIComponent(current.id)}/source-collections`, { method: "PUT", body: JSON.stringify({ collection_ids: [...selected] }) });
        scopeWatch.remember(current.id, saved.collection_ids);
        if (saved.scope_reduced) {
          announceScopeReduction(current.id);
          discardScope(current.id);
        }
        if (state.caseId !== current.id) return;
        await load({ quiet: true });
        notify(saved.scope_reduced ? "Permisos actualizados. Actualiza la búsqueda para evaluar los respaldos disponibles." : "Antecedentes guardados para este expediente. Actualiza la búsqueda para incluir esta selección.");
      } catch (error) {
        status.textContent = error.message;
        status.className = "form-status error";
        form.querySelectorAll("input,button").forEach((control) => { control.disabled = false; });
      } finally { busy = false; updateSave(); }
    });
    const pickerId = `collection-picker-${current.id}`;
    const previous = document.getElementById(pickerId);
    if (previous?.isConnected) state.collectionPickerOpen = previous.open;
    return el("details", {
      id: pickerId,
      className: "collection-picker",
      open: state.collectionPickerOpen || Boolean(state.collectionsError),
      onToggle: (event) => {
        if (state.caseId === current.id && event.currentTarget.isConnected)
          state.collectionPickerOpen = event.currentTarget.open;
      },
    },
      el("summary", { onClick: (event) => {
        if (!event.defaultPrevented && state.caseId === current.id)
          state.collectionPickerOpen = !event.currentTarget.parentElement.open;
      } }, `Antecedentes para consultar · ${state.linkedCollections.length ? `${state.linkedCollections.length} ${state.linkedCollections.length === 1 ? "colección vinculada" : "colecciones vinculadas"}` : "Ninguna colección vinculada"}`), form);
  }

  function archiveMetadata(source) {
    const related = [...new Set(source.related_source_ids || [])];
    const aliases = source.aliases || [];
    const block = el("section", { className: "archive-metadata", "aria-label": "Contexto del documento histórico" },
      historicalBadges(source),
      el("p", { className: "small muted" }, `Grupo histórico: ${historicalGroups(source).join(" · ") || "Sin grupo registrado"}`),
      source.radicados?.length ? el("p", { className: "small" }, "Radicados: ", source.radicados.join(" · ")) : null,
      source.office_numbers?.length ? el("p", { className: "small" }, "Oficios: ", source.office_numbers.join(" · ")) : null,
      source.document_status === "draft" ? el("p", { className: "warning-box" }, "Este documento está marcado como borrador. Su conservación no demuestra expedición, firma ni entrega.") : null,
      source.verification_status === "reported_by_user" ? el("p", { className: "warning-box" }, "La verificación fue informada por el usuario. El sistema no la ha comprobado de forma independiente.") : null,
      source.verification_note ? el("p", { className: "small" }, source.verification_note) : null,
      source.extraction_status && source.extraction_status !== "ready" ? el("p", { className: "warning-box" }, source.extraction_status === "partial" ? "Solo parte del texto está disponible para consulta. El original se conserva completo." : "El original está conservado, pero aún no hay texto utilizable para la búsqueda automática.", source.extraction_note ? ` ${source.extraction_note}` : "") : null);
    if (source.import_notes?.length || source.classification_basis) block.append(el("details", { className: "archive-catalog-notes", open: Boolean(source.import_notes?.length) },
      el("summary", {}, "Observaciones del catálogo"),
      source.import_notes?.length ? el("ul", {}, source.import_notes.map((note) => el("li", {}, textOf(note)))) : null,
      source.classification_basis ? el("p", { className: "small muted" }, "Criterio de clasificación: ", source.classification_basis) : null,
      el("p", { className: "small muted" }, "Los identificadores se conservan tal como fueron registrados. Comprueba cualquier diferencia contra el documento original.")));
    if (related.length) block.append(el("details", { className: "archive-related" }, el("summary", {}, `Documentos relacionados · ${related.length}`),
      el("ul", {}, related.map((id) => { const other = state.sources.find((item) => item.id === id); return el("li", {}, smallButton(other?.title || other?.filename || "Consultar documento relacionado", () => { block.closest("dialog")?.close(); showSource(id); }, "quiet")); }))));
    if (aliases.length) block.append(el("details", { className: "archive-aliases" }, el("summary", {}, `${aliases.length} ${aliases.length === 1 ? "ubicación de origen conservada" : "ubicaciones de origen conservadas"}`),
      el("p", { className: "small muted" }, "Las copias idénticas comparten un original conservado. Estos nombres permiten reconocer de dónde provienen."),
      el("ul", {}, aliases.slice(0, 12).map((alias) => {
        const url = driveUrl(alias.drive_url);
        const name = url ? (alias.filename || alias.member || source.filename) : String(alias.member || alias.path || alias.zip_path || source.filename).split(/[\\/]/).at(-1);
        return el("li", {}, `${name}${alias.group ? ` · ${alias.group}` : ""}`, url ? [" · ", driveLink(url)] : null);
      })),
      aliases.length > 12 ? el("p", { className: "small muted" }, `Y ${aliases.length - 12} ubicaciones adicionales registradas.`) : null));
    return block;
  }

  function validityBadgeText(source) {
    const base = validityLabels[source.validity] || "Estado por comprobar";
    if (source.validity !== "current") return base;
    if (source.validity_from && source.validity_until)
      return `Vigente (${source.validity_from} a ${source.validity_until})`;
    if (source.validity_until) return `Vigente hasta ${source.validity_until}`;
    if (source.validity_from) return `Vigente desde ${source.validity_from}`;
    return base;
  }

  function reviewBadges(source) {
    return el(
      "div",
      { className: "source-badges" },
      el(
        "span",
        {
          className: `source-tag ${source.review_status === "reviewed" ? "reviewed" : "pending"}`,
        },
        source.review_status === "reviewed"
          ? "Procedencia revisada"
          : "Pendiente de revisión",
      ),
      el(
        "span",
        {
          className: `source-tag ${source.validity === "current" || source.validity === "not_applicable" ? "" : "pending"}`,
        },
        validityBadgeText(source),
      ),
    );
  }

  function caseView() {
    const current = getCase();
    if (current?.status !== "confirmed") return null;
    const mapping = state.mapping;
    const searchableCount =
      mapping?.source_count ??
      state.sources.filter(
        (source) =>
          source.category !== "previous_response" &&
          source.category !== "archive_only" &&
          source.validity !== "superseded" &&
          (!isHistorical(source) || state.linkedCollections.includes(source.collection_id)),
      ).length;
    const isRunning = mapping?.status === "running";
    const stale = mapping?.stale || mapping?.status === "stale";
    const canSearch = searchableCount > 0 || Boolean(mapping?.secop_eligible);
    const requests = current.identification?.requests || [];
    const results = mapping?.results || [];
    const selected =
      requests.find((item) => item.id === state.selected) || requests[0];
    const isDemo = /ejemplo ficticio/i.test(current.filename || "");
    const panel = el(
      "section",
      {
        className: "sources-workspace panel",
        id: "sources-workspace",
        "aria-labelledby": "sources-heading",
      },
      el(
        "div",
        { className: "sources-heading" },
        el(
          "div",
          {},
          el(
            "p",
            { className: "section-kicker" },
            "FUENTES Y EVIDENCIA",
          ),
          el("h2", { id: "sources-heading" }, "Qué tenemos para responder"),
          el(
            "p",
            { className: "muted" },
            "Consulta los respaldos de cada solicitud y distingue qué comprobaciones o documentos quedan pendientes.",
          ),
        ),
        smallButton("Abrir biblioteca", openLibrary),
      ),
      el(
        "div",
        { className: "sources-next" },
        el(
          "p",
          {},
          el(
            "strong",
            {},
            !searchableCount && mapping?.secop_eligible
              ? "SECOP II disponible para consulta automática"
              : `${searchableCount} ${searchableCount === 1 ? "fuente para consultar" : "fuentes para consultar"}`,
          ),
          " en este expediente. Los oficios de estilo y las fuentes reemplazadas se conservan en la biblioteca, pero no se usan como evidencia en esta búsqueda.",
        ),
        el(
          "div",
          { className: "button-group" },
          button(
            isRunning
              ? "Buscando fuentes…"
              : stale
                ? "Actualizar búsqueda"
                : results.length
                  ? "Volver a buscar"
                  : "Buscar fuentes",
            search,
            "primary",
            {
              disabled:
                state.busy || state.loading || isRunning || !canSearch,
            },
          ),
          smallButton("Agregar fuente", () => uploadDialog(), "secondary", {
            disabled: state.busy || isRunning,
          }),
        ),
      ),
      storageNote(),
    );
    const collectionOptions = collectionPicker();
    if (collectionOptions) panel.append(collectionOptions);
    if (!state.loaded || state.loading)
      panel.append(
        el(
          "p",
          { className: "source-loading", role: "status" },
          "Cargando fuentes del expediente…",
        ),
      );
    if (state.error)
      panel.append(
        el(
          "div",
          { className: "warning-box", role: "alert" },
          el("p", {}, state.error),
          smallButton("Reintentar carga", () => load(), "quiet"),
        ),
      );
    if (stale)
      panel.append(
        el(
          "p",
          { className: "warning-box", role: "status" },
          "La biblioteca o la identificación cambiaron. Estos resultados corresponden a la búsqueda anterior; actualiza la búsqueda antes de utilizarlos.",
        ),
      );
    if (isRunning)
      panel.append(
        el(
          "div",
          {
            className: "search-progress",
            role: "status",
            "aria-live": "polite",
            "aria-busy": "true",
          },
          el(
            "strong",
            {},
            mapping.retrieval_progress?.phase === "indexing"
              ? `Preparando las fuentes para la búsqueda · ${mapping.retrieval_progress.prepared || 0} fragmentos`
              : `Buscando por solicitud · ${mapping.completed_count || 0} de ${mapping.total_count || requests.length}`,
          ),
          el(
            "p",
            {},
            mapping.retrieval_progress?.phase === "indexing"
              ? "Esta preparación se guarda y se reutiliza en las siguientes búsquedas. Puedes volver a este expediente después."
              : "Se consultan los documentos disponibles y se conservan las citas encontradas. Puedes volver a este expediente después.",
          ),
          el(
            "div",
            { className: "loading-bars", "aria-hidden": "true" },
            el("span"),
            el("span"),
            el("span"),
          ),
        ),
      );
    if (mapping?.status === "error")
      panel.append(
        el(
          "p",
          { className: "warning-box", role: "alert" },
          mapping.error ||
            "La búsqueda se interrumpió. Puedes volver a intentarlo.",
        ),
      );
    if (!results.length && !isRunning) {
      panel.append(
        el(
          "div",
          { className: "source-empty" },
          el(
            "h3",
            {},
            canSearch
              ? "El siguiente paso es buscar"
              : "Primero, agrega los documentos de consulta",
          ),
          el(
            "p",
            {},
            canSearch
              ? "La búsqueda recorrerá cada solicitud confirmada y consultará SECOP II automáticamente cuando corresponda."
              : "Carga normas o soportes del expediente y revisa su procedencia. Necesitas al menos una fuente de consulta que no esté marcada como reemplazada.",
          ),
          isDemo
            ? smallButton("Cargar fuentes del ejemplo", example, "secondary", {
                disabled: state.busy,
              })
            : null,
        ),
      );
      return panel;
    }
    if (results.length || (isRunning && !stale && !mapping.scope_revoked && Object.keys(mapping.secop_pending || {}).length)) {
      panel.append(
        el(
          "div",
          { className: "search-summary", role: "status" },
          el(
            "p",
            {},
            el("strong", {}, `${results.length} solicitudes consultadas`),
          ),
          el(
            "p",
            { className: "small muted" },
            `Última búsqueda: ${dateLabel(mapping.searched_at, true)}${stale ? " · Por actualizar" : ""}`,
          ),
        ),
      );
      panel.append(
        el("div", { className: "evidence-state-summary", "aria-label": "Estados de las solicitudes" },
          Object.keys(evidenceLabels).map(code => el("div", { className: `evidence-state-total evidence-state-${code}` },
            el("strong", {}, String(results.filter(result => evidenceStates(result).includes(code)).length)),
            el("span", {}, evidenceLabels[code]),
            el("p", { className: "small muted" }, evidenceHints[code])))),
        el("p", { className: "small muted evidence-state-help" },
          "Una solicitud puede tener respaldo y una confirmación pendiente al mismo tiempo. Los estados no se excluyen."),
      );
      const shared = sharedChecksView(mapping.shared_checks || [], requests);
      if (shared) panel.append(shared);
      panel.append(verifications.view());
      const selector = el(
        "select",
        {
          id: "source-request-select",
          onChange: (event) => {
            state.selected = event.target.value;
            render();
            document
              .getElementById("source-request-select")
              ?.focus({ preventScroll: true });
          },
        },
        requests.map((request) => {
          const result = results.find((item) => item.request_id === request.id);
          return el(
            "option",
            { value: request.id },
            `${request.label}. ${request.title} — ${evidenceStates(result).map(code => evidenceLabels[code]).join(" · ") || "Por consultar"}`,
          );
        }),
      );
      selector.value = selected?.id || "";
      panel.append(field("Solicitud que quieres comprobar", selector));
      const result = results.find((item) => item.request_id === selected?.id);
      const secop = selected && requestSecopPanel(mapping, selected.id, current.id);
      const coverage = fieldCoverageNote(result, mapping);
      const activity = secop || coverage ? el("div") : null;
      if (activity) activity.innerHTML = (secop || "") + coverage;
      if (selected)
        panel.append(
          el(
            "div",
            { className: "request-evidence" },
            el("h3", {}, `${selected.label}. ${selected.title}`),
            el(
              "p",
              { className: "evidence-request-description" },
              selected.description,
            ),
            activity,
            result
              ? resultView(result)
              : el(
                  "p",
                  { className: "muted" },
                  "Esta solicitud todavía no tiene resultado. La búsqueda sigue en curso.",
                ),
          ),
        );
    }
    panel.append(
      el(
        "details",
        { className: "process source-process" },
        el("summary", {}, "Ver cómo se buscan las fuentes"),
        el(
          "div",
          { className: "process-body" },
          el(
            "p",
            {},
            el("strong", {}, "Python conserva y busca. "),
            "Lee los documentos, guarda sus versiones y recupera fragmentos relacionados con la solicitud.",
          ),
          el(
            "p",
            {},
            el("strong", {}, "La IA relaciona. "),
            "Propone qué fragmentos son pertinentes y qué evidencia puede faltar. Las citas se comprueban contra el texto conservado.",
          ),
          el(
            "p",
            {},
            el("strong", {}, "LangGraph coordina. "),
            "Organiza la búsqueda por solicitud y conserva los resultados para continuar la revisión.",
          ),
          el(
            "p",
            {},
            el("strong", {}, "Tú compruebas. "),
            "Revisa el alcance de cada respaldo. Una comprobación documentada en un oficio anterior puede reutilizarse cuando su aplicación a esta solicitud quede registrada.",
          ),
        ),
      ),
    );
    return panel;
  }

  function selectRequest(requestId) {
    state.selected = requestId;
    render();
    document.getElementById("source-request-select")?.focus({ preventScroll: true });
    document.querySelector(".request-evidence")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function checkSourceLinks(item) {
    return (item.linked_source_ids || []).map(id => {
      const source = state.sources.find(source => source.id === id);
      return smallButton(`Abrir ${source?.filename || source?.title || "archivo"} ↗`, () => showSource(id), "quiet");
    });
  }

  function verificationSupports(result) {
    return [...(result.supports || []), ...(result.candidate_documents || [])
      .flatMap(source => (source.chunks || []).map(chunk => ({ ...source, ...chunk })))];
  }

  function checkItem(item, result) {
    const code = evidenceLabels[item.state] ? item.state : "confirmation_pending";
    const shared = (state.mapping?.shared_checks || []).find(check => check.check_key === item.check_key);
    return el("li", { className: "evidence-check" },
      stateBadge(code),
      el("p", {}, textOf(item)),
      item.reason_code === "search_incomplete"
        ? el("p", { className: "small muted" }, "Búsqueda local por completar. Aún no se puede afirmar que falte el documento.") : null,
      code === "document_missing"
        ? el("p", { className: "small muted" }, `Alcance: ${result.search_audit?.scope || "catálogo local consultado"}. Este resultado no acredita inexistencia en otros sistemas.`) : null,
      shared?.request_ids.length > 1
        ? el("p", { className: "small muted" }, `Comprobación compartida por ${shared.request_ids.length} preguntas; se conserva su aplicación a cada una.`) : null,
      el("div", { className: "button-group" }, checkSourceLinks(item)),
      verifications.checkAction(item, [result.request_id], verificationSupports(result)),
    );
  }

  function sharedChecksView(checks, requests) {
    const shared = checks.filter(item => item.request_ids?.length > 1 && item.stage !== "fulfillment");
    if (!shared.length) return null;
    const unresolved = item => item.applications?.some(application => application.resolution?.status !== "resolved");
    return el("details", { className: "shared-checks" },
      el("summary", {}, `Comprobaciones compartidas · ${shared.filter(unresolved).length} pendientes de ${shared.length}`),
      el("p", { className: "small muted" }, "Una comprobación sobre el mismo documento se agrupa aquí. Cada pregunta conserva su alcance y su resultado."),
      shared.map(item => el("article", { className: "shared-check" },
        el("p", {}, textOf(item)),
        el("div", { className: "button-group" }, checkSourceLinks(item)),
        verifications.checkAction(item, item.request_ids,
          (state.mapping?.results || []).filter(result => item.request_ids.includes(result.request_id))
            .flatMap(verificationSupports)),
        el("div", { className: "shared-check-questions", "aria-label": "Preguntas relacionadas" },
          item.request_ids.map(id => {
            const request = requests.find(request => request.id === id);
            const application = item.applications?.find(application => application.request_id === id);
            const resolved = application?.resolution?.status === "resolved";
            return smallButton(`${request?.label || id} · ${resolved ? "Aplicación registrada" : "Pendiente"}`,
              () => selectRequest(id), "quiet", { title: request?.title || id });
          })))),
    );
  }

  function resultView(result) {
    const supports = result.supports || [];
    const missing = result.missing || [];
    const body = el(
      "div",
      { className: "evidence-result" },
      el("div", { className: "evidence-state-badges", "aria-label": "Estados de esta solicitud" },
        evidenceStates(result).map(code => stateBadge(code))),
    );
    if (missing.length)
      body.append(
        el(
          "div",
          { className: "evidence-missing" },
          el("h4", {}, "Comprobaciones y búsquedas pendientes"),
          el(
            "ul",
            {},
            missing.map(item => checkItem(item, result)),
          ),
        ),
      );
    const resolved = (result.checks || []).filter(item => item.resolution?.status === "resolved");
    if (resolved.length)
      body.append(el("details", { className: "evidence-resolved" },
        el("summary", {}, `Comprobaciones aplicadas a esta pregunta · ${resolved.length}`),
        resolved.map(item => el("div", { className: "evidence-check" },
          el("p", {}, textOf(item)),
          el("p", { className: "small muted" }, `Aplicación registrada por ${item.resolution.recorded_by || "el responsable registrado"}. ${item.resolution.basis || ""}`),
          el("div", { className: "button-group" }, checkSourceLinks(item))))));
    if (result.actions?.length)
      body.append(el("details", { className: "evidence-actions" },
        el("summary", {}, `Actuaciones para completar la respuesta · ${result.actions.length}`),
        el("p", { className: "small muted" }, "Estas tareas corresponden a la preparación o entrega de esta respuesta. Se conservan para su cumplimiento y no se cuentan como evidencia faltante."),
        el("ul", {}, result.actions.map(item => el("li", {}, textOf(item))))));
    body.append(
      el(
        "p",
        { className: "evidence-summary" },
        result.summary ||
          "Revisa los documentos relacionados con esta solicitud.",
      ),
    );
    if (result.secondary_source_checks?.length)
      body.append(el("details", {}, el("summary", {}, "Cotejo de fuentes complementarias"),
        el("ul", {}, result.secondary_source_checks.map(item =>
          el("li", {}, (item.resolution?.status === "resolved" ? "Resuelto · " : "Abierto · ")
            + item.description)))));
    const warnings = (result.warnings || []).map(textOf).filter(Boolean);
    if (warnings.length)
      body.append(
        el(
          "div",
          { className: "warning-box small" },
          warnings.map((warning) => el("p", {}, warning)),
        ),
      );
    if (!supports.length)
      body.append(
        el(
          "p",
          { className: "source-empty-small" },
          result.status === "error" || result.evidence_states?.includes("analysis_error")
            ? "No se pudo completar la evaluación de los fragmentos. Reintenta la búsqueda para recuperar el avance; este error no indica que falten documentos o información."
            : "No encontramos fragmentos pertinentes en los documentos consultados. Esto no demuestra que el documento o la información no existan.",
        ),
      );
    const groups = new Map();
    supports.forEach((support) => {
      const key = `${support.source_id}:${support.version}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(support);
    });
    for (const group of groups.values()) {
      const source = group[0];
      body.append(
        el(
          "details",
          { className: "evidence-document", open: groups.size === 1 },
          el(
            "summary",
            {},
            el(
              "span",
              {},
              el("strong", {}, source.title),
              el(
                "span",
                { className: "small muted" },
                `Versión ${source.version} · ${group.length} ${group.length === 1 ? "fragmento" : "fragmentos"}`,
              ),
            ),
          ),
          el(
            "div",
            { className: "evidence-document-body" },
            el(
              "p",
              { className: "small muted" },
              categories[source.category] || source.category,
            ),
            reviewBadges(source),
            supportRoles[source.role] ? el("p", { className: "warning-box small" }, supportRoles[source.role]) : null,
            group.map((support) =>
              el(
                "article",
                { className: "evidence-fragment" },
                el(
                  "p",
                  { className: "evidence-reason" },
                  el("strong", {}, "Relación con lo pedido: "),
                  support.reason,
                ),
                el("blockquote", { className: "source-quote" }, support.quote),
                smallButton(
                  `${location(support)} · Líneas ${support.line_start}–${support.line_end} ↗`,
                  () => showSource(support.source_id, support),
                  "quiet",
                ),
              ),
            ),
          ),
        ),
      );
    }
    const candidates = (result.candidate_documents || []).filter(item => !item.selected_as_support);
    if (candidates.length) body.append(el("details", { className: "response-detail" },
      el("summary", {}, `Otros archivos encontrados para cotejo (${candidates.length})`),
      el("p", { className: "small muted" }, "Estos archivos aparecieron en la búsqueda. Su pertinencia y el contenido necesario aún deben cotejarse; no son soportes seleccionados del resultado."),
      el("ul", { className: "candidate-list" }, candidates.map(candidate => el("li", {},
        el("strong", {}, candidate.title),
        el("div", { className: "response-citations" }, (candidate.chunks || []).map(chunk =>
          smallButton(`${location(chunk)} · Líneas ${chunk.line_start}–${chunk.line_end} ↗`,
            () => showSource(candidate.source_id, chunk), "quiet"))))))));
    return body;
  }

  function dialog(title) {
    const previousFocus = document.activeElement;
    const modal = el("dialog", {
      className: "source-dialog",
      "aria-labelledby": "source-dialog-title",
    });
    const close = () => modal.close();
    modal.append(
      el(
        "div",
        { className: "source-dialog-head" },
        el("h2", { id: "source-dialog-title" }, title),
        smallButton("Cerrar", close, "quiet", {
          "aria-label": "Cerrar ventana de fuentes",
        }),
      ),
    );
    modal.addEventListener("close", () => {
      modal.remove();
      previousFocus?.isConnected &&
        previousFocus.focus({ preventScroll: true });
    });
    document.body.append(modal);
    modal.showModal();
    return { modal, close };
  }

  function uploadDialog(previous = null) {
    if (uploadEvidence && previous?.category !== 'previous_response') return uploadEvidence(previous);
    const { modal, close } = dialog(
      previous ? "Agregar una nueva versión" : "Agregar una fuente",
    );
    const current = getCase();
    const title = el("input", {
      name: "title",
      required: true,
      maxLength: 300,
      value: previous?.title || "",
    });
    const origin = el("input", {
      name: "origin",
      required: true,
      maxLength: 2000,
      value: previous?.origin || "",
      placeholder: "Entidad, responsable o enlace de procedencia",
    });
    const category = el(
      "select",
      { name: "category", disabled: Boolean(previous) },
      Object.entries(categories)
        .filter(([value]) => manualCategories.has(value) && (current || value !== "case_evidence"))
        .map(([value, label]) => el("option", { value }, label)),
    );
    category.value =
      previous?.category || (current ? "case_evidence" : "institutional_norm");
    const file = el("input", {
      type: "file",
      name: "file",
      accept: ".pdf,.docx,.txt,.png,.jpg,.jpeg",
      required: true,
    });
    const scope = el("p", { className: "upload-scope" });
    const updateScope = () => {
      scope.textContent =
        previous?.case_id || category.value === "case_evidence"
          ? "Se conservará dentro del expediente seleccionado."
          : "Esta fuente estará disponible para todos los expedientes.";
    };
    category.addEventListener("change", updateScope);
    updateScope();
    const status = el("p", {
      className: "form-status",
      role: "status",
      "aria-live": "polite",
    });
    const submit = el(
      "button",
      { type: "submit", className: "button button-primary" },
      previous ? "Guardar nueva versión" : "Guardar fuente",
    );
    const form = el(
      "form",
      { className: "source-form" },
      previous
        ? el(
            "p",
            { className: "muted" },
            `El original de la versión ${previous.version} se conserva. La nueva carga tendrá su propia revisión.`,
          )
        : el(
            "p",
            { className: "muted" },
            "Carga el archivo y registra su procedencia. Después podrás comprobar la lectura y registrar la revisión.",
          ),
      field(
        "Archivo PDF, DOCX, TXT o imagen PNG/JPG",
        file,
        "Hasta 20 MB. PDF: hasta 300 páginas. Las imágenes requieren cotejar la lectura automática. En DOCX se lee el cuerpo del documento; si necesitas encabezados, pies o anotaciones, carga una copia en PDF.",
      ),
      field("Nombre para reconocer la fuente", title),
      field("Función del documento", category),
      scope,
      field(
        "De dónde proviene",
        origin,
        "Un enlace se conserva como referencia; no conecta ni descarga contenido de otro servicio.",
      ),
      status,
      submit,
    );
    let saving = false;
    modal.addEventListener("cancel", (event) => {
      if (saving) event.preventDefault();
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (saving || !form.reportValidity()) return;
      const body = new FormData();
      body.append("file", file.files[0]);
      body.append("title", title.value.trim());
      body.append("origin", origin.value.trim());
      body.append("category", category.value);
      if (previous) body.append("document_id", previous.document_id);
      const caseId =
        previous?.case_id ||
        (category.value === "case_evidence" ? current?.id : null);
      if (caseId) body.append("case_id", caseId);
      saving = true;
      modal.querySelectorAll("button,input,select").forEach((node) => {
        node.disabled = true;
      });
      status.className = "form-status";
      status.textContent =
        "Guardando y leyendo el documento… Los archivos escaneados pueden tardar más porque requieren OCR.";
      status.setAttribute("aria-busy", "true");
      try {
        const result = await api("/api/sources", { method: "POST", body });
        close();
        await load({ quiet: true });
        notify(
          result.deduplicated
            ? "Este archivo ya estaba conservado. Se mantiene su versión existente."
            : "Fuente guardada. Comprueba el texto, la procedencia y la vigencia en «Ver documento».",
        );
      } catch (error) {
        status.textContent = error.message;
        status.className = "form-status error";
        status.setAttribute("role", "alert");
        modal.querySelectorAll("button,input,select").forEach((node) => {
          node.disabled = false;
        });
        category.disabled = Boolean(previous);
      } finally {
        saving = false;
        status.removeAttribute("aria-busy");
      }
    });
    modal.append(form);
    file.focus();
  }

  async function showSource(id, ref = null) {
    const { modal } = dialog("Comprobar la fuente");
    if (state.caseId) modal.dataset.caseSource = state.caseId;
    const scope = state.scopeVersion;
    const body = el(
      "div",
      { className: "source-detail-content" },
      el("p", { role: "status" }, "Cargando el documento…"),
    );
    modal.append(body);
    try {
      const [detail, history] = await Promise.allSettled([
        api(sourceUrl(id)),
        api(sourceUrl(id, "/versions")),
      ]);
      if (!modal.isConnected || scope !== state.scopeVersion) return;
      if (detail.status === "rejected") throw detail.reason;
      const source = detail.value.source || detail.value;
      const pages = detail.value.pages || source.pages || [];
      const versions =
        history.status === "fulfilled"
          ? Array.isArray(history.value)
            ? history.value
            : history.value.versions || []
          : [];
      body.replaceChildren(
        el("h3", {}, source.title),
        el(
          "p",
          { className: "muted small" },
          `${categories[source.category] || source.category} · Versión ${source.version} · ${source.filename}`,
        ),
        el(
          "p",
          { className: "source-origin" },
          el("strong", {}, "Procedencia: "),
          source.origin,
        ),
        reviewBadges(source),
        el(
          "p",
          { className: "muted small" },
          `Conservado: ${dateLabel(source.created_at, true)}`,
        ),
        el(
          "a",
          {
            href: sourceUrl(id, "/original"),
            target: "_blank",
            rel: "noopener",
            className: "small-link",
          },
          "Abrir archivo original ↗",
        ),
      );
      const driveUrls = [...new Set((source.aliases || []).map(alias => driveUrl(alias.drive_url)).filter(Boolean))];
      if (driveUrls.length) body.append(el("div", { className: "response-citations", "aria-label": "Originales en Drive" },
        driveUrls.map(url => driveLink(url))));
      if (isHistorical(source)) body.append(archiveMetadata(source));
      if (source.is_latest === false)
        body.append(
          el(
            "p",
            { className: "warning-box" },
            "Estás consultando una versión anterior. Se conserva para verificar las búsquedas realizadas con ella.",
          ),
        );
      if (ref)
        body.append(
          el(
            "div",
            { className: "reference-preview" },
            el("h4", {}, "Fragmento citado en la búsqueda"),
            el("blockquote", { className: "source-quote" }, ref.quote),
          ),
        );
      const pageView = el("div", { className: "source-page-view" });
      const pageSelect = el(
        "select",
        {
          "aria-label":
            source.location_kind === "section"
              ? "Sección de la fuente"
              : "Página de la fuente",
        },
        pages.map((page) =>
          el(
            "option",
            { value: page.number },
            `${source.location_kind === "section" ? "Sección" : "Página"} ${page.number}`,
          ),
        ),
      );
      const renderPage = (number) => {
        const page =
          pages.find((item) => item.number === Number(number)) || pages[0];
        if (!page) {
          pageView.replaceChildren(
            el(
              "p",
              { className: "warning-box" },
              "No hay texto disponible. Consulta el archivo original.",
            ),
          );
          return;
        }
        pageView.replaceChildren();
        if (
          source.location_kind !== "section" &&
          source.filename?.toLowerCase().endsWith(".pdf")
        ) {
          const img = el("img", {
            src: sourceUrl(id, `/pages/${page.number}.png`),
            className: "source-page-image",
            alt: `Página ${page.number} de ${source.title}`,
            loading: "lazy",
          });
          img.addEventListener("error", () =>
            img.replaceWith(
              el(
                "p",
                { className: "muted small" },
                "La imagen no está disponible. Puedes abrir el archivo original.",
              ),
            ),
          );
          pageView.append(
            el(
              "details",
              { className: "source-page-original" },
              el("summary", {}, "Ver imagen de la página"),
              img,
            ),
          );
        }
        if (page.needs_review)
          pageView.append(
            el(
              "p",
              { className: "warning-box" },
              "Esta lectura requiere revisión. Comprueba nombres, números y fechas contra el original.",
            ),
          );
        pageView.append(
          el(
            "p",
            { className: "muted small" },
            source.location_kind === "section"
              ? "Las secciones agrupan texto extraído; no representan páginas del documento original."
              : "Líneas del texto extraído de la página.",
          ),
          el(
            "ol",
            {
              className: "line-list source-full-text",
              tabindex: "0",
              "aria-label": "Texto de la fuente con líneas numeradas",
            },
            textLines(page.text).map((line, index) =>
              el(
                "li",
                {
                  className:
                    ref?.page === page.number &&
                    index + 1 >= ref.line_start &&
                    index + 1 <= ref.line_end
                      ? "highlight"
                      : "",
                },
                line || " ",
              ),
            ),
          ),
        );
      };
      pageSelect.value = String(ref?.page || pages[0]?.number || 1);
      pageSelect.addEventListener("change", (event) =>
        renderPage(event.target.value),
      );
      renderPage(pageSelect.value);
      body.append(
        pages.length ? el(
          "div",
          { className: "source-page-toolbar" },
          field(
            source.location_kind === "section"
              ? "Texto por sección"
              : "Texto por página",
            pageSelect,
          ),
        ) : null,
        pageView,
      );
      if (source.is_latest !== false) body.append(reviewForm(source));
      else
        body.append(
          el(
            "p",
            { className: "muted small" },
            "La revisión se registra sobre la versión vigente de la biblioteca.",
          ),
        );
      if (versions.length)
        body.append(
          el(
            "details",
            { className: "source-versions" },
            el(
              "summary",
              {},
              `Historial · ${versions.length} ${versions.length === 1 ? "versión" : "versiones"}`,
            ),
            el(
              "ol",
              {},
              versions.map((version) =>
                el(
                  "li",
                  {},
                  el(
                    "span",
                    {},
                    `Versión ${version.version} · ${dateLabel(version.created_at, true)} · ${version.filename}`,
                  ),
                  version.id !== id
                    ? smallButton(
                        "Consultar",
                        () => {
                          modal.close();
                          showSource(version.id);
                        },
                        "quiet",
                      )
                    : el("span", { className: "muted small" }, "Consultando"),
                ),
              ),
            ),
          ),
        );
      if (history.status === "rejected")
        body.append(
          el(
            "p",
            { className: "muted small" },
            "No se pudo cargar el historial de versiones. Vuelve a abrir el documento para intentarlo.",
          ),
        );
    } catch (error) {
      if (modal.isConnected)
        body.replaceChildren(
          el("p", { className: "warning-box", role: "alert" }, error.message),
        );
    }
  }

  function reviewForm(source) {
    const name = el("input", {
      required: true,
      maxLength: 200,
      value: source.reviewed_by || "",
    });
    const validity = el(
      "select",
      {},
      el("option", { value: "unknown" }, "Aún no pude comprobarla"),
      el("option", { value: "current" }, "Comprobé que está vigente"),
      el("option", { value: "superseded" }, "Está reemplazada o sin vigencia"),
      el(
        "option",
        { value: "not_applicable" },
        "No aplica: es un soporte o referencia",
      ),
    );
    validity.value = source.validity || "unknown";
    const validityFrom = el("input", {
      type: "date",
      value: source.validity_from || "",
    });
    const validityUntil = el("input", {
      type: "date",
      value: source.validity_until || "",
    });
    const periodFields = el(
      "div",
      { className: "source-validity-period" },
      field("Vigente desde (opcional)", validityFrom),
      field("Vigente comprobado hasta (opcional)", validityUntil),
    );
    const syncPeriodVisibility = () => {
      const show = validity.value === "current";
      periodFields.hidden = !show;
      validityFrom.disabled = !show;
      validityUntil.disabled = !show;
    };
    validity.addEventListener("change", syncPeriodVisibility);
    syncPeriodVisibility();
    const note = el("textarea", {
      rows: 3,
      required: true,
      maxLength: 3000,
      value: source.review_note || "",
    });
    const status = el("p", {
      className: "form-status",
      role: "status",
      "aria-live": "polite",
    });
    const form = el(
      "form",
      { className: "source-review-form" },
      el("h4", {}, "Registrar la revisión de esta versión"),
      el(
        "p",
        { className: "muted small" },
        "Registra quién revisó el documento, qué comprobó y con qué soporte. La revisión conserva ese alcance; no cambia automáticamente el estado de emisión ni declara suficiente la fuente para responder una solicitud.",
      ),
      field("Nombre del responsable de la revisión", name),
      field("Vigencia", validity),
      periodFields,
      field("Qué comprobaste y con qué referencia", note),
      status,
      el(
        "button",
        { type: "submit", className: "button button-primary" },
        "Guardar revisión",
      ),
    );
    let busy = false;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || !form.reportValidity()) return;
      busy = true;
      const body = JSON.stringify({
        reviewed_by: name.value.trim(),
        review_note: note.value.trim() || null,
        validity: validity.value,
        validity_from:
          validity.value === "current" ? validityFrom.value.trim() || null : null,
        validity_until:
          validity.value === "current" ? validityUntil.value.trim() || null : null,
      });
      form.querySelectorAll("input,select,textarea,button").forEach((node) => {
        node.disabled = true;
      });
      status.textContent = "Guardando la revisión…";
      status.className = "form-status";
      try {
        await api(sourceUrl(source.id, "/review"), { method: "PUT", body });
        await load({ quiet: true });
        status.textContent =
          "Revisión guardada. Si había resultados de búsqueda, actualízalos para incluir este cambio.";
        const reviewSummary = form.parentElement?.querySelector("summary");
        if (reviewSummary)
          reviewSummary.textContent = `Revisión registrada por ${name.value.trim()} · Ver o actualizar`;
        const updated = state.sources.find((item) => item.id === source.id);
        const badges = form
          .closest(".source-detail-content")
          ?.querySelector(".source-badges");
        if (updated && badges) badges.replaceWith(reviewBadges(updated));
      } catch (error) {
        status.textContent = error.message;
        status.className = "form-status error";
      } finally {
        busy = false;
        form
          .querySelectorAll("input,select,textarea,button")
          .forEach((node) => {
            node.disabled = false;
          });
        syncPeriodVisibility();
      }
    });
    return el(
      "details",
      { className: "source-review", open: source.review_status !== "reviewed" },
      el(
        "summary",
        {},
        source.review_status === "reviewed"
          ? `Revisión registrada por ${source.reviewed_by || "responsable"} · Ver o actualizar`
          : "Revisar procedencia y vigencia",
      ),
      form,
    );
  }
  return { load, setCase, caseView, libraryView, upload: uploadDialog, showSource, state };
}
