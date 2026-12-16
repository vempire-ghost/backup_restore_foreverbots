@echo off
setlocal

set "ROOT=J:\WoWForever"
set "DEST=C:\Users\vempire_ghost\OneDrive\backup_forever"

echo Executando backup do ForeverBots...

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\repack\Backup-Now.ps1"

if errorlevel 1 (
    echo ERRO: Falha ao gerar o backup.
    pause
    exit /b 1
)

echo.
echo Copiando backups para o OneDrive...

robocopy "%ROOT%\backups" "%DEST%" /E /Z /R:3 /W:5

if errorlevel 8 (
    echo ERRO: Falha na copia dos backups.
    pause
    exit /b 1
)

echo.
echo Removendo backups manuais antigos do OneDrive...

powershell.exe -NoProfile -Command "$ErrorActionPreference = 'Stop'; Get-ChildItem -LiteralPath '%DEST%' -Directory -Filter 'pre-manual-*' | Sort-Object Name -Descending | Select-Object -Skip 5 | Remove-Item -Recurse -Force"

if errorlevel 1 (
    echo ERRO: Falha na limpeza dos backups antigos.
    pause
    exit /b 1
)

echo.
echo Backup concluido e copiado com sucesso!
pause