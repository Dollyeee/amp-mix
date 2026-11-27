"""Instalador: deteccoes, atalhos e registro (com nomes de teste, apagados no fim), conferencia
de assinatura digital, instalacao "seca" numa pasta de teste e remocao segura.
--rede: tambem baixa o VB-CABLE e o WebView2 dos sites oficiais e confere as assinaturas."""
import io
import os
import sys
import time
import winreg
from contextlib import redirect_stdout

import comum
from comum import check
import instalador as I

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
tmp = comum.pasta_temporaria("instalador")
foto = comum.Foto()
r = I.Relator()
try:
    check("detecta o VB-CABLE", bool(I.vbcable_instalado()), I.vbcable_instalado())
    check("detecta o WebView2", bool(I.webview2_instalado()), I.webview2_instalado())
    check("acha a Area de Trabalho e o Menu Iniciar", os.path.isdir(I.pasta_area_de_trabalho()) and os.path.isdir(I.pasta_menu_iniciar()))

    # atalhos para um caminho com espaco e acento
    alvo_dir = tmp / "pasta com espaço e acentuação"
    alvo_dir.mkdir()
    alvo = str(alvo_dir / I.NOME_EXE)
    open(alvo, "wb").write(b"MZ")
    for rotulo, base in (("Menu Iniciar", I.pasta_menu_iniciar()), ("Area de Trabalho", I.pasta_area_de_trabalho())):
        lnk = os.path.join(base, "AMP-MIX-TESTE.lnk")
        I.criar_atalho(lnk, alvo)
        _, s = I._powershell("(New-Object -ComObject WScript.Shell).CreateShortcut($env:L).TargetPath", {"L": lnk})
        check(f"atalho no {rotulo} aponta para o app", s.strip() == alvo, s.strip())
        check(f"atalho no {rotulo} e removido", I.remover_arquivo(lnk) and not os.path.exists(lnk))

    # registro: entrada de desinstalar e inicio com o Windows (nomes de teste)
    chave = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AMP-MIX-TESTE"
    run_real = I.ler_inicio()
    I.registrar_desinstalacao(str(alvo_dir), chave=chave)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, chave) as k:
        nome = winreg.QueryValueEx(k, "DisplayName")[0]
        desinst = winreg.QueryValueEx(k, "UninstallString")[0]
    check("entrada em 'Aplicativos instalados' com o nome AMP//MIX", nome == "AMP//MIX", nome)
    check("desinstalar aponta para a pasta instalada", str(alvo_dir) in desinst)
    check("le a pasta instalada de volta", I.pasta_registrada(chave) == str(alvo_dir))
    check("entrada de desinstalar e removida", I.remover_desinstalacao(chave) and not I.remover_desinstalacao(chave))
    nome_run = I.NOME_RUN
    I.NOME_RUN = "AmplificadorMic-TESTE"
    try:
        I.registrar_inicio(alvo)
        check("iniciar com o Windows grava o comando (escondido na bandeja)", (I.ler_inicio() or "").endswith("--bandeja"), I.ler_inicio())
        check("iniciar com o Windows e removido", I.remover_inicio() and I.ler_inicio() is None)
    finally:
        I.NOME_RUN = nome_run
    check("o 'iniciar com o Windows' de verdade ficou intacto", I.ler_inicio() == run_real)

    # assinatura digital
    check("arquivo sem assinatura e recusado", I.assinatura_confere(str(comum.PROJ / "amplificador.py"), I.ASSINANTES_VBCABLE)[0] is False)
    check("arquivo inexistente e recusado", I.assinatura_confere(str(tmp / "nao existe.exe"), I.ASSINANTES_VBCABLE)[0] is False)

    # instalacao seca: so copia o programa para a pasta de teste e descreve o resto
    exe = comum.PROJ / I.NOME_EXE
    if exe.exists():
        vb, wv = I.vbcable_instalado, I.webview2_instalado
        I.vbcable_instalado = I.webview2_instalado = lambda: None
        try:
            with redirect_stdout(io.StringIO()):
                res = I.instalar(r, atalho_desktop=True, iniciar_windows=True, teste_seco=str(tmp / "seco"))
        finally:
            I.vbcable_instalado, I.webview2_instalado = vb, wv
        check("instalacao seca conclui e copia o programa", res.get("ok") and os.path.isfile(res.get("exe", "")), res)
    else:
        check("(sem AmplificadorMic.exe compilado: instalacao seca pulada)", True)

    # remocao: a pasta do app some inteira; uma pasta qualquer perde so o desinstalador
    for nome_pasta in ("AMP-MIC", "outra pasta"):
        pasta = tmp / "rm" / nome_pasta
        pasta.mkdir(parents=True)
        for arq in (I.NOME_DESINSTALADOR, "alheio.txt"):
            (pasta / arq).write_text("x")
        I.agendar_remocao(str(pasta))
    check("desinstalar apaga a pasta do app", comum.esperar(lambda: not (tmp / "rm" / "AMP-MIC").exists(), 10, 0.5))
    check("desinstalar nao apaga arquivos de outra pasta",
          comum.esperar(lambda: sorted(os.listdir(tmp / "rm" / "outra pasta")) == ["alheio.txt"], 10, 0.5),
          os.listdir(tmp / "rm" / "outra pasta"))

    if "--rede" in sys.argv:
        with redirect_stdout(io.StringIO()):
            setup = I.baixar_vbcable(str(tmp / "vb"), r)
        check("baixa o VB-CABLE do site oficial com assinatura valida", os.path.isfile(setup), setup)
        arq = str(tmp / "wv2.exe")
        with redirect_stdout(io.StringIO()):
            I.baixar_arquivo(I.URL_WEBVIEW2, arq, r, "WebView2", limite=20 * 1024 * 1024)
        check("WebView2 baixado tem assinatura da Microsoft", I.assinatura_confere(arq, I.ASSINANTES_MICROSOFT)[0])
        check("assinatura da Microsoft nao passa como se fosse do VB-CABLE", not I.assinatura_confere(arq, I.ASSINANTES_VBCABLE)[0])
finally:
    foto.restaurar()
sys.exit(comum.resumo())
