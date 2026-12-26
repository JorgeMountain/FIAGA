# FIAGA · Dónde se fueron los 149,36 segundos

14 de diciembre de 2026 · Windows local · análisis 32 · ensayo aislado

**En la ejecución real, FIAGA seleccionó los pasajes en 3,51 s.** Para entregar las diez respuestas para revisión, también verificó originales, leyó fuentes, preparó puntos, planificó borradores y comprobó las citas. La [validación del recorrido](../rag/busqueda-ra.md#comprobación-de-la-versión-32-con-un-escrito-anterior) se hizo una única vez con la IA configurada en `de6763e`. El ensayo de rendimiento posterior reutilizó esa captura con la red bloqueada. El servidor local y los expedientes de trabajo quedaron fuera de la prueba.

## Tiempo medido con la IA configurada

El cronómetro externo comenzó al analizar el PDF y terminó al quedar disponible la revisión. La precarga anterior y la espera humana se excluyen. El sondeo tenía una resolución de 0,45 s. Para tareas paralelas se unieron los intervalos superpuestos. Las tres primeras filas suman el tiempo total.

| Intervalo | Segundos | Qué incluye |
|---|---:|---|
| Alguna petición al proveedor en curso | 81,48 | 12,52 de identificación, 29,17 de lectura y 39,79 de planificación, redacción y comprobación. Puede haber trabajo local simultáneo. |
| Dentro de las tres etapas, sin petición al proveedor | 22,57 | 1,46 en identificación, 17,13 en fuentes y 3,98 en borradores. |
| Fuera de las tres etapas | 45,31 | 21,44 entre identificación y fuentes, 16,29 entre fuentes y borradores, 7,58 en los extremos. Incluye verificaciones y sincronización. |
| **Total** | **149,36** | **67,88 s sin llamadas en curso.** |

La instrumentación inicial cubría solo parte de la preparación. Los 45,31 s exteriores se obtuvieron por diferencia. La reproducción permitió observar el trabajo de esas transiciones. Las duraciones de una ejecución no se pueden asignar exactamente a la otra.

- La recuperación local de las diez preguntas ocupó 3,509 s y la preparación semántica, 5,747 s. Estos tiempos ya están incluidos en el total. La referencia de pocos segundos del laboratorio corresponde a la búsqueda.
- Hubo 43 llamadas sin reintentos HTTP registrados. Una identificación, diez lecturas, diez planes, diez redacciones, once comprobaciones y una reparación de citas. El registro de duración total de identificación es local.
- Se registraron 1.166.457 tokens de entrada, de los cuales 274.743 estaban en caché, y 26.968 de salida. Planificación, escritura y controles consumieron 853.123 de los tokens de entrada. Sin precios configurados en la captura, se omite el importe.
- La séptima pregunta necesitó corregir una cita y comprobarla otra vez. Su tarea de borrador duró 28,82 s y arrancó en el segundo grupo de cinco. El control se mantuvo en todos los ensayos.

## Qué se cambió y cómo se comprobó

La rama local de FIAGA `laboratorio/latencia-recorrido-32` parte de `79cfd6f`. El cambio `a4752ed` reduce las lecturas repetidas. `e2caf1b` agrega medición de la preparación completa y sus transiciones, incluida la verificación de originales del índice residente y la cola de vectores. La telemetría conserva nombres y tiempos, sin textos del expediente. Hay operaciones anidadas.

1. **Catálogo.** Cada ejecución agrupa una sola vez las fuentes y pasajes autorizados. Cada pregunta usa sus propios objetivos. Una vista de otro expediente, colección o conjunto de pasajes se rechaza. El control reconstruía el inventario diez veces.
2. **Selección y originales.** Para comprobar los soportes de una respuesta, SQLite recupera solo las versiones vigentes seleccionadas. Durante la redacción se consultan los permisos antes y después de cotejar los archivos por SHA-256. Las consultas individuales a `original()` pasaron de 1.805 a 264 en el primer contraste. Los cotejos de contenido siguen ejecutándose también en los lotes.
3. **Preparación y revisión.** Para saber si hay una búsqueda en curso se lee el estado. La entrega de resultados sigue validando vigencia. Se aprovecha la revisión recién construida en el mismo paso y se vuelven a validar los insumos al redactar. Las lecturas del catálogo completo mediante `scoped()` pasaron de once a tres.
4. **Vectores parciales.** Se reutilizan las huellas cuando coinciden textos, orden e índice. Se vuelven a leer los vectores de SQLite y se normalizan en bloque. En el primer contraste, la preparación semántica pasó de 5,44 a 3,13 s y el armado de la matriz de pasajes de 0,85 a 0,15 s.

## Comparación con las mismas entradas

Cada prueba partió de una copia privada nueva con la identificación ya confirmada y el índice precargado. Se conservaron las seis colecciones, 15.696 fuentes elegibles, 104.947 pasajes, 24.687 de 103.452 vectores, 24 candidatos por pregunta y cinco tareas simultáneas por etapa. La cola de vectores admite el trabajo pendiente mientras se mantiene fijo el corte del índice. Los archivos de la biblioteca de pruebas solo se abren para lectura.

El programa durmió el tiempo registrado de cada una de las 42 llamadas posteriores a la identificación y devolvió su salida guardada. Se ejecutaron la recuperación, las verificaciones, los grafos y la escritura local. Cambiar el momento en que una tarea queda libre también cambia cuánto se superponen las esperas. La carga de Windows, el disco y el sondeo introducen variación.

| Desde iniciar la preparación hasta revisión | Control 79cfd6f | Cambio a4752ed | Con métricas e2caf1b |
|---|---:|---:|---:|
| Preparar y leer fuentes, incluida la validación final | 83,66 s | 53,37 s | 53,13 s |
| Sincronizar puntos | 12,32 s | 5,85 s | 6,34 s |
| Preparar y comprobar borradores | 48,63 s | 42,53 s | 43,17 s |
| Preparar revisión y finalizar | 9,06 s | 2,11 s | 2,26 s |
| **Total de preparación** | **153,66 s** | **103,86 s** | **104,91 s** |

La primera diferencia fue **49,81 s, un 32,4 % de la preparación reproducida**. En la segunda comprobación el ahorro frente al mismo control fue **48,76 s (31,7 %)**. Las sumas pueden variar ligeramente por redondeo.

Para situar el resultado, si se agregan los 14,38 s de identificación originales a la última reproducción se obtienen **unos 119 s**. Es una referencia de laboratorio. El control con esos mismos 14,38 s daría 168,04 s, mientras que la ejecución real midió 149,36 s. No se debe restar el ahorro de laboratorio al tiempo real ni asumir un plazo de servicio.

**Criterio de calidad.** Se exigió la coincidencia de los 240 candidatos en orden y contenido, solicitudes al lector, hallazgos y entradas para planificar. También se compararon planes y borradores entregados al comprobador, los diez textos de revisión con sus citas, soportes disponibles, suficiencia, pendientes y aprobaciones. Las tres reproducciones terminaron en `ready` sin discrepancias. Las respuestas del proveedor estaban fijadas. Esto comprueba que se conservaron estas entradas y salidas, sin estimar la variación de una generación nueva o la calidad en otros escritos. La cobertura semántica sigue siendo parcial y la reserva ciega sigue cerrada.

En la segunda prueba, la nueva telemetría registró 15,60 s de arranque de fuentes, incluidos 7,83 s de cotejo de originales. La creación del inventario autorizado tomó 0,87 s. Al terminar la búsqueda, validar el mapa tomó 6,27 s. La preparación de puntos tomó otros 6,26 s. Estos valores ayudan a localizar el trabajo restante y ya están incluidos en la tabla.

## Dónde probar el siguiente ahorro

La siguiente prueba que recomiendo es iniciar la redacción de una pregunta cuando se cierre su lectura y sus decisiones estén disponibles. Conservar el orden de presentación y el cotejo de todo el expediente antes de mostrar o aprobar la respuesta. Un cambio de biblioteca, permisos, identificación o decisión debe invalidar el trabajo afectado. Hoy hay una barrera entre completar todas las lecturas y comenzar los borradores.

| Escenario modelado sobre la captura real | Ahorro teórico en tareas |
|---|---:|
| Adelantar la redacción con un máximo de cinco tareas en total y prioridad a las lecturas | 1,21 s |
| Adelantarla con cinco plazas independientes para cada etapa | 14,45 s |
| Mantener las etapas consecutivas y aumentar ambas a ocho plazas | 21,67 s |

El modelo de cola usa las duraciones por pregunta registradas en la ejecución inicial, incluidas las esperas locales. Si se cuentan exclusivamente las llamadas al proveedor, el segundo escenario ahorraría 9,40 s en ese componente. El tercer escenario excede los límites actuales de configuración. Estas alternativas se excluyen entre sí en la tabla. Sus ahorros no se suman al del nuevo código. Falta observar cuotas, saturación, reintentos y paridad en más casos. Se mantuvieron el modelo, el contexto, el número de candidatos y las comprobaciones.

## Verificación y trazabilidad local

Pasaron 199 pruebas seleccionadas en cuatro grupos. El primero cubrió catálogo, vectores, alcance, rendimiento y evidencia en `a4752ed` (121). Con la medición ampliada pasaron preparación y lotes (37), reutilización de índices y revocaciones (31) y controles de borradores (10). Los últimos tres grupos informaron una advertencia cada uno. También se verificaron Ruff, los cambios de Git y el archivo de dependencias. El servidor local siguió en `79cfd6f`. Los cambios permanecen en la rama de laboratorio.

Los [scripts de medición](../../scripts/latencia-ra32/) requieren la copia privada del ensayo en `scripts/latencia-ra32/local/qa-alcance-32`. Los datos se excluyen de Git. El verificador coteja las citas y sus ubicaciones. El análisis de tiempos abre los registros en modo de lectura. La reproducción crea una copia nueva por nombre, bloquea las conexiones y utiliza el código del commit seleccionado.

Para repetir las comprobaciones, abre una sesión temporal de PowerShell desde la raíz de FIAGA con el entorno local instalado y las dos revisiones disponibles.

~~~powershell
$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
Set-Location -LiteralPath 'scripts/latencia-ra32'
$env:PYTHONUTF8 = '1'
$env:OPENAI_API_KEY = ''
$env:PQRS_CLARO_API_KEY = ''
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:PQRS_CLARO_KEY_FILE = Join-Path $PWD 'local/sin-clave'
$python = uv python find --system 3.12
$env:PYTHONPATH = "$repo\.runtime\Lib\site-packages;$repo\src"
& $python -B .\validar_recorrido.py
if ($LASTEXITCODE -ne 0) { throw 'Revisar la captura de citas' }
& $python -B .\esperas_ra32.py
if ($LASTEXITCODE -ne 0) { throw 'Revisar la captura de tiempos' }
foreach ($rev in '79cfd6f','e2caf1b') {
    $name = 'rep' + [guid]::NewGuid().ToString('N')
    $dir = (New-Item -ItemType Directory -Path "local/src-$name").FullName
    git -C $repo archive -o "$dir/rev.zip" $rev src
    if ($LASTEXITCODE -ne 0) { throw 'Revisión no disponible' }
    Expand-Archive -LiteralPath "$dir/rev.zip" -DestinationPath $dir
    $env:PYTHONPATH = "$repo\.runtime\Lib\site-packages;$dir\src"
    & $python -B .\reproducir_preparacion.py $name --wait
    if ($LASTEXITCODE -ne 0) { throw 'Revisar diferencias del ensayo' }
}
~~~

La reproducción sin `--wait` permite verificar resultados, aunque la coincidencia de tareas en CPU altera los tiempos. Los registros privados de esta comparación están en `local/latencia-<nombre>/times.json`.

| Nombre | SHA-256 de tiempos |
|---|---|
| control1 | `3ee4e313afebaa6f62fbbd4eed606443d1b64bd7734edf05ab05d6d7ba05452d` |
| candidate1 | `69e016a232d25743e56ab79a33c4719e3ae4b7b21cce844a48d17361ed16dae9` |
| candidate2 | `d040fcda3845eed2472e60c83ae05960e68c6c61fab24ad7e83aef63934865dd` |
