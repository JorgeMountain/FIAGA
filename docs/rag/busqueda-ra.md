# RA de FIAGA V2

La [validación local antes del traslado](../evaluaciones/validacion-ra-33.md) documenta el cierre de la cola semántica, la alternancia de ámbitos, la compactación en copia y la primera evaluación ciega.

Esta guía describe el buscador de biblioteca `legacy_ra`. [Comprueba el modo activo](../arquitectura/ARQUITECTURA.md#cómo-identificar-el-buscador-activo) antes de interpretar las trazas. En modo automático, FIAGA puede utilizar el corpus unificado. Las cifras vinculadas a RA32 corresponden al ensayo original. Para la versión de análisis y la política de lectura vigentes, consulta `SOURCE_ANALYSIS_VERSION` y `SOURCE_READER_POLICY_VERSION` en [source_service.py](../../src/pqrs_claro/source_service.py).

## Qué se consulta

La identificación puede proporcionar un concepto y hasta tres equivalentes por solicitud en la llamada que FIAGA ya realiza. El servicio filtra números ajenos al escrito, direcciones web y correos. Guarda los términos aceptados en el registro interno del caso, vinculados a la solicitud y sus referencias. Si faltan o se modifica la solicitud, RA usa su título ordinario. Siempre conserva la descripción. Los términos adicionales se usan solo para localizar pasajes.

Antes de indexar, el servicio restringe los documentos al expediente y a sus colecciones habilitadas. Excluye el escrito de entrada por SHA-256, las versiones sustituidas, los registros de archivo sin uso probatorio y los fragmentos vacíos o sin extracción utilizable. Comprueba de nuevo los permisos durante la búsqueda. Las páginas pendientes de revisión conservan sus advertencias.

## Cómo se eligen los pasajes

1. BM25 con raíces en español busca en los textos autorizados. Si hay vectores locales válidos, E5 y FAISS aportan una segunda lista por grupo mediante producto interno exacto. La fusión combina las posiciones de hasta 48 candidatos de cada lista.
2. RA distribuye hasta 24 pasajes entre normas (N), resoluciones y series históricas (P), soportes del expediente (E), actas (D) y resto del histórico (H). Redistribuye los turnos de los grupos vacíos.
3. El reordenamiento conserva los primeros ocho puestos de la fusión. Para N y P considera además artículos, ventanas de texto y el respaldo documental del conjunto de solicitudes. Un período explícito permite desempatar copias con igual título, texto, categoría y canal. Si una subpregunta queda sin candidatos, RA busca por el texto de su padre explícito dentro de la misma sesión. El sufijo `_parent` identifica esos pasajes y el lector sigue evaluando la subpregunta.
4. El lector recibe las citas originales, con su identidad y ubicación. Una resolución histórica sigue siendo un antecedente. El grupo de búsqueda y la coincidencia de período no otorgan vigencia ni autoridad normativa.

### Controles de cobertura y lectura

Antes de enviar los 24 candidatos al lector, RA contrasta la selección con la pregunta original. Los controles trabajan sobre el índice autorizado y conservan las citas literales.

- [Incisos](../../src/pqrs_claro/ra_completion.py). Si faltan expresiones distintivas del original, se pueden incorporar hasta dos pasajes de la misma fuente N o P en la misma página o una contigua. Con la lista llena solo se sustituye otro pasaje de esa fuente. Se protegen los primeros ocho puestos, la primera página y los anclajes. Este paso reutiliza las posiciones del índice y evita generar otros vectores de consulta.
- [Referencias expresas](../../src/pqrs_claro/ra_references.py). El tipo, el número y los datos de cabecera permiten recuperar el original o el correo de remisión solicitado entre copias de una petición. Cuando hay un único documento identificado también se busca la página o el literal indicado.
- [Contestaciones históricas](../../src/pqrs_claro/ra_replies.py). Ante copias literales de la petición en documentos distintos, una contestación puede ocupar el lugar de una copia redundante. Se exige la pregunta literal, una separación explícita y una declaración con la misma referencia numerada. El cotejo admite hasta tres fragmentos contiguos del mismo documento y versión. El lector recibe un único fragmento original y conserva su categoría histórica.
- [Edición y fecha](../../src/pqrs_claro/ra_editions.py). Una copia con período explícito puede entrar desde fuera de los 24 si coincide en texto, título, categoría y canal. Para preguntas de fecha, el índice permite cotejar hasta 256 pasajes y ocho fechas por pasaje con términos del evento. El lector debe verificar la correspondencia y distinguir los hechos previstos de los ocurridos.

El índice conserva en memoria los términos próximos a las fechas en un máximo de 4.096 textos y 65.536 términos. Cada solicitud vuelve a evaluar permisos, período y evento. Para ordenar las propuestas de N y P, RA calcula en bloque los pesos de las coincidencias. El diagnóstico detallado permite localizar también la ventana de cada propuesta.

La [lectura independiente](../../src/pqrs_claro/independent_support.py) también puede activarse cuando el único obstáculo es una duda de transcripción sobre un pasaje OCR citado. Una segunda lectura recibe la pregunta y las fuentes nativas revisadas, sin sugerirle la respuesta dudosa. Solo se admite si respalda por sí misma todos los incisos y supera el cotejo de las dos lecturas, sus citas, cifras, fechas, atribuciones y alcance. El control sobre el OCR permanece abierto y separado. Una discrepancia o una obligación pendiente impiden resolver el punto por esta vía. Este paso puede añadir una llamada de lectura.

La edición de una solicitud obliga a volver a localizar pasajes para el escrito. El grafo puede reutilizar la lectura de otra solicitud si las entradas del lector y la lista ordenada de candidatos siguen siendo idénticas y la política del lector lo permite.

## Operación local en Windows

Desde la raíz del proyecto, estos comandos preparan las dependencias de `.runtime` y prueban el arranque con una bandeja temporal.

```powershell
.\scripts\setup.ps1
.\scripts\dev-python.ps1 scripts\check-fiaga-startup.py
.\scripts\dev-python.ps1 -m pytest -q tests/test_source_ra.py tests/test_source_ra_passages.py tests/test_ra_identification.py tests/test_source_index_reuse.py
.\scripts\dev-python.ps1 -m pytest -q tests/test_ra_completion.py tests/test_ra_references.py tests/test_ra_replies.py tests/test_ra_editions.py tests/test_native_transcription_retry.py
```

Al iniciar FIAGA con `.\scripts\start.ps1`, el servidor revisa en segundo plano el último expediente abierto que se consultó si su búsqueda cubría al menos 1.000 fuentes. Comprueba que sigue abierto y vuelve a determinar sus permisos. La precarga no llama al proveedor, no lanza una nueva petición y no modifica los resultados del expediente.

### Qué se conserva

- El servicio conserva hasta dos ámbitos recientes con un presupuesto estimado de 4 GiB. Compartir un índice entre expedientes exige que todas las fuentes sean comunes y coincidan los permisos, las revisiones y las exclusiones efectivas. El presupuesto excluye sesiones en curso y memoria temporal. Si escasea el espacio, FIAGA puede conservar solo el índice de texto.
- Las copias reemplazables en `data/ra-index/compiled.ra` y `compiled-2.ra` guardan vocabularios y estructuras numéricas de ámbitos comunes. Deben protegerse igual que la biblioteca. No almacenan preguntas, citas completas, soportes privados ni respuestas. Si las firmas, el contenido o el orden cambian, FIAGA rechaza la copia.
- Cuando cambia la biblioteca, FIAGA vuelve a determinar las fuentes elegibles. Reutiliza los pasajes de fuentes con la misma generación y revisión. Reaprovecha los conteos y las ventanas de las filas idénticas y recalcula las estadísticas del conjunto vigente. Los originales se siguen comprobando por SHA-256, incluso si no ha cambiado la fecha del archivo.
- Cada escrito conserva su propio contexto. Los puntajes BM25 usados para estimar el apoyo del escrito se reutilizan en la selección de pasajes hasta un máximo de 24 MiB por sesión. Si se supera ese límite se recalculan los restantes. Hasta seis consultas locales pueden ejecutarse a la vez en un grupo de trabajadores compartido por la aplicación. Los lectores usan su propia configuración. Se comprueba el acceso al buscar y de nuevo antes de entregar los resultados, incluso los ya calculados.

### Historial y traslado a otro equipo

Las búsquedas nuevas comparten la instantánea del catálogo cuando sus bytes coinciden. La clave SHA-256 se comprueba al recuperar la lista. Cada ejecución conserva su expediente, sus permisos y su orden. Los historiales previos siguen siendo legibles.

Para compactar una copia de la biblioteca, usa un destino nuevo y guarda el original. El comando copia SQLite, comprueba la integridad y compara los datos reconstruidos de cada ejecución. Requiere espacio adicional para la copia y la compactación.

```powershell
.\scripts\dev-python.ps1 -B -m pqrs_claro.source_snapshot_migration --source .\respaldo\biblioteca.sqlite --destination .\traslado-verificado
```

El resultado incluye únicamente la base del catálogo. Para un traslado completo se necesitan también los originales, los expedientes y el resto del respaldo compatible del mismo corte. Una versión anterior sin soporte de instantáneas compartidas debe usar el respaldo original. Evita mezclar versiones o copiar archivos SQLite en uso sin sus transacciones pendientes.

### Preparación y diagnóstico

La cola de términos usa `ra-bm25s-es-1`. El primer arranque de una biblioteca grande puede tardar más mientras se construye la copia. El campo `ra` de `GET /api/library/preparation` indica el límite de trabajadores, si hay un índice residente y cómo terminó la precarga. Cada búsqueda informa en `retrieval_progress` si reutilizó el índice de memoria (`ra_cache_hit`), el de disco (`ra_disk_hit`), cuántos pasajes reaprovechó (`ra_reused_rows`) y si reutilizó FAISS (`matrix_reused`).

A partir de 4.096 pasajes, con el trabajador de vectores activo, la consulta carga los vectores ya preparados y deja las inferencias pendientes en la cola. En los demás casos conserva un presupuesto de 15 segundos. RA indica si la cobertura semántica es parcial y sigue usando el texto autorizado. Se puede comprobar la cola en `GET /api/library/semantic-preparation`. Con la cobertura incompleta pueden cambiar los resultados.

La caché E5 exige la revisión y las huellas correctas del modelo y del tokenizador. Las claves antiguas sin esas garantías no se convierten automáticamente en vectores verificados. Véase la [guía semántica](busqueda-semantica-local.md).

## Referencia previa a la ejecución paralela del 14 de diciembre de 2026

El ensayo aislado usó 19.024 fuentes de once colecciones, 243.134 pasajes y vectores locales verificados. Se reprodujeron las identificaciones C ya capturadas. Una referencia cuenta cuando se recuperan la fuente, la página y las líneas exigidas dentro del límite de candidatos.

| Entrada de los siete escritos de desarrollo | Entre 8 | Entre 24 |
|---|---:|---:|
| Títulos enriquecidos de C | 13/81 | 31/81 |
| Mismas descripciones y títulos ordinarios | 10/81 | 23/81 |

La aplicación reprodujo los 1.896 puestos de referencia de RA en 79 consultas. En los cinco escritos con entrada comparable, el motor anterior recuperó 11/68 y RA 30/68 entre 24, conservando las once citas. Los otros dos escritos habían usado entradas distintas. La reserva ciega siguió cerrada.

Las dos mediciones seriales reprodujeron las mismas listas. Los tiempos se expresan en segundos para las 53 consultas con títulos enriquecidos de tres escritos. La construcción inicial se midió una vez por ensayo, por separado.

| Entorno | Construcción inicial del índice de texto | Búsqueda serial | Validación posterior |
|---|---:|---:|---:|
| Ensayo de integración | 56,620 | 7,949 | 1,464 |
| Código final con Python 3.12 del arranque de FIAGA | 84,261 | 10,905 | 1,777 |

Se reutilizó el índice de texto tras verificar que las filas autorizadas eran idénticas. Un cambio de expediente, permisos, versión o exclusiones puede exigir reconstruirlo en el servicio. La búsqueda incluye el montaje de FAISS por escrito. Quedan fuera del tiempo de búsqueda la preparación de datos y vectores pendientes, la comprobación previa del ámbito, la identificación remota, la lectura y la redacción. Esta medición serial superó la meta de cinco segundos para las 53 consultas.

## Prueba de ejecución paralela del 14 de diciembre de 2026

En el ensayo aislado `ra05` se repitieron las 53 consultas de tres escritos con las mismas 243.134 filas y vectores completos. Los 1.272 puestos coincidieron con el control `ra03` en cada pasada. La reserva ciega permaneció cerrada.

| Recuperación con el índice de texto listo | Primera ronda | Segunda ronda | Mediana |
|---|---:|---:|---:|
| Referencia previa, FAISS por escrito | 10,662 s | 11,148 s | 10,905 s |
| FAISS compartido en serie | 4,182 s | 4,693 s | 4,438 s |
| FAISS compartido con hasta seis consultas simultáneas | 2,353 s | 2,464 s | 2,408 s |

Al incluir el filtro y la validación del laboratorio, el ciclo paralelo dio una mediana de 5,354 s. La primera construcción del índice de texto duró 112,316 s. Guardarlo tomó 3,577 s y recuperarlo desde disco con las filas ya cargadas tomó 4,744 s. Al volver a consultar el primer escrito con FAISS vacío coincidieron los 528 puestos.

Estos tiempos excluyen el arranque del servicio, la comprobación de los archivos originales de la biblioteca, la generación de vectores faltantes, la identificación, la lectura y la redacción. El tiempo hasta recibir un borrador también depende de esas etapas.

## Comprobación de la versión 32 con un escrito anterior

Se volvió a procesar en una copia aislada un PDF de diez preguntas que había dejado dos puntos pendientes. Se confirmó el mismo archivo y el mismo ámbito de seis colecciones. Se generaron diez borradores para revisión con una identificación nueva y lectura real. Las trece citas de respaldo se cotejaron con las páginas extraídas. La copia quedó sin aprobaciones ni envíos.

Con el índice residente, la selección de pasajes para esas diez preguntas ocupó 3,509 s entre la primera entrada y la última salida. Desde el inicio del análisis hasta la disponibilidad de la revisión transcurrieron 149,36 s, incluida la lectura y la redacción con IA. Se excluyeron la precarga, la gestión inicial y las esperas de revisión humana. Había 24.687 vectores preparados de 103.452. Una sola ejecución con cobertura semántica parcial no permite predecir resultados para otros casos.

Después de optimizar la selección se repitió la recuperación local con las mismas consultas y vectores. En las tres pasadas coincidieron los 240 puestos de la ejecución real en identidad, texto y canal. La mediana de sesión y selección fue 1,185 s. La identificación y la redacción de la copia se conservaron para estas repeticiones.

El [diagnóstico de latencia](../evaluaciones/latencia-ra32.md) separa las llamadas a la IA del trabajo local y compara la preparación con las respuestas guardadas.

### Comparación final por turnos

En el ensayo local `ra10` se alternaron el control `fc6e752` y el motor `e17ecca` en un mismo proceso, con el mismo modelo, vectores completos, 416 etiquetas de período y seis trabajadores. Se invirtió el orden en la segunda ronda. La tabla muestra la mediana de la búsqueda con índice listo. Se excluyen la preparación de la biblioteca, los filtros del laboratorio, la validación posterior y las llamadas a IA.

| Entrada | Control, 53 consultas | Versión 32, 53 consultas | Control, 79 consultas | Versión 32, 79 consultas | Citas entre 24 en ambos |
|---|---:|---:|---:|---:|---:|
| Títulos enriquecidos | 3,112 s | 3,002 s | 5,128 s | 5,064 s | 31/81 |
| Títulos ordinarios | 3,020 s | 2,876 s | 5,046 s | 4,791 s | 23/81 |

Se conservaron las citas de la pauta y sus posiciones frente al control. Las 58 sesiones reprodujeron las listas de la prueba anterior a la última optimización numérica. Se trata de los siete escritos de desarrollo. La reserva ciega permaneció cerrada. Dos rondas permiten identificar regresiones en este equipo, con variación esperable en los tiempos.

## Código y trazabilidad

- [Sesión y permisos](../../src/pqrs_claro/source_search.py), [ordenación RA](../../src/pqrs_claro/source_ra.py) e [índice auxiliar](../../src/pqrs_claro/source_ra_passages.py).
- [Servicio de expedientes](../../src/pqrs_claro/source_service.py) y [borradores en lote](../../src/pqrs_claro/pool_drafts.py).
- [Prueba con entradas privadas](../../scripts/check_retrieval_benchmark.py). Los datos, los casos y las respuestas permanecen fuera de Git.
- `source_retrieval.py` queda disponible para pruebas históricas y los diagnósticos anteriores de biblioteca completa. La aplicación no lo carga ni lo usa al fallar la vía semántica. La etiqueta local `fiaga-antes-ra` identifica el punto de retorno del código.
