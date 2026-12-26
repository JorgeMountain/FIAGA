# FIAGA · Protocolo de evaluación ciega

**Estado inicial pendiente.** Se requieren entre tres y cinco radicados inéditos. La [plantilla privada](muestra-ciega.json) está vacía. Ninguna activación ni respuesta se presume a partir del diseño.

**Regla de cierre.** Antes de que el equipo de desarrollo vea los escritos, congelar la revisión de Git, dependencias, modelo, esfuerzo, configuración sin credenciales, permisos, corpus e índices. Conservar estos datos y la fecha de corte en un acta privada. La persona que custodia los originales prepara el paquete y puntúa contra evidencia independiente. El operador recibe únicamente el plan de ejecución. Una vez vistos los casos, se prohíbe ajustar prompts, reglas, parámetros, extractos, evidencia esperada o integrantes de esta muestra. Una corrección posterior requiere otra cohorte inédita. Conservar también los fallos y las interrupciones de esta serie.

## Insumos por radicado

Entregar al custodio por canal privado el escrito original o su ruta autorizada, número y fecha de radicación, texto íntegro de los puntos elegidos con su contexto, referencias que permiten evaluarlos y los respaldos reservados. Mantener los archivos, el historial, las trazas y la clave de corrección fuera del repositorio, la bandeja y el corpus. No subir nombres, correos ni identificadores personales innecesarios. Comprobar autorización para usar los servicios externos.

Copiar la plantilla a `paquete.json` en UTF-8. Conservar los tres casos o añadir hasta dos. El custodio completa los siguientes campos.

| Campo | Contenido |
| --- | --- |
| `cases[].id`, `radicado`, `date` | Alias único C01…C05, número oficial como texto conservando ceros y fecha `AAAA-MM-DD`. |
| `original_sha`, `exclude` | SHA-256 del archivo original en minúsculas y lista de huellas de copias, respuestas previas u otros documentos que revelarían la solución. En PowerShell usar `(Get-FileHash -LiteralPath $archivo -Algorithm SHA256).Hash.ToLowerInvariant()`. |
| `question`, `deidentified` | Extracto fiel, sin pistas añadidas. Marcar `true` tras revisarlo. El piloto lo convierte en un PDF de una página. Si no cabe, excluirlo antes del cierre o usar otro protocolo. Esta prueba no mide la lectura del original ni de sus adjuntos. |
| `points[].text` | Un fragmento literal distinto de `question` por cada punto esperado, en orden. El número de orden es su clave privada. Incluir también puntos sin flujo especial. |
| `criterion`, `support` de cada punto | Hechos, periodos, unidades, resultado admisible, contradicciones, faltantes y motivos que deben bloquear una afirmación. Indicar fuente autorizada, versión o huella y página, línea, hoja o rango para comprobarlo. Indicar si la fuente falta y qué abstención sería correcta. |
| `flows` de cada punto | Lista de oportunidades previstas entre `excel`, `directed` y `turn`. Usar `[]` para los demás. Las tres deben estar representadas en la cohorte. |
| `reserved_sha` para `turn` | Huella del respaldo reservado. Entregar por separado el PDF, DOCX, TXT o imagen admitida, título, origen y dependencia responsable. Conservar al menos otro punto en el mismo escrito para verificar aislamiento. |

Para `excel` elegir una suma, conteo u otra operación sobre varias filas de un libro real ya autorizado en el corpus. Fijar hoja, filtros, fechas, tratamiento de duplicados y vacíos, unidad, resultado de cálculo independiente y tolerancia. Para `directed` elegir un vacío que pueda resolverse siguiendo una referencia documental y anotar el vínculo y la evidencia esperados. Para `turn` buscar un soporte que deba aportar una dependencia y que esté ausente de la búsqueda inicial. No reformular peticiones para provocar estas rutas.

## Exclusión y sellado

El custodio cruza los radicados con los cinco escritos del [banco de 73 consultas](corpus/medicion-ola5.md), los cinco de [7C y sus repeticiones](corpus/OLA_7C.md), el [contraste adicional de la Ola 8](corpus/OLA_8.md) y cualquier otro ensayo previo. Completar `previous_radicados` con los números históricos. Comprobar también reenvíos, otras versiones, paráfrasis y preguntas incluidas en otro escrito. Declarar `history_complete: true` solo tras ese cotejo. Sin un inventario verificable, la muestra sigue pendiente.

El validador comprueba el sello del banco, el número de casos, radicados normalizados, SHA-256 declarados y coincidencias de texto normalizado con las consultas del banco y los planes históricos entregados. Comprueba los fragmentos nuevos frente a textos anteriores completos. La autenticidad de los ficheros, la integridad de la lista histórica y los solapamientos parciales requieren cotejo humano.

Desde una copia limpia y con el entorno de FIAGA activo, ejecutar en PowerShell. Ajustar las rutas privadas. Usar el banco original de 73 y todos los `plan.json` previos, incluidos controles y variantes. Detenerse ante errores de validación.

```powershell
$base = Join-Path $env:LOCALAPPDATA 'FIAGA-privado\ciega-01'
$banco = Join-Path $base 'historial\muestra-73.json'
$previos = Get-ChildItem -LiteralPath (Join-Path $base 'historial') -Filter plan.json -Recurse -File |
    Sort-Object FullName | Select-Object -ExpandProperty FullName
$sello = Join-Path $base 'sello'
$plan = Join-Path $sello 'plan.json'
$serie = Join-Path $base 'serie'
$metricas = Join-Path $base 'metricas.json'
$opciones = @('--packet', (Join-Path $base 'paquete.json'), '--baseline', $banco,
              '--output', $sello, '--previous') + @($previos)
python -m scripts.blind_pqrs @opciones
python -m scripts.blind_pqrs @opciones --check
python -m scripts.live_pqrs --plan $plan --baseline $banco --output $serie
```

Los tres comandos anteriores se ejecutan sin llamadas externas. Guardar una copia independiente e inmutable de `freeze.json` junto con el acta. Contiene la revisión y huellas del paquete, planes anteriores, banco y plan entregado al operador. El paquete conserva la rúbrica. El plan contiene la pregunta, alias, fecha, huellas y un criterio neutro. Solo la pregunta entra al PDF. El auditor excluye originales y respaldos reservados por huella en la primera pasada.

## Una pasada en vivo

Tras comprobar los sellos, el operador abre una bandeja aislada por caso. La ejecución cobra uso de IA y puede consultar SECOP II. La aceptación de ingreso se simula. No aprobar respuestas ni enviar oficios. No usar `--with-evidence`. La comprobación de la serie exige el perfil habitual y rechaza los dos ajustes experimentales de [latencia](LATENCIA_IA.md). El custodio ejecuta las dos comprobaciones posteriores incluso si la corrida devuelve error y conserva las incidencias.

```powershell
python -m scripts.live_pqrs --plan $plan --baseline $banco --output $serie --live
python -m scripts.blind_pqrs @opciones --series $serie
python -m scripts.audit_live_pqrs $serie --output $metricas
```

Contrastar `manifest.json` y la configuración con el acta. Si falta una traza, hay una cita inválida o cambia el sello, registrar el alcance de la incidencia y dejar los resultados afectados sin validar. Conservar la serie original cerrada antes de intervenir. El piloto termina en revisión. El turno y el recálculo requieren sus propias observaciones.

### Qué acredita cada flujo

- **Excel.** En `trace.json` registrar `tabular_query` exitoso con `excel=true`, filas recorridas y coincidentes, extracción parcial y truncamiento. Exigir para el punto el libro y la operación identificables, `supports[].tabular_query.summary` coherente con `tabular_result` en `sources.json` y reconstrucción del auditor. Cotejar el cálculo independiente, alcance y cita. Distinguir candidato, consulta, agregado calculado y agregado correcto citado. Una fila, una vista previa o un conteo global de llamadas son insuficientes.
- **Ronda dirigida.** Leer `second_search.rounds` del punto en `sources.json`. Correlacionar por `run_id` y `request_id` en `data/files/<case_id>/performance.sqlite`, tabla `events`, JSON `body`. Exigir `library.retrieve` nuevo dentro de `sources.second_search` o `sources.third_search`. El intervalo de cada evento va de `at - seconds` a `at`. La ronda 2 puede limitarse a fuentes externas o provenir de un resultado reutilizado. Ante evidencia ambigua registrar «ronda observada, dirección sin verificar». Informar por ronda `number`, `status`, `added_candidates`, `added_supports` y `newly_covered`, aun cuando haya fallado o no aporte nada.
- **Dependencia.** Distinguir `review.requests[].information_request` preparado, trámite realmente publicado y tomado, aporte guardado, integración y recálculo del punto. Verificar los pasos siguientes por separado.

### Prueba del respaldo en FIAGA

Con la bandeja de prueba cerrada, trabajar sobre dos copias independientes de `$serie\<alias>\data`. Para cada una, en una consola nueva fijar `PQRS_CLARO_DATA_DIR` a la copia y `PQRS_CLARO_CORPUS_DIR` al mismo corpus autorizado. Abrir `python -m pqrs_claro.unified_app --port 8873` en un puerto local libre y verificar el expediente, el usuario de prueba y los permisos. Guardar estado, IDs, revisión, fuentes, borradores, citas, pendientes y última medición antes de cada actuación. Usar el mismo respaldo verificado por SHA-256. No precargarlo ni modificar la bandeja operativa.

1. **Consulta interna y recálculo.** En la primera copia, documentar la consulta del pendiente, dependencia y solicitud de información. Adjuntar el respaldo en ese pendiente. Verificar en `POST /api/evidence` que `category=case_evidence`, `shared=false` y que `case_id`, `version`, `request_id`, `pending_id` y `review_revision` corresponden. Conservar recibo y `target_request_ids`. Esperar a que termine `/api/cases/{id}/preparation`. Comprobar eventos nuevos `sources.request` solo del punto seleccionado, redacción, citas, bloqueos y permanencia de los demás puntos. Una carga aceptada o en cola todavía no demuestra recálculo.
2. **Turno en el pool.** En la otra copia completar la revisión de las cuatro etapas, registrar el plan y publicar los trámites para los faltantes reales. Con el gestor de prueba tomar el turno, adjuntar el archivo y completar el aporte. Guardar en `/api/cases/{id}/pool` la ronda, tarea, responsable, `request_id`, estado e identificador del archivo. Verificar en revisión final la integración puntual, `contribution_sources`, `gap_resolutions` y la cita literal. La integración de `pool_drafts.py` puede ocurrir sin búsqueda RAG nueva. Si hay otros faltantes, documentar los trámites adicionales exigidos y si impiden aislar el punto.

Si no aparece el pendiente previsto, falta el turno o falla la carga, registrar ese resultado. No crear un pendiente artificial ni combinar los pasos de dos copias como si fueran una ejecución continua.

## Acta de resultados

Completar una fila por punto esperado y fase, inclusive si FIAGA omitió el punto. Documentar divisiones, fusiones y puntos extra por separado. Registrar por flujo «sí», «no», «falló» o «sin verificar» con referencia al artefacto. Conservar las cifras iniciales separadas de las dos intervenciones.

| Alias y punto esperado | ID FIAGA y fase | Excel y resultado | Ronda y ganancia | Consulta, turno, respaldo y recálculo | Estado técnico y cotejo independiente | Citas válidas/total, bloqueos y causa | Segundos |
| --- | --- | --- | --- | --- | --- | --- | --- |

- Aplicar la clasificación técnica de `scripts.wave8_score.point` a los puntos auditables de la primera pasada. Completa exige borrador verificado, párrafos citados, requisitos cubiertos y ningún pendiente. Parcial contiene texto y falla algún criterio. Sin texto y sin error se registra como abstención. Separar errores de análisis, omisiones y resultados no auditables. Marcar si la abstención estaba justificada y cualquier afirmación sin respaldo.
- Cotejar aparte el contenido de cada respuesta con la rúbrica congelada, incluidas contradicciones y referencias exactas. Informar recuentos por punto esperado y por radicado. Un radicado solo es completo si lo son todos sus puntos y pasan el cotejo. Mantener todos los fallos en el denominador. Publicar los flujos que nunca se activaron.
- Registrar por radicado `elapsed.json.job` en milisegundos convertido a segundos, tiempos de ingreso, IA, RAG, Excel y SECOP II, y tiempo adicional desde cada carga hasta la revisión actualizada. Separar espera humana y precarga. Informar media, mediana y número de mediciones disponibles. No sumar etapas solapadas ni atribuir cero segundos a fallos. La serie describe estos casos y no permite estimar la precisión de toda FIAGA.
