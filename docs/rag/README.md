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
- `no_new_evidence` indica que la búsqueda dirigida sí devolvió fragmentos pero no aportó información nueva sobre el ejercicio actual de un cargo. Si se cumplen los controles de continuidad, FIAGA conserva la primera lectura y sus citas, mantiene pendientes la confirmación del cargo y la aplicabilidad temporal y registra `skipped_assessment`. Un nuevo acto pertinente, una posible contradicción o una duda de identificación requieren cotejo.
- `retained` conserva la evaluación previa cuando no se puede demostrar que se mantienen las citas, los controles y la cobertura. `no_progress` detiene la expansión cuando no aparecen soportes o incisos adicionales.

Para incorporar un respaldo de una dependencia, consulta la [guía de entradas por expediente](../integraciones/ENTRADAS_POR_EXPEDIENTE.md).

[Documentación](../README.md) · [Fuentes externas](../integraciones/README.md) · [Modelo de datos](../bases-de-datos/MODELO.md)
