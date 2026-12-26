# Entregar FIAGA a otro equipo

[Primer arranque en Windows](INICIO.md) · [Modelo de datos](../bases-de-datos/MODELO.md) · [Práctica de Aula Abierta](../desarrollo/AULA_ABIERTA.md)

## Para colaborar con el código

Comparte [FIAGA](https://github.com/JorgeMountain/FIAGA) y sigue el [primer arranque](INICIO.md) en la rama `main`. El clon trae el código, las guías, los recursos de interfaz y los ejemplos ficticios. La persona que lo recibe puede arrancar la bandeja vacía y comprobar el PDF de ejemplo sin usar credenciales. No necesita una copia de expedientes reales.

| Elemento | Qué preparar en el equipo receptor |
| --- | --- |
| Entorno Python | Instalar con `.\scripts\setup.ps1` y las versiones de `uv.lock`. Generar `.runtime/` en el equipo receptor. |
| IA | Para las llamadas reales, configurar una clave autorizada en `.env.local` o en el entorno. El entorno del proceso tiene prioridad. Revisar [las tareas de IA](../agentes/AGENTES.md) antes de analizar documentos. |
| Gmail y JEV | Configurar solo las integraciones necesarias. Consultar [Gmail](../integraciones/GMAIL.md) y [clasificación con JEV](../agentes/JEV_CLASIFICACION.md). Mantener tokens y claves fuera de Git. |
| Biblioteca | Empezar con las fuentes ficticias del [ejercicio](../desarrollo/AULA_ABIERTA.md). Los expedientes, la biblioteca real, los índices y el corpus institucional se gestionan por separado. |
| Exportación | Word de escritorio permite convertir el oficio a PDF. La descarga en Word y el ZIP con anexos tienen controles propios en la [revisión final](../flujos/EXPEDIENTE.md). |

## Cuando existe autorización para trasladar datos

1. Identifica las rutas efectivas de `PQRS_CLARO_DATA_DIR` y `PQRS_CLARO_CORPUS_DIR`. Revisa si los originales o los índices residen fuera del directorio de datos. Sigue el [inventario de persistencia](../bases-de-datos/MODELO.md).
2. Detén los procesos que escriben en esas rutas. Crea un respaldo completo y consérvalo sin cambios. Una base SQLite aislada puede dejar fuera los originales, las revisiones o archivos asociados.
3. Restaura en una carpeta independiente y con acceso limitado. Configura la conexión a Gmail y las credenciales del proveedor en el equipo receptor. Excluye bases, tokens, claves, originales y capturas de cualquier publicación en GitHub.
4. Arranca la copia en un puerto libre, con directorios explícitos para los datos y el corpus. Cambiar solo el puerto mantiene el acceso a los mismos expedientes. Evita guardar una base activa en una carpeta sincronizada.
5. Comprueba el estado del servidor y coteja con la instalación de origen una muestra autorizada de originales, fuentes, decisiones y archivos. Si hay discrepancias, detén la copia y conserva el respaldo para investigar.

La selección local de administrador o tramitador sirve para recorrer el prototipo. Una puesta en servicio multiusuario requiere controles de acceso institucionales.

## Criterios de entrega del código

- `git branch --show-current` devuelve `main` en un clon nuevo.
- El [control de arranque](INICIO.md#2-comprobar-el-arranque-sin-clave) comprueba una bandeja temporal.
- [Aula Abierta](../desarrollo/AULA_ABIERTA.md) permite contrastar las tres peticiones con las dos fuentes de ejemplo.
- El nuevo colaborador puede localizar la pantalla, la ruta de API y el almacenamiento en el [mapa de módulos](../arquitectura/ARQUITECTURA.md) y preparar su [primer PR](../../CONTRIBUTING.md).

[Volver a la documentación](../README.md)
