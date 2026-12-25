# Arquitectura de FIAGA

[Inicio del proyecto](../../README.md) · [Instalación](../instalacion/INICIO.md) · [Recorrido de una PQRS](../flujos/EXPEDIENTE.md) · [Agentes](../agentes/AGENTES.md) · [Modelo de datos](../bases-de-datos/MODELO.md)

Esta es la referencia técnica de la aplicación que abre [`scripts/start.ps1`](../../scripts/start.ps1). FIAGA organiza el trabajo alrededor de un **expediente**. Cada petición del escrito tiene su propia evidencia y respuesta. El administrador revisa el conjunto, gestiona los aportes de otras dependencias y aprueba una versión del oficio.

## Qué se ejecuta

[`start-unificado.ps1`](../../scripts/start-unificado.ps1) inicia [`pqrs_claro.unified_app`](../../src/pqrs_claro/unified_app.py) con Uvicorn en `127.0.0.1:8772` por defecto. [`create_app`](../../src/pqrs_claro/app.py) conecta los servicios, registra las rutas de FastAPI y monta la interfaz. Navegador y API usan el mismo origen. Los módulos de la tabla pertenecen al paquete [`src/pqrs_claro/`](../../src/pqrs_claro/).

```mermaid
flowchart TD
    web["Navegador · FIAGA"] --> api["FastAPI · interfaz y API"]
    api --> rev["Revisión administrativa"]
    api --> pool["Pool · revisión, turnos y aprobación"]
    rev --> prep["Identificación, fuentes y redacción"]
    prep --> rag["Recuperación documental"]
    rev -->|Borrador revisado| pool
    pool --> entrega["Oficio y anexos"]
    pool --> datos[("SQLite y archivos locales")]
    prep --> datos
    rag --> datos
    rag --> corpus[("Corpus unificado opcional")]
    prep -.-> ext["Proveedores de IA y SECOP II"]
    api -.-> correo["Gmail"]
```

Las flechas muestran dependencias y el traspaso del borrador. Las líneas discontinuas indican conexiones externas. Según la operación y la configuración, FIAGA puede enviar contenido a un proveedor de IA. Gmail requiere una conexión autorizada de lectura. Los perfiles de administrador y tramitador representan roles locales del prototipo.

## Mapa del código

| Si necesitas cambiar… | Dónde empezar | Qué controla |
| --- | --- | --- |
| Inicio y navegación | [recorrido_ui.py](../../src/pqrs_claro/recorrido_ui.py) · [fiaga.js](../../src/pqrs_claro/static/recorrido/fiaga.js) · [app.js](../../src/pqrs_claro/static/recorrido/app.js) | La portada abre `fiaga.html`. Las vistas con `case`, `view` o `section` usan también el espacio de revisión de `index.html`. |
| Configuración y rutas | [config.py](../../src/pqrs_claro/config.py) · [app.py](../../src/pqrs_claro/app.py) | Directorios, modelos, modos de búsqueda, alta de expedientes y registro de los enrutadores. |
| Recepción y bandeja | [storage.py](../../src/pqrs_claro/storage.py) · [management.py](../../src/pqrs_claro/management.py) · [case_lifecycle.py](../../src/pqrs_claro/case_lifecycle.py) | Original, versiones, responsables, cierre y papelera. |
| Lectura del PDF | [extraction.py](../../src/pqrs_claro/extraction.py) · [local_ocr.py](../../src/pqrs_claro/local_ocr.py) · [preanalysis.py](../../src/pqrs_claro/preanalysis.py) | Extracción por página, reconocimiento óptico y cotejo del escrito. |
| Identificación y clasificación | [service.py](../../src/pqrs_claro/service.py) · [workflow.py](../../src/pqrs_claro/workflow.py) · [intake_service.py](../../src/pqrs_claro/intake_service.py) | Identificación de peticiones, pausa para revisión y decisiones sobre cada punto. |
| Biblioteca y permisos | [source_api.py](../../src/pqrs_claro/source_api.py) · [source_library.py](../../src/pqrs_claro/source_library.py) · [source_scope.py](../../src/pqrs_claro/source_scope.py) | Versiones, colecciones vinculadas y evidencia propia del expediente. |
| Preparación y búsqueda | [preparation.py](../../src/pqrs_claro/preparation.py) · [source_service.py](../../src/pqrs_claro/source_service.py) · [source_search.py](../../src/pqrs_claro/source_search.py) | Coordinación de etapas, selección del buscador y búsqueda por petición. |
| Corpus, normas y tablas | [ingestion/](../../src/pqrs_claro/ingestion/) · [corpus_bridge.py](../../src/pqrs_claro/corpus_bridge.py) · [unified_retriever.py](../../src/pqrs_claro/unified_retriever.py) · [tabular_engine.py](../../src/pqrs_claro/tabular_engine.py) | Preparación por lotes, consulta de documentos, artículos y filas, cálculos sobre tablas. |
| Citas y faltantes | [source_graph.py](../../src/pqrs_claro/source_graph.py) · [source_assessment.py](../../src/pqrs_claro/source_assessment.py) · [evidence_contract.py](../../src/pqrs_claro/evidence_contract.py) | Lectura de pasajes, comprobación de respaldos y requisitos pendientes. |
| Borrador y revisión por petición | [draft_graph.py](../../src/pqrs_claro/draft_graph.py) · [review_graph.py](../../src/pqrs_claro/review_graph.py) · [review_service.py](../../src/pqrs_claro/review_service.py) | Propuesta de texto, comprobaciones y decisión humana sobre la respuesta. |
| Entrega al pool | [office_workspace.py](../../src/pqrs_claro/office_workspace.py) · [pool_admin_review.py](../../src/pqrs_claro/pool_admin_review.py) | Valida la lectura y reúne el borrador, los respaldos y los pendientes que pasan a revisión inicial. |
| Turnos y aportes | [pool_api.py](../../src/pqrs_claro/pool_api.py) · [pool_service.py](../../src/pqrs_claro/pool_service.py) · [pool_jobs.py](../../src/pqrs_claro/pool_jobs.py) · [pool_integration.py](../../src/pqrs_claro/pool_integration.py) | Etapas, turnos, publicación de tareas e integración de respuestas en segundo plano. |
| Descarga final | [pool_annexes.py](../../src/pqrs_claro/pool_annexes.py) · [pool_document.py](../../src/pqrs_claro/pool_document.py) · [office_renderer.py](../../src/pqrs_claro/office_renderer.py) | Selección de anexos, DOCX, conversión a PDF con Word y entrega en ZIP. |
| Integraciones | [gmail_service.py](../../src/pqrs_claro/gmail_service.py) · [secop_preparation.py](../../src/pqrs_claro/secop_preparation.py) · [external_connectors.py](../../src/pqrs_claro/external_connectors.py) · [import_drive_snapshot.py](../../scripts/import_drive_snapshot.py) | Recepción por correo, consultas de contratación e importación de una copia de Drive. |

## Seguir una operación desde la pantalla

1. En **Recepción**, `fiaga.js` envía el PDF a `POST /api/cases` con `workflow=fiaga`. El valor predeterminado del endpoint es `legacy`. Si lo omites al reproducir una solicitud, el expediente seguirá otro recorrido.
2. En `app.py`, `upload` conserva el original y `enroll_receipt` vincula las colecciones e inscribe el caso en el pool. `PoolService.enroll` crea el estado `admin_review`.
3. Para seguir el borrador hasta la revisión inicial, busca `POST /api/cases/{case_id}/pool/import-review`. `PoolAdminReview.submit` comprueba que las peticiones, la lectura y el borrador correspondan a la versión entregada. `PoolService.import_admin_review` guarda esa versión y cambia a `initial_review`.
4. Para investigar una descarga, parte de `GET /api/cases/{case_id}/pool`. La aprobación final exige respuestas sin faltantes abiertos y corresponde al administrador. [La prueba de revisión administrativa](../../tests/test_pool_admin_review.py) y [las pruebas de turnos](../../tests/test_pool_service.py) muestran los contratos entre estas etapas.

## Cómo identificar el buscador activo

Consulta `GET /api/config` y revisa `retrieval_mode`, `unified_corpus_ready` y `corpus_vectors`. [`Settings.effective_retrieval_mode`](../../src/pqrs_claro/config.py) resuelve `PQRS_CLARO_RETRIEVAL_MODE`. En `auto` elige `unified_v2` si existen las dos bases principales del corpus y `legacy_ra` en los demás casos.

- **`legacy_ra`** consulta la biblioteca local mediante [RAIndex](../../src/pqrs_claro/source_ra.py) y puede combinarla con [búsqueda semántica local](../../src/pqrs_claro/source_semantic.py).
- **`unified_v2`** consulta además el corpus preparado y puede incorporar [vectores](../../src/pqrs_claro/corpus_vectors.py), planificación y reordenación con IA. Forzar este modo sin las bases requeridas impide el arranque.

En ambos modos conviene probar qué evidencia queda disponible al retirar una colección. Consulta [revocación de acceso](../../tests/test_source_scope_revocation.py) y [búsqueda combinada](../../tests/test_unified_local_retrieval.py). La [guía de pruebas](../../CONTRIBUTING.md) explica cómo comprobar el resto del proyecto.
