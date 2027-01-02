# Paralelismo de FTS5 y NumPy en FIAGA

Se midió la recuperación local de pasajes en `unified_v2` sobre la copia reconstruida disponible en el laboratorio. Se usaron las 11 colecciones autorizadas, los 18.998 documentos elegibles y los 341.796 vectores de 256 dimensiones de esa copia. Los 59 documentos y versiones de referencia estaban presentes.

El [índice histórico de 3.051.752 vectores](OLA_7D.md) y el [banco de 73 consultas](OLA_8.md) no estaban disponibles en este equipo. La medición corresponde al banco local de 84 preguntas más 30 de reserva ya utilizadas en el laboratorio. Es una comprobación de regresión. Para extrapolar el rendimiento al índice institucional se requiere repetir la prueba en esa instalación.

## Diseño

- Se ejecutó el código de `f994153` desde una extracción independiente y se guardaron los resultados de sus 114 preguntas. Luego se compararon cuatro configuraciones del nuevo código sobre las mismas 114 preguntas, con una segunda ronda tras corregir la primera apertura de bases SQLite en modo WAL.
- Cada consulta abre una sesión nueva desde `SourceService.prepare_search` hasta el retorno de los pasajes de `source_search.retrieve`. Se verificaron la generación, el alcance y las versiones. Se mantuvieron la búsqueda semántica local y la selección de 24 resultados. Se desactivaron el planificador y el reordenador de IA. La prueba termina antes del lector y de la generación de respuestas.
- Se precargó el índice y se descartó una consulta de calentamiento por configuración. Las sesiones compartían la caché del sistema operativo. Se rotó el orden por pregunta en ciclos de cuatro para que cada configuración ocupara cada posición una vez por ciclo. Se usaron los órdenes BFDV, FVBD, VDFB y DBVF, donde B es la referencia, F solo FTS5, V solo NumPy y D ambos.
- Entorno local con Windows, Ryzen 7 8840HS, Python 3.12 y NumPy 2.2.6. Los límites de OpenBLAS, MKL y OpenMP se fijaron en un hilo para evitar paralelismo adicional. El percentil 95 se tomó en la posición 109 de 114 tiempos ordenados.

## Tiempos de la ronda final

La referencia de la tabla ejecuta en serie las lecturas FTS5 de bloques y el cálculo de NumPy. En las cuatro filas, FIAGA ya solapa la recuperación documental con la vectorial. Los tiempos de las etapas se superponen y sus medianas no se pueden sumar.

| Configuración | Mediana total | P95 total | Mediana documental | Mediana de productos NumPy | Tiempo acumulado |
| --- | ---: | ---: | ---: | ---: | ---: |
| Referencia secuencial | 766,5 ms | 1.370,6 ms | 679,0 ms | 21,4 ms | 89,73 s |
| Solo FTS5 paralelo | 430,2 ms | 765,5 ms | 360,4 ms | 23,1 ms | 52,19 s |
| Solo NumPy paralelo | 743,0 ms | 1.454,7 ms | 683,2 ms | 16,5 ms | 89,73 s |
| FTS5 y NumPy en paralelo | 432,2 ms | 711,8 ms | 357,4 ms | 17,5 ms | 49,92 s |

Con ambos cambios, la mediana bajó un 43,6 %, el P95 bajó un 48,1 % y el tiempo acumulado bajó un 44,4 %. De las 114 preguntas, 109 fueron más rápidas que en la configuración secuencial. La mediana de las diferencias por pregunta fue de 317,5 ms a favor de la ejecución combinada.

La mayor reducción provino de FTS5. En esta ronda, activar también NumPy costó 2 ms de mediana frente a FTS5 solo y redujo el P95 en 53,7 ms. Con solo NumPy en paralelo, el cálculo pasó de 21,4 a 16,5 ms, aunque el tiempo total mejoró en 56 de 114 preguntas. El cálculo de puntuaciones suele finalizar mientras sigue en curso la búsqueda documental.

El commit anterior, medido en un proceso separado, registró una mediana de 1.004,3 ms y un P95 de 2.563,8 ms. La primera comparación intercalada dio 758,1 ms en serie y 442,9 ms con ambos cambios. Para estimar el efecto de las optimizaciones se usan las comparaciones intercaladas dentro de cada ronda, porque la caché y la carga del equipo varían entre procesos.

## Calidad de recuperación

Las cuatro configuraciones reprodujeron las 2.736 filas del commit anterior en cada ronda. Se cotejaron las huellas de los resultados completos y ordenados, los identificadores, las versiones, las puntuaciones, los diagnósticos sin tiempos y las posiciones de referencia.

| Primeros resultados | Documento correcto | Página correcta | Cita literal | Preguntas con todas las citas |
| --- | ---: | ---: | ---: | ---: |
| 5 | 272/292 | 223/292 | 185/292 | 58/114 |
| 10 | 282/292 | 239/292 | 200/292 | 64/114 |
| 24 | 292/292 | 264/292 | 218/292 | 70/114 |

La cobertura literal a 24 resultados quedó en el 74,7 %. Persisten 74 criterios sin la cita literal esperada. Esta comparación mide la recuperación del pasaje, sin evaluar la corrección de una respuesta generada.

En un ensayo adicional se codificó el texto de cada pregunta con Potion y se comparó la matriz completa con el bucle original de NumPy. Se alternó qué versión puntuaba primero. Se compararon **38.964.744 valores de 32 bits sin encontrar una sola diferencia**. La mediana de ese cálculo aislado bajó de 22,0 a 17,5 ms y las 114 operaciones fueron más rápidas. Se cronometró solo el cálculo de puntuaciones, sin la búsqueda documental, la codificación de la pregunta ni la selección de los mejores candidatos.

## Tres solicitudes simultáneas

Se eligieron 15 posiciones distribuidas a lo largo del banco. Con tres solicitudes en curso se ejecutaron cuatro lotes en orden B, D, D, B, para un total de 30 consultas por configuración. Se mantuvieron las mismas filas y diagnósticos sin tiempos en las 60 ejecuciones.

| Configuración | Mediana por consulta | P95 | Duración de dos lotes | Consultas por segundo |
| --- | ---: | ---: | ---: | ---: |
| Referencia secuencial | 1.091,6 ms | 2.042,3 ms | 11,97 s | 2,51 |
| FTS5 y NumPy en paralelo | 830,3 ms | 1.351,3 ms | 8,57 s | 3,50 |

La duración se midió desde el envío de cada lote hasta su finalización. Es una prueba breve en un solo proceso. La memoria y el comportamiento con más usuarios siguen pendientes de medición en el equipo de destino.

## Verificación y reversión

Pasaron 662 pruebas de 39 módulos. Tras reforzar las comprobaciones de ejecución en los hilos de trabajo, se repitieron las 41 pruebas de paralelismo, generación y vectores. Todas pasaron. Starlette emitió un aviso de obsolescencia del alias de AnyIO.

Las [pruebas de paralelismo](../../../tests/test_unified_parallel.py) usan documentos de prueba, sin pesos externos. Cubren el reparto de rangos con huecos, la equivalencia bit a bit, el umbral mínimo, las cuatro configuraciones, permisos simultáneos, exclusión del archivo de entrada, errores de SQLite, apertura en frío y cambios de índice.

Para ejecutarlas en el entorno de desarrollo de FIAGA, use `python -m pytest -q tests/test_unified_parallel.py tests/test_unified_generation.py tests/test_corpus_vectors.py`. Las preguntas, las bases de datos y los archivos de vectores permanecen fuera de Git.

En la [guía de configuración](../../rag/BUSQUEDA_VECTORIAL.md#paralelismo-del-buscador-local) se describe cómo desactivar cada cambio por separado sin reconstruir el índice.
