# Reconstruir la Ola 6 de FIAGA desde la Ola 5

`python -m scripts.rebuild_corpus` coordina las 18 operaciones de la
[receta de la Ola 6](medicion-ola6.md). Produce una copia auditable en
`<trabajo>/corpus`. El comando mantiene la configuración de FIAGA y los
respaldos existentes. Solo `--execute` ejecuta procesos y escribe resultados.

El censo corresponde a los **11.748 PDF pendientes** de la
[Ola 5](OLA_5.md). El inventario rechaza otra cohorte. Las rutas de los
originales y los extractos registrados en el catálogo deben seguir accesibles.
La auditoría reutiliza el corte físico de la Ola 3B sin iniciar PostgreSQL.

## Inspección

Desde la raíz del repositorio, usar el entorno Python de FIAGA. Para la ejecución
completa se necesitan Windows con OCR en español, los pesos locales de Indra
Tiny y el modelo de vectores de FIAGA. El siguiente ejemplo de PowerShell
permite cambiar cada ruta de forma independiente.

```powershell
$raiz = 'E:\Archivo FIAGA'
$plan = @(
    '--source',      "$raiz\ola5\corpus",
    '--work',        "$raiz\reconstruccion-nueva",
    '--inventory',   "$raiz\ola3b\audit",
    '--names',       "$raiz\ola4\inventory\locators.sqlite",
    '--large-books', "$raiz\ola5\hojas\overflow.sqlite"
)
python -B -m scripts.rebuild_corpus @plan
python -B -m scripts.rebuild_corpus @plan --check
```

El primer comando muestra los pasos incluso si faltan archivos. El segundo
comprueba la presencia de las entradas y las salidas ya registradas. Ninguno
crea el directorio de trabajo. La comprobación de contenido se realiza durante
la ejecución de cada etapa.

- Conservar junto a la carpeta `corpus` anterior los archivos `coverage.json`,
  `audit_post/summary.json` y `audit_post/archivo.sqlite`.
- En el inventario físico se necesitan `origen.sqlite`, `fisico.sqlite` y
  `archivo.sqlite` del mismo corte.
- Elegir una carpeta nueva o vacía fuera del repositorio, de las entradas y
  del corpus activo. Conservar allí el registro, los extractos,
  las lecturas y los informes. Pueden contener rutas y datos privados.

## Ejecución por etapas

Se puede ejecutar todo con `python -m scripts.rebuild_corpus @plan --execute`.
Para revisar el avance por bloques, usar las mismas entradas y cambiar solo
el último paso incluido.

```powershell
python -m scripts.rebuild_corpus @plan --execute --until inventory
python -m scripts.rebuild_corpus @plan --execute --until prepare
python -m scripts.rebuild_corpus @plan --execute --until verify
python -m scripts.rebuild_corpus @plan --execute
```

| Etapas en orden | Resultado |
| --- | --- |
| `snapshot`, `inventory` | Copia independiente de cuatro bases y censo de originales por huella. |
| `ocr`, `review`, `rescue-0`, `rescue-1` | OCR en español, segunda lectura de páginas insuficientes y dos particiones de recuperación con Indra. |
| `prepare`, `apply`, `install` | Cotejo de las páginas, integración de transcripciones y registro de localizadores. |
| `norm`, `dossiers`, `sap`, `hints`, `books` | Índices de normas, expedientes, SAP, nombres y libros extensos. |
| `verify`, `vectors`, `derived`, `audit` | Comprobación literal, vectores, revisión de derivados y comparación de cobertura con la generación anterior. |

Las etapas se ejecutan en serie. Para ajustar los procesos internos, añadir a
`$plan` las opciones necesarias desde el inicio. Los valores predeterminados son
`--ocr-workers 11`, `--review-workers 3`, `--seal-workers 2` y `--install-workers 5`.

## Interrupciones y resultados

`rebuild.json` registra los comandos, las rutas, el tamaño y la fecha de las
entradas, la versión del corpus de partida y las etapas completadas. El comando
comprueba estos datos al reanudar. Un fallo de proceso o la ausencia de un
informe esperado detienen la secuencia. La marca `.rebuild.lock` impide que
dos ejecuciones escriban simultáneamente en la misma carpeta.

Si se interrumpe `ocr`, `review`, `rescue-0`, `rescue-1` o `prepare`, se puede
repetir el comando para reutilizar resultados por huella. Si se usó una señal
`STOP-ocr`, `STOP-review`, `STOP-rescue` o `STOP-seal`, retirarla antes de
continuar. Si se interrumpió otra operación, cambiaron las entradas o quedó un
bloqueo tras un cierre abrupto, conservar la copia parcial para el diagnóstico
y elegir otra carpeta de trabajo.

Al terminar, revisar `coverage.json`, `audit_post/summary.json`,
`verify-stats.json`, `vectors-stats.json` y `derived-6.json`. La activación
y la [evaluación emparejada de las 73 consultas](medicion-ola6.md#evaluación)
son pasos independientes.
