# Datos de FIAGA

[Arquitectura](../arquitectura/ARQUITECTURA.md) · [Recorrido de una PQRS](../flujos/EXPEDIENTE.md) · [Instalación](../instalacion/INICIO.md) · [Índice](../README.md)

Para rastrear una PQRS, empieza por **`expedientes.sqlite → cases.id`**. Ese identificador aparece como `case_id` en los demás almacenes. Para consultar una petición concreta, conserva también su `request_id`. Para saber si el oficio de FIAGA ya se puede descargar, comprueba la etapa de `case_pool`.

Las rutas de esta guía son relativas a `PQRS_CLARO_DATA_DIR`, que por defecto apunta a `data/` en la raíz del proyecto. [`Settings.load`](../../src/pqrs_claro/config.py) consulta primero el entorno del proceso y después `.env.local`. Algunas tablas, bases y carpetas se crean al usar la función correspondiente.

## Relaciones principales

Las flechas representan vínculos lógicos que mantienen los servicios. SQLite no impone claves foráneas entre archivos. Muchas tablas combinan columnas de identificación y control con una columna `body` de texto JSON. Las peticiones identificadas están en `cases.body.identification.requests`.

```mermaid
flowchart TD
    caso["cases · id"] -->|case_id| versiones["revisions · version"]
    caso -->|case_id| pool["case_pool · stage y revision"]
    pool -->|case_id| adjuntos["case_pool_files · id"]
    caso -->|case_id| permisos["case_source_collections"]
    permisos -->|collection_id| colecciones["Colecciones habilitadas"]
    caso -->|case_id| busqueda["source_runs · id"]
    busqueda -->|source_run_id| borrador["draft_runs · id"]
    borrador -->|draft_run_id| respuesta["review_requests · case_id y request_id"]
    respuesta --> historial["review_history · revision"]
    respuesta -->|Lectura y edición| oficio["office_workspace · case_id"]
    oficio -->|Entrega a revisión inicial| pool
```

`version` del expediente, `revision` de cada respuesta, `revision` del espacio de edición y `revision` del pool son controles independientes. Los servicios verifican el valor correspondiente antes de aceptar cambios. Una ejecución de búsqueda o de redacción tiene su propio `id` y puede haber varias para el mismo expediente.

## Expediente y turnos

Estas tablas comparten **`expedientes.sqlite`**. Los enlaces llevan a los módulos que crean o gestionan cada grupo de registros.

| Área | Tablas y claves | Qué conservan |
| --- | --- | --- |
| [Expediente](../../src/pqrs_claro/storage.py) | `cases(id)`, `revisions(case_id, version)` | Estado actual, huella del original, páginas, identificación e historial de versiones guardadas. |
| [Ciclo de vida](../../src/pqrs_claro/case_lifecycle.py) | `case_lifecycle`, `case_lifecycle_events`, `case_purges` | Fecha de paso a papelera, acciones por revisión y marcador de eliminación en curso. |
| [Gestión](../../src/pqrs_claro/management.py) y [tiempos](../../src/pqrs_claro/work_sessions.py) | `managers`, `case_management`, `management_events`, `work_sessions`, `work_external`, `work_tracking_config` | Gestores, asignaciones, cambios de gestión, actividad por actor y tiempo declarado. |
| [Preanálisis](../../src/pqrs_claro/preanalysis.py), [identificación](../../src/pqrs_claro/intake_service.py) y [preparación](../../src/pqrs_claro/preparation.py) | `case_preanalysis`, `intake_reviews`, `intake_history`, `preparations` | Lectura, decisiones y avance por `case_id`. El historial admite varias entradas. |
| [Pool](../../src/pqrs_claro/pool_service.py) | `case_pool(case_id)`, `case_pool_previous_review`, `case_pool_progress`, `case_pool_work_results(case_id, step, request_id)` | Etapa, ronda, tareas, versión del borrador, eventos, avance y resultados parciales. |
| [Archivos de un aporte](../../src/pqrs_claro/pool_service.py) | `case_pool_files(id)` con `case_id` | Nombre, bytes del original en `original` de tipo BLOB y texto extraído en `extracted`. |
| [Gmail](../../src/pqrs_claro/gmail_service.py) | `gmail_messages(id)` con par único `(account, message_id)` | Metadatos del mensaje y vínculo opcional al expediente importado. |

## Fuentes, borradores y decisiones

| Base | Relación que conviene seguir |
| --- | --- |
| [`biblioteca.sqlite`](../../src/pqrs_claro/source_library.py) | `sources.id` identifica una versión. El par `(document_id, version)` es único. `source_relationships` enlaza versiones por `source_id`, `target_id` y `kind`. `case_source_collections(case_id, collection_id)` vincula las colecciones al expediente. El [control de alcance](../../src/pqrs_claro/source_scope.py) también comprueba la pertenencia de las fuentes privadas. |
| [Búsquedas en la biblioteca](../../src/pqrs_claro/source_snapshots.py) | `source_runs(id, case_id, body)` guarda los resultados. `source_run_progress` usa `run_id`. Cuando hay una instantánea, `source_snapshot_links` une `run_id` con `source_snapshots.sha256`. Compartir metadatos idénticos no da acceso a otra colección. |
| [`comprobaciones.sqlite`](../../src/pqrs_claro/source_verifications.py) | `verifications.id` identifica la comprobación. `verification_applications` enlaza `verification_id` y `case_id` para registrar su uso. `verification_events` identifica el objeto afectado por `target_type` y `target_id`. |
| [`borradores.sqlite`](../../src/pqrs_claro/draft_store.py) | `draft_runs(id, case_id, body)` guarda ejecuciones de redacción. [DraftService](../../src/pqrs_claro/draft_service.py) registra la búsqueda de origen en `body.source_run_id` y reúne resultados por petición. |
| [`revisiones.sqlite`](../../src/pqrs_claro/review_store.py) | `review_requests(case_id, request_id)` guarda la revisión vigente. `review_history` agrega `revision` a la clave. [ReviewService](../../src/pqrs_claro/review_service.py) conserva `draft_run_id` cuando corresponde. `review_approvals` registra aprobaciones por punto y `response_readings` las lecturas del conjunto. |
| [Edición en revisiones](../../src/pqrs_claro/office_workspace.py) | [`response_proposals`](../../src/pqrs_claro/response_proposals.py) conserva propuestas por petición y `office_workspace(case_id)` la versión editable del oficio. [PoolAdminReview](../../src/pqrs_claro/pool_admin_review.py) entrega una copia del borrador y sus respaldos a `case_pool`. |
| [`oficios.sqlite`](../../src/pqrs_claro/office_store.py) | `office_runs(id, case_id, body)` registra las ejecuciones de [OfficeService](../../src/pqrs_claro/office_service.py). Sus archivos se ubican en `oficios/<case_id>/<run_id>/`. |

**La aprobación final de FIAGA se guarda en `case_pool`.** [PoolService.approve](../../src/pqrs_claro/pool_service.py) fija `stage=approved` y registra `approved_at`. [`pool_document.py`](../../src/pqrs_claro/pool_document.py) genera el DOCX o PDF en una carpeta temporal y prepara el ZIP en memoria al descargarlo. Una aprobación por petición o una fila en `office_runs` por sí sola no acredita esa decisión final.

## Puntos de reanudación de LangGraph

Los grafos usan `SqliteSaver` para guardar el avance de sus hilos. El identificador `thread_id` permite distinguir peticiones, intentos o versiones del trabajo. [La eliminación de expedientes](../../src/pqrs_claro/case_purge.py) localiza los registros de `checkpoints` y `writes` mediante estos identificadores.

| Base | Hilo y responsabilidad |
| --- | --- |
| [`checkpoints.sqlite`](../../src/pqrs_claro/service.py) | Identificación con `thread_id=case_id`. El [pool](../../src/pqrs_claro/pool_drafts.py) también admite hilos con prefijo `<case_id>:pool:`. |
| [`source_checkpoints.sqlite`](../../src/pqrs_claro/source_service.py) | Lectura de fuentes por petición y clave de análisis, con intento adicional cuando corresponde. |
| [`draft_checkpoints.sqlite`](../../src/pqrs_claro/draft_service.py) | Redacción por petición e [integración de aportes](../../src/pqrs_claro/pool_drafts.py) con prefijo `<case_id>:pool:integration:`. |
| [`review_checkpoints.sqlite`](../../src/pqrs_claro/review_service.py) | Comprobación y pausa de revisión con `review:<case_id>:<request_id>:<id>`. |

## Archivos y datos auxiliares

- [Original del expediente](../../src/pqrs_claro/storage.py) en `files/<case_id>/original.pdf`. Las [métricas](../../src/pqrs_claro/performance_metrics.py) se guardan en `performance.sqlite`, tabla `events`, dentro de esa misma carpeta.
- [Fuentes cargadas](../../src/pqrs_claro/source_library.py) en `library/<source_id>/original.<extensión>`. La lectura del archivo coteja su SHA-256. Los [membretes](../../src/pqrs_claro/office_templates.py) usan `templates/active.json` y archivos DOCX.
- [Correos](../../src/pqrs_claro/gmail_service.py) en `gmail/messages/<clave>/original.eml`. [La conexión de Gmail](../../src/pqrs_claro/gmail_auth.py) usa `gmail/connection/` y la protección del usuario de Windows.
- [Índices de búsqueda](../../src/pqrs_claro/source_service.py) en `ra-index/`. En `semantic/`, [`embeddings.sqlite`](../../src/pqrs_claro/retrieval_generation.py) asocia cada vector a `(model_key, text_key)` y [`preparation.sqlite`](../../src/pqrs_claro/semantic_preparation.py) identifica trabajos por `(source_id, model_key)`. La [verificación visual opcional](../../src/pqrs_claro/ocr_vision_verifier.py) usa `ocr_vision_cache.sqlite`.
- [Consultas a SECOP II](../../src/pqrs_claro/secop_lookup.py) en una tabla temporal `lookups` de SQLite en memoria durante la preparación. Los resultados que se incorporan al expediente siguen su propio ciclo de persistencia.

## Corpus unificado opcional

[`UnifiedCorpusBridge`](../../src/pqrs_claro/corpus_bridge.py) consulta en modo de solo lectura el directorio `PQRS_CLARO_CORPUS_DIR`, por defecto `corpus/` dentro de la raíz de datos. El modo automático detecta el corpus por la presencia de las dos primeras bases.

| Recurso | Qué enlaza |
| --- | --- |
| [`corpus_master.sqlite`](../../src/pqrs_claro/corpus_master.py) | `documents.doc_id` con ubicaciones, raíces de almacenamiento y colecciones mediante `document_locations`. `document_dossiers` agrupa documentos por `dossier_id`. |
| [`corpus_text.sqlite`](../../src/pqrs_claro/corpus_text.py) | `doc_id` con `document_pages(doc_id, page_no)` y `document_blocks(block_id)`. `docs_fts` y `blocks_fts` permiten la búsqueda de texto. |
| [`tabular_store.sqlite`](../../src/pqrs_claro/corpus_tabular.py) | Libro por `doc_id`, hojas por `sheet_id` y filas por `(sheet_id, excel_row_num)`. |
| [`normativa_estructurada.sqlite`](../../src/pqrs_claro/norm_index_builder.py) | Normas, ediciones, unidades y segmentos. El [adaptador normativo](../../src/pqrs_claro/corpus_norm_bridge.py) conserva el vínculo con los documentos de origen. |
| Índices auxiliares | [`document_links.sqlite`](../../src/pqrs_claro/document_links.py), [`sap_links.sqlite`](../../src/pqrs_claro/sap_index.py), [`archive_hints.sqlite` y `large_book_refs.sqlite`](../../src/pqrs_claro/archive_hints.py) y [`vector_index/current.json`](../../src/pqrs_claro/corpus_vectors.py) para la generación vectorial activa. |

## Límites al copiar o restaurar

Un clon de Git contiene código y ejemplos ficticios. Para una prueba aislada usa una raíz de datos propia, otro puerto y comprueba también la ruta del corpus. Para respaldar una instalación, detén sus procesos antes de copiar el conjunto de bases y archivos. Varias conexiones usan el diario WAL y las bases contienen referencias a originales que pueden estar fuera de esa raíz.

La papelera conserva el expediente. La [eliminación definitiva](../../src/pqrs_claro/case_purge.py) coordina operaciones en varios archivos, conserva un marcador para reintentar si se interrumpe y desvincula el correo. Puede conservar fuentes compartidas y comprobaciones reutilizadas. Evita alterar filas a mano o incluir expedientes, credenciales, índices o copias de bases en Git.
