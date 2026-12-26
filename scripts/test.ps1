$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $python = Join-Path $PSScriptRoot 'dev-python.ps1'
    $changed = $args.Count -gt 0 -and $args[0] -eq '-Changed'
    if ($args.Count -gt 0 -and -not $changed) {
        & $python -m pytest -q @args
        exit $LASTEXITCODE
    }

    $full = $true
    $frontend = $true
    $diagrams = $false
    $testFiles = @()
    $lintPaths = @('src', 'tests')
    if ($changed) {
        $base = if ($args.Count -eq 1) { 'origin/main' } else { $args[1] }
        if ($args.Count -gt 2 -or [string]::IsNullOrWhiteSpace($base) -or $base.StartsWith('-')) {
            throw 'Uso: .\scripts\test.ps1 -Changed [referencia]'
        }
        $json = & $python -m scripts.ci_scope --local $base
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $plan = ($json -join [Environment]::NewLine) | ConvertFrom-Json
        if ($plan.scope -notin @('docs', 'diagrams', 'frontend', 'python', 'rag', 'full') -or
            $plan.tests -isnot [array] -or $plan.frontend -isnot [bool] -or $plan.diagrams -isnot [bool]) {
            throw 'El selector de pruebas no produjo un plan valido.'
        }
        Write-Host "FIAGA - $($plan.scope) frente a $base"
        & $python scripts/check_docs.py
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        if ($plan.scope -eq 'docs') { exit 0 }
        $full = $plan.scope -eq 'full'
        $frontend = $full -or $plan.frontend
        $diagrams = $plan.diagrams
        $lintPaths += 'scripts'
        if (-not $full) {
            $testFiles = @($plan.tests)
            if ($plan.scope -in @('python', 'rag') -and $testFiles.Count -eq 0) {
                throw 'Faltan pruebas de Python para el cambio.'
            }
            foreach ($file in $testFiles) {
                if ($file -isnot [string] -or $file -notmatch '\Atests/(?:[\w-]+/)*(?:test_[\w-]+|[\w-]+_test)\.py\z') {
                    throw 'Ruta de prueba no valida.'
                }
            }
        }
    }

    if ($full -or $testFiles.Count -gt 0) {
        & $python -m ruff check @lintPaths
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        if ($changed) {
            # Keep the startup probe off the configured corpus and running server.
            $savedCorpus = $env:PQRS_CLARO_CORPUS_DIR
            try {
                $env:PQRS_CLARO_CORPUS_DIR = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
                & $python scripts/check-fiaga-startup.py
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            } finally { $env:PQRS_CLARO_CORPUS_DIR = $savedCorpus }
        }
        & $python -m pytest -q @testFiles
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    if ($frontend) {
        node --test tests/*.mjs
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        if ($changed) {
            node --experimental-vm-modules scripts/check_review_approval.mjs
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
    }
    if ($frontend -or $diagrams) {
        $pattern = if ($frontend) { 'check_*_browser.py' } else { 'check_*diagram*_browser.py' }
        & $python -PythonArgs @('-m', 'pytest', '-q', '-ra', '-o', "python_files=$pattern", 'tests')
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    exit 0
} finally { Pop-Location }
