# FIAGA · Revisión de la interfaz de trámites

## Qué se comprobó

El recorrido cubre el paso del borrador a la asignación, la entrega de aportes por turnos y la revisión final del oficio. Las pruebas usan expedientes ficticios. La aprobación del caso de prueba se ejecuta contra una instancia temporal de FIAGA.

| Pantalla | Comportamiento verificado |
| --- | --- |
| Gestión de pendientes | Cada turno muestra su petición, dependencia, tramitador opcional y encargo. Se puede cambiar el orden con arrastre o con los botones Subir y Bajar. Una petición pendiente sin asignación bloquea la publicación. |
| Mi trabajo | La reserva restringe quién puede tomar el turno. El tramitador puede consultar la petición, registrar el resultado y quitar archivos antes de entregar. La entrega habilita el siguiente turno. |
| Integración y revisión final | Las entregas se agrupan por petición. Las citas históricas de una respuesta sustituida, los aportes de varias rondas y las atribuciones dudosas figuran como aportes recibidos. El administrador puede abrir otra ronda y consultar las anteriores. |
| Anexos | Las selecciones de la petición y de la lista completa se sincronizan por identificador. La aprobación espera la selección vigente, su confirmación y el guardado. Se puede deshacer y reintentar la consulta. |

## Casos de regresión

- Cambiar de petición antes de abrir el formulario de devolución debe actualizar el destinatario predeterminado. Una segunda devolución explícita debe conservar la anterior.
- Una corrección manual posterior a la entrega puede cambiar el sentido de la respuesta. El encabezado y el detalle deben distinguir entre un aporte recibido y un aporte citado en la respuesta vigente.
- Una sugerencia automática para un encargo anterior pierde validez si cambia la petición o la instrucción. Se conserva el responsable escrito a mano.
- Las modificaciones de anexos pendientes de guardar bloquean la aprobación. El ZIP descargado en Chrome debe incluir el Word y el acta seleccionada, y excluir el archivo retirado. La prueba compara los bytes del acta con el archivo entregado.

## Pantallas y accesibilidad

Se revisaron las tres vistas en Chrome con una simulación local de los datos del expediente y ocho anchos de pantalla entre 360 y 1.487 px. No se detectó desplazamiento horizontal de la página. En escritorio se ven juntos la secuencia y el editor. En móvil los paneles se apilan. En tableta se distribuyen los cinco pasos de navegación según la longitud de sus rótulos.

Se usa la tipografía local Inbox Roboto y se mantienen el escudo y los iconos del proyecto. Las acciones y estados se identifican mediante texto e iconos además del color. Al seleccionar un turno con el teclado, el foco pasa al editor. El control de archivos anuncia si permite elegirlos o cambiarlos.

## Reproducción

Con las dependencias de desarrollo y Chrome instalados, ejecutar desde la raíz del repositorio.

```powershell
node --test tests/test_fiaga_plan.mjs tests/test_fiaga_turns.mjs tests/test_fiaga_integration.mjs
uv run --group browser python -m pytest -q tests/check_fiaga_pool_browser.py
```

El [recorrido de Chrome](../../tests/check_fiaga_pool_browser.py) usa la API local para los turnos, permisos, aportes, anexos, correcciones, aprobación y descargas. La prueba automatizada emplea dobles para Gmail y los modelos de IA, y desactiva la conversión de Word a PDF. Las capturas de referencia se conservan localmente bajo `output/`. La verificación no cubre otros navegadores, servicios externos en vivo ni el envío de oficios.
