# Pruebas y evaluaciones

| Objetivo | Qué hace falta | Qué permite concluir |
| --- | --- | --- |
| Leer el escrito de ejemplo | [Aula Abierta](../desarrollo/AULA_ABIERTA.md) con el entorno instalado | El extractor encuentra el texto de las tres peticiones y se dispone de dos fuentes ficticias. |
| Comparar variantes de recuperación | [15 PQRS ficticias y 21 referencias](BENCHMARK_RAG.md) generadas en una carpeta vacía | Verifica el orden y la cobertura de pasajes locales. Las dos peticiones sin respaldo sirven como control. |
| Repetir la evaluación de 73 consultas | [Muestra congelada](corpus/medicion-ola5.md), [protocolo de comparación](corpus/medicion-ola6.md), corpus e índices autorizados | Permite estudiar regresiones en las mismas 51 preguntas reales y 22 controles construidos. El clon público carece del corpus privado. |
| Medir el recorrido completo | [Piloto con cinco PQRS](corpus/OLA_7C.md) y acceso autorizado a los proveedores | Observa tiempos y pendientes del caso medido. Puede consumir saldo o consultar servicios externos. |

La unidad evaluada en la búsqueda es el pasaje o la referencia anotada. Una cita encontrada puede resultar insuficiente para contestar una solicitud. Los resultados de estas muestras describen sus condiciones de ejecución.

## Informes y protocolos

- [Evolución del corpus y resultados de cada ola](corpus/README.md). Incluye el tablero HTML y los informes numéricos.
- [Cierre de estabilización](CIERRE_ESTABILIZACION.md). Requisitos del catálogo y diagnóstico del piloto.
- [Perfil de latencia y resultados comparados](LATENCIA_IA.md). Tiempos, consumo, cobertura y condiciones de activación.
- [Evaluación ciega](MUESTRA_CIEGA.md) y [plantilla de la cohorte](muestra-ciega.json). Se reservan de tres a cinco radicados inéditos.
- [Latencia de RA32](latencia-ra32.md) y [validación previa al traslado](validacion-ra-33.md). Mediciones de la biblioteca local.
- [Pruebas e informes de etapas anteriores](../historico/README.md). Resultados fechados, pilotos y decisiones conservadas.

Los resultados locales y las capturas de trabajo se guardan en `output/qa/`. Antes de publicar una conclusión, indica la revisión de código, el perfil de la muestra, la variante y las limitaciones. Excluye originales, identificadores privados y archivos de la instalación.

[Documentación](../README.md) · [Recuperación documental](../rag/README.md) · [Pruebas de código](../../CONTRIBUTING.md)
