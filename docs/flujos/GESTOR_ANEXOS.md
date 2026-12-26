# Anexos de la respuesta en FIAGA

FIAGA propone los archivos al preparar cada punto. El administrador puede abrirlos, quitar una propuesta, elegir otros soportes disponibles y revisar el oficio antes de aprobar. La selección actualiza las llamadas «Ver anexo…» y el listado final con nombre de archivo y punto. Un mismo original usado en dos puntos se incluye una sola vez.

## Dónde revisar

- En **Borrador** y **Oficio**, abre **Anexos**. Descarga cada propuesta para cotejarla y guarda los cambios del documento. Si editas una respuesta, comprueba la nueva versión de su cuadro o informe.
- En la **revisión inicial** o la **revisión final** de la bolsa, elige los documentos y pulsa **Guardar anexos**. Puedes guardar una selección vacía. Las aportaciones de los tramitadores se ofrecen para elección individual tras la integración.
- Si una corrección deja sin respaldo un anexo seleccionado, FIAGA lo retira de la selección y pide revisarla. Si ves **Confirmar y guardar anexos**, guarda la selección vigente, incluso si has decidido dejarla vacía.
- Después de aprobar, utiliza **Descargar paquete con anexos**. En la bolsa, el ZIP incluye el oficio Word, su PDF si hay conversión disponible y la carpeta `anexos/` numerada. El editor de oficios conserva su flujo de generación con Word y PDF. Con una selección vacía, la bolsa mantiene la descarga del oficio por separado.

## Qué se prepara

| Solicitud | Propuesta | Comprobación pendiente del revisor |
| --- | --- | --- |
| Copia de un documento identificado | Original citado o coincidencia por número y encabezado entre los documentos del propio expediente. | Confirmar versión y alcance. Varias coincidencias requieren una elección. FIAGA no expide certificaciones. |
| Listado o consolidado contractual con inventario comprobado de SECOP II | Excel con inventario, resumen anual y alcance. Solo incluye las fichas aceptadas para ese inventario. | Revisar el período, los campos ausentes y la diferencia entre valor publicado y pago efectivo. |
| Listado contractual con [matriz institucional verificable](../rag/CONSULTAS_TABULARES.md) | Libro separado con subtotales por año y contraparte, detalle, filas pendientes y contraste por ID con SECOP II cuando está disponible. | Cotejar diferencias con los originales, comprobar cobertura y verificar los giros con tesorería. Evitar sumar inventarios superpuestos. |
| Tabla o matriz | Excel con el contenido respaldado por punto, tema y referencias, más una hoja de evidencias. | Verificar que la estructura y las columnas satisfacen el pedido concreto. |
| Desglose presupuestal | Excel con las menciones monetarias literales y su ubicación. | Verificar unidad, período y concepto. Los importes no se suman automáticamente. |
| Informe comparativo | Word con los párrafos respaldados, sus citas y los pasajes de soporte. | Verificar que se cubren todos los elementos que se pide comparar. |
| Soporte aportado por otra dependencia | Archivo original recibido en la bolsa. | Se incorpora solo por selección manual. |

**El Excel de Fuentes es de trabajo.** Puede incluir la hoja «Revisión IA» o «Por clasificar». El gestor crea una versión para entregar a partir de la constancia verificada. Antes de adjuntarla revisa las brechas que se indican en la tercera hoja. Si dos puntos tienen distinto alcance, sus recuentos pueden compartir contratos y no deben sumarse.

## Límites y controles

La detección del formato usa reglas en español y las peticiones identificadas. La generación se apoya en las citas del borrador y en la clasificación SECOP ya disponible. Abrir o descargar un anexo no dispara una nueva consulta a SECOP ni al modelo de IA.

Hay un máximo conjunto de 20 archivos y 200 MiB. El servidor deriva las opciones desde el expediente y verifica contenido, acceso e identidad de los archivos. Los resultados inciertos requieren revisión. Un archivo cambiado puede impedir la preparación del paquete. Un borrador anterior conserva el texto que se guardó, por lo que conviene revisar referencias antiguas a hojas de trabajo antes de aprobarlo.

Guardar o descargar el paquete no envía la respuesta, no sustituye la revisión de su contenido y no cierra los faltantes de la PQRS.
