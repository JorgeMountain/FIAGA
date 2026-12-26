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

[Documentación](../README.md) · [Fuentes externas](../integraciones/README.md) · [Modelo de datos](../bases-de-datos/MODELO.md)
