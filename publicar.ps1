# Publica uma nova versao do AMP//MIX no GitHub.
# Os apps instalados procuram versoes novas sozinhos, baixam e trocam na proxima abertura.
#
# Uso: aumente VERSAO em amplificador.py (ex.: 3.0 -> 3.1) e rode
#      publicar.bat "o que mudou nesta versao"

param([string]$Notas = "")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$linha = Select-String -Path "amplificador.py" -Pattern '^VERSAO = "([^"]+)"' | Select-Object -First 1
if (-not $linha) { throw "VERSAO nao encontrada em amplificador.py" }
$versao = $linha.Matches[0].Groups[1].Value
$tag = "v$versao"

cmd /c "gh release view $tag >nul 2>nul"
if ($LASTEXITCODE -eq 0) {
    throw "A versao $versao ja foi publicada. Aumente VERSAO em amplificador.py antes de publicar."
}

Write-Host "== Compilando o app $versao"
cmd /c "`"$PSScriptRoot\compilar.bat`""
if ($LASTEXITCODE -ne 0) { throw "falha ao compilar o app" }

Write-Host "== Compilando o instalador"
cmd /c "`"$PSScriptRoot\compilar_instalador.bat`""
if ($LASTEXITCODE -ne 0) { throw "falha ao compilar o instalador" }

Write-Host "== Enviando o codigo para o GitHub"
git add -A
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -m "AMP//MIX $versao"
    if ($LASTEXITCODE -ne 0) { throw "falha no commit" }
}
git tag $tag
git push origin HEAD --tags
if ($LASTEXITCODE -ne 0) { throw "falha ao enviar para o GitHub" }

Write-Host "== Criando a versao $versao"
$instalador = Join-Path $env:TEMP "Instalar-AMP-MIX.exe"
Copy-Item "Instalar AMP-MIX.exe" $instalador -Force
if (-not $Notas) { $Notas = "AMP//MIX $versao" }
gh release create $tag "AmplificadorMic.exe" $instalador --title "AMP//MIX $versao" --notes $Notas
if ($LASTEXITCODE -ne 0) { throw "falha ao criar a versao no GitHub" }
Remove-Item $instalador -Force

Write-Host ""
Write-Host "Pronto: versao $versao publicada."
Write-Host "Os apps instalados baixam sozinhos (em ate 6 horas, ou ao abrir) e trocam na proxima abertura."
