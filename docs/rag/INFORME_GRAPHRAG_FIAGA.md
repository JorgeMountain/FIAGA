# GraphRAG y el perfil rápido de FIAGA

**Informe para revisión técnica de Gemini** · 26 de diciembre de 2026 · Código de referencia `main` en `da6736a`

> **Decisión tras la revisión. GraphRAG queda pospuesto.** Se mantiene desactivado el perfil rápido. Esta iteración prioriza la atribución de enunciados en `claim_grounding.py`, medir el esquema compacto con el razonamiento habitual y auditar los enlaces existentes. No se crea otro índice. Las fases de grafo descritas más adelante quedan como propuesta histórica.

Para reabrir la propuesta se exigirá que el cruce resuelva al menos un 20 a 25 % de los puntos fallidos que sí disponen de respaldo, sin confundir contratos ni vulnerar permisos y con un incremento máximo del 5 % en el p95 de búsqueda local. Si se justifica, se consolidarán los enlaces actuales con tipo y vigencia, con un máximo de dos saltos y revalidación de cada documento. Para reconsiderar la vía rápida se requieren al menos diez puntos reales elegibles, sin pérdida de citas por línea ni de verificaciones de hechos y con un ahorro neto de 8 a 10 segundos por PQRS.

## Qué muestran las mediciones

FIAGA prepara borradores de respuesta a peticiones, quejas, reclamos y sugerencias (PQRS). En la última evaluación recuperó todas las referencias anotadas entre los primeros diez resultados. En otro ensayo, con cinco PQRS reales desidentificadas, ninguno de los seis puntos llegó a una respuesta completa. Las dos pruebas miden etapas diferentes.

| Medida | Base | Repetición 1 | Repetición 2 |
| --- | ---: | ---: | ---: |
| Tiempo medio por PQRS | 43,98 s | 46,60 s | 50,27 s |
| Citas válidas en el análisis | 7/7 | 5/5 | 10/10 |
| Transcripciones dentro de las líneas citadas | 4/4 | 4/4 | 4/4 |
| Puntos parciales / sin texto / completos | 3 / 3 / 0 | 3 / 3 / 0 | 3 / 3 / 0 |

Las dos repeticiones con el perfil habitual y el cotejo por enunciado produjeron los mismos cuatro párrafos. Cambiaron la selección de pasajes y algunos controles. El cotejo añadió unos 2,6 segundos de proveedor por PQRS en promedio. Las alertas incluyeron una condición de la petición y una cautela sobre la identidad de las partes. Conviene revisar su atribución antes de calificarlas como errores.

### Por qué mantener el perfil habitual

En el ensayo adaptativo anterior, la media pasó de 44,27 a 47,25 segundos. Ninguna de las seis evaluaciones de fuentes usó el esfuerzo bajo. El ensayo no permite atribuir la diferencia al razonamiento rápido. También hubo pérdidas de cobertura y una transcripción fuera del rango citado. Para reconsiderar la activación se necesitan casos realmente elegibles, evidencia congelada y una comparación independiente de la prueba del grafo.

**Fuentes de FIAGA.** [Ensayo del perfil adaptativo](../evaluaciones/PERFIL_ADAPTATIVO.md) y [verificación de afirmaciones y tiempos](../evaluaciones/EVIDENCIA_ESTABLE.md).

---

## Qué aportaría un grafo de conocimiento

El RAG recupera pasajes para que la IA redacte con evidencia. GraphRAG añade una representación de entidades y relaciones que permite buscar a través de documentos que usan identificadores distintos. Para FIAGA interesa la búsqueda local de entidades concretas. La búsqueda global de Microsoft resume grupos de documentos y requiere más recursos.

### Ejemplo de una consulta contractual

Una PQRS pide el valor inicial de un convenio, sus adiciones y cuánto se giró efectivamente. Un comprobante puede identificar la factura sin mencionar el convenio. Si cada vínculo está documentado, FIAGA podría seguir esta ruta ilustrativa.

**Convenio** → **Pedido SAP** → **Factura** → **Comprobante de Tesorería**

La ficha SECOP II y los otrosíes permiten investigar el valor contractual. El importe pagado requiere evidencia del giro, su fecha y su beneficiario. Si falta el comprobante o hay dos facturas incompatibles, FIAGA debe conservar la ambigüedad y solicitar el respaldo correspondiente.

### Qué se puede reutilizar

| Componente actual | Función y límite |
| --- | --- |
| Recuperación híbrida | Combina texto, vectores y referencias exactas. Excel y SECOP II tienen vías de consulta propias. |
| `document_links.py` | Localiza documentos por referencias literales. Cada candidato debe volver a comprobarse en la fuente autorizada. |
| `dossier_links.py` | La expansión de identificadores del expediente admite un salto y exige comprobar el vínculo. |
| `source_graph.py` | Coordina búsqueda, evaluación y suficiencia. El grafo de conocimiento propuesto almacenaría relaciones entre entidades. |
| `claim_grounding.py` | Contrasta enunciados con pasajes permitidos. Debe seguir funcionando al recuperar documentos mediante el grafo. |

El índice local `document_links.sqlite` contiene **38.255 localizadores en 32.002 documentos**. Hay 25.968 de códigos, 8.825 de actos y normas, 3.216 de contratos o pedidos, 198 de SECOP y 48 de cursos. Cada registro identifica una combinación de tipo, referencia y documento. Queda por medir cuántos permiten verificar relaciones útiles.

**Referencias.** [Métodos de consulta de Microsoft GraphRAG](https://microsoft.github.io/graphrag/query/overview/) y [evaluación comparativa de RAG y GraphRAG](https://arxiv.org/abs/2502.11371).

---

## Dónde probarlo y cómo integrarlo

El piloto debe distinguir tres causas de una respuesta parcial. Puede faltar un documento, existir un documento que FIAGA no logró relacionar o haberse atribuido una afirmación a la fuente equivocada. El grafo tiene mayor potencial en el segundo caso.

| Caso conocido | Qué investigar | Límite de la respuesta |
| --- | --- | --- |
| AR1 | Vincular un convenio al identificador oficial de SECOP II mediante documentos internos. | Conservar la duda si quedan varios contratos posibles. |
| AR2 | Seguir un identificador hasta el acto, la evaluación y los criterios de decisión. | Un número coincidente por sí solo no demuestra el resultado. |
| H11 | Ordenar nombramiento, posesión, cambios y retiro a la fecha consultada. | El nombramiento por sí solo no acredita continuidad. |
| H16 | Distinguir la condición de entrega de la petición y el contenido de la norma. | Priorizar la corrección de la atribución en el verificador. |
| H20 | Localizar un mensaje y sus adjuntos por referencias del hilo. | Si falta el original, solicitarlo y mantener el pendiente. |

### Fases propuestas

**A. Auditar los vínculos.** Contar claves únicas, colisiones, documentos sin conexión y vínculos con respaldo literal. Identificar en qué puntos faltaba una fuente disponible y en cuáles el archivo nunca estuvo accesible.

**B. Construir un índice piloto en SQLite.** Empezar por convenios, contratos, pedidos y comprobantes. Guardar para cada relación su tipo, origen, destino, vigencia, documento, versión, huella y líneas. Distinguir una pista de un vínculo verificado. Posponer la ingesta masiva y la incorporación de otra base de datos.

**C. Recuperar automáticamente.** Activar el recorrido solo cuando el punto requiera cruzar fuentes. Probar dos saltos y evaluar un tercero por separado. Limitar candidatos, tiempo y ciclos. Verificar permisos, expediente y fecha en cada salto. Mantener la búsqueda habitual disponible si el índice está ausente o desactualizado.

**D. Mejorar la atribución.** Contrastar los hechos con las líneas del documento, las condiciones con el escrito original y las actuaciones de FIAGA con el registro de ejecución. Conservar los pendientes que exijan confirmación institucional. Probar este cambio por separado para aislar su efecto.

**E. Comparar en paralelo.** Conservar el resultado habitual para el usuario y medir la alternativa en una copia aislada, sin aprobar oficios ni modificar expedientes. El grafo orienta la búsqueda. La cita final debe remitir al original.

---

## Cómo decidir si merece la inversión

En el banco actual de 51 consultas reales y 22 controles coincidieron las 73 trazas y 1.704 pasajes entre las versiones evaluadas. Se recuperaron 93 de 95 referencias entre los primeros cinco resultados y 95 de 95 entre los primeros diez. El tiempo acumulado pasó de 84,04 a 85,81 segundos. Estos datos son la referencia previa al piloto de GraphRAG.

### Prueba propuesta

| Muestra | Qué permite comprobar |
| --- | --- |
| 73 consultas existentes | Detectar pérdidas de referencias, cambios de orden y regresiones de tiempo. |
| Las mismas 5 PQRS reales | Comparar citas, cobertura, texto, alertas y requisitos pendientes. |
| 20 preguntas que exigen cruces | Medir si se completan cadenas documentales con respaldo previamente anotado. |
| 10 controles negativos | Probar homónimos, códigos repetidos, fechas incompatibles, permisos y ausencia de comprobantes. |
| 3 a 5 PQRS inéditas | Evaluar generalización con reglas congeladas y revisión independiente. Pendientes de recibir. |

Comparar el sistema actual con una ampliación sencilla de los enlaces existentes y con el grafo piloto. Usar el mismo índice, modelo, perfil habitual y presupuesto de contexto. Alternar el orden de ejecución y registrar el coste de construir y actualizar el índice, las llamadas al modelo y la latencia de extremo a extremo.

### Condiciones propuestas para continuar

- Mejorar la proporción de puntos completos entre los que sí disponen de respaldo suficiente. Contar por separado las abstenciones correctas y los falsos bloqueos.
- Conservar las referencias necesarias, la validez de las citas y los bloqueos justificados. Exigir cero vínculos mal atribuidos y cero accesos fuera del expediente autorizado.
- Limitar al 5 % el aumento del percentil 95 de búsqueda local frente al control. Informar también el tiempo total por PQRS y el coste adicional. Acordar el umbral mínimo de mejora antes del ensayo ciego.

### Preguntas para Gemini

1. ¿Qué ventaja medible aportaría un grafo frente a ampliar los enlaces actuales a dos saltos?
2. ¿Qué relaciones exigirían un identificador oficial y cuáles podrían validarse con dos soportes independientes?
3. ¿Cómo conservar la trazabilidad al cambiar versiones, permisos o fechas de vigencia?
4. ¿Qué resultado mínimo justificaría el mantenimiento del grafo y qué evidencia permitiría reabrir la decisión del perfil rápido?

**Se solicita una revisión técnica**, con riesgos priorizados, cambios sugeridos y un criterio de aceptación para cada propuesta. El [protocolo de muestra ciega](../evaluaciones/MUESTRA_CIEGA.md) sirve de referencia.
