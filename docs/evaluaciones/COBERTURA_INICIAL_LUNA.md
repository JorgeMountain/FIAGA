# Cobertura de la primera lectura con Luna

**El cambio recuperó anexos omitidos de la lista inicial en las simulaciones. En las siete PQRS sin alterar no aumentó la cobertura.** El lector recibió las mismas entradas en las 27 solicitudes originales. El diagnóstico permite distinguir documentos por localizar, hechos por confirmar y gestiones pendientes.

## Qué ocurrió en las 11 solicitudes originales

El banco congelado contenía cuatro escritos históricos anonimizados y tres simulaciones. Los once puntos sin soporte pertenecían a tres históricos. Cada uno había recibido 14 pasajes normativos. Ninguno de esos escritos incluía un anexo en el catálogo de la prueba. Algunas fechas, periodos e identificadores estaban suprimidos. Las respuestas históricas y los criterios de evaluación se mantuvieron fuera de las fuentes.

| Prioridad de revisión | Puntos | Qué faltaba comprobar |
| --- | ---: | --- |
| Documentos | 7 | Comunicaciones sobre una orden, actas, actuaciones, estudio individual, mensaje de envío y oficio. |
| Hechos | 2 | Estado de una cuenta y validez de un enlace. |
| Gestiones | 2 | Firma del oficio y notificación a los destinatarios indicados. |

La búsqueda dirigida ordinaria necesita un soporte del que extraer una clave. La ampliación local se detuvo nueve veces por falta de una referencia literal utilizable y dos por ausencia de un vacío buscable. En ninguno de los once puntos se ejecutó una segunda consulta. La clasificación anterior da prioridad a la localización cuando además hay hechos pendientes. Ningún resultado demuestra que un archivo institucional no exista.

## Cambio en FIAGA

- En `SourceService` y `PoolDrafts`, si la lista está vacía o contiene únicamente normas, el grafo examina los anexos del mismo expediente en la vista ya autorizada. Con una referencia documental numerada o contractual explícita en el punto se mantiene la búsqueda por identidad.
- Se exige coincidencia textual con el pedido o mención de un anexo por título acompañada de coincidencias en el contenido del escrito. Se excluyen las líneas de otras preguntas del contexto común. La petición orienta la búsqueda y nunca se utiliza como comprobante.
- Se agregan como máximo dos pasajes nativos, uno por archivo distinto, sin desplazar candidatos ni exceder 24. Se mantienen las comprobaciones de ámbito, catálogo y generación. Quedan excluidos históricos, otras versiones, OCR, muestras tabulares, constancias de SECOP y material marcado para revisión. La ruta ordinaria conserva sus controles propios.
- El lector elige las citas. El diagnóstico `initial_coverage` registra cantidades y, cuando solo hubo normas y faltó respaldo, orienta la revisión según los pendientes. No cierra comprobaciones ni acredita entrega, cumplimiento o inexistencia.
- La versión del análisis pasa de 39 a 40. Los resultados guardados con la política anterior pueden aparecer desactualizados al activar esta versión. No se modificaron expedientes reales.

## Prueba con las siete PQRS

Se comparó `38bc7dc` con este cambio. Cada versión ejecutó en memoria los grafos de lectura y borradores con `gpt-6-luna`, nivel estándar, revisión numérica opcional desactivada y hasta cuatro puntos simultáneos por escrito. Se congelaron las solicitudes y listas de candidatos del banco anterior. No se repitieron ingreso, OCR, búsqueda global ni consultas a conectores externos. El catálogo local de anexos del banco incluía los seis documentos de las tres simulaciones. Ninguna solicitud pidió otra consulta dirigida en esta corrida.

Se verificaron las huellas SHA-256 de las entradas y del cuerpo JSON del primer mensaje al lector. Los 27 pares originales coincidieron y se conservaron los pasajes iniciales. La reproducción local de las lecturas antiguas conservó soportes, faltantes y comprobaciones en los 27 puntos. Las dos ejecuciones nuevas fueron independientes, se solaparon en el tiempo y tuvieron distinta exposición a la caché del proveedor. Los cambios en las respuestas, la latencia y los tokens del banco intacto no pueden atribuirse al selector.

## Calidad, tiempos y consumo observados

| Medida tras completar ambos recorridos | Anterior | Con cambio |
| --- | ---: | ---: |
| Solicitudes con soporte citado | 16/27 | 16/27 |
| Con cita de un anexo del expediente | 8/27 | 9/27 |
| Requisitos respaldados según el lector | 7/35 | 6/35 |
| Solicitudes con todos sus requisitos respaldados | 3/27 | 2/27 |
| Solicitudes con texto | 16/27 | 16/27 |
| Con texto y control final superado | 9/27 | 9/27 |
| Cobertura orientativa de contenido | 24,5/52 | 23/52 |
| Mediana de lectura por punto | 16,41 s | 15,71 s |
| Mediana de lectura y borrador por punto | 33,73 s | 40,69 s |
| Mediana por PQRS | 117,34 s | 98,27 s |
| Suma de tiempos de las siete PQRS | 796,93 s | 653,45 s |
| Llamadas a Luna | 105 | 100 |
| Tokens de lectura | 784.288 | 691.504 |
| Tokens de plan, texto, controles y reparación | 2.149.348 | 2.111.959 |
| Entrada | 2.724.309 | 2.607.346 |
| Entrada en caché, ya incluida | 950.162 | 1.174.370 |
| Salida | 209.327 | 196.117 |
| Tokens totales | 2.933.636 | 2.803.463 |

Un control superado puede admitir texto parcial con pendientes. Para contrastar contenido releí los párrafos de cada versión, incluidos los que requerían corrección, frente a los 52 criterios ya definidos para los siete escritos. Asigné 1 por criterio cubierto, 0,5 por cobertura parcial y 0 si faltaba. Excluí las notas internas. Fue una revisión única, con las versiones visibles y sin panel humano independiente. La diferencia de 1,5 puntos no permite declarar superioridad. Por ejemplo, la nueva ejecución pidió cotejar un abono con el portal, pero omitió el vínculo entre una carta docente y la certificación solicitada.

En la repetición aparecieron 11 puntos sin soporte por versión, con diez en común. Un punto ganó una norma sobre las funciones de una unidad y otro perdió respaldo normativo. Ninguno de esos movimientos corresponde a la recuperación de un original del caso. Los 11 puntos de la auditoría congelada tampoco son exactamente los mismos que los once de cada corrida nueva.

**Efecto de las reanudaciones.** En su primera pasada, la referencia tardó 634,03 s y consumió 2.692.190 tokens. Terminó con un error de validación de citas en un punto simulado que pedía comprobar una entrega previa. Se reanudó únicamente ese punto dos veces con la misma entrada. La segunda reanudación produjo una lectura válida y un borrador que superó el control. Se sumaron 162,90 s y 241.446 tokens para completarlo. Los dos ciclos fallidos, cada uno con su corrección automática, consumieron en conjunto 100.481 tokens, incluidos en el total anterior. La versión nueva completó los 27 a la primera, incluida una corrección interna en ese punto. La tabla cuenta todos los intentos. Al comparar primeras pasadas, la referencia quedó incompleta.

Los tiempos por PQRS incluyen la ejecución concurrente de sus puntos y se suman por condición sin contar las pausas entre reanudaciones. Las medianas por solicitud incluyen las que quedaron sin texto. Los tiempos individuales incluyen el tiempo HTTP de los intentos fallidos. El solapamiento entre condiciones y las diferencias en reintentos impiden interpretar el tiempo total como una aceleración demostrada.

## Prueba separada de retirada de anexos

Se retiraron los dos anexos de cada una de las tres simulaciones de la lista inicial, conservándolos en el catálogo autorizado de su propio expediente. No se agregó contenido ni se alteraron las preguntas. Esta prueba terminó en la lectura con Luna, sin redactar borradores. Los nueve pares partían de listas idénticas. La nueva selección agregó dos candidatos por punto. El lector decidió cuáles utilizar.

| Medida de lectura | Anterior | Con cambio |
| --- | ---: | ---: |
| Solicitudes con cualquier soporte | 3/9 | 9/9 |
| Con cita localizada de un anexo del caso | 0/9 | 8/9 |
| Requisitos respaldados | 1/13 | 6/13 |
| Mediana por solicitud | 12,31 s | 15,67 s |
| Suma de tiempos de las tres PQRS | 62,56 s | 95,65 s |
| Llamadas | 9 | 10 |
| Tokens | 194.037 | 231.338 |

El noveno punto citó reglas de acceso. Un requisito que el lector había marcado como cubierto en esa pregunta quedó pendiente al repetirla. Recuperar anexos mejoró la evidencia disponible en este escenario artificial, con 37.301 tokens adicionales. El ensayo no permite estimar cuántas veces ocurre esa omisión en producción. Entre la prueba principal y la prueba de retirada se completaron 224 llamadas y se consumieron 6.162.474 tokens.

## Cómo verificarlo

Ejecutar `python -m pytest -q tests/test_initial_coverage.py` en el entorno de pruebas del proyecto. Se incluyen integración con carga local por API y generación inicial de borradores, límites de selección, referencias numeradas, revocación de ámbito y exclusión de versiones, documentos y expedientes ajenos. Los datos reales, mensajes y borradores quedan fuera del repositorio.

La regresión de 57 módulos pasó 1.125 pruebas. Las dos pruebas semánticas omitidas por falta de modelo se ejecutaron después en una copia aislada con los pesos verificados y pasaron. Tras reforzar los filtros se repitieron 129 pruebas específicas, incluidas las 38 de cobertura inicial, sin fallos. Estas cifras se solapan.

Antes de recomendar el despliegue, medir en expedientes independientes con anexos autorizados y documentos parecidos que puedan inducir atribuciones erróneas. Verificar con una persona revisora qué documentos debían citarse y en qué puntos era correcto mantener el pendiente.
