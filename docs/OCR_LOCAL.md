# Lectura local de peticiones, anexos y lotes

| Flujo | Motor predeterminado | Cuándo se utiliza |
| --- | --- | --- |
| PQRS, preanálisis, identificación y pool | PaddleOCR PP-OCRv6 Small mediante RapidOCR | Cuando la capa de texto del PDF falta o es insuficiente |
| Biblioteca y reextracción | Indra Tiny | PDF escaneados e imágenes PNG/JPG/JPEG |
| Corpus | Indra Tiny | Al ejecutar el comando `ocr` para PDF pendientes o parciales |

Los motores ejecutan la transcripción en CPU. El OCR se inicia bajo demanda, reutiliza el
proceso y elimina el PNG temporal de cada página. El tiempo máximo de espera es de 45 s
para iniciar el motor y de 45 s por lectura. El OCR local funciona sin clave y sin enviar
imágenes a servicios externos. Las etapas posteriores de análisis y redacción pueden
enviar texto al proveedor configurado.

## Instalación y comprobación

Ejecuta `.\scripts\setup.ps1` desde la carpeta de FIAGA y reinicia la aplicación tras
actualizarla. RapidOCR 3.10.1 incluye los modelos Small. El instalador comprueba los
archivos de PaddleOCR y reinstala RapidOCR si es necesario. Comprueba los ocho archivos
de Indra Tiny en `.runtime/ocr/indra-tiny` y descarga de Hugging Face los que falten o
estén dañados. FIAGA verifica las huellas SHA-256 antes de cargar los
modelos. Si algo falla, informa del error sin cambiar a un OCR remoto.

Para verificar ambos motores sin descargar o para reparar los archivos de Indra Tiny, respectivamente,
ejecuta el comando correspondiente.

```powershell
.\scripts\dev-python.ps1 -m pqrs_claro.ocr_models
.\scripts\dev-python.ps1 -m pqrs_claro.ocr_models --download
```

Las nuevas fuentes PNG/JPG/JPEG cargadas en `SourceLibrary.add` utilizan el mismo
proveedor OCR configurado para la biblioteca. Se decodifica el formato real, se normaliza
un PNG temporal y se conserva una sola sección. Una carga sin motor OCR o sin texto
suficiente devuelve un error claro y revierte el alta, sin registrar texto ficticio.

## Estados y trazabilidad

- `ready` indica que terminó la lectura técnica de todas las páginas, incluidas las páginas leídas
  por OCR. No significa que una persona haya aprobado la transcripción o su contenido.
- `partial` indica que hay texto consultable, pero quedaron páginas sin completar.
- `pending` en la biblioteca y `needs_ocr` en la cola del corpus indican que falta texto consultable.
- Toda página OCR conserva `method=ocr` y `needs_review=true`, aun si el documento queda
  en `ready`. Las cifras, nombres, correos y tablas deben cotejarse con el original cuando
  sean relevantes para una respuesta.

Una salida vacía, solo con puntuación o con marcadores como `[ILEGIBLE]` o
`[PÁGINA EN BLANCO]` no acredita una lectura. En PQRS se informa de la página que
falló. Una hoja completamente blanca puede conservar su lugar entre páginas útiles.
Un PDF sin contenido legible no pasa a identificación.

La reextracción conserva los bytes y SHA-256 del original, la numeración de páginas y el
texto nativo ya extraído. Solo procesa páginas vacías o marcadas para revisión. Cuando una
página ya contiene texto, ese texto permanece literalmente al inicio y se agregan líneas
OCR que no aparecen en él; el resultado de esa página requiere cotejo porque puede tener
redundancias o un orden de lectura distinto del diseño visual.

La lectura adicional no modifica `review_status`, `reviewed_by`, `verification_status`,
las decisiones sobre respuestas ni `source_reviews`. Registra `extraction_revision`,
motor/idioma, fecha, acciones y páginas pendientes. El estado actual de las fuentes cambia
para que los análisis que dependían de la extracción anterior puedan identificarse como
desactualizados.

## Reextraer una biblioteca existente

Inventario, sin escritura en la biblioteca:

```powershell
.\scripts\dev-python.ps1 scripts/reextract_sources.py inventory
```

Preparar una propuesta completa, sin aplicar cambios en SQLite:

```powershell
.\scripts\dev-python.ps1 scripts/reextract_sources.py prepare `
  --plan output/ocr-local/propuesta.json
```

El alcance predeterminado son los PDF pendientes o parciales de las colecciones
`onman-20260907` y `drive-pqrs-fuentes`. Se puede limitar con `--collection` y `--source-id`,
repitiendo las opciones. `prepare` acepta `--engine indra` (predeterminado), `--engine paddle`
o `--engine windows`. Con Windows OCR se necesita WinRT y se puede seleccionar otro
idioma instalado mediante `--language`. Usa `--resume` con el mismo motor para continuar
una propuesta interrumpida. Si una fuente cambió, se vuelve a procesar.

Para imágenes PNG/JPG/JPEG, usar `--kind images` tanto en inventario como al preparar:

```powershell
.\scripts\dev-python.ps1 scripts/reextract_sources.py prepare --kind images `
  --plan output/ocr-local/propuesta-imagenes.json
```

Cada imagen de un solo fotograma genera la sección 1; conserva `location_kind=section`
y actualiza `page_count=1` como dato derivado del original validado. Los píxeles se
normalizan temporalmente a PNG, con la orientación EXIF, fondo blanco y un máximo de
3200 píxeles por lado (o el límite menor del motor). El original PNG/JPEG y su SHA no
cambian. Si OCR falla, la sección queda pendiente, sin interpretar una imagen como vacía.
El aplicador no permite extender páginas de un PDF usando esta excepción para imágenes.

El umbral mínimo de caracteres detecta salidas vacías, pero no demuestra fidelidad en
escritura manuscrita, fórmulas ni tablas. Antes de aplicar un lote debe cotejarse una muestra
y cualquier transcripción evidentemente deformada. Una salida descartada por cotejo se
conserva solo en el registro de auditoría; su sección mantiene el texto previo y el estado
pendiente, sin convertir caracteres espurios en una fuente consultable.

La propuesta registra las páginas completas y las acciones por página. Se guarda al
terminar cada documento para permitir la recuperación tras una interrupción. Antes de
aplicarla, revisar `source_errors`, `page_events` y `pending_pages`; una extracción vacía
no se interpreta como prueba de inexistencia del documento.

Aplicación explícita de la propuesta revisada:

```powershell
.\scripts\dev-python.ps1 scripts/reextract_sources.py apply `
  --plan output/ocr-local/propuesta.json `
  --backup output/ocr-local/biblioteca-antes.sqlite
```

El respaldo SQLite debe ser nuevo. La aplicación usa una transacción y verifica el
SHA-256 de cada original y la huella del estado previo de cada fuente. Rechaza propuestas
obsoletas, fuera de alcance o que modifiquen campos ajenos a la extracción. La copia previa
conserva la extracción anterior y sus metadatos; los originales siguen en `data/library`.

## Comprobar y reparar el corpus

Usa las rutas de la misma pareja de bases del corpus. El siguiente ejemplo supone que
ambas están en `D:\fiaga_corpus`. La verificación informa si hay documentos `ready`
con páginas OCR sin texto útil.

```powershell
$master = 'D:\fiaga_corpus\corpus_master.sqlite'
$texto = 'D:\fiaga_corpus\corpus_text.sqlite'
.\scripts\dev-python.ps1 -m pqrs_claro.corpus_text --master-db $master --text-db $texto verify
```

Los comandos de lectura **actualizan ambas bases**. Guarda una copia antes de ejecutarlos.
El primero reintenta exclusivamente los casos históricos detectados en `ready`. El
segundo procesa la cola habitual, incluidos los que continúan pendientes tras el reintento.

```powershell
.\scripts\dev-python.ps1 -m pqrs_claro.corpus_text --master-db $master --text-db $texto ocr --retry-empty --limit 20
.\scripts\dev-python.ps1 -m pqrs_claro.corpus_text --master-db $master --text-db $texto ocr --engine indra --limit 20 --max-pages-per-doc 20 --dpi 160
```

Los lotes procesan por defecto las líneas `normative` y `documental`, excluyen
`restricted_pii` y comprueban el SHA-256 de cada PDF. Se puede acotar el alcance con
`--collection` o elegir `--engine paddle`. La cola conserva las lecturas útiles y
reanuda las páginas restantes en el siguiente lote. Revisa `pages_failed`, `partial`,
`needs_ocr` y `error` en el resultado. Vuelve a ejecutar `verify` al terminar.

## Referencias técnicas

- [PaddleOCR PP-OCRv6 Small](https://huggingface.co/PaddlePaddle/PP-OCRv6_small_rec) y [RapidOCR](https://github.com/RapidAI/RapidOCR).
- [Indra](https://github.com/datalab-to/indra) y [pesos de la variante Tiny](https://huggingface.co/datalab-to/indra-tiny).

- [Motor OCR de Windows](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr.ocrengine).
- [Operaciones asíncronas de PyWinRT](https://pywinrt.readthedocs.io/en/stable/types.html).
