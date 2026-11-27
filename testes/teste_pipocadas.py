"""Pipocadas no microfone: abre o app inteiro tocando um tom continuo e grava, pela captura
por processo do Windows, exatamente o que ele entregou. Qualquer buraco de silencio ou salto
no tom e uma pipocada que os amigos ouviriam. Opcional: --carga ocupa o processador a 100%."""
import ctypes
import json
import subprocess
import sys
import time
from ctypes import byref, wintypes
from pathlib import Path

sys.coinit_flags = 0  # COM multithread, antes de importar o comtypes
import comum
from comum import check
import numpy as np
import duplicador as D

SEG, ESPERA = 20.0, 8.0
k32 = ctypes.windll.kernel32
k32.GetCurrentProcess.restype = wintypes.HANDLE
k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.SetPriorityClass(k32.GetCurrentProcess(), 0x80)  # a gravacao nao pode perder nada

if comum.indice_steam() is None:
    check("Steam Streaming Speakers presente (saida inaudivel do teste)", False)
    sys.exit(comum.resumo())

carga = []
if "--carga" in sys.argv:
    carga = [subprocess.Popen([sys.executable, "-c", "while True: pass"], creationflags=0x08000000) for _ in range(12)]
aqui = Path(__file__).parent
filho = subprocess.Popen([sys.executable, "-u", str(aqui / "_app_com_tom.py"), str(SEG + ESPERA + 1)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
try:
    cli = D._ativar_cliente(filho.pid)
    fmt = D.WAVEFORMATEX(3, D.CANAIS, D.TAXA, D.TAXA * D.CANAIS * 4, D.CANAIS * 4, 32, 0)
    flags = D.AUDCLNT_STREAMFLAGS_LOOPBACK | D.AUDCLNT_STREAMFLAGS_EVENTCALLBACK | D.AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
    cli.Initialize(0, flags, 2_000_000, 0, byref(fmt), None)  # 200 ms de folga na gravacao
    h = k32.CreateEventW(None, False, False, None)
    cli.SetEventHandle(h)
    cap = cli.GetService(byref(D.IAudioCaptureClient._iid_)).QueryInterface(D.IAudioCaptureClient)
    cli.Start()
    time.sleep(ESPERA)  # o app abre e o som comeca
    while cap.GetNextPacketSize():
        _, n, _, _, _ = cap.GetBuffer()
        cap.ReleaseBuffer(n)
    blocos, falhas_gravacao = [], 0
    fim = time.monotonic() + SEG
    while time.monotonic() < fim:
        k32.WaitForSingleObject(h, 50)
        while cap.GetNextPacketSize():
            p, n, f, _, _ = cap.GetBuffer()
            falhas_gravacao += bool(f & 1)
            if n and p and not f & 2:
                blocos.append(np.frombuffer(ctypes.string_at(p, n * D.CANAIS * 4), dtype=np.float32)[::D.CANAIS].copy())
            elif n:
                blocos.append(np.zeros(n, np.float32))
            cap.ReleaseBuffer(n)
    cli.Stop()
finally:
    for c in carga:
        c.kill()
saida_filho = filho.communicate(timeout=30)[0]
x = np.concatenate(blocos) if blocos else np.zeros(0, np.float32)
vivo = np.where(np.abs(x) > 1e-6)[0]
x = x[vivo[0]: vivo[-1] + 1] if len(vivo) else x
z = (np.abs(x) < 1e-6).astype(np.int8)
d = np.diff(np.concatenate(([0], z, [0])))
buracos = [(b - a) / 48 for a, b in zip(np.where(d == 1)[0], np.where(d == -1)[0]) if b - a >= 24]
saltos = int(np.sum(np.abs(np.diff(x)) > 0.05))  # o tom varia no maximo ~0.017 por amostra
faltas = next((json.loads(l[7:]) for l in saida_filho.splitlines() if l.startswith("FALTAS ")), None)
rotulo = " (processador a 100%)" if carga else ""
check(f"som gravado do app{rotulo}", len(x) > 48000 * (SEG - 1) and falhas_gravacao == 0, f"{len(x) / 48000:.1f} s")
check(f"nenhum buraco de silencio no som{rotulo}", not buracos, ", ".join(f"{b:.0f} ms" for b in buracos[:10]))
check(f"nenhum salto (estalo) no som{rotulo}", saltos == 0, saltos)
tardias = [t for t in (faltas or []) if t > 3]
check("buffer do app nao esvaziou depois de aberto", faltas is not None and not tardias,
      f"faltas em {faltas} s" if faltas else "")
sys.exit(comum.resumo())
