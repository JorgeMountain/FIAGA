# Ola 5 · Archivo institucional, libros y evaluación de FIAGA

El corte de referencia es la [Ola 4](OLA_4.md). Se incorporaron las selecciones cerradas 04 y 05 del mismo inventario físico. El servicio sigue usando las colecciones autorizadas para cada expediente. El catálogo activo anterior se conserva para reversión.

| Originales nuevos | Seleccionados y catalogados | Lectura directa | Extractos con datos | Solo localización | Sin pasajes |
|---|---:|---:|---:|---:|---:|
| PDF y DOCX | 38.958 | 2.953 | 17.166 | 6.420 | 12.419 |
| XLS y XLSX | 4.831 | 209 | 2.403 | 2.192 | 27 |
| Total | 43.789 | 3.162 | 19.569 | 8.612 | 12.446 |

La cobertura con contenido revisable del archivo pasó de 25.154 a 47.885 originales de 500.187. Cada huella se cuenta una vez. El catálogo general incluye las otras colecciones y las proyecciones, por lo que sus 143.568 entradas no equivalen a originales. La auditoría conservó los contenidos previos. Se reutilizaron 2.186.180 vectores y el índice quedó con 3.031.664 pasajes.

El límite de OCR dejó 11.748 originales pendientes. Hubo 491 errores de lectura y 207 fuentes restringidas sin pasaje. Los derivados mantienen la trazabilidad al original. Una referencia de archivo, una fila de localización o una fecha contable solo ayudan a buscar respaldos. Las celdas que faltan permanecen sin dato.

## Qué cambia en el buscador

- Para una norma identificada por tipo, número y año se consideran también los encabezados literales de copias autorizadas. Se conserva la versión y se corta el contexto al cambiar de artículo. Una enumeración que continúa en otra página necesita su propia cita.
- Las búsquedas tabulares usan los campos pedidos, celdas con valor, muestras de varias partes de la hoja y diversidad de contrapartes. Un listado exhaustivo requiere ejecutar la operación sobre las filas aplicables. Una muestra de pasajes carece de esa cobertura.
- Se registraron 760.095 filas de 3.952 hojas. En 43 hojas extensas se hizo un barrido adicional. El índice auxiliar permite localizar 59.521 filas visibles de cuatro libros por claves exactas. Se excluyen celdas de fórmula y ubicaciones ocultas del índice auxiliar. Los proyectos inferidos por sufijos siguen fuera de los cruces automáticos.
- Los resultados de preselección se reutilizan en memoria con la generación, los permisos, el expediente y la huella de entrada. Se vuelve a comprobar la autorización al materializar las citas. Un diario SQLite pendiente invalida la reutilización. Los índices auxiliares comprueban la generación antes de devolver coincidencias.
- En Windows, una escritura seguida del vaciado del diario puede conservar el tamaño y la fecha visibles del índice. El control de reutilización incluye también las cabeceras de la base y del archivo de memoria compartida de SQLite y la identidad del diario. Ante un fallo de lectura de estas señales se omite la caché.
- Si el recorrido solo pide libros e incluye Archivo general, SQLite puede partir de las filas del carril tabular y buscar los alias por documento. Se usa ese orden únicamente cuando existe el índice por documento. Las restricciones de versión, sensibilidad, expediente, estado y huella de entrada son comunes a los dos planes.

## Reconstrucción en un entorno local vacío

Usar el intérprete del proyecto, las dependencias de OCR y conversión, y los modelos locales. Los comandos ilustran las rutas del equipo de ingestión. Los programas de OCR y auditoría usan las constantes de rutas de esta ola. En otra instalación se deben adaptar antes de comenzar. Para reproducir el mismo subconjunto de OCR hay que conservar también las colas y los manifiestos, pues el límite de tiempo por sí solo depende del equipo. Cada etapa de escritura se ejecuta una vez y en orden sobre una copia nueva. Conservar las salidas fuera del repositorio.

~~~powershell
$w = "D:/fiaga_ola5"
$c = "$w/corpus"
$h = "$w/hojas"
$prev = "D:/fiaga_ola4"
$env:PYTHONPATH = "$PWD/src;$PWD"
$env:HF_HUB_OFFLINE = "1"
python scripts/wave2.py snapshot $c --source "$prev/corpus"
python -m scripts.wave5_batch prepare $c --inventory D:/fiaga_ola2/archivo.sqlite
python -m scripts.wave5_batch extract $c --workers 9
python -m scripts.wave5_origins $c
python -m scripts.wave5_ocr word
python -m scripts.wave5_ocr detect --seconds 725
python -m scripts.wave5_ocr transcribe --pages 1708 --seconds 1500 --label piloto
python -m scripts.wave5_ocr report
python -m scripts.wave5_sheets convert $h
python -m scripts.wave5_sheets_stage $h
python -m scripts.wave5_sheets_install register $c
python -m scripts.wave5_install scan $c
python -m scripts.wave5_install batch $c
python -m scripts.wave5_sheets_install install $c
python -m scripts.wave5_install hojas $c
python scripts/wave2.py norm $c
python -m scripts.wave3_dossiers $c
python -m pqrs_claro.sap_index $c
python -m scripts.wave4_hints $c "$prev/inventory/locators.sqlite"
python -m scripts.wave5_sheets_overflow $h
python -m scripts.wave5_sheets_keys $h
python -m scripts.wave5_large $c "$h/overflow.sqlite"
python -m scripts.wave4_verify $c --output "$w/derived-5.json"
python scripts/wave2.py verify $c
python scripts/wave2.py vectors $c
python -m scripts.wave5_sheets_audit $c --derivatives
python -m scripts.wave5_ocr_audit --wait 300
~~~

## Prueba de regresión y publicación

Seguir el [protocolo de evaluación por pregunta](medicion-ola5.md). Congelar ambos paquetes de código y alternar el orden de las búsquedas. Revisar pérdidas individuales incluso si aumenta el total. Separar los controles sintéticos de los escritos reales. Registrar tiempos de primera ejecución, mediana y cola de latencia. Las pruebas de recuperación no miden la calidad de una carta completa.

Para R01 ejecutar `python -m scripts.financial_eval` en dos procesos, primero con `--stage initial` y después con `--stage local`. En ambos indicar `--corpus`, `--previous` con la captura local de las 507 fichas y `--output` con el mismo directorio nuevo de resultados. En la etapa local añadir `--baseline` con el resultado de la generación anterior. El comparador verifica la matriz y los anexos, la conservación de citas y párrafos, la repetibilidad y las dos configuraciones de permisos.

El ensayo opcional `python -m scripts.wave5_answers PAQUETE REFERENCIA DIRECTORIO --retrieve CORPUS` obtiene las entradas normativas sin llamar a la red. El modo `--generate` consume un archivo JSON con las huellas de entradas públicas revisadas. Los pasajes elegibles se limitan a las ediciones del conjunto. Todo respaldo se vuelve a cotejar por origen, página, líneas y texto, incluso si se reutiliza una generación. La revisión automática no garantiza que se haya respondido cada parte de la petición.

Antes de cambiar `PQRS_CLARO_CORPUS_DIR`, cotejar generaciones, integridad, cobertura, manifiestos y resultados. Con el servicio local sin trabajos en curso, apuntar al nuevo directorio, reiniciar y consultar `/api/config` y `/recorrido-status`. Para revertir, restablecer la ruta de la generación anterior con su versión de código, reiniciar y repetir esos controles. Las muestras, los originales, los informes con respuestas y las bases locales son privados.
