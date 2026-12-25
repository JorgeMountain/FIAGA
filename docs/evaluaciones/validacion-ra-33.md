# Validación local de RA antes del traslado

14 de diciembre de 2026 · Windows · Código de FIAGA `b0f7d6b` · Buscador principal RA

El código local integra la [optimización del recorrido](latencia-ra32.md), el límite de un hilo interno de FAISS por trabajador, las instantáneas compartidas y la caché de dos ámbitos. La configuración de análisis y la política de lectura se mantienen. Los cambios de almacenamiento son compatibles con ejecuciones antiguas al leer desde esta versión. Conservar una copia anterior al cambio si se necesita volver a una versión antigua.

## Reproducción del recorrido anterior

Se repitió el ensayo del mismo PDF contra `79cfd6f`. Cada proceso usó una copia privada del mismo corte histórico, con la identificación confirmada, el índice precargado y 24.687 de 103.452 claves semánticas disponibles. Primero se ejecutó la versión integrada y luego el control. En ambos se bloquearon las conexiones de red y se reprodujeron las 42 respuestas y esperas del proveedor posteriores a la identificación.

| Etapa, segundos | Control | Integrada |
|---|---:|---:|
| Fuentes y comprobación | 68,716 | 44,722 |
| Sincronización de puntos | 8,752 | 4,228 |
| Preparación y comprobación de borradores | 45,564 | 41,103 |
| Revisión y cierre | 5,684 | 1,387 |
| **Total** | **128,716** | **91,440** |

En esta pareja el ahorro fue de 37,276 s, un 29,0 %. El 32,4 % previo corresponde a otra pareja del [laboratorio de latencia](latencia-ra32.md). El tiempo de recuperación de las diez solicitudes en la versión integrada fue de 2,816 s dentro del total, contando una sola vez las búsquedas simultáneas. La precarga de 23,14 s y la identificación quedan fuera. Se verificó la igualdad de los 240 candidatos en orden y contenido, los hallazgos, las entradas de planificación, los diez borradores y sus revisiones. La repetición no estima el tiempo de una generación nueva ni el efecto de completar la cola actual.

## Cobertura del índice

Se completó la cola local de E5 con la identidad del modelo y del tokenizador instalados. La verificación de solo lectura cotejó el catálogo, las revisiones y las claves de texto contra los vectores. Había 19.027 fuentes elegibles y preparadas, 111 inactivas según el catálogo y 20 sin extracción utilizable. El contador de la cola por sí solo incluye 73 inactivas porque solo cuenta los trabajos registrados para esta clave. La auditoría del catálogo recorrió las 19.158 fuentes.

Los 241.219 fragmentos contados por documento correspondían a 237.565 textos únicos. Se encontraron todos con 384 dimensiones, valores finitos y norma positiva. La aplicación vuelve a comprobar el permiso de cada escrito. El ámbito compartido de once colecciones contiene 19.024 fuentes y 237.562 claves únicas. El banco histórico de la prueba ciega usa otro corte y se mantiene separado.

## Coste de volver a un ámbito

Una consulta de prueba en una copia privada con seis y once colecciones alternadas, sin llamadas a IA. Ambos modos disponen de dos archivos compilados en disco. El control retiene un solo ámbito en RAM. La comparación usa el tercer y cuarto recorrido de cada serie, una observación por combinación. Incluye comprobación de originales, preparación y búsqueda. Los diez recorridos conservaron el contenido y el orden de los 24 pasajes de su ámbito.

| Colecciones | Pasajes | Un ámbito residente | Dos residentes | Comprobación inicial con dos | Preparación con dos |
|---|---:|---:|---:|---:|---:|
| 6 | 104.947 | 30,759 s | 7,097 s | 6,752 s | 0,147 s |
| 11 | 243.128 | 56,255 s | 11,538 s | 11,104 s | 0,226 s |

En el primer montaje sin archivos compilados se midieron 69,717 y 79,058 s respectivamente. Con la RAM vacía, volver a seis colecciones desde disco tomó 33,370 s. El coste en frío y el de comprobar originales siguen siendo importantes. El sistema protege el orden y los permisos también al recuperar índices existentes.

Los vectores siguen en precisión simple. Solo se redujo el tamaño de las posiciones en los índices que admiten enteros de 32 bits. Las matrices y posiciones ocuparon 536.035.500 bytes en conjunto, dentro de los 512 MiB configurados. El pico de memoria residente del proceso llegó a 4.401.016.832 bytes. El presupuesto de 4 GiB de la caché estima las estructuras conservadas y excluye los temporales. Los límites pueden impedir conservar ambas matrices si crece el catálogo.

## Historial

El [procedimiento de compactación](../rag/busqueda-ra.md#historial-y-traslado-a-otro-equipo) se ejecutó en copia. Se reconstruyeron y cotejaron 45 búsquedas en el mismo orden con nueve instantáneas distintas. El contenido de las instantáneas pasó de 2.606.676.737 a 296.589.415 bytes. La base compactada, incluido el efecto de `VACUUM`, pasó de 3.549.245.440 a 1.162.829.824 bytes. La comprobación de integridad SQLite fue satisfactoria. La base activa no se sustituyó.

## Evaluación ciega

Las 79 listas de RA de los siete escritos conocidos se reprodujeron íntegramente. La alternativa DOC busca documentos adicionales por coincidencia de BM25 y E5 en los canales de normas y resoluciones. En desarrollo pasó de 31 a 33 citas completas de 81. La decisión se contrastó con ocho escritos colectivos públicos antes de promoverla.

| Motor | Archivo entre 24 | Página entre 24 | Cita entre 24 | Directa | Contexto | Solicitudes con alguna cita |
|---|---:|---:|---:|---:|---:|---:|
| RA | 23/68 | 7/68 | 5/68 | 4/36 | 1/32 | 5/35 |
| DOC | 26/68 | 7/68 | 5/68 | 4/36 | 1/32 | 5/35 |
| G histórico | 28/68 | 13/68 | 12/68 | 7/36 | 5/32 | 10/35 |

Los tres aciertos adicionales de archivo de DOC se concentraron en un escrito. Ninguno añadió una cita completa. DOC se mantiene en laboratorio. G obtuvo la cobertura más alta en esta muestra y perdió las cinco referencias concretas que RA sí encontró. La cobertura sigue siendo baja. El ensayo no determina la calidad de las respuestas finales ni el grado de sobreajuste.

Un agente independiente preparó entradas y pauta antes de la búsqueda. Los ocho escritos proceden de un único archivo público. Hubo 45 solicitudes, diez exclusiones justificadas y 68 pares de solicitud y referencia. Se exigieron las líneas literales de la fuente correcta. Faltan segunda revisión humana y representatividad de casos privados. Esta reserva ya está consumida. Los futuros cambios requieren otra muestra para una nueva prueba ciega.

## Entrega

Se validaron 3.553 pruebas Python, 276 de JavaScript, 16 comprobaciones de aprobación sin aprobar casos y la revisión estática con Ruff. Quedó un aviso de obsolescencia de Starlette. El ensayo concurrente de FAISS 1.16.1 dio 18 resultados idénticos al control en tres rondas de seis trabajadores.

El [respaldo completo](../historico/planes/ALMACENAMIENTO.md) debe corresponder a un mismo corte. La copia compactada por sí sola contiene solo el catálogo. La caché semántica contiene datos derivados y requiere la misma protección que las fuentes. Verificar en el destino la identidad del modelo, el estado de la cola, el acceso a originales y la lectura del historial. Las mediciones pertenecen a este equipo.
