# Agentes y tareas de IA de FIAGA

[Documentación](../README.md) · [Recorrido del expediente](../flujos/EXPEDIENTE.md) · [Arquitectura](../arquitectura/ARQUITECTURA.md)

En FIAGA, un agente es una función especializada. Varios roles comparten el mismo motor. Por ejemplo, el redactor llama al modelo para planificar, escribir y comprobar un texto. Los servicios deciden cuándo ejecutar cada tarea y validan las salidas. **El administrador decide la ruta, publica los trámites y aprueba el oficio.**

Para seguir un caso, abre el [mapa interactivo](../diagramas/fiaga-interactivo.html) en el navegador y selecciona **Agentes de IA**. Para conocer la configuración activa, consulta `GET /api/config` en tu servidor. Los valores iniciales se definen en [config.py](../../src/pqrs_claro/config.py) y [.env.example](../../.env.example).

## Qué datos se procesan y dónde

| Motor | Uso en el recorrido |
| --- | --- |
| OCR local | [PDFExtractor](../../src/pqrs_claro/extraction.py) aprovecha el texto nativo. Para páginas que requieren transcripción, [CaseService](../../src/pqrs_claro/service.py) usa PaddleOCR PP-OCRv6 Small en la petición. [La biblioteca](../../src/pqrs_claro/app.py) usa Indra Tiny, también empleado en la [ingesta por lotes](../../src/pqrs_claro/ingestion/ocr.py). Coteja la transcripción con el original. |
| Búsqueda semántica local | [E5 multilingüe](../../src/pqrs_claro/source_semantic.py) calcula vectores de consultas y pasajes. La búsqueda por similitud complementa la búsqueda textual cuando hay modelo e índice utilizables. [Vectores del corpus](../../src/pqrs_claro/corpus_vectors.py). |
| OpenAI | El modelo de `PQRS_CLARO_MODEL` recibe los datos de la tarea, que pueden incluir el texto del escrito, pasajes, respuestas, aportes o imágenes si se habilita el cotejo visual. Las llamadas usan `store=False`. El procesamiento sigue siendo externo. |
| JEV de TypeSafe | Con `PQRS_CLARO_CLASSIFICATION_PROVIDER=jev`, el clasificador envía al proveedor datos de la petición, extractos y contexto del escrito. El resto de los roles de OpenAI mantiene su configuración. |

Usa el [caso ficticio](../desarrollo/AULA_ABIERTA.md) para practicar. Antes de trabajar con un expediente real verifica qué información puedes enviar a cada proveedor. Para revisar la configuración, basta con los nombres de las opciones y los estados de disponibilidad. Mantén las claves y los registros de expedientes fuera de Git.

## 1. Del original a las peticiones

| Rol y código | Entrada y resultado | Qué comprobar |
| --- | --- | --- |
| [Preanalista](../../src/pqrs_claro/preanalysis_engine.py) | Páginas numeradas → datos del remitente, lenguaje e indicios de ilegibilidad o texto incompleto. | Cotejar nombre y contacto con las líneas citadas. Distinguir palabras del remitente de expresiones que relata. [Preanálisis](../../src/pqrs_claro/preanalysis.py) requiere confirmar las alertas antes de seguir. |
| [Identificador](../../src/pqrs_claro/identification.py) | Páginas y método de lectura → asunto, solicitudes y subpeticiones con título, descripción y referencias al original. | [El grafo](../../src/pqrs_claro/workflow.py) valida los rangos de página y línea. Guarda la propuesta y espera confirmación humana. |
| [Clasificador](../../src/pqrs_claro/petition_classification.py) | Título, descripción y pasajes originales → un tipo por identificador. OpenAI por defecto o [JEV 1.14.0](../../src/pqrs_claro/jev_classification.py). | [IntakeService](../../src/pqrs_claro/intake_service.py) clasifica antes de consultar la biblioteca. El administrador resuelve los tipos indeterminados y registra una decisión por petición. |

## 2. De la pregunta al respaldo

En modo `auto`, la presencia de `corpus_master.sqlite` y `corpus_text.sqlite` activa `unified_v2`. En su ausencia se usa `legacy_ra`. [SourceService](../../src/pqrs_claro/source_service.py) selecciona la búsqueda y delimita las colecciones y versiones disponibles para el expediente.

| Rol y código | Entrada y resultado | Límite o control |
| --- | --- | --- |
| [Planificador de búsqueda](../../src/pqrs_claro/unified_retriever.py) | Pregunta → términos y sugerencias de búsqueda en documentos, normas o tablas. | Amplía el [plan local](../../src/pqrs_claro/retrieval_query.py) del corpus. Si falla, conserva ese plan. |
| [Reordenador](../../src/pqrs_claro/unified_retriever.py) | Pregunta y hasta 30 candidatos con extractos y metadatos → prioridad de lectura. | Solo admite identificadores presentes en los candidatos. Ante un fallo conserva el orden previo. |
| [Verificador visual de OCR](../../src/pqrs_claro/ocr_vision_verifier.py) | Imagen de la página del PDF y transcripción del pasaje → dictamen de coincidencia. | Opcional. Si la imagen es dudosa o el cotejo falla, permanece el aviso de revisión. |
| [Lector de fuentes](../../src/pqrs_claro/source_assessment.py) | Petición, contexto y hasta 24 pasajes autorizados por lectura → hasta ocho respaldos, citas, cobertura y faltantes. | FIAGA comprueba los identificadores, la ubicación y las citas. El [grafo de fuentes](../../src/pqrs_claro/source_graph.py) admite hasta dos rondas adicionales si encuentra pistas o evidencia nueva. |
| [Lectura independiente](../../src/pqrs_claro/independent_support.py) | Cuando procede, el mismo lector evalúa pasajes nativos alternativos para contrastar una transcripción. | El código compara afirmaciones, requisitos y citas. Un fallo de esta lectura deja disponible la primera evaluación. |
| [Clasificador de SECOP II](../../src/pqrs_claro/secop_classifier.py) | Fichas de un inventario contractual → figura propuesta y campo que la sustenta para cada ID. | [La consulta](../../src/pqrs_claro/secop_preparation.py) obtiene los registros. [La revisión](../../src/pqrs_claro/secop_review.py) contrasta las propuestas con los campos originales. Una coincidencia ambigua queda pendiente. |

Las opciones `PQRS_CLARO_UNIFIED_AI_PLANNER` y `PQRS_CLARO_UNIFIED_AI_RERANKER` vienen activas y requieren corpus unificado y clave de OpenAI. La lectura independiente está habilitada por defecto con `PQRS_CLARO_INDEPENDENT_OCR_READ=1`. El cotejo de imágenes se activa por separado con `PQRS_CLARO_OCR_VISION_VERIFY=1`.

## 3. Del respaldo al borrador

El [grafo de redacción](../../src/pqrs_claro/draft_graph.py) organiza las operaciones de [OpenAIDraftEngine](../../src/pqrs_claro/draft_engine.py) por petición. Si faltan respaldos, el punto puede quedar pendiente o incluir un texto parcial con límites explícitos.

| Tarea | Entrada y resultado | Control |
| --- | --- | --- |
| Planificar | Petición y hallazgos → objetivo, puntos y detalles que la respuesta debe cubrir. | Valida las referencias dentro de los respaldos disponibles. |
| Redactar | Plan y citas → párrafos con identificadores de respaldo y pendientes. | Verifica que las referencias correspondan a esa petición. |
| Comprobar | Plan, texto y soportes → observaciones de cobertura, precisión y citas. | Combina la evaluación del modelo con [controles locales](../../src/pqrs_claro/draft_claim_checks.py). |
| Ajustar citas | Si hay errores corregibles, intenta un [ajuste acotado](../../src/pqrs_claro/draft_repair.py) y vuelve a comprobar el resultado aceptado. | Un intento por ejecución del grafo. Si se rechaza, conserva la versión anterior y señala la incidencia. |
| [Interpretar el alcance](../../src/pqrs_claro/procedure_scope.py) | Lectura del texto sin ver los respaldos → interpretación de las referencias a procedimientos. | Piloto opcional para redacción y revisión, desactivado con `PQRS_PROCEDURE_SCOPE_PILOT=false`. |
| [Proponer un cambio](../../src/pqrs_claro/response_proposal_engine.py) | A petición del usuario, toma la respuesta, hechos y decisiones → texto alternativo con resumen de cambios. | [El servicio](../../src/pqrs_claro/response_proposals.py) comprueba la propuesta por separado. Para aplicarla, el usuario decide y la revisión base debe seguir vigente. |
| [Revisar](../../src/pqrs_claro/review_engine.py) | Versión guardada o propuesta, hechos y citas → evaluación de cobertura y respaldo. Puede volver a planificar los detalles que debe cubrir el texto. | [La revisión por petición](../../src/pqrs_claro/review_graph.py) vincula su decisión a la versión evaluada. La aprobación final de FIAGA corresponde al administrador en el pool. |

## 4. De los faltantes a los aportes

| Rol y código | Entrada y resultado | Control |
| --- | --- | --- |
| [Sugerencia de responsables](../../src/pqrs_claro/pool_routing.py) | Asunto, petición, faltantes y encargo → responsable probable y motivo. | Es una ayuda opcional. El administrador puede corregirla, asignar tramitador y decidir el orden. |
| [Integración de aportes](../../src/pqrs_claro/pool_integration.py) | Respuesta anterior y notas o archivos legibles de los turnos de esa petición → respuesta revisada, citas y faltantes restantes. | [PoolDrafts](../../src/pqrs_claro/pool_drafts.py) actualiza los puntos afectados. Para cambiar la respuesta exige citar el aporte y para cerrar un faltante exige una cita vinculada a ese faltante. |

La preparación de anexos, el orden de los turnos y la generación de los archivos de descarga se resuelven con código local. Una sugerencia del modelo nunca publica un trámite ni aprueba un envío.

## Componentes alternativos y de laboratorio

- [OpenAIOCR](../../src/pqrs_claro/extraction.py) y [Windows OCR](../../src/pqrs_claro/windows_ocr.py) son alternativas al reconocimiento que configura el arranque habitual.
- [OpenAIIntakeEngine](../../src/pqrs_claro/intake_engine.py) y [JevIntakeEngine](../../src/pqrs_claro/jev_intake.py) conservan una evaluación más amplia de contexto y antecedentes. Para la clasificación actual sigue `PetitionClassificationEngine`.
- El [laboratorio JEV](../../src/pqrs_claro/jev_lab.py) prueba preguntas sobre texto con otro cliente. El [laboratorio Laya](../../src/pqrs_claro/laya_lab.py) explora tipo y lenguaje con un servidor local. Ambos se ejecutan fuera del recorrido habitual.

Para ver ejemplos de validación, consulta las pruebas de [lectura independiente](../../tests/test_independent_support.py), [reparación de citas](../../tests/test_draft_repair.py), [propuestas](../../tests/test_response_proposals.py) e [integración de aportes](../../tests/test_pool_drafts.py).
