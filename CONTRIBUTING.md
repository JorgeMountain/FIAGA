# Colaborar con FIAGA

Empieza por el [primer arranque](docs/instalacion/INICIO.md) y la [práctica sin IA](docs/desarrollo/AULA_ABIERTA.md). El [mapa de módulos](docs/arquitectura/ARQUITECTURA.md) y el [recorrido de una PQRS](docs/flujos/EXPEDIENTE.md) permiten seguir una operación desde la pantalla hasta sus datos. El paquete Python conserva el nombre `pqrs_claro`.

## Preparar una rama

La rama predeterminada es `main`. `master` es una referencia histórica de solo lectura. Los cambios en `main` se integran por pull request (PR). Antes de cambiar de rama comprueba que has guardado tus cambios locales.

```powershell
git status --short --branch
git fetch origin
git switch main
git pull --ff-only origin main
git switch -c docs/guia-de-ejemplo
```

Sustituye el nombre del ejemplo por una descripción breve. Usa `docs/` para guías, `feat/` para funcionalidades, `fix/` para correcciones y `test/` para pruebas. Si tu clon antiguo señala a `master` como rama remota predeterminada, actualiza esa referencia con `git remote set-head origin -a` después de `git fetch origin`.

## Entorno de desarrollo

Instala las dependencias con `.\scripts\setup.ps1`. El control de arranque y la práctica local funcionan sin claves. Para trabajar en un equipo que ya tiene expedientes, separa los datos y el corpus y usa un puerto libre.

```powershell
$env:PQRS_CLARO_DATA_DIR = Join-Path $PWD 'output/qa/mi-cambio'
$env:PQRS_CLARO_CORPUS_DIR = Join-Path $env:PQRS_CLARO_DATA_DIR 'corpus'
.\scripts\start.ps1 -Port 8782
```

Los valores del proceso tienen prioridad sobre los de `.env.local`. Dos instancias que usan el mismo directorio comparten expedientes incluso en puertos distintos.

## Cambios y validación

1. Localiza la pantalla, la ruta de API, el servicio y las [relaciones entre datos](docs/bases-de-datos/MODELO.md) del cambio.
2. Conserva los originales, las revisiones y la confirmación humana. Comprueba que volver a una etapa guardada recupera su resultado sin repetir llamadas de IA.
3. Para cambios de interfaz, comprueba la navegación en escritorio y en una ventana estrecha. Para cambios en búsqueda, usa primero las [15 PQRS ficticias](docs/evaluaciones/BENCHMARK_RAG.md). Las [73 consultas de referencia](docs/evaluaciones/README.md) requieren el corpus y la muestra autorizados.
4. Si modificas una guía, revisa sus enlaces y su índice, ejecuta los ejemplos locales y distingue las pruebas con coste. Mantén las instrucciones anteriores en el [archivo histórico](docs/historico/README.md).
5. Para comprobar el código completo en Windows, instala Node.js y Google Chrome además de las dependencias del proyecto. Las pruebas usan datos temporales y dobles de los proveedores.

```powershell
.\scripts\test.ps1
.\scripts\dev-python.ps1 -m ruff check src tests scripts
$jsTests = @(Get-ChildItem tests -Filter 'test_*.mjs' -File | ForEach-Object FullName)
node --test @jsTests
git diff --check
```

La interfaz es JavaScript modular sin compilación npm. Python y sus herramientas
usan `scripts/dev-python.ps1`, que carga `.runtime/`. Las dependencias se declaran
en `pyproject.toml` y las versiones resueltas se conservan en `uv.lock`.

### Pruebas locales por cambio

Para comprobar solo el trabajo de tu rama frente a `origin/main`, actualiza la
referencia y ejecuta la selección desde la raíz del proyecto.

```powershell
git fetch origin main
.\scripts\test.ps1 -Changed
```

Puedes indicar otra base, por ejemplo `.\scripts\test.ps1 -Changed HEAD` para
revisar solo el trabajo sin confirmar. El modo local incluye cambios preparados,
sin preparar y archivos nuevos que Git no ignora. Si no hay diferencias o la
base es desconocida, se elige la verificación completa. Para consultar el plan
sin ejecutar las pruebas, usa `.\scripts\dev-python.ps1 -m scripts.ci_scope --local origin/main`.
La ejecución habitual de `.\scripts\test.ps1` sigue disponible, al igual que
`.\scripts\test.ps1 tests/test_preanalysis.py` para un archivo concreto.

### Pruebas en GitHub

Para los PR hacia `main` y `master`, [el flujo de verificación](.github/workflows/fiaga.yml)
evalúa todos los archivos modificados desde el antepasado común de las ramas.
Una eliminación también cuenta. En un cambio de nombre se revisan las dos rutas.

| Cambios en el PR | Comprobaciones |
| --- | --- |
| Solo guías, plantillas Markdown de GitHub o informes `medicion-*.json` bajo `docs/` | Lectura, formato, enlaces locales y títulos enlazados en Markdown |
| Diagramas, imágenes o HTML de documentación, con o sin guías | Las anteriores y las pruebas de diagramas en Chrome sin conexión |
| Interfaz estática, JavaScript o pruebas de navegador | JavaScript, aprobación, Chrome y pruebas Python del recorrido y sus rutas |
| Módulos Python con selección definida | Pruebas del área, pruebas que mencionan el módulo y, si corresponde, recorridos en Chrome |
| Recuperación y evaluación de fuentes (RAG) | Recuperación, selección de citas, requisitos, cobertura, alcance, procedencia e integración |
| Configuración, permisos, almacenamiento, dependencias, CI, rutas desconocidas o interfaz y backend juntos | Suite completa con Python, JavaScript, aprobación y Chrome |

El [verificador](scripts/check_docs.py) contrasta las rutas con Git, incluidas las
mayúsculas y las referencias `@docs/…md` de los visores. Comprueba las anclas de
encabezados Markdown con `#`. Los enlaces externos quedan fuera de esta prueba.

La [selección de pruebas](scripts/ci_scope.py) usa la suite completa si la comparación
falla o queda vacía. Para revisar los documentos localmente, ejecuta
`python scripts/check_docs.py`. Con las dependencias de navegador instaladas,
`python -m pytest -q -o 'python_files=check_*diagram*_browser.py' tests` ejecuta
solo las pruebas de diagramas. El grupo `browser` incluye Pillow para validar
las imágenes. La prueba de descarga comprueba el pseudocódigo publicado.

El selector acumula los grupos necesarios cuando cambia más de un módulo. Si
un archivo de pruebas proporciona funciones a otros, se ejecuta la suite completa.
Los trabajos de Python se distribuyen entre uno y cuatro equipos Windows por
módulos enteros. El reparto usa pesos estimados y cada grupo registra sus diez
pruebas más lentas. El arranque y Ruff se comprueban una vez. Solo se descarga el
modelo semántico o el de OCR en el grupo que lo necesita. La comprobación de
Python exige que todos los grupos seleccionados terminen correctamente.

Una actualización del mismo PR espera a que termine la ejecución activa. Si
solo se corrige Markdown documental en un PR interno ya verificado, se comprueban
los documentos y se puede [reutilizar el resultado](scripts/ci_reuse.py). Se exige
una ejecución correcta del mismo PR y la misma base, con una huella coincidente
de todos los demás archivos del árbol de integración. Si falta la constancia,
cambia el código o falla la consulta, se ejecuta el plan normal del PR.

### Verificación nocturna y manual

El flujo [Verificación de FIAGA](https://github.com/JorgeMountain/FIAGA/actions/workflows/fiaga.yml)
está programado todos los días a las 02:17 de Colombia (07:17 UTC) sobre `main`.
También puede iniciarse desde **Actions → Verificación de FIAGA → Run workflow**.
Ambas modalidades fuerzan la verificación completa sin reutilizar resultados de PR.
Los trabajos usan datos de prueba en GitHub y modelos públicos. No requieren la
biblioteca institucional, expedientes reales ni credenciales de servicios de IA.

## Qué incluir en Git

Incluye código, pruebas, documentación, recursos públicos de interfaz con su
licencia y ejemplos ficticios. Revisa `git diff --cached` antes de publicar.

Guarda los informes y capturas de trabajo en `output/qa/`; los ensayos desechables
pueden ir en `tmp/`. No incluyas `.env.local`, claves, tokens Gmail, bases SQLite,
originales de expedientes ni copias de bibliotecas. `.env.example` contiene opciones
vacías o de ejemplo. La [guía de entrega](docs/instalacion/ENTREGA.md) explica cómo separar la
transferencia del código de una eventual migración de datos autorizada.

## Publicar y revisar

Prepara solo los archivos de tu cambio y revisa `git diff --cached` y `git diff --cached --check` antes de crear el commit. Publica tu rama con `git push -u origin HEAD` y abre un [PR hacia `main`](https://github.com/JorgeMountain/FIAGA/compare). Explica el resultado esperado, las pruebas realizadas y los límites de lo que verificaste.

Revisa los resultados de [GitHub Actions](.github/workflows/fiaga.yml) y resuelve las conversaciones pendientes antes de integrar. La protección de `main` exige un PR y permite que una persona que trabaja sola lo integre sin una aprobación adicional. Después de la integración, elimina la rama de trabajo si ya no contiene cambios pendientes. El [registro histórico de ramas](docs/historico/RAMAS.md) permite consultar los cortes anteriores.
