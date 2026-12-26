# Biblioteca de fuentes de FIAGA

[Índice de documentación](../README.md) · [Práctica con fuentes ficticias](../desarrollo/AULA_ABIERTA.md)

Abre **Recursos → Biblioteca de fuentes** (`/?view=library`). En un clon nuevo la biblioteca puede estar vacía. Usa **Agregar fuente** para cargar un documento compartido. Para consultar las solicitudes, vuelve a **Expedientes** (`/#expedientes`).

Desde la biblioteca puedes realizar estas tareas.

- Buscar documentos compartidos por título, archivo, radicado incluido en el nombre, procedencia o nombre de colección. Esta búsqueda filtra el catálogo; no es búsqueda semántica dentro del contenido.
- Filtrar por tema, dependencia emisora, período, tipo y estado de extracción, y recorrer los resultados con paginación. La opción **Sin registrar** permite encontrar versiones que todavía carecen de una etiqueta.
- Desde **Ver documento → Editar etiquetas**, corregir los temas, la dependencia que emitió la fuente y el período de la versión consultada. Los campos sin evidencia pueden dejarse vacíos. La dependencia encargada de tramitar la petición se determina en el expediente.
- Consultar texto extraído por página/sección y abrir el original.
- Consultar versiones anteriores y cargar nuevas versiones de normas, respuestas y anexos históricos, conservando el original y la colección de procedencia.
- Cargar PDF, DOCX, TXT e imágenes mediante el servicio existente. Los duplicados exactos se reutilizan dentro del mismo alcance y tipo. La carga no certifica el contenido ni aprueba respuestas.

La biblioteca muestra las colecciones que se hayan importado en esa instalación, incluidas las de ONMAN y [Drive](../integraciones/DRIVE.md) cuando existan. Los soportes privados permanecen en sus expedientes. Los documentos de Drive se incorporan por lotes. El alcance de búsqueda depende de las colecciones autorizadas para cada petición. Ver un documento en el catálogo no acredita que responda a una solicitud.

## Recepción y archivo histórico

En el catálogo migrado, una PQRS nueva empieza con seis colecciones. Las actas de los dos consejos y los actos individuales seleccionados de los consejos y Rectoría se consultan bajo demanda. Si la petición requiere uno de esos documentos, abre **Fuentes de consulta** en el expediente, marca el archivo del organismo, guarda la selección y vuelve a buscar. FIAGA respeta esa selección al reabrir el caso o reintentar su recepción.

En el recorrido de revisión administrativa, el administrador cambia el alcance durante la etapa de revisión. En los expedientes existentes al adoptar la partición, la colección original y sus archivos se conceden o retiran juntos. Así se mantiene el acceso que tenían las citas y corridas históricas. Los documentos conservan su identificador y la apertura del original sigue sujeta a los permisos del expediente.

Las copias redundantes y extracciones inutilizables aprobadas se identifican con `archive_only`. Para ofrecer nuevamente una de esas extracciones como evidencia, revisa la copia o el OCR y restituye su categoría. Una posible sustitución normativa requiere revisión de la edición, del acto sucesor y de su alcance antes de registrar `superseded`.

La migración del catálogo de diciembre de 2026 se administra con `scripts/adopt_catalog_archive.py`. Las operaciones `apply`, `verify` y `rollback` reciben `--database`, `--cases-database`, `--backup` y `--manifest`. El respaldo debe ser una copia anterior restaurable y el CSV debe coincidir con la huella incorporada al script. Conserva ambos fuera de Git. La aplicación se detiene durante la migración o la reversión. El script contrasta el alcance, la visibilidad histórica y el estado del catálogo antes de confirmar la transacción.

La reversión automática admite que hayan terminado los trabajos léxicos de las fuentes migradas. Si entraron expedientes o cambiaron permisos o datos documentales después de aplicar el lote, exige conciliación. En ese caso se deben preservar esas altas, revocaciones y corridas al planificar la inversión.

Las etiquetas organizan el catálogo. La [configuración de recuperación](../../src/pqrs_claro/config.py) en modo `auto` elige el [corpus unificado](BUSQUEDA_VECTORIAL.md) si está disponible y el [buscador RA](busqueda-ra.md) en caso contrario. El piloto histórico de búsqueda sectorial (`piloto/biblioteca-sectorial-fiaga`) probaba primero un subconjunto por tema, emisor y período.

## Cobertura temporal de una edición

Al revisar una versión de una norma, `validity_from` y `validity_until` delimitan las fechas que acredita esa edición completa, inclusive. Una compilación puede incluir reformas y concordancias publicadas años después del acto principal. Para ampliar el intervalo hacia el pasado hace falta evidencia que cubra también esos pasajes.

Si la única fecha acreditada para la edición completa es su corte de actualización, registra ese día en ambos límites. Por ejemplo, para una compilación certificada el 30 de junio de 2026, ambos campos quedan en `2026-06-30`. Una consulta histórica todavía puede recuperar la fuente y mostrar sus citas. El administrador verá el pendiente de vigencia para las fechas que requieran comprobación adicional. Si falta la certificación de la edición, conserva `unknown`.

## Operación y conservación

El [arranque de FIAGA](../instalacion/INICIO.md) ejecuta la interfaz y la API en un solo proceso (`pqrs_claro.unified_app`). Usa el puerto `8772` y la carpeta `data/` de forma predeterminada. Si ya hay una instancia en el puerto elegido, el lanzador comprueba la existente. Para practicar con una biblioteca independiente, elige otro puerto y otro directorio de datos.

La interfaz está en `src/pqrs_claro/static/recorrido/`. El clon incluye los recursos de inicio en `src/pqrs_claro/static/demo/`. En instalaciones anteriores, [el servidor](../../src/pqrs_claro/recorrido_ui.py) puede reutilizar la demo de `output/ux-peticiones-20260910/` si allí existen `data.json` y la carpeta `files/`. No hace falta copiar esa carpeta para instalar FIAGA.

Si el servicio no está disponible, el panel muestra un error con reintento. No sustituye la biblioteca real por resultados de demostración.

Al confirmar la identificación, FIAGA inicia la [preparación automática](../flujos/PREPARACION_AUTOMATICA.md). Agregar un documento a la biblioteca compartida fuera de un expediente solo guarda la fuente. La revisión y la aprobación del oficio se hacen en el expediente. Tras aprobarlo, se puede descargar el Word, el PDF si está disponible y el [paquete con anexos](../flujos/GESTOR_ANEXOS.md) cuando corresponda.

## Validación histórica de la biblioteca

Se probaron los contratos de carga compartida, duplicado, versiones, conservación del original, alcance privado y errores de conexión. Una norma importada conserva su colección al agregar una versión. En navegador se cargaron fuentes ficticias exclusivamente en la copia QA, se consultaron ambas versiones, se probaron filtros y se comprobó el panel a 320, 768, 1024 y 1440 píxeles. La comprobación en 8772 utilizó lecturas de los documentos reales.

Las copias de trabajo de aquella validación se guardaron fuera de Git en `output/qa/library-recorrido-20260910/`.
