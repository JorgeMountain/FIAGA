# Búsqueda por significado en el equipo local

El [buscador RA de FIAGA V2](busqueda-ra.md) combina BM25 y la localización de
artículos y ventanas de texto con búsqueda semántica en las fuentes autorizadas.
El canal de significado ayuda a localizar candidatos. El lector y el equipo deben
comprobar la autenticidad de la fuente y su aplicabilidad al caso.

Se utiliza `intfloat/multilingual-e5-small`, con 384 dimensiones, prefijos
`query:` / `passage:`, media de tokens y normalización. La inferencia ONNX se hace
en CPU. Tanto el modelo como los vectores permanecen en el equipo: la instalación
descarga archivos públicos del modelo y nunca envía documentos o consultas.

## Instalación y ejecución

Después de instalar las dependencias del proyecto, el modelo se descarga de forma
explícita, una sola vez:

```powershell
.\scripts\dev-python.ps1 -m pqrs_claro.source_semantic --download
```

No hay descargas al importar el módulo ni al buscar. La versión de los archivos
está fijada por revisión de Hugging Face, y la huella SHA-256 del ONNX se comprueba
antes de cargarlo. El archivo ONNX ocupa aproximadamente 118 MB; el resto de
archivos incluye el tokenizador. No se requiere GPU ni una API key nueva.

La aplicación usa `data/semantic` junto a su directorio de datos. Para preparar
un corpus congelado sin alterar expedientes:

```powershell
.\scripts\dev-python.ps1 -m pqrs_claro.source_semantic `
  --chunks output/audit-peticion-maquinas/chunks.json
```

`SemanticIndex.prepare(chunks)` completa la caché antes de recorrer los numerales.
RA solicita a `passage_vectors` las posiciones y los vectores de pasajes preparados.
Obtiene cada consulta de `query_vector` y calcula las coincidencias con FAISS.
La aplicación limita normalmente la inferencia a cuatro hilos de CPU y lotes de
ocho textos. La preparación explícita permite ajustar `--threads 8` en equipos
que dispongan de suficientes núcleos. Preparar decenas de miles de fragmentos por
primera vez puede tomar varios minutos; ese coste no se repite por pregunta.

### E5 en memoria durante las búsquedas

El servicio de búsqueda carga E5 en la primera consulta que requiere inferencia
y reutiliza esa sesión ONNX en los expedientes siguientes del mismo proceso.
El índice de texto y los vectores completos pueden servir a otro expediente con
las mismas fuentes autorizadas y sin soportes privados. Las consultas, su contexto
y los resultados pertenecen a una única ejecución. La preparación en segundo plano
tiene su propio ciclo de vida.

Antes de reutilizar la sesión, el servicio comprueba la ruta, la configuración
de hilos y las huellas del modelo y del tokenizador. Un fallo de carga o de
inferencia deja disponible la búsqueda léxica y genera un aviso. Si falló una
sesión cargada, se descarta. La siguiente búsqueda que necesite inferencia
intenta cargar el modelo local de nuevo. Cerrar el servicio libera la sesión.

## Persistencia y límites

Con E5 instalado, el trabajador de la biblioteca detecta fuentes recuperables
al arrancar y al cambiar el catálogo. Prepara en segundo plano documentos
nuevos, nuevas versiones y correcciones de OCR antes de que llegue una pregunta.
Una colección histórica entra en este proceso cuando está vinculada a un
expediente autorizado. El servicio vuelve a comprobar el ámbito y la vigencia
al buscar.

La cola se conserva en disco. El equipo dedica CPU local a la indexación mientras
la aplicación está abierta. La primera búsqueda puede encontrar una preparación
en curso, especialmente después de incorporar una colección grande. En ese caso
usa el índice léxico y los vectores ya disponibles, e informa la cobertura
semántica pendiente. El avance del trabajador se consulta en
`GET /api/library/semantic-preparation`.

- `data/semantic/models` contiene el modelo público.
- `data/semantic/embeddings.sqlite` contiene vectores y huellas, en una base
  independiente de los expedientes. La clave incorpora modelo, revisión,
  configuración y SHA-256 del título más texto original.
- La indexación guarda cada lote. Un reinicio reutiliza lo terminado; un cambio
  de contenido calcula únicamente los vectores nuevos. Cambiar una revisión
  humana no modifica el significado del texto original.
- Los lotes agrupan textos de longitud similar para reducir el relleno del
  tokenizador, conservando el contenido. E5 admite hasta 512 tokens por vector;
  el fragmento que recibe el evaluador conserva su cita completa.
- La caché puede contener otros expedientes, pero la matriz de puntuación se
  construye exclusivamente a partir de `eligible`. El índice nunca incorpora
  por su cuenta una colección o un documento no autorizado.
- Si falta el modelo o falla el canal, se expone `warning` y continúa la búsqueda
  por los demás canales. El canal no inventa candidatos para disimular el fallo.

## Reutilización de matrices y selección exacta

Dentro de una sesión, RA agrupa los vectores por canal y construye índices
`IndexFlatIP` de FAISS. Busca por producto interno exacto con vectores normalizados.
Amplía el corte si hay empates y aplica el orden físico de los pasajes autorizados.
La fusión combina hasta 48 posiciones semánticas y 48 léxicas por canal. Las citas
siempre proceden de las filas vigentes de la sesión.

`PQRS_CLARO_SEMANTIC_MATRIX_CACHE_MB` permite retener los índices de FAISS para
las demás consultas del escrito y para ámbitos compatibles cuando se ha completado
la cobertura. Acepta valores enteros de 0 a 1024 MiB y
por defecto usa 512 MiB. Se configura al arrancar en `.env.local` o en el entorno
del proceso, que tiene prioridad. El presupuesto cuenta los vectores y sus
posiciones. Con cero o si se supera el presupuesto se reconstruyen en cada consulta.
El modelo, los textos, las estructuras léxicas y los cálculos temporales necesitan
memoria adicional.

Cada trabajador de búsqueda configura FAISS con un hilo interno al iniciar su
primera búsqueda densa. El servicio reparte el presupuesto de matrices entre
hasta dos ámbitos, priorizando el más reciente. Si solo cabe una matriz,
el otro ámbito puede conservar los vectores y volver a montar FAISS.
La reutilización exige el mismo índice de pasajes, la clave de modelo
verificada y la revisión de la caché vectorial. Cada sesión valida de nuevo sus
permisos y las exclusiones del PDF. Las matrices parciales se liberan al terminar
la ejecución. Tras un reinicio se reconstruye FAISS con los vectores locales.
Véase la [operación de RA](busqueda-ra.md) para conocer los límites de la precarga.

### Completar la cola local

Con la cola inicializada y el modelo instalado, se puede dejar que FIAGA procese
el trabajo pendiente o añadir temporalmente trabajadores locales. Desde la raíz
del proyecto, por ejemplo, para tres trabajadores adicionales en Windows

```powershell
.\scripts\dev-python.ps1 -B scripts\prepare-semantic-pending.py --data-dir .\data --workers 3 --stop-file .\data\pausar-semantic.flag
```

El catálogo se abre en modo lectura. Solo se escriben estados de la cola y vectores
derivados. Cada trabajador reserva una fuente en SQLite y vuelve a comprobar su
versión y elegibilidad. El programa se detiene cuando no encuentra más trabajos
en cola. Otras instancias pueden seguir procesando fuentes reservadas.
El resumen muestra documentos y fragmentos. Para verificar el cierre, consulta
`GET /api/library/semantic-preparation` y revisa trabajos pendientes, errores y
fuentes sin texto por separado. Los vectores antiguos sin huella del tokenizador
se conservan bajo su propia clave.

Para limitar la prueba, añade `--jobs 20`. Crear el archivo indicado en
`--stop-file` solicita la parada entre lotes. Para reanudar, retira esa marca
y vuelve a ejecutar el comando. Más trabajadores aumentan el consumo de CPU
y memoria y pueden afectar a las consultas interactivas.

Las mediciones anteriores a RA se conservan en
[OPTIMIZACION_RAG.md](../historico/planes/OPTIMIZACION_RAG.md).

## Comprobaciones

```powershell
.\scripts\dev-python.ps1 -m pytest tests/test_source_semantic.py -q
```

Las pruebas cubren persistencia, cambios de contenido y modelo, aislamiento de
otros expedientes, reanudación tras interrupción y errores. Una prueba adicional,
ejecutada cuando está instalado el modelo, recupera una paráfrasis en español
sin términos discriminantes compartidos. Esta prueba nunca descarga el modelo.

Referencias técnicas: [ejemplo oficial de FastEmbed para E5-small](https://github.com/qdrant/fastembed#-dense-text-embeddings),
[informe de los autores de Multilingual E5](https://arxiv.org/abs/2402.05672),
[revisión del modelo utilizada](https://huggingface.co/intfloat/multilingual-e5-small/tree/614241f622f53c4eeff9890bdc4f31cfecc418b3).
