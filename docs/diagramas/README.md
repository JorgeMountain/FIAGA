# Diagramas de FIAGA

Después de clonar el repositorio, abre los archivos HTML en un navegador de escritorio. La vista de código de GitHub permite leer el archivo. Para usar los controles, abre la copia local. Los visores funcionan sin iniciar FIAGA.

```powershell
Start-Process -FilePath .\docs\diagramas\fiaga-diagramas.html
```

| Si quieres… | Abre |
| --- | --- |
| Seguir las decisiones y simular los turnos | [Diagramas de flujo](fiaga-diagramas.html). En la sección del pool prueba los cuatro escenarios. |
| Identificar dependencias y límites del sistema | [Diagrama de sistemas](fiaga-sistemas.html) |
| Pasar de una operación a su implementación | [Flujos y pseudocódigo](fiaga-flujos.html) · [Versión en texto](fiaga-pseudocodigo.txt) |
| Navegar entre personas, agentes, datos y código | [Mapa interactivo del proyecto](fiaga-interactivo.html) |
| Explorar las responsabilidades de cada área | [Mapa por áreas](fiaga-por-areas.html) |
| Seguir relaciones entre componentes | [Red de información en 3D](fiaga-red-3d.html) |

Las [láminas de arquitectura](arquitectura_framework.png), [flujo](flujo_expediente_fiaga.png) y [agentes](mapa_ias_y_control.png) se conservan junto a la [guía visual anterior](../historico/guias/GUIA_VISUAL_PQRS_CLARO.md). Para los componentes de la versión actual, consulta el [mapa del código](../arquitectura/ARQUITECTURA.md).

[Documentación](../README.md) · [Pruebas de los visores](../../tests/check_fiaga_diagrams_browser.py)
