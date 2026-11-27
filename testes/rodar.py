"""Roda todos os testes do AMP//MIX e mostra o placar.

    python testes\\rodar.py            todos os testes (uns 5 minutos)
    python testes\\rodar.py --rede     inclui os downloads do instalador (VB-CABLE e WebView2)
    python testes\\rodar.py --carga    repete o teste de pipocadas com o processador a 100%
    python testes\\rodar.py buffer teto   so os testes com esses nomes

Durante os testes:
- o AMP//MIX aberto e fechado (o microfone virtual fica mudo) e reaberto no fim;
- uma janela de teste do AMP//MIX aparece e clica sozinha: nao use o teclado nesse tempo;
- todo o som vai para o Steam Streaming Speakers (ninguem ouve);
- antes de comecar, uma foto do Windows e tirada (dispositivos padrao de cada papel, volume
  geral, iniciar com o Windows, icones da bandeja); no fim tudo e devolvido e conferido.
Se o Discord estiver usando o microfone virtual (em chamada), os testes nao rodam sem --forcar.
"""
import subprocess
import sys
import time
from pathlib import Path

import comum

AQUI = Path(__file__).parent
SUITES = [  # (nome, arquivo, limite em segundos)
    ("buffer", "teste_buffer.py", 60),
    ("nucleo", "teste_nucleo.py", 120),
    ("teto", "teste_teto.py", 120),
    ("instalador", "teste_instalador.py", 300),
    ("pipocadas", "teste_pipocadas.py", 150),
    ("interface", "teste_interface.py", 600),
]


def discord_em_chamada():
    import comtypes
    import psutil
    from pycaw.pycaw import AudioUtilities, IAudioSessionControl2, IAudioSessionManager2
    comtypes.CoInitialize()
    col = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(1, 1)
    for i in range(col.GetCount()):
        disp = col.Item(i)
        if not AudioUtilities.CreateDevice(disp).FriendlyName.lower().startswith("cable output"):
            continue
        ses = disp.Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
        for k in range(ses.GetCount()):
            c = ses.GetSession(k).QueryInterface(IAudioSessionControl2)
            try:
                if c.GetState() == 1 and psutil.Process(c.GetProcessId()).name().lower().startswith("discord"):
                    return True
            except Exception:
                pass
    return False


def fechar_app():
    """Fecha o AMP//MIX aberto e devolve o caminho do executavel (para reabrir), ou None."""
    import psutil
    caminho = None
    for p in psutil.process_iter(["name", "exe"]):
        if (p.info["name"] or "").lower() == "amplificadormic.exe":
            caminho = caminho or p.info["exe"]
            try:
                p.kill()
            except Exception:
                pass
    if caminho:
        time.sleep(1.5)
    return caminho


def rodar_suite(arquivo, extra, limite):
    linhas, inicio = [], time.monotonic()
    proc = subprocess.Popen([sys.executable, "-u", str(AQUI / arquivo)] + extra, cwd=str(AQUI),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    try:
        for linha in proc.stdout:
            linha = linha.rstrip()
            if linha.startswith(("PASS ", "FAIL ", "====", "  FALHOU")) or "Traceback" in linha or "Error" in linha[:40]:
                print("   " + linha, flush=True)
            linhas.append(linha)
            if time.monotonic() - inicio > limite:
                proc.kill()
                linhas.append("FAIL tempo esgotado")
                break
        proc.wait(timeout=30)
    except Exception as e:
        proc.kill()
        linhas.append(f"FAIL {e}")
    passou = sum(l.startswith("PASS ") for l in linhas)
    falhou = sum(l.startswith("FAIL ") for l in linhas)
    tem_placar = any(l.startswith("====") for l in linhas)
    if (proc.returncode not in (0, None) and not falhou) or not tem_placar:
        falhou += 1
        print("   FAIL a suite terminou sem chegar ao placar; ultimas linhas:\n      " + "\n      ".join(linhas[-8:]), flush=True)
    return passou, falhou, round(time.monotonic() - inicio)


def principal():
    nomes = [a for a in sys.argv[1:] if not a.startswith("--")]
    suites = [s for s in SUITES if not nomes or s[0] in nomes]
    if discord_em_chamada() and "--forcar" not in sys.argv:
        print("O Discord esta usando o microfone virtual (em chamada?). Os testes fecham o AMP//MIX por uns minutos.")
        print("Rode de novo com --forcar para testar mesmo assim.")
        return 2
    app = fechar_app()
    foto = comum.Foto()
    placar = []
    try:
        for nome, arquivo, limite in suites:
            extra = [a for a in ("--rede",) if a in sys.argv and nome == "instalador"]
            print(f"\n== {nome}", flush=True)
            placar.append((nome,) + rodar_suite(arquivo, extra, limite))
            if nome == "pipocadas" and "--carga" in sys.argv:
                print("\n== pipocadas com o processador a 100%", flush=True)
                placar.append(("pipocadas (carga)",) + rodar_suite(arquivo, ["--carga"], limite))
    finally:
        comum.parar_tons()
        foto.restaurar()
        difs = foto.diferencas()
        if app:
            subprocess.Popen([app, "--bandeja"], creationflags=0x00000008)  # DETACHED_PROCESS
    print("\n=============== PLACAR ===============")
    for nome, passou, falhou, seg in placar:
        print(f"  {'OK   ' if not falhou else 'FALHA'} {nome:18} {passou:3} passaram, {falhou} falharam   ({seg} s)")
    print(f"  {'OK   ' if not difs else 'FALHA'} {'Windows restaurado':18} " + ("igual ao de antes dos testes" if not difs else str(difs)))
    if app:
        print("  AMP//MIX reaberto na bandeja.")
    return 0 if all(not p[2] for p in placar) and not difs else 1


if __name__ == "__main__":
    sys.exit(principal())
