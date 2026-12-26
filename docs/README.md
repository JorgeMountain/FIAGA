# Documentación de FIAGA

**¿Es tu primer día en FIAGA?** [Instala el proyecto](instalacion/INICIO.md), [prueba una petición ficticia](desarrollo/AULA_ABIERTA.md) y [sigue el recorrido del expediente](flujos/EXPEDIENTE.md). El ejemplo permite comprobar la lectura del escrito sin credenciales.

[Proyecto](../README.md) · [Contribuir](../CONTRIBUTING.md) · [Diagramas](diagramas/README.md) · [Archivo histórico](historico/README.md)

## Guías de referencia

| Quiero… | Por dónde empezar |
| --- | --- |
| Configurar Windows o entregar una copia | [Primer arranque](instalacion/INICIO.md) · [Transferencia de datos](instalacion/ENTREGA.md) · [OCR local](instalacion/OCR_LOCAL.md) |
| Encontrar el código de una funcionalidad | [Arquitectura y mapa de módulos](arquitectura/ARQUITECTURA.md) · [Visores interactivos](diagramas/README.md) |
| Entender qué ocurre después de cargar el PDF | [Flujo, turnos y aprobación](flujos/EXPEDIENTE.md) · [Operaciones de expediente](flujos/README.md) |
| Identificar qué hace la IA y qué comprueba una persona | [Agentes y tareas de IA](agentes/AGENTES.md) · [Clasificación opcional con JEV](agentes/JEV_CLASIFICACION.md) |
| Rastrear dónde se guarda una decisión | [Bases de datos, relaciones y archivos](bases-de-datos/MODELO.md) · [Diseño de consolidación de raíces](bases-de-datos/CONSOLIDACION_RAICES.md) |
| Investigar cómo se eligió una cita | [Recuperación, tablas y criterios de evidencia](rag/README.md) |
| Configurar correo o consultar datos externos | [Gmail, SECOP II, SAP y Drive](integraciones/README.md) |
| Revisar una pantalla o probar una entrega | [Interfaz y casos de regresión](interfaz/README.md) · [Guía de colaboración](../CONTRIBUTING.md) |
| Medir la búsqueda con datos ficticios | [Ejercicio de recuperación](evaluaciones/BENCHMARK_RAG.md) · [Protocolos, mediciones y límites](evaluaciones/README.md) |
| Consultar una decisión o ensayo anterior | [Planes, guías antiguas e informes fechados](historico/README.md) · [Ramas integradas](historico/RAMAS.md) |

## Cómo leer las guías

Las guías de inicio y arquitectura describen la rama `main`. FIAGA conserva el paquete Python `pqrs_claro` y variables con el prefijo `PQRS_CLARO_`. Para usar el proyecto basta con el repositorio [JorgeMountain/FIAGA](https://github.com/JorgeMountain/FIAGA).

Los informes de evaluación indican qué se midió en cada muestra. Las instrucciones del archivo histórico corresponden a versiones previas y pueden mencionar otros puertos, repositorios y ramas. Para instalar o configurar el sistema, usa siempre el [primer arranque](instalacion/INICIO.md).

Al añadir una guía, enlázala desde el índice de su área y comprueba sus rutas desde un clon limpio. Al sustituir instrucciones, conserva en el archivo histórico las decisiones y los resultados que permitan interpretar pruebas anteriores.

<details>
<summary>Rutas anteriores que conservan un enlace a la guía actual</summary>

Algunas instrucciones en el código, en la plantilla de configuración y en copias anteriores aún usan estas rutas. Para enlaces nuevos, utiliza los destinos de la tabla principal.

[Entrega](ENTREGA.md) · [Clasificación JEV](JEV_CLASIFICACION.md) · [Búsqueda vectorial](BUSQUEDA_VECTORIAL.md) · [Criterios de procedimiento](CLARIDAD_PROCEDIMIENTOS_RAG.md) · [Prueba de recuperación](BENCHMARK_RAG.md) · [Medición de la ola 5](medicion-ola5.md)

</details>
