# Consulta automática de SECOP II en FIAGA

Al preparar o recalcular una respuesta, FIAGA evalúa cada petición. Si requiere contrastar información contractual pública, inicia la consulta en paralelo con la recuperación local. Una petición puede obtener su primera constancia aunque el expediente aún no tenga documentos locales. No hace falta pulsar un botón para activar la búsqueda.

## Qué ocurre al preparar una respuesta

| Situación | Comportamiento |
| --- | --- |
| La petición cita un ID oficial de contrato | Consulta por ID y exige una coincidencia inequívoca. |
| Pide contrastar un contrato con referencia o datos parciales | Busca candidatos y examina las fuentes locales. Una referencia o un proceso de adquisición por sí solos no acreditan qué contrato debe citarse. |
| Solo aparece un pedido interno | Busca el vínculo en los soportes locales. Si encuentra la correspondencia con un ID, consulta en ese momento. No mezcla filas contiguas de una matriz. |
| La consulta es normativa general o exclusivamente privada | Continúa con la búsqueda local. |
| El lector detecta un requisito pendiente y una pista documentada | Puede hacer una búsqueda adicional y conserva las citas válidas de la primera lectura. Si dos contratos compiten por una referencia, retira las constancias provisionales ambiguas. |
| Se recalcula un único punto | Consulta SECOP II para ese punto si corresponde. Abrir el expediente, desplegar una constancia o ver el avance no inicia consultas. |

Cada nueva preparación pertinente vuelve a consultar en línea, incluso el mismo día. Dentro de una preparación se comparte una operación por ID o por referencia y ámbito equivalentes. Los diez candidatos de una búsqueda por texto solo sirven para identificar registros individuales.

## Inventarios de la Universidad de Antioquia

Para un listado institucional con periodo identificable, FIAGA filtra por el NIT 890980040 en los campos de contratante y proveedor. Divide las firmas por año y consulta por separado los contratos anteriores o sin fecha de firma cuyas fechas de ejecución se cruzan con el periodo, si el alcance lo requiere. Ante un corte por radicación, usa la fecha de recepción registrada. Si solo consta la fecha del escrito, señala el corte como provisional.

La consulta ordena las filas por ID, recorre páginas de 150 fichas y contrasta el recuento, los ID distintos y la última actualización antes y después de la lectura. Cuenta cada contrato una sola vez. Si los resultados cambian, se interrumpe la paginación o se alcanza el límite de 80 páginas, muestra la cobertura incompleta. Si expira el plazo global, la preparación deja la consulta pendiente.

### Segunda lectura automática con IA

En listados interadministrativos, la marca del tipo de contrato o de la justificación define la selección inicial. Con el lector de IA de FIAGA se revisan **todas las fichas**, incluidas las seleccionadas inicialmente. Las peticiones que comparten filtro, fechas y alcance de consulta reutilizan una sola revisión en esa preparación. Cada una recibe un inventario según las figuras solicitadas. En una petición con el Bloque C, el subtotal interadministrativo y la tabla ampliada pueden diferir. No deben sumarse entre sí.

1. FIAGA cruza el portafolio de cada contrato con [Procesos de contratación](https://www.datos.gov.co/d/p6dx-8zbt). Exige coincidencia del aviso, la entidad compradora y, cuando consta, el contrato. Un título común a varias adjudicaciones sin ID de contrato específico no acredita su inclusión.
2. El lector recibe lotes de hasta 28 fichas y cuatro llamadas simultáneas como máximo. Examina objeto, modalidad, tipo, justificación, referencia, título del procedimiento, contraparte y fechas. Las identidades de los supervisores, las cuentas, el texto de la PQRS y los documentos privados quedan fuera de estos lotes. El modelo indica la figura y el campo que la respalda. FIAGA comprueba el vínculo con la ficha, extrae la cita y calcula los importes con aritmética decimal.
3. Para casos dudosos se buscan identificadores literales de contrato en las colecciones autorizadas del corpus unificado. La búsqueda exige el mismo expediente o un documento compartido permitido, un único ID contractual, lectura nativa y original verificado. Una coincidencia permite orientar el cotejo. Una contradicción detectada puede frenar una inclusión. Los extractos locales no se copian en el Excel.
4. Las filas omitidas, duplicadas o inválidas del modelo se vuelven a solicitar una vez. Si la lectura falla, quedan pendientes y no aumentan los importes. Un lector sin capacidad de clasificación conserva el inventario inicial y la pestaña «Por clasificar».

La hoja **Revisión IA** reúne todos los ID, su decisión, el campo de respaldo, la cita disponible y el motivo o pendiente. Solo las incluidas se computan en el inventario y el resumen anual. La clasificación es preliminar y la aprobación sigue sujeta a la evidencia faltante. Cada libro se descarga desde su expediente y se comprueba la huella SHA-256 del inventario.

Si se solicitan nombres, el Excel distingue al supervisor de la entidad compradora, su ordenador del gasto y el representante legal publicado. Coincidir en una ficha no acredita quién suscribió la minuta. Los nombres se incorporan por función, sin números de identificación personal, cuentas ni datos de contacto. Cuando se comparte el inventario entre puntos, basta que uno solicite los nombres.

La redacción parcial utiliza hechos respaldados por la constancia, marca los pendientes y mantiene la revisión antes de aprobar. Los importes son los publicados al consultar. Para establecer los giros de la Universidad se necesitan soportes de tesorería. Las fechas de inicio y fin por sí solas tampoco acreditan ejecución efectiva durante todo el intervalo.

## Cómo interpretar Fuentes y Redacción

En **SECOP II · Consulta automática** se puede abrir el detalle de la petición y ver el motivo, la referencia, la hora de Bogotá, la duración, si hubo envío y el enlace disponible.

- **ID verificado** permite consultar la constancia incorporada al expediente y su versión. Se sigue comprobando qué afirmaciones respalda.
- **Evidencia incompleta** indica que la ficha omite un dato pedido o que falta acreditar la respuesta con esa ficha.
- **Contrato por identificar** muestra posibles coincidencias. Solo una identidad acreditada habilita el uso de la constancia. La opción de precisar el ID es complementaria.
- **Sin coincidencias** describe la búsqueda realizada. Puede haber documentos pertinentes en otras fuentes.
- **Faltan datos para consultar** indica que se detectó la necesidad, pero faltan términos contractuales utilizables.
- **Servicio no disponible**, **servicio en pausa** y los estados de tiempo agotado dejan abierta la verificación. La siguiente preparación pertinente vuelve a evaluar la necesidad.

Una consulta pendiente permite avanzar con las demás peticiones. Si cambia el contenido oficial, FIAGA crea una versión de la constancia y puede actualizar el texto generado. Conserva el texto editado o aprobado por una persona y señala los cambios para revisión. Una respuesta que llega después del plazo no modifica el borrador.

## Cobertura y tratamiento de los datos

La fuente principal es [SECOP II · Contratos Electrónicos](https://www.datos.gov.co/Gastos-Gubernamentales/SECOP-II-Contratos-Electr-nicos/jbjy-vk9h) de Colombia Compra Eficiente. FIAGA contrasta los campos publicados de identidad, objeto, partes, estado, valor y fechas. Para reconstruir el historial de otrosíes, prórrogas, suspensiones y reinicios hay que contrastar los documentos del contrato con la fecha de corte. Esta integración no cubre SECOP I ni consulta por separado los conjuntos de adiciones y modificaciones.

La consulta automática usa identificadores o términos contractuales acotados. Se depuran correos, teléfonos e identificaciones antes de extraer referencias. El texto íntegro de la solicitud y las instrucciones generadas por el modelo quedan fuera de la consulta automática. La búsqueda manual envía los términos que se escriban en ella.

Los resultados de red se procesan en una base SQLite en memoria durante la preparación. El expediente conserva el seguimiento y los datos mínimos de las coincidencias. Las constancias verificadas se guardan por lote al finalizar la lectura del catálogo, después de comprobar el expediente, su versión y las colecciones autorizadas. Una constancia idéntica conserva su versión.

## Configuración y diagnóstico

El servidor funciona sin token. Para usar un [token de aplicación de Socrata](https://dev.socrata.com/docs/app-tokens.html), establezca `PQRS_CLARO_SOCRATA_APP_TOKEN` en el entorno del servidor o en `.env.local` y reinicie FIAGA. El valor se transmite mediante `X-App-Token` por HTTPS al portal oficial. Mantenga el archivo local fuera del control de versiones.

La consulta inicial de contratos dispone de **9 segundos** desde su detección, incluida la cola y los reintentos. El proceso de FIAGA admite dos llamadas simultáneas al portal entre búsquedas automáticas y manuales. Se respeta `Retry-After` y se hace una pausa breve tras fallos repetidos. Una referencia descubierta más tarde inicia su propio plazo. La segunda etapa dispone de hasta 12 segundos adicionales para recuperar los procesos, en lotes de 100 portafolios. La lectura del modelo tiene su propio tiempo de ejecución. El cotejo local espera hasta 2 segundos. En el seguimiento, `duration_ms` mide la consulta inicial y `review_ms` la segunda etapa.

Para medir el piloto, registre por separado el tiempo hasta el primer resultado local (`first_local_ms`), el primer borrador generado (`draft_ms`) y cada operación externa (`duration_ms`). Los valores ausentes indican que la etapa no se midió en esa preparación. Agrupe por `operation_id` para distinguir peticiones atendidas de operaciones compartidas y sume los intentos HTTP una sola vez por operación. Consulte la [rúbrica de evaluación del RAG](../evaluaciones/BENCHMARK_RAG.md).

## Inventario para entrega

El [gestor de anexos](../flujos/GESTOR_ANEXOS.md) utiliza la constancia verificada para generar un Excel con los registros incluidos, el resumen anual y las advertencias de alcance. La hoja de revisión de decisiones y las fichas descartadas o por clasificar permanecen en el archivo interno de Fuentes.
