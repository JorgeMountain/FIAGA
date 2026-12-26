# FIAGA · Ola 4

## Alcance

La versión se construye en una copia del corpus de la [Ola 3B](OLA_3B.md). El inventario privado de procedencias se divide en lotes disjuntos por SHA-256. Se conservan los originales y las rutas alternativas. Una alerta de una ruta requiere revisar el archivo compartido. La prioridad se asigna por metadatos y señales de la PQRS. La lectura completa es una operación posterior.

El índice de Archivo general maneja situaciones distintas.

- Un original legible puede aportar pasajes dentro de sus permisos. OCR y documentos reparados conservan la marca de revisión.
- Un extracto parcial conserva campos con ubicación y procedencia. Los originales restringidos permanecen fuera del índice de texto. Se comprueba también que el original no sea el escrito de entrada del expediente.
- Un localizador ayuda a encontrar material pendiente. Una clave en el nombre del archivo no es un hecho acreditado. La búsqueda por claves exactas devuelve recuentos para la revisión y evita atribuir valores o fechas a partir del nombre.
- Una solicitud de transferencia entre proyectos requiere cotejar su ejecución y el destinatario. Los giros solo se consideran acreditados con sus soportes. La consulta usa los documentos locales y las constancias de SECOP disponibles.

Los recuentos y desgloses de las matrices se muestran al preparar la petición. Se conserva el alcance de cada expediente. Las pruebas con una séptima colección se ejecutan en una copia temporal. La actualización del servicio no recalcula textos ni altera anexos ya almacenados.

## Reproducción del piloto local

Usar un directorio privado nuevo. El piloto requiere los documentos locales, el inventario de la Ola 2, la auditoría 3B, la versión anterior, la medición congelada, el modelo de vectores descargado y los lectores de Office y OCR. Los comandos parten de la raíz del proyecto en PowerShell. Revisar cada resultado antes de continuar. Un fallo de integridad exige corregir la copia y repetir la etapa afectada.

```powershell
$py = './scripts/dev-python.ps1'
$base = 'D:/fiaga_ola3b'
$work = 'D:/fiaga_ola4_reproduccion'
$corpus = "$work/corpus"
$inventory = 'D:/fiaga_ola2/archivo.sqlite'
$lo = 'D:/fiaga_ola2/conversion/tools/lo/program'
$test = 'tmp/fiaga-verificacion-real/ia507-d7381fe1'
& $py scripts/wave2.py snapshot $corpus --source "$base/corpus"
& $py -m scripts.wave4_targets --corpus "$base/corpus" --baseline "$base/metrics/final" --previous $test --output "$work/targets.json"
& $py -m scripts.wave4_inventory select --folder $work --source "$base/audit_post/archivo.sqlite"
Copy-Item -LiteralPath "$work/inventory/lots/02_proyectos.json" -Destination "$work/follow.json"
& $py -m scripts.wave4_batch both $corpus --inventory $inventory
& $py -m scripts.wave4_follow $corpus --selection "$work/follow.json" --inventory $inventory --program $lo
```

El lector de DOCX verifica la integridad del cuerpo ZIP y la estructura XML antes de recuperar texto. El OCR prioriza PDF vinculados y grupos breves. Los límites por tiempo pueden cambiar la cantidad de páginas entre equipos. Las colas originales documentan los tres pases.

```powershell
& $py -m scripts.wave4_inventory ocr --folder $work
& $py -m scripts.wave4_inventory extend --folder $work --label extra
& $py -m scripts.wave4_inventory extend --folder $work --label second
& $py -m scripts.wave4_inventory recover --folder $work
& $py -m scripts.wave4_follow $corpus --ocr
& $py -m scripts.wave4_recover $base "$work/recovery"
& $py -m scripts.wave4_recover $work "$work/extra" --batch
& $py -m scripts.wave4_recover $work "$work/upgrades" --upgrades
& $py -m scripts.wave4_recover $work "$work/pilot_extra" --pilot-extra
& $py -m scripts.wave4_install $corpus
```

El instalador revisa las huellas del original y del extracto. Ante un localizador que se pudo mejorar, prevalece el extracto con datos. Los 1.070 pendientes se validan contra el manifiesto de la generación anterior. Los cambios en un archivo o en sus permisos invalidan su reutilización.

## Controles de publicación

```powershell
& $py -m scripts.wave3_dossiers $corpus
& $py -m pqrs_claro.sap_index $corpus
& $py -m scripts.wave4_hints $corpus "$work/inventory/locators.sqlite"
& $py -m scripts.wave4_verify $corpus --output "$work/derived-4.json"
& $py scripts/wave2.py verify $corpus
& $py scripts/wave2.py vectors $corpus
& $py -m scripts.wave3b_audit --corpus $corpus --reuse "$base/audit" --output "$work/audit_post"
& $py -m scripts.financial_eval --corpus $corpus --previous $test --output "$work/metrics/final" --stage initial
& $py -m scripts.financial_eval --corpus $corpus --previous $test --output "$work/metrics/final" --stage local --baseline "$base/metrics/final"
```

Comprobar que la normativa coincide con la generación anterior, que todas las bases superan la verificación de SQLite y que las referencias se construyeron sobre la misma versión. Revisar por separado variaciones de contenido, primera ejecución y mediana de tres ejecuciones por petición. El piloto controla las citas, los párrafos previos y los anexos. La medición local excluye la precarga, las llamadas externas, la generación remota y el empaquetado posterior de anexos.

Para activar una generación verificada, sustituir únicamente el valor de `PQRS_CLARO_CORPUS_DIR` en la configuración local con el servicio inactivo y reiniciarlo con su puerto habitual. Comprobar el recorrido y el estado del índice en `/api/config`. Para revertir, restablecer la ruta anterior y reiniciar. Conservar los directorios de extractos de todas las generaciones utilizadas.
