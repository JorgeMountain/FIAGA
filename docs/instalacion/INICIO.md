# Primer arranque de FIAGA en Windows

Desde un clon de `main` puedes comprobar el servidor y leer una PQRS ficticia sin credenciales. La instalación inicial necesita Internet para descargar las dependencias y los modelos locales de OCR.

## 1. Preparar el entorno

Instala Git, PowerShell y `uv`. En una carpeta donde quieras crear el proyecto, ejecuta en PowerShell lo siguiente.

```powershell
git clone --branch main https://github.com/JorgeMountain/FIAGA.git
Set-Location FIAGA
git branch --show-current
uv python install 3.12
.\scripts\setup.ps1
if (-not (Test-Path -LiteralPath .env.local)) {
    Copy-Item -LiteralPath .env.example -Destination .env.local
}
```

Comprueba que la rama indicada sea `main`. Si ya tienes el repositorio, entra en su raíz, revisa `git status --short --branch` y conserva tus cambios antes de cambiar de rama. El instalador deja las dependencias en `.runtime/`. En los comandos siguientes, `dev-python.ps1` usa ese entorno y el código de `src/`.

## 2. Comprobar el arranque sin clave

```powershell
.\scripts\dev-python.ps1 scripts/check-fiaga-startup.py
```

La comprobación abre un puerto local libre, usa una bandeja temporal vacía y detiene su servidor al terminar. Si funciona, muestra «FIAGA respondió con la portada, el recorrido unificado y la bandeja temporal». Puedes seguir con la [práctica de Aula Abierta](../desarrollo/AULA_ABIERTA.md) sin iniciar otro servidor.

## 3. Abrir la interfaz con datos de práctica

Usa un puerto libre. El puerto habitual es `8772`. Para esta práctica usaremos `8782` y carpetas separadas de los expedientes operativos.

```powershell
$env:PQRS_CLARO_DATA_DIR = Join-Path $PWD 'output/qa/aula-abierta'
$env:PQRS_CLARO_CORPUS_DIR = Join-Path $env:PQRS_CLARO_DATA_DIR 'corpus'
.\scripts\start.ps1 -Port 8782
```

Deja abierta esa terminal. En otra, comprueba el servicio.

```powershell
Invoke-RestMethod http://127.0.0.1:8782/recorrido-status
```

Espera `interface=recorrido`, `mode=unified` y `library=connected`. Abre [FIAGA en el navegador](http://127.0.0.1:8782/) y selecciona **Administrador**. La biblioteca de un clon nuevo puede estar vacía.

- Si ya hay otra instancia de FIAGA en el puerto, el lanzador puede reutilizarla. Elige otro puerto libre y actualiza las dos direcciones antes de cargar datos.
- Las variables de esa terminal tienen prioridad sobre `.env.local`. Los archivos persisten al cerrar la sesión. Repite los ajustes para retomar la práctica o cambia de carpeta para empezar otra. Para detener tu servidor, pulsa `Ctrl+C`.
- Para analizar documentos con OpenAI, configura una clave autorizada en `OPENAI_API_KEY` dentro de `.env.local` y reinicia FIAGA. El proveedor puede recibir contenido y cobrar por el uso. Mantén credenciales, documentos reales y bases locales fuera de Git.

## 4. Validar cambios

Para todas las pruebas locales instala también Node.js y Google Chrome. Ejecuta `.\scripts\test.ps1` desde la raíz. Para probar un archivo Python concreto, pasa su ruta al mismo script, por ejemplo `.\scripts\test.ps1 tests/test_office_renderer.py`.

[Guía de entrega](ENTREGA.md) · [Índice de documentación](../README.md) · [Proyecto FIAGA](../../README.md)
