# FIAGA · Ola 7C

[Medición local de 7A y 7B](OLA_7.md) · [Guía de FIAGA](../../../README.md)

## Qué se pudo responder

**Ninguna de las seis peticiones de los cinco radicados nuevos produjo un párrafo de respuesta en la primera pasada.** FIAGA propuso continuar los seis puntos, buscó evidencia y los dejó para revisión. Cuatro quedaron sin coincidencia útil y dos con soportes insuficientes. Una abstención puede ser razonable y aun así revelar una falla de recuperación. El primer caso lo demuestra.

La muestra incluye extractos revisados de dos escritos de archivo y tres entradas de un mismo inventario histórico. Los cinco radicados son distintos de los usados para las 73 consultas. Tres provienen de un conjunto relacionado. La independencia se refiere al radicado y al texto, no a la procedencia ni a cinco usuarios independientes. Los criterios se fijaron antes de medir y no formaron parte del PDF. El piloto no mide la extracción de los originales completos, la disponibilidad de adjuntos históricos, la corrección jurídica ni el tiempo de una revisión humana.

### Primera pasada, sin agregar soportes

| Caso | Resultado frente al criterio de contraste | Preparación | RAG acumulado |
| --- | --- | ---: | ---: |
| AR1 · Copia de contrato | Omitió el contrato esperado que sí estaba indexado. SECOP II dio candidatos ambiguos. | 49,23 s | 13,93 s |
| AR2 · Calificación y criterios | Separó las dos peticiones y evitó equiparar dos identificadores parecidos. Faltaban el caso individual y sus criterios. | 55,25 s | 25,44 s |
| H11 · Designación | Halló la regla general, sin acreditar quién ocupaba el cargo ni el acto de designación. | 51,09 s | 9,52 s |
| H16 · Matrícula | Una búsqueda adicional tampoco acreditó la habilitación solicitada. La referencia sobre matrícula extemporánea era insuficiente. | 90,33 s | 11,55 s |
| H20 · Correo y anexos | No se recuperaron el mensaje ni los anexos. El resultado no permite concluir que no existan. | 51,55 s | 10,54 s |

La mediana por radicado fue **51,55 s** y la media 59,49 s. La mediana de recuperación acumulada fue 11,55 s, incluida la planificación y la reordenación. El componente local estimado por diferencia tuvo una mediana de 4,53 s. Las etapas se solapan. Los tiempos van desde iniciar la carga del PDF hasta recibir el estado de preparación. Excluyen precarga, lectura posterior de pantallas y trabajo humano. Los 59 intentos HTTP al proveedor de IA y los dos a SECOP II recibieron respuesta satisfactoria. Eso acredita conectividad. No acredita calidad de respuesta.

### Repeticiones dirigidas

- **AR1.** Para una solicitud de copia sin identificador, el buscador contrasta un nombre compuesto y otra pista en el cuerpo de originales autorizados. Conserva los límites de fecha y acceso. Reserva hasta dos candidatos para cotejo. La primera repetición falló al usar una referencia histórica como prueba de entrega (87,47 s). Se alinearon los roles que se ofrecen al modelo con la comprobación local de identidad. La repetición final situó el contrato esperado en primer lugar y seleccionó dos pasajes. El nombre del programa difería y la entrega siguió pendiente. Se hicieron dos búsquedas, con 12,06 s de recuperación y 105,19 s de preparación. La fase de fuentes pasó de 28,79 a 85,87 s. No se atribuye toda la diferencia de tiempo al índice.
- **H11.** El acto de designación estaba en el archivo físico, fuera del índice activo. En una bandeja nueva se agregaron dos extractos del acto y la posesión. El análisis identificó el nombre y el acto, pero dejó pendiente la procedencia de los extractos y la posible necesidad de un número de identificación. Ese dato se había omitido. La petición no exigía explícitamente ese número. Fue un análisis preliminar de 63,59 s, sin borrador. No se modificó el catálogo compartido.

Estas repeticiones sirven para diagnosticar fallas. No se cuentan como nuevos aciertos independientes.

### Dos controles diseñados con registros reales

**CT1 · Consulta por identificador.** En 75,89 s, una consulta de SECOP II (0,62 s) verificó el registro y aparecieron importes de 290 y 249 millones de pesos. El sistema no explicó la diferencia y no redactó. El cotejo independiente de la hoja de ingresos y el convenio distingue 249 millones de aporte en dinero y 41 millones en especie. Son componentes del valor total. Por sí solos no demuestran una adición ni un giro. Hubo candidatos de Excel, sin ejecutar una agregación completa de la hoja.

**CT2 · Listado por contraparte.** El primer borrador incluyó 11 párrafos y omitió el subtotal que había calculado. Se agregó el subtotal con su cobertura, se distinguieron filas de referencias distintas en el borrador y se añadieron dos columnas al anexo por contraparte. Se preserva la validación de resúmenes anteriores. El segundo borrador contiene 13 párrafos con citas y tres pendientes. Sigue incluyendo detalles de supervisión y ejecución que la pregunta no pidió.

| Medición de CT2 | Primera | Repetición |
| --- | ---: | ---: |
| Preparación | 51,28 s | 60,33 s |
| Búsqueda tabular de candidatos | 2,02 s | 1,30 s |
| Dos consultas de la hoja, acumuladas | 29,47 ms | 26,65 ms |
| Cuatro consultas de SECOP II, acumuladas | 4,05 s | 3,68 s |
| Redacción | 2,34 s | 2,07 s |

Se cotejó el resultado con el libro de origen, sin usar el resumen generado como patrón. Se revisaron 89 filas. Las 28 fechadas en el periodo contenían 27 referencias distintas, una fila sin número y 23 nombres de contraparte. Solo 21 filas informaban cuantías, con un subtotal de **$125.904.947.616 COP**. Las siete ausencias no se trataron como ceros. Se reprodujeron 23 de 23 grupos, incluidos seis sin cuantía. El detalle muestra 24 de las 27 referencias presentes. El filtro de exportación reservó tres para revisión. Los recuentos se refieren a la matriz, sin certificar la modalidad jurídica de cada instrumento. El alcance de SECOP II fue universitario. Los dos conjuntos se superponen.

El control por identificador y el listado son ejercicios diseñados para observar las integraciones. No corresponden a PQRS nuevas. Los resultados permiten evaluar un borrador parcial y comparar dos pasadas. No permiten establecer una tasa general de precisión ni estimar un percentil 95 de producción.

## Regresión local

En las 73 consultas congeladas coincidieron las huellas de muestra, consultas y generación vectorial con la pasada B de la primera ronda 7B. `check_traces` conservó las 73 trazas, incluidas las citas literales, el orden, la revisión y los vínculos. De 95 referencias, 93 quedaron en las cinco primeras posiciones y 95 en las diez primeras. No se registraron vínculos falsos en los tres controles negativos.

| Serie | Mediana | Percentil 95 | Acumulado |
| --- | ---: | ---: | ---: |
| 7B · pasada B de referencia | 1,354 s | 2,624 s | 106,87 s |
| 7C · repetición local | 1,238 s | 2,600 s | 103,72 s |

Medición con `scripts.wave5_eval --trace`, sin llamadas de IA ni HTTP externas. Es una sola repetición, sin alternar versiones. La diferencia no demuestra una mejora estable de velocidad. Esta medición controla la recuperación local. Los casos reales de 7C muestran la distancia entre localizar referencias y redactar una respuesta.

## Cómo repetir la medición

Los scripts se ejecutan desde el entorno de FIAGA en un proceso independiente. Cada caso abre una aplicación unificada con su propia bandeja, los modelos locales y el corpus configurado. Se usa la API del flujo FIAGA con confirmación de entrada simulada. No se aprueban respuestas ni se envían oficios. Las trazas temporizan el transporte real hacia los proveedores y distinguen candidatos, soportes, citas y párrafos. El diagnóstico por punto separa un error de análisis de una abstención.

1. Preparar fuera del repositorio un plan JSON con una lista de objetos. Cada objeto contiene `id` de letras mayúsculas y dígitos, `kind` con valor `real` o `control`, `date` en formato ISO, `question`, `text_sha` (SHA-256 del texto UTF-8), `criteria` y `deidentified` verdadero. Para un caso real se exige `original_sha`. Se pueden indicar huellas adicionales en `exclude` para detectar contaminación de citas en el cotejo. Verificar por separado la identidad del radicado, los originales y los permisos para las conexiones en vivo.
2. Validar el plan frente a la muestra anterior. El validador comprueba huellas y textos normalizados. No detecta todas las paráfrasis. La entrada ha de caber íntegra en una página. La ejecución en vivo necesita credenciales y puede generar costes.
3. Conservar los archivos de ejecución en una carpeta privada nueva. El auditor vuelve a leer los fragmentos y reconstruye los informes de Excel. Las citas literales y la presencia de identificadores no sustituyen el cotejo de contenido contra los criterios.

```powershell
python -m scripts.live_pqrs --plan $plan --baseline $muestraAnterior --output $serie
python -m scripts.live_pqrs --plan $plan --baseline $muestraAnterior --output $serie --live
python -m scripts.audit_live_pqrs $serie --output $metricas
```

Para un ensayo con soporte adicional, incluir una lista `evidence` con `title`, `origin`, `text`, `sha256` del texto y `reviewed` verdadero. Usar otra carpeta y `--with-evidence`. Todos los casos de esa ejecución deben llevar soportes. El plan, los textos, las citas, el libro y las bases de prueba son privados.
