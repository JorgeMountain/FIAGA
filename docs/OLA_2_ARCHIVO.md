# Segunda carga del archivo universitario

FIAGA consulta las nuevas fuentes al preparar cada petición con el corpus unificado y el ámbito de colecciones autorizado. Las claves de colección son `oficios-pqrs-z-p2`, `actas-z-p3`, `dependencias-ascon` y `dependencias-ceset-asesoria`. Si un expediente tiene una selección explícita, se respeta. Los archivos de trabajo, las respuestas reales y las bases de datos permanecen fuera de Git.

## Qué hace cada etapa

- El lector de PostgreSQL comprueba que sea la instancia local del archivo y toma una instantánea de las procedencias aprobadas. Preserva el estado previo del servicio. Propaga las marcas de sensibilidad a las copias con el mismo SHA-256.
- El catálogo conserva todas las rutas de P2 y P3 y una sola identidad por contenido. La importación es aditiva para conservar P1. La generación se construye en un directorio nuevo.
- La lectura nativa extrae documentos y tablas en lotes. Para DOC, XLS y PPT se usa LibreOffice local con un perfil aislado. Cada derivado tiene la huella del original y una huella de salida. Solo se admiten conversiones verificadas con texto o tablas aprovechables.
- El OCR local de Indra trabaja por página y conserva las páginas nativas legibles. Verifica la huella del PDF, guarda el avance en SQLite y permite una segunda lectura de páginas con tinta insuficientemente reconocidas. Una lectura parcial conserva la marca de revisión. Se cotejan cifras, fechas y nombres con el original antes de usarlos como evidencia.
- El clasificador usa reglas locales sobre título, primeras páginas y encabezados. Distingue solicitudes, comunicaciones, respuestas y tipos de soporte contractual. Una respuesta histórica necesita una señal explícita en el texto y sigue sujeta a revisión. Las peticiones identificadas y el contenido restringido salen del índice. La detección por reglas puede omitir señales y requiere evaluación de muestras.
- La tabla `wave2_case_groups` agrupa documentos admisibles de P2 por una sola referencia explícita. Solo guarda una huella de la referencia. Los radicados agrupados son candidatos para revisión y requieren comprobar la solicitud y su respuesta antes de contar casos en una evaluación.
- La selección de prioridad 4 queda en `seleccion_p4.sqlite`, fuera del buscador. Las señales de nombre y carpeta ayudan a escoger el siguiente lote. Una señal financiera puede ser una cotización o una factura. Para afirmar un giro se requiere el comprobante pertinente.
- El verificador contrasta las identidades y las extracciones, las tablas de búsqueda, las exclusiones y todos los fragmentos con sus líneas literales. La reutilización vectorial exige que coincidan el modelo, el archivo, el título, la clave y el contenido efectivo de cada unidad. Se vuelven a aplicar los permisos del catálogo actual.

## Ejecución local sobre una generación nueva

Desde la raíz del proyecto en PowerShell, usar un directorio privado nuevo fuera del repositorio. Se requieren el entorno local de FIAGA, el modelo vectorial instalado, los modelos de OCR, el espejo Z y el entorno PostgreSQL de inventario. El ejemplo supone LibreOffice con Python y UNO dentro de `conversion/tools/lo/program`. Para otra instalación suministrar `--program` al conversor.

```powershell
$base = 'D:/fiaga_corpus'
$work = 'D:/fiaga_proxima_carga'
$stage = "$work/corpus"
$run = './scripts/dev-python.ps1'

& $run scripts/wave2.py snapshot $stage --source $base
& $run -m pqrs_claro.wave2_archive --output "$work/archivo.sqlite"
& $run scripts/wave2.py ingest $stage
& $run scripts/wave2.py native $stage --workers 4
& $run scripts/wave2_convert.py --master "$base/corpus_master.sqlite" --archive "$work/archivo.sqlite" --directory "$work/conversion" --workers 4
& $run scripts/wave2_convert.py --master "$base/corpus_master.sqlite" --archive "$work/archivo.sqlite" --directory "$work/conversion" --only-failed
& $run scripts/wave2.py conversion $stage
& $run scripts/wave2.py classify $stage
& $run scripts/wave2.py p3 $stage
& $run scripts/wave2.py p4 $stage
```

El archivo `prioridad-p3.json` ordena las actas por tipo y vínculo identificado a proyecto o contrato. Para seleccionar el lote temático se suman los recuentos por tipo de `p3-stats.json` salvo el grupo `otros`. El corte se fija antes de empezar.

```powershell
$types = (Get-Content "$work/p3-stats.json" -Raw | ConvertFrom-Json).types
$count = ($types.PSObject.Properties | Where-Object Name -ne 'otros' | ForEach-Object { $_.Value.documents } | Measure-Object -Sum).Sum
& $run scripts/wave2_ocr.py --folder "$work/ocr" --corpus-dir $stage --workers 5 --threads 1 --retry-ink
& $run scripts/wave2_ocr.py --folder "$work/ocr_archivo" --corpus-dir $stage --collection oficios-pqrs-z-p2 --retry-ink
& $run scripts/wave2_ocr.py --folder "$work/ocr_archivo" --corpus-dir $stage --collection actas-z-p3 --priority "$work/prioridad-p3.json" --priority-only --limit $count --workers 4 --threads 1 --retry-ink
& $run scripts/wave2.py ocr $stage
& $run scripts/wave2.py ocr $stage --source "$work/ocr_archivo"
& $run scripts/wave2.py classify $stage
& $run scripts/wave2.py norm $stage
& $run scripts/wave2.py verify $stage
& $run scripts/wave2.py vectors $stage
```

Revisar el código de salida de cada paso antes de continuar. Para pausar el OCR, crear un archivo vacío llamado `STOP` en la carpeta de resultados y esperar al cierre. Retirar únicamente ese marcador para reanudar con la misma orden. El argumento `--status` permite consultar resultados. Las dos importaciones de OCR se pueden repetir. Los recuentos de cada operación quedan en su registro de consola y el último resumen se guarda en `ocr-stats.json`.

## Evaluación y activación

Correr `python -m scripts.wave2_eval` primero con `--corpus` apuntando al índice anterior y luego al candidato. Proporcionar en ambos casos la misma carpeta de fichas mediante `--previous` y un `--output` distinto. Añadir `--baseline` con el resultado anterior en la segunda corrida. Los argumentos `--audit` y `--pilot` apuntan a la evaluación tabular y al conjunto local de prueba. La comparación usa los mismos puntos 33 y 34, descarta ecos de la petición y distingue las coincidencias en fragmentos de las halladas al recorrer documentos completos. El ensayo con `scripts/replay_contract_tables.py` se ejecuta aparte, con la evidencia SECOP congelada y la matriz correspondiente. Un ensayo sobre dos puntos de una sola PQRS no mide la precisión general.

Comprobar que la generación previa siga intacta, que el catálogo, los textos, las tablas y las normas verifiquen correctamente y que los vectores carguen con estado `ready`. Revisar las diferencias del piloto. Activar solo la copia validada mediante `PQRS_CLARO_CORPUS_DIR` en la configuración local y reiniciar FIAGA cuando no haya operaciones en curso. Confirmar la generación con `/api/config`. Para volver a la anterior se restaura la ruta previa y se reinicia el servicio. Las modificaciones futuras se preparan en una copia nueva.
