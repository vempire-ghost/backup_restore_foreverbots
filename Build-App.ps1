#requires -Version 5.1
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Test-PythonVersion {
    param([string]$Executable, [string[]]$Prefix = @())

    try {
        & $Executable @Prefix -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (4, 0) else 1)' 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Invoke-BuildPython {
    param([string]$Step, [string[]]$Arguments)

    & $venvPython @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao $Step (código de saída: $LASTEXITCODE)."
    }
}

$venvPath = Join-Path $PSScriptRoot '.venv'
$venvPython = Join-Path $venvPath 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPath)) {
    $launcher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher -and (Test-PythonVersion -Executable $launcher.Source -Prefix @('-3'))) {
        $python = $launcher.Source
        $pythonPrefix = @('-3')
    } else {
        $pythonCommand = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $pythonCommand -or -not (Test-PythonVersion -Executable $pythonCommand.Source)) {
            throw 'Python 3.11 ou mais recente da série 3 não encontrado. Instale o Python e disponibilize py ou python no PATH.'
        }
        $python = $pythonCommand.Source
        $pythonPrefix = @()
    }

    Write-Host 'Criando o ambiente virtual .venv...'
    & $python @pythonPrefix -m venv $venvPath
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao criar o ambiente virtual .venv (código de saída: $LASTEXITCODE)."
    }
}

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf) -or -not (Test-PythonVersion -Executable $venvPython)) {
    throw 'O ambiente .venv está inválido ou não usa Python 3.11+. Renomeie ou remova .venv e execute o script novamente.'
}

Write-Host 'Atualizando o pip e instalando as dependências...'
Invoke-BuildPython -Step 'atualizar o pip' -Arguments @('-m', 'pip', 'install', '--upgrade', 'pip')
Invoke-BuildPython -Step 'instalar as dependências' -Arguments @('-m', 'pip', 'install', '-r', 'requirements.txt', 'pyinstaller')

Write-Host 'Empacotando o ForeverBots Backup...'
Invoke-BuildPython -Step 'empacotar o aplicativo com o PyInstaller' -Arguments @(
    '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed', '--onefile',
    '--collect-all', 'customtkinter', '--name', 'ForeverBotsBackup',
    '--icon', (Join-Path $PSScriptRoot 'ForeverB.ico'), '--specpath', 'build', 'app\main.py'
)

$exePath = Join-Path $PSScriptRoot 'dist\ForeverBotsBackup.exe'
if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    throw "O executável não foi encontrado no caminho esperado: $exePath"
}

Write-Host "Executável gerado: $exePath"
Write-Host 'Na primeira execução, ao salvar a configuração, o config.json será criado ao lado do executável.'
