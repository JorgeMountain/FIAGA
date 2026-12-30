# Pruebas y evaluaciones

| Objetivo | Qué hace falta | Qué permite concluir |
| --- | --- | --- |
| Leer el escrito de ejemplo | [Aula Abierta](../desarrollo/AULA_ABIERTA.md) con el entorno instalado | El extractor encuentra el texto de las tres peticiones y se dispone de dos fuentes ficticias. |
| Comparar variantes de recuperación | [15 PQRS ficticias y 21 referencias](BENCHMARK_RAG.md) generadas en una carpeta vacía | Verifica el orden y la cobertura de pasajes locales. Las dos peticiones sin respaldo sirven como control. |
| Repetir la evaluación de 73 consultas | [Muestra congelada](corpus/medicion-ola5.md), [protocolo de comparación](corpus/medicion-ola6.md), corpus e índices autorizados | Permite estudiar regresiones en las mismas 51 preguntas reales y 22 controles construidos. El clon público carece del corpus privado. |
| Medir el recorrido completo | [Piloto con cinco PQRS](corpus/OLA_7C.md) y acceso autorizado a los proveedores | Observa tiempos y pendientes del caso medido. Puede consumir saldo o consultar servicios externos. |

La unidad evaluada en la búsqueda es el pasaje o la referencia anotada. Una cita encontrada puede resultar insuficiente para contestar una solicitud. Los resultados de estas muestras describen sus condiciones de ejecución.

## Informes y protocolos

- [Cobertura inicial con Luna](COBERTURA_INICIAL_LUNA.md). Siete PQRS, diagnóstico de once solicitudes sin soporte y prueba de anexos omitidos.
- [Guía numérica y reparación selectiva con Luna](GUIA_NUMERICA_LUNA.md). Compara los borradores de siete escritos con las mismas lecturas y explica cómo activar el piloto.

- [Cinco PQRS con vínculos y rondas dirigidas](PQRS_VINCULOS_Y_RONDAS.md). Compara las citas y los tiempos con la referencia habitual y separa la validación de OnBase y OTRS del piloto.

- [Evolución del corpus y resultados de cada ola](corpus/README.md). Incluye el tablero HTML y los informes numéricos.
- [Cierre de estabilización](CIERRE_ESTABILIZACION.md). Requisitos del catálogo y diagnóstico del piloto.
- [Perfil de latencia y resultados comparados](LATENCIA_IA.md). Tiempos, consumo, cobertura y condiciones de activación.
- [Perfil adaptativo en modo de prueba](PERFIL_ADAPTATIVO.md). Cuatro variantes con evidencia congelada, cinco PQRS en vivo y 73 consultas alternadas.
- [Selección de evidencias y verificación del borrador](EVIDENCIA_ESTABLE.md). Dos repeticiones en vivo, cotejo por enunciado y paridad del banco de 73 consultas.
- [Atribución y latencia](ATRIBUCION_Y_LATENCIA.md). Revisión de parciales y comparación del esquema compacto manteniendo el esfuerzo habitual.
- [Auditoría de enlaces existentes](ENLACES_EXISTENTES.md). Inventario y viabilidad de filtrar referencias masivas por año o rol.
- [Evaluación ciega](MUESTRA_CIEGA.md) y [plantilla de la cohorte](muestra-ciega.json). Se reservan de tres a cinco radicados inéditos.
- [Latencia de RA32](latencia-ra32.md) y [validación previa al traslado](validacion-ra-33.md). Mediciones de la biblioteca local.
- [Pruebas e informes de etapas anteriores](../historico/README.md). Resultados fechados, pilotos y decisiones conservadas.

Los resultados locales y las capturas de trabajo se guardan en `output/qa/`. Antes de publicar una conclusión, indica la revisión de código, el perfil de la muestra, la variante y las limitaciones. Excluye originales, identificadores privados y archivos de la instalación.

## Duración de las pruebas de software

La [verificación de GitHub](../../CONTRIBUTING.md#pruebas-en-github) distribuye la
suite de Python por módulos completos. Se compararon dos ejecuciones integrales
en Windows, desde el primer registro del selector hasta el último trabajo,
sin la cola previa al arranque.

| Ejecución | Pruebas Python aprobadas | Espera total del flujo | Tiempo acumulado de pytest en Python |
| --- | ---: | ---: | ---: |
| [PR 29, un equipo](https://github.com/JorgeMountain/FIAGA/actions/runs/51889575414) | 4.824 | 36 min 40 s | 35 min 55 s |
| [PR 30, cuatro equipos](https://github.com/JorgeMountain/FIAGA/actions/runs/51896131215) | 4.862 | 13 min 56 s | 40 min 45 s |

La espera bajó un 62 %. Los cuatro grupos aprobaron 690, 1.464, 1.318 y 1.390
pruebas. La colección conjunta coincidió con la de pytest sin dividir, sin
omisiones ni duplicados. El grupo más lento tardó 12 min 53 s en pytest.
La suma del tiempo de los cuatro equipos aumentó. Ambas ejecuciones aprobaron
también 332 pruebas JavaScript, 16 comprobaciones de aprobación y 17 recorridos
de Chrome. Son dos observaciones con versiones y cargas de trabajo distintas.
Estos tiempos miden la verificación de software y excluyen la atención de PQRS.

[Documentación](../README.md) · [Recuperación documental](../rag/README.md) · [Pruebas de código](../../CONTRIBUTING.md)
