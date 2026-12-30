# Búsqueda vectorial en el corpus unificado de FIAGA

FIAGA combina los resultados de texto con pasajes parecidos por significado. El modo `unified_v2` usa los vectores automáticamente si el modelo y el índice local coinciden con el corpus. Se mantiene la consulta por códigos, artículos, sinónimos y documentos relacionados. El modo anterior `legacy_ra` y la biblioteca local conservan su propia ruta semántica.

## Consultar el estado

En la raíz de FIAGA, con el entorno del proyecto instalado, ejecute en PowerShell

```powershell
.\scripts\dev-python.ps1 -PythonArgs @('-m', 'pqrs_claro.corpus_vectors', 'status')
```

`ready` indica que la versión, las dimensiones y los archivos coinciden en la comprobación rápida. Al abrir el índice se verifican también las huellas SHA-256 de sus tres archivos y de los dos artefactos del modelo. FIAGA anticipa la verificación y la preparación de encabezados en segundo plano al iniciar el servidor. Una petición que llegue antes de terminar puede esperar la carga. La API `GET /api/config` muestra `corpus_vectors` con el estado, el modelo y el total de unidades cuando están disponibles. En la preparación, `retrieval_progress.corpus_vectors` identifica el estado observado durante la búsqueda.

| Estado | Acción |
|---|---|
| `ready` | Buscar normalmente. |
| `disabled` | Revisar el modo y la opción de vectores si se quieren habilitar. |
| `model_missing` | Instalar el modelo local. |
| `missing`, `incomplete` o `stale` | Generar el índice después de actualizar las fuentes. |
| `invalid` o `fallback` durante la consulta | Verificar modelo, archivos y permisos. Regenerar si procede. El buscador conserva la vía de texto. |

## Instalación y actualización

El comando `install` descarga únicamente el [modelo multilingüe fijado para FIAGA](https://huggingface.co/minishlab/potion-multilingual-128M/tree/73908c3438cf03b6a01bcb9611d62b23d0726f08). Los archivos se verifican y se guardan en `<datos>/semantic/models/<revisión>`. La consulta y la generación de vectores son locales. No se descargan pesos al recibir una PQRS.

```powershell
.\scripts\dev-python.ps1 -PythonArgs @('-m', 'pqrs_claro.corpus_vectors', 'install')
.\scripts\dev-python.ps1 -PythonArgs @('-m', 'pqrs_claro.corpus_vectors', 'build')
.\scripts\dev-python.ps1 -PythonArgs @('-m', 'pqrs_claro.corpus_vectors', 'status')
```

Los comandos usan la configuración de FIAGA. `--corpus-dir` y `--cache-dir` permiten apuntar a una copia de prueba. Tras la ingesta, extracción o actualización de cualquiera de los cuatro SQLite, vuelva a ejecutar `build`. Cada generación requiere unos 1.120 bytes por unidad más el catálogo de rangos y unos 512 MB de pesos compartidos. El proceso conserva la generación anterior y publica la nueva reemplazando `vector_index/current.json` al final. Si cambia la huella de los SQLite o de su WAL durante la construcción, la publicación se cancela. Las carpetas anteriores y las incompletas siguen en disco. Para liberar espacio identifique la generación activa en `current.json` y conserve cualquier generación que pueda seguir abierta.

Conserve `vector_index` bajo las mismas restricciones de acceso que el corpus. Los archivos derivados contienen vectores y referencias a los originales. El modelo y el índice no deben subirse a Git.

La opción `PQRS_CLARO_UNIFIED_VECTORS=0` en `.env.local` permite volver a la búsqueda de texto del corpus sin cambiar el modo de recuperación. Use `1` para reactivarla. Los cambios de configuración requieren reiniciar el servidor. Una nueva generación se detecta al preparar la siguiente consulta.

## Paralelismo del buscador local

En `unified_v2` ambos ajustes están activos por defecto. Se pueden cambiar de forma independiente en `.env.local` y aplicar al reiniciar el servidor.

| Variable | Con `1` | Con `0` |
| --- | --- | --- |
| `PQRS_CLARO_UNIFIED_PARALLEL_FTS` | Anticipa las búsquedas OR de bloques en hasta tres conexiones de solo lectura mientras avanza el resto de la consulta. | Ejecuta las mismas lecturas en serie. |
| `PQRS_CLARO_UNIFIED_PARALLEL_VECTORS` | Reparte el cálculo exacto entre hasta cuatro hilos a partir de 65.536 filas autorizadas. | Calcula los mismos productos con un hilo y mantiene activa la búsqueda vectorial si está habilitada. |

Los límites se comparten entre las consultas de un proceso. El orden de acumulación de FTS5 y la selección global por puntuación se conservan. No hace falta volver a indexar. Consulte la [comparación local de las cuatro configuraciones](../evaluaciones/corpus/PARALELISMO_LOCAL.md).

## Cómo se seleccionan y validan los pasajes

1. El índice cubre cada bloque de texto, unidad normativa y fila de tabla no vacíos con extracción disponible, versión vigente y ubicación activa admitida por el catálogo. Una misma norma puede aportar bloques y artículos. El total de vectores cuenta esas representaciones por separado. Los archivos sin extracción o sin contenido recuperable no producen vectores.
2. El codificador Model2Vec usa 256 dimensiones, promedia subpalabras y normaliza en L2. Los textos largos se dividen y se promedian sus segmentos. El título acompaña al cuerpo y las filas incluyen el nombre de la hoja. Los encabezados se codifican en memoria para no diluir una columna útil dentro de filas extensas.
3. El buscador limita el cálculo del coseno a documentos admitidos para el expediente y las colecciones seleccionadas. Excluye el original por su huella. Para representar una hoja, se elige la fila de mayor similitud positiva. Si el coseno de la columna o del nombre de la hoja alcanza 0,35, se toma la mayor puntuación entre la original y la combinación de 60 % de encabezado y 40 % de fila. Se reservan hasta ocho libros distintos entre las 32 pistas. Una columna sin dato en la fila pierde su bonificación al verificarla en SQLite.
4. Se descartan puntuaciones inferiores a 0,20. FIAGA vuelve al SQLite para verificar identidad, versión, ubicación y cita literal. Conserva los controles de contrato y fecha y combina los dos órdenes de resultados por rango recíproco. Los artículos explícitos y vínculos exactos mantienen su prioridad. Se protegen también los encabezados de artículos de normas sin índice estructurado cuando coinciden el título, el número y el año solicitado. Si el primer turno de la búsqueda de texto incluye una tabla, se conservan sus primeros cinco candidatos y se intercalan filas y texto en el resto. Una fila similar por sí sola no demuestra una obligación, un importe total o la identidad de un contrato.
5. La [medición del RAG](../evaluaciones/BENCHMARK_RAG.md) compara `all` y `hybrid` con los mismos documentos autorizados. El piloto separa recuperación de evidencias, calidad de redacción y consultas externas.
