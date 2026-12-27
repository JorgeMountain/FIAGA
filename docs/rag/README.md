# Recuperación documental y evidencia

FIAGA busca pasajes para cada petición y conserva su procedencia para que una persona pueda cotejar la respuesta. Este proceso de recuperación y generación asistida se conoce como **RAG**. Antes de estudiar un resultado, identifica el [buscador activo](../arquitectura/ARQUITECTURA.md#cómo-identificar-el-buscador-activo) y las colecciones disponibles en el expediente.

## Seguir una cita

1. **Alcance.** Revisa la [biblioteca](BIBLIOTECA_RECORRIDO.md), la [preparación del índice](PREPARACION_BIBLIOTECA.md), los [antecedentes](HISTORICOS.md) y el [contexto del escrito](CONTEXTO_ORIGINAL_PQRS.md).
2. **Búsqueda.** El motor de biblioteca utiliza [RA](busqueda-ra.md) y puede usar [búsqueda semántica local](busqueda-semantica-local.md). El corpus preparado añade [vectores](BUSQUEDA_VECTORIAL.md) y [consultas de tablas](CONSULTAS_TABULARES.md).
3. **Selección.** Contrasta la [continuidad de los documentos](RECUPERACION_GENERAL_CONTEXTO.md) y la [cobertura de cada inciso](RAG_COBERTURA_GENERAL.md).
4. **Verificación.** Comprueba la [ubicación literal](CITAS_POR_UBICACION.md), el [estado de la fuente](COMPROBACIONES.md) y la [suficiencia de la respuesta](SUFICIENCIA.md). Revisa qué [unidades de información](UNIDADES_RESPUESTA_RAG.md) llegaron al borrador.
5. **Decisión.** Si falta una prueba o un anexo, consulta los [criterios documentales](criterios/README.md) y el [flujo de trámites](../flujos/EXPEDIENTE.md).

Para reproducir un problema sin documentos reales, empieza por el [banco de pruebas ficticio](../evaluaciones/BENCHMARK_RAG.md). La [guía de medición](../evaluaciones/README.md) distingue esa prueba del control privado de 73 consultas.

La [decisión sobre GraphRAG](INFORME_GRAPHRAG_FIAGA.md) pospone el índice adicional. Consulta la [auditoría de enlaces](../evaluaciones/ENLACES_EXISTENTES.md) y los [resultados de atribución y latencia](../evaluaciones/ATRIBUCION_Y_LATENCIA.md).

## Cómo interpretar una búsqueda adicional

Cuando se pide una copia contractual, FIAGA intenta recuperar el encabezado, la referencia y el objeto. Los enlaces del índice existente permiten consultar hasta tres piezas complementarias con funciones distintas, como una modificación, un informe o un plan. La relación es una pista. Cada hecho requiere cotejo contra las líneas de su propia fuente. Si ningún rol autorizado permite acreditar la entrega, la lectura ordinaria de contenido excluye ese uso del esquema y conserva las verificaciones por inciso.

En cada punto, `directed_search.attempts` indica cuántas rondas adicionales se intentaron. `directed_search.stop` explica el cierre en esa etapa. Otros controles posteriores pueden dejar pendientes. Las entradas de `second_search.rounds` muestran la vía, duración en milisegundos y resultados de cada intento.

- `local_literal` usa una referencia inequívoca de la petición o de líneas citadas que coincida con el vacío. Recupera localmente y selecciona hasta cuatro pasajes nuevos por ronda. No lanza consultas a SECOP ni envía la consulta al planificador o al reordenador de IA. Cuando existen pasajes pertinentes, el lector puede volver a evaluarlos.
- `no_new_candidates` indica que ningún fragmento adicional pasó los filtros. No se repite la lectura en esa ronda.
- `document_review` conserva la verificación sobre el original recuperado o el cotejo entre documentos ya citados. `identity_review` evita ampliar la búsqueda con referencias de una ficha cuya identidad está en duda. Un pedido explícito puede seguir buscándose localmente.
- `no_new_evidence` indica que la búsqueda dirigida sí devolvió fragmentos pero no aportó información nueva sobre el ejercicio actual de un cargo. Si se cumplen los controles de continuidad, FIAGA conserva la primera lectura y sus citas, mantiene pendientes la confirmación del cargo y la aplicabilidad temporal y registra `skipped_assessment`. Un nuevo acto pertinente, una posible contradicción o una duda de identificación requieren cotejo.
- `retained` conserva la evaluación previa cuando no se puede demostrar que se mantienen las citas, los controles y la cobertura. `no_progress` detiene la expansión cuando no aparecen soportes o incisos adicionales.

Para incorporar un respaldo de una dependencia, consulta la [guía de entradas por expediente](../integraciones/ENTRADAS_POR_EXPEDIENTE.md).

## Alcance de los parciales y de las matrices

La consulta automática a SECOP II conserva su traza cuando el inventario institucional no distingue una dependencia, una contraparte u otro filtro solicitado. Ese inventario queda fuera de la redacción y de los anexos del punto. Las fichas individuales siguen requiriendo identidad y citas propias.

Un punto con pendientes puede adelantar información respaldada por pasajes verificables de la norma, el acta o la ficha correspondiente. El borrador conserva los controles abiertos y no resuelve por su cuenta contradicciones, firmas ni autorizaciones de entrega.

Para una matriz autorizada y con columnas inequívocas, FIAGA distingue dos consultas.

- `grouped` agrupa las firmas por año y contraparte dentro de la dependencia. Informa por separado cuántas filas tienen cuantía y cuánto suman. Una celda vacía no cuenta como cero.
- `records` relaciona instrumentos de las contrapartes pedidas con inicio documentado en el periodo. No presume ejecución por la fecha de firma, por el año del número contractual ni por una fecha de otra hoja. Queda pendiente el cotejo de los contratos que pudieron empezar antes o carecen de inicio verificable.

El anexo conserva las filas incluidas y los motivos de exclusión. Para cotejar estos párrafos se reproduce la consulta sobre el original autorizado, se comprueban las huellas del informe y su resumen y se compara la redacción con el resultado. La fila de referencia permite localizar la hoja. Por sí sola no acredita un subtotal. Los controles `tabular_report_verified` y `matrix_statements_verified` se cuentan aparte de las citas por línea del lector.

Si el lector solo vio una fila y pidió agrupar esa misma hoja, `matrix_calculated` registra la comprobación original, la huella del informe reproducido y el control que sigue abierto. Se conservan las verificaciones de modalidad, cobertura y cuantías faltantes. El cálculo nunca confirma un pago.

Cuando los pasajes permiten identificar el mismo instrumento y localizar el desacuerdo, el borrador puede exponer por separado las versiones de la prórroga, el estado contractual o el importe. El control `contrasting_passages_verified` comprueba que se pueden reconstruir los párrafos y que siguen pendientes los cotejos. En una matriz por fecha de inicio se marca la fila en conflicto. Si el vínculo es ambiguo, FIAGA se abstiene de atribuirlo.

Si la referencia interna de un proyecto no da resultado en SECOP II, se puede buscar el ID oficial de una cita cuando lo corrobora un segundo documento del proyecto, con otra huella. El segundo documento debe incluir el ID en otra cita o en el título y texto de un anexo histórico autorizado. Si hay identificadores en conflicto se descarta la pista. El resultado sigue siendo candidato mientras falte verificar la relación con el proyecto.

El contraste de importes conserva el contexto del pago porcentual. Si una prórroga y una terminación publicadas coinciden en días y fecha, se pueden mostrar las filas citadas sin sumar dos veces el plazo. El cotejo del concepto y del plazo queda abierto.

En paráfrasis se admiten formatos equivalentes de fechas, pesos y porcentajes. Las citas entre comillas se cotejan literalmente. Un intento de reparación que deja el borrador intacto conserva los avisos y el bloqueo anterior sin repetir la evaluación.

## Identidad de las citas y relectura de un punto

Desde la política de lectura 27, si el lector seleccionó los datos de una ficha individual verificada de SECOP II pero dejó por fuera la línea del ID, FIAGA comprueba la versión, la huella, el fragmento y la consulta del expediente. Si el ID es único y se encuentra en ese mismo fragmento, lo agrega como una cita independiente con `selection=secop_identity`. No se amplía el pasaje original. Al comparar el número de citas entre versiones conviene separar estas líneas de identidad de los datos de fondo.

Una nueva lectura del mismo punto puede conservar citas literales de la anterior si siguen autorizadas y presentes en los candidatos con la misma versión, alcance y requisitos. Los índices conservados quedan en `revalidated_coverage_indexes`. Se vuelve a comprobar la ubicación exacta. El cotejo del texto no cierra los pendientes de la nueva lectura. El historial de otro expediente o de una prueba independiente queda fuera de esta operación.

Antes de solicitar una reparación, el verificador puede reproducir una suma en centavos a partir de los importes en pesos y las identidades citadas de cada contrato solicitado. Para atribuir el total a una matriz, exige además la fila que identifica al mismo grupo y el valor coincidente. La suma sigue sujeta a la comprobación semántica de las afirmaciones y no acredita pagos.

El encabezado del escrito, la fecha de recepción registrada y la fecha de corte cumplen funciones distintas. Los borradores y la integración de aportes contrastan las fechas atribuidas a la recepción con el expediente. Si una propuesta del turno las confunde, se mantiene la respuesta previa y se pide un cotejo. Una corrección de recepción en Gestión obliga a recalcular la integración.

[Documentación](../README.md) · [Fuentes externas](../integraciones/README.md) · [Modelo de datos](../bases-de-datos/MODELO.md)
