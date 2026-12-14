# RA de FIAGA V2

FIAGA usa **RA** para buscar pasajes en expedientes y al preparar borradores en lote. Cada ejecución de fuentes guarda `retrieval_engine="RA"` y la versión de análisis 31. Se conservan los originales, las revisiones y las citas históricas. Los análisis de versiones anteriores requieren una búsqueda nueva para quedar al día.

## Qué se consulta

La identificación puede proporcionar un concepto y hasta tres equivalentes por solicitud en la llamada que FIAGA ya realiza. El servicio filtra números ajenos al escrito, direcciones web y correos. Guarda los términos aceptados en el registro interno del caso, vinculados a la solicitud y sus referencias. Si faltan o se modifica la solicitud, RA usa su título ordinario. Siempre conserva la descripción. Los términos adicionales se usan solo para localizar pasajes.

Antes de indexar, el servicio restringe los documentos al expediente y a sus colecciones habilitadas. Excluye el escrito de entrada por SHA-256, las versiones sustituidas, los registros de archivo sin uso probatorio y los fragmentos vacíos o sin extracción utilizable. Comprueba de nuevo los permisos durante la búsqueda. Las páginas pendientes de revisión conservan sus advertencias.

## Cómo se eligen los pasajes

1. BM25 con raíces en español busca en los textos autorizados. Si hay vectores locales válidos, E5 y FAISS aportan una segunda lista por grupo mediante producto interno exacto. La fusión combina las posiciones de hasta 48 candidatos de cada lista.
2. RA distribuye hasta 24 pasajes entre normas (N), resoluciones y series históricas (P), soportes del expediente (E), actas (D) y resto del histórico (H). Redistribuye los turnos de los grupos vacíos.
3. El reordenamiento conserva los primeros ocho puestos de la fusión. Para N y P considera además artículos, ventanas de texto y el respaldo documental del conjunto de solicitudes. Un período explícito permite desempatar copias con igual título, texto, categoría y canal. Si una subpregunta queda sin candidatos, RA busca por el texto de su padre explícito dentro de la misma sesión. El sufijo `_parent` identifica esos pasajes y el lector sigue evaluando la subpregunta.
4. El lector recibe las citas originales, con su identidad y ubicación. Una resolución histórica sigue siendo un antecedente. El grupo de búsqueda y la coincidencia de período no otorgan vigencia ni autoridad normativa.

La edición de una solicitud obliga a volver a localizar pasajes para el escrito. El grafo puede reutilizar la lectura de otra solicitud si las entradas del lector y la lista ordenada de candidatos siguen siendo idénticas y la política del lector lo permite.

## Operación local en Windows

Desde la raíz del proyecto, estos comandos preparan las dependencias de `.runtime` y prueban el arranque con una bandeja temporal.

```powershell
.\scripts\setup.ps1
.\scripts\dev-python.ps1 scripts\check-fiaga-startup.py
.\scripts\dev-python.ps1 -m pytest -q tests/test_source_ra.py tests/test_source_ra_passages.py tests/test_ra_identification.py tests/test_source_index_reuse.py
```

Al iniciar FIAGA con `.\scripts\start.ps1`, la cola reconstruye los términos cuya versión sea anterior a `ra-bm25s-es-1`. La búsqueda puede calcular los términos que falten. El primer índice grande requiere tiempo y memoria adicional. La preparación semántica interactiva dispone de 15 segundos antes de dejar trabajo en segundo plano. RA usa los vectores disponibles y mantiene la vía léxica si falta el modelo o falla FAISS. Conviene revisar los avisos y el avance en `/api/library/preparation` y `/api/library/semantic-preparation`.

La caché E5 exige la revisión y las huellas correctas del modelo y del tokenizador. Las claves antiguas sin esas garantías no se convierten automáticamente en vectores verificados. Véase la [guía semántica](busqueda-semantica-local.md).

## Validación del 14 de diciembre de 2026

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

Se reutilizó el índice de texto tras verificar que las filas autorizadas eran idénticas. Un cambio de expediente, permisos, versión o exclusiones puede exigir reconstruirlo en el servicio. La búsqueda incluye el montaje de FAISS por escrito. Quedan fuera del tiempo de búsqueda la preparación de datos y vectores pendientes, la comprobación previa del ámbito, la identificación remota, la lectura y la redacción. La meta de cinco segundos para las 53 consultas queda pendiente.

## Código y trazabilidad

- [Sesión y permisos](../src/pqrs_claro/source_search.py), [ordenación RA](../src/pqrs_claro/source_ra.py) e [índice auxiliar](../src/pqrs_claro/source_ra_passages.py).
- [Servicio de expedientes](../src/pqrs_claro/source_service.py) y [borradores en lote](../src/pqrs_claro/pool_drafts.py).
- [Prueba con entradas privadas](../scripts/check_retrieval_benchmark.py). Los datos, los casos y las respuestas permanecen fuera de Git.
- `source_retrieval.py` queda disponible para pruebas históricas y los diagnósticos anteriores de biblioteca completa. La aplicación no lo carga ni lo usa al fallar la vía semántica. La etiqueta local `fiaga-antes-ra` identifica el punto de retorno del código.
