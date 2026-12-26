# De la recepción de una PQRS a la descarga del oficio

[Documentación](../README.md) · [Arquitectura](../arquitectura/ARQUITECTURA.md) · [Agentes de IA](../agentes/AGENTES.md) · [Modelo de datos](../bases-de-datos/MODELO.md)

Una **PQRS** abre un expediente. Cada **petición** del escrito conserva su propia respuesta, sus citas y sus faltantes. Cuando se necesita un aporte, el administrador crea uno o más **trámites** para la petición correspondiente. Una **ronda** agrupa los trámites que se publican juntos.

El **administrador** revisa el original, confirma la identificación, edita el borrador, organiza los turnos y aprueba el oficio. El **tramitador** toma el turno habilitado y aporta información o archivos. Son perfiles locales del prototipo.

## Ruta de un expediente nuevo

El diagrama sigue la [interfaz de FIAGA](../../src/pqrs_claro/static/recorrido/fiaga-route.js). Los nombres en inglés identifican el estado guardado en `case_pool.stage`. Durante las cuatro [etapas de análisis](../../src/pqrs_claro/static/recorrido/fiaga-stages.js), el estado sigue siendo `admin_review`.

```mermaid
flowchart TD
    entrada["Recepción por PDF o Gmail"] --> pre
    subgraph analisis["Análisis y borrador · admin_review"]
        pre["1. Preanálisis"] --> id["2. Identificación y clasificación"]
        id --> continuar{"¿Continúan todos los puntos?"}
        continuar -->|Sí| fuentes["3. Fuentes y redacción"]
        fuentes --> lectura["Confirmar lectura de respuestas y faltantes"]
        lectura --> borrador["4. Borrador del oficio"]
    end
    continuar -->|No| otra["Registrar otra ruta y pausar la preparación"]
    borrador --> faltantes["Revisión de faltantes · initial_review"]
    faltantes -->|Sin trámites| final["Revisión final · final_review"]
    faltantes -->|Publicar turnos| turnos["Trámites en orden · pool"]
    turnos -->|Último aporte de la ronda| integrar["Integración · integration"]
    integrar --> final
    final -->|Pedir correcciones| turnos
    final -->|Aprobar| aprobado["Oficio aprobado · approved"]
    aprobado --> salida["Descargar DOCX, PDF o ZIP con anexos"]
```

## 1. Recibir y analizar

Las rutas abreviadas de las tablas parten de `/api/cases/{case_id}`. Para seguir una ejecución, conserva ese identificador y el `request_id` de la petición que estás revisando.

| Paso | Qué ocurre y qué decide la persona | Dónde seguirlo |
| --- | --- | --- |
| Recepción | [La pantalla](../../src/pqrs_claro/static/recorrido/fiaga.js) envía `POST /api/cases` con `workflow=fiaga`. Se valida el PDF, se conserva el original, se vinculan colecciones y se registra el expediente en `admin_review`. Desde Gmail se puede elegir un PDF adjunto, confirmar el cuerpo del mensaje como petición o vincular el correo a un expediente. | [API de ingreso](../../src/pqrs_claro/app.py), [Gmail](../../src/pqrs_claro/gmail_service.py), [PoolService.enroll](../../src/pqrs_claro/pool_service.py) |
| Preanálisis | Se extraen las páginas, con OCR si procede. El administrador coteja remitente, lenguaje e integridad, revisa las alertas y confirma el inicio de la identificación. | [PreanalysisService](../../src/pqrs_claro/preanalysis.py) · `/preanalysis/check` y `/preanalysis/start` |
| Identificación | El grafo separa los puntos y conserva las líneas del escrito. Se propone un tipo por petición a partir del original. El administrador corrige la selección y registra decisiones para el documento y cada punto. Para continuar, todos deben tener ruta `continue` y tipo definido. Otra ruta deja la preparación en pausa. | [Grafo de identificación](../../src/pqrs_claro/workflow.py), [IntakeService.decide](../../src/pqrs_claro/intake_service.py) · `/initial-review/decision` |
| Fuentes y redacción | Con la identificación confirmada, se buscan respaldos autorizados y se redactan los puntos habilitados. El administrador coteja los pasajes, corrige el texto y confirma la lectura de la versión vigente. Una petición preparada puede pasar al borrador solo con faltantes explícitos si todavía carece de respuesta. | [Preparación](../../src/pqrs_claro/preparation.py), [confirmación de lectura](../../src/pqrs_claro/response_reading.py) · `/preparation` y `/review/reading-confirmation` |
| Borrador | El editor reúne las respuestas en el oficio. Al pasar a la revisión de faltantes se comprueban el perfil, el preanálisis, las decisiones, la lectura, la revisión del editor y la correspondencia entre peticiones y fuentes. Se guarda una copia del borrador para el pool. | [Editor](../../src/pqrs_claro/office_workspace.py), [PoolAdminReview.submit](../../src/pqrs_claro/pool_admin_review.py) · `/office/workspace` y `/pool/import-review` |

**Dos nombres parecidos aparecen en momentos distintos.** La ruta `/initial-review` registra las decisiones de identificación. El estado `initial_review` del pool corresponde a la revisión de faltantes posterior al borrador.

### Cómo se prepara cada respuesta

1. [SourceService](../../src/pqrs_claro/source_service.py) fija el alcance, las versiones y el contexto de la pregunta. [El buscador](../../src/pqrs_claro/source_search.py) localiza pasajes de la biblioteca y, cuando está disponible, del corpus unificado. El escrito original se excluye como respaldo.
2. [SECOP II](../../src/pqrs_claro/secop_preparation.py) puede consultarse por criterios contractuales de la solicitud o referencias encontradas en la evidencia. Si la identidad es ambigua, el candidato queda pendiente. Las [consultas tabulares](../../src/pqrs_claro/tabular_answers.py) cotejan campos cuando corresponde.
3. [El grafo de fuentes](../../src/pqrs_claro/source_graph.py) evalúa citas y suficiencia. Si quedan vacíos con pistas útiles, puede ampliar la búsqueda en dos rondas más. [Los controles de evidencia](../../src/pqrs_claro/evidence_contract.py) registran límites y verificaciones.
4. [El grafo de redacción](../../src/pqrs_claro/draft_graph.py) planifica, escribe, comprueba y puede intentar un ajuste de citas. La preparación puede quedar en `waiting_review` por puntos parciales, consultas pendientes o errores. Revisa cada punto antes de reintentar.

## 2. Resolver faltantes y aprobar

Las operaciones de esta tabla parten de `/api/cases/{case_id}/pool`. [PoolService](../../src/pqrs_claro/pool_service.py) controla quién puede ejecutar cada transición y comprueba la revisión vigente.

| Estado | Decisión y transición | Operación |
| --- | --- | --- |
| `initial_review` | El administrador puede corregir una respuesta o sus faltantes con un motivo. Cada petición con faltantes necesita al menos un trámite. Publicar sin trámites lleva directamente a revisión final. | `POST /requests/{request_id}/review` y `POST /publish` |
| `pool` | Solo el primer turno queda disponible. Si tiene tramitador asignado, solo esa persona puede tomarlo. Quien lo toma entrega una nota, archivos o ambos desde **Mi trabajo**. Se habilita el siguiente turno del expediente. | `POST /tasks/{task_id}/claim` y `POST /tasks/{task_id}/complete` |
| `integration` | El último aporte activa la [integración de la ronda](../../src/pqrs_claro/pool_drafts.py). Solo se revisan las peticiones afectadas. Se cotejan las citas con los aportes y se conservan los faltantes sin sustento para cerrarlos. | [PoolJobs](../../src/pqrs_claro/pool_jobs.py) · `POST /start` para reintentar una integración fallida |
| `final_review` | El administrador compara texto, aportes y anexos. Puede corregir con motivo o devolver puntos en otra ronda. Aprobar exige respuesta en cada punto, cero faltantes y una selección de anexos vigente. | `PUT /annexes`, `POST /return` o `POST /approve` |
| `approved` | Se permite descargar el DOCX. Para PDF se requiere Word de escritorio. Si hay anexos seleccionados, el ZIP incluye el oficio, el PDF cuando está disponible y los anexos numerados. El envío al solicitante queda fuera de este flujo. | [Descargas](../../src/pqrs_claro/pool_document.py) · `GET /document.docx`, `GET /document.pdf` y `GET /document.zip` |

La confirmación de lectura permite avanzar al borrador. La [aprobación por petición](../../src/pqrs_claro/review_graph.py) y las ejecuciones de `/office/generate` pertenecen a operaciones distintas. Para averiguar si FIAGA ya permite descargar el oficio, consulta `GET /api/cases/{case_id}/pool` y comprueba `stage` y las URL de descarga disponibles.

## 3. Retomar un expediente

- **Al volver a abrirlo**, consulta el estado del pool y los resultados guardados en [Expedientes](../../src/pqrs_claro/static/recorrido/fiaga-case.js). La última etapa con datos guardados puede contener trabajo pendiente.
- **Si cambió el texto, una cita o un faltante**, revisa la versión actual y confirma de nuevo la lectura si cambió su huella. Ante un conflicto de revisión, vuelve a cargar el expediente antes de enviar otra decisión.
- **Tras un reinicio**, la preparación que estaba corriendo queda marcada como interrumpida. Al continuar, los grafos pueden reutilizar pasos compatibles. Las integraciones pendientes sin error se vuelven a programar. Si hay error, consulta el motivo antes de reintentar.
- **Si la API muestra `legacy` o `preparing`**, revisa el origen del expediente. La API de carga usa `legacy` si se omite `workflow`. Para borradores de un flujo anterior en `preparing`, el administrador puede abrir las cuatro etapas mediante `/pool/open-review`.

**Para practicar**, sigue [Aula Abierta](../desarrollo/AULA_ABIERTA.md). La solicitud de una copia del acta permite comprobar por qué mencionar un documento y disponer de su archivo son condiciones distintas.

**Pruebas de referencia** · [Paso del editor al pool](../../tests/test_pool_admin_review.py) · [Turnos y aprobación](../../tests/test_pool_service.py) · [Recuperación](../../tests/test_pool_recovery.py) · [Anexos](../../tests/test_pool_annexes.py) · [Recorrido en Chrome](../../tests/check_fiaga_pool_browser.py).
