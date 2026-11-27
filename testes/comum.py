"""Pecas comuns dos testes do AMP//MIX.

- PROJ: pasta do projeto (os testes importam o app de la)
- check(): registra PASS/FAIL e imprime uma linha por verificacao
- tom_isolado(): toca um tom inaudivel (Steam Streaming Speakers) num processo
  "tom_teste.exe", fora da arvore do teste. O Windows guarda a saida e o volume
  escolhidos POR PROGRAMA: com um nome proprio, o que os testes fazem com o tom
  nunca vale para o python.exe do teste nem para outros programas.
- Foto: guarda o estado do Windows que os testes tocam (padroes de cada papel,
  volume geral, inicio com o Windows, icones da bandeja) e devolve no fim.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
from pathlib import Path

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ))
STEAM = "Steam Streaming Speakers"  # saida que ninguem ouve: o som dos testes vai para ela
EXE_TOM = "tom_teste.exe"
EXE_FALA = "fala_teste.exe"  # segundo "programa" de teste (quem fala, no teste de abaixar)

RES = []


def check(nome, cond, detalhe=""):
    RES.append((nome, bool(cond), str(detalhe)))
    print(("PASS " if cond else "FAIL ") + nome + (f"  [{detalhe}]" if detalhe != "" else ""), flush=True)
    return bool(cond)


def resumo():
    """Imprime o placar e devolve o codigo de saida (0 = tudo passou)."""
    falhas = [r for r in RES if not r[1]]
    print(f"==== {len(RES) - len(falhas)} de {len(RES)} passaram ====", flush=True)
    for nome, _, det in falhas:
        print("  FALHOU:", nome, det, flush=True)
    return 1 if falhas else 0


def esperar(cond, limite=4.0, passo=0.1):
    fim = time.time() + limite
    while time.time() < fim:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(passo)
    return False


def pasta_temporaria(nome):
    return Path(tempfile.mkdtemp(prefix=f"ampmix_{nome}_"))


def indice_steam():
    import sounddevice as sd
    wasapi = next(i for i, h in enumerate(sd.query_hostapis()) if "WASAPI" in h["name"])
    return next((i for i, d in enumerate(sd.query_devices())
                 if d["hostapi"] == wasapi and d["max_output_channels"] > 0 and STEAM in d["name"]), None)


def tom_isolado(segundos=300, amplitude=0.5, nome=EXE_TOM, freq=440):
    """Abre o tom e devolve o psutil.Process dele (ou None se nao houver o Steam Streaming Speakers)."""
    import psutil
    steam = indice_steam()
    if steam is None:
        return None
    base = Path(sys.base_prefix)
    pasta = Path(tempfile.gettempdir()) / "ampmix_tom"
    pasta.mkdir(exist_ok=True)
    exe = pasta / nome
    if not exe.exists():
        shutil.copy2(base / "python.exe", exe)
    for dll in base.glob("*.dll"):  # python3xx.dll, vcruntime...
        if not (pasta / dll.name).exists():
            shutil.copy2(dll, pasta / dll.name)
    marca = f"#tom-ampmix-{os.getpid()}-{nome}"
    codigo = ("import numpy as np, sounddevice as sd; "
              f"t=np.arange(48000*{int(segundos)})/48000; x=({amplitude}*np.sin(2*np.pi*{freq}*t)).astype('float32'); "
              f"sd.play(np.column_stack([x,x]), 48000, device={steam}, extra_settings=sd.WasapiSettings(auto_convert=True)); sd.wait() {marca}")
    env = dict(os.environ, PYTHONHOME=str(base))
    # "start": o tom fica fora da arvore de processos do teste (o mixer ignora os filhos do proprio app)
    subprocess.Popen(["cmd", "/c", "start", "", "/min", str(exe), "-c", codigo], env=env, creationflags=0x08000000)
    for _ in range(100):
        for p in psutil.process_iter(["name", "cmdline"]):
            try:
                if (p.info["name"] or "").lower() == nome and any(marca in c for c in (p.info["cmdline"] or [])):
                    return p
            except Exception:
                pass
        time.sleep(0.1)
    return None


def isolar_nivelador(n):
    """O teto e o "abaixar quando falam" valem para todos os programas do PC. Nos testes, so os
    tons de teste entram: o seu jogo, navegador ou Discord nunca abaixam (nem o volume geral)."""
    nv = n.nivelador
    original = nv.definir_fontes

    def so_testes(faixas, mestre):
        original([f for f in faixas if f.chave in (EXE_TOM, EXE_FALA)], None)

    nv.definir_fontes = so_testes
    so_testes(n.faixas, None)


def parar_tons():
    import psutil
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() in (EXE_TOM, EXE_FALA):
            try:
                p.kill()
            except Exception:
                pass


# ---------------------------------------------------------------- foto do Windows
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_ICONES = r"Control Panel\NotifyIconSettings"


class Foto:
    """Estado do Windows que os testes podem tocar. Foto() tira; .restaurar() devolve; .diferencas() compara."""

    def __init__(self):
        self.dados = self._ler()

    @staticmethod
    def _ler():
        import comtypes
        import sistema
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        comtypes.CoInitialize()
        d = {"padroes": {f"{f}_{p}": v for (f, p), v in sistema.padroes().items()}}
        try:
            disp = AudioUtilities.GetDeviceEnumerator().GetDefaultAudioEndpoint(0, 1)
            vol = disp.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)
            d["volume"] = {"id": d["padroes"]["0_1"], "nivel": round(vol.GetMasterVolumeLevelScalar(), 3), "mudo": bool(vol.GetMute())}
        except Exception:
            d["volume"] = None
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN) as k:
            d["run"] = {n: [v, t] for n, v, t in (winreg.EnumValue(k, i) for i in range(winreg.QueryInfoKey(k)[1]))}
        icones = {}
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _ICONES) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    sub = winreg.EnumKey(k, i)
                    try:
                        with winreg.OpenKey(k, sub) as s:
                            try:
                                icones[sub] = winreg.QueryValueEx(s, "IsPromoted")[0]
                            except OSError:
                                icones[sub] = None
                    except OSError:
                        pass
        except OSError:
            pass
        d["icones"] = icones
        return d

    def diferencas(self):
        agora = self._ler()
        difs = []
        for chave in ("padroes", "volume", "run"):
            if agora[chave] != self.dados[chave]:
                difs.append((chave, self.dados[chave], agora[chave]))
        mudaram = {s: v for s, v in agora["icones"].items() if s in self.dados["icones"] and self.dados["icones"][s] != v}
        if mudaram:
            difs.append(("icones", {s: self.dados["icones"][s] for s in mudaram}, mudaram))
        return difs

    def restaurar(self):
        import comtypes
        import sistema
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        comtypes.CoInitialize()
        sistema.restaurar_padroes({(int(k[0]), int(k[2])): v for k, v in self.dados["padroes"].items()})
        v = self.dados["volume"]
        if v:
            try:
                en = AudioUtilities.GetDeviceEnumerator()
                col = en.EnumAudioEndpoints(0, 1)
                for n in range(col.GetCount()):
                    disp = col.Item(n)
                    if disp.GetId() == v["id"]:
                        vol = disp.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)
                        vol.SetMasterVolumeLevelScalar(v["nivel"], None)
                        vol.SetMute(int(v["mudo"]), None)
            except Exception:
                pass
        agora = self._ler()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0, winreg.KEY_ALL_ACCESS) as k:
            for nome in set(agora["run"]) - set(self.dados["run"]):
                if "amplificador" in nome.lower() or "amp-mi" in nome.lower():  # so o que e nosso
                    winreg.DeleteValue(k, nome)
            for nome, (valor, tipo) in self.dados["run"].items():
                if agora["run"].get(nome) != [valor, tipo]:
                    winreg.SetValueEx(k, nome, 0, tipo, valor)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _ICONES) as k:
                for sub, valor in self.dados["icones"].items():
                    if sub not in agora["icones"] or agora["icones"][sub] == valor:
                        continue
                    try:
                        with winreg.OpenKey(k, sub, 0, winreg.KEY_ALL_ACCESS) as s:
                            if valor is None:
                                try:
                                    winreg.DeleteValue(s, "IsPromoted")
                                except OSError:
                                    pass
                            else:
                                winreg.SetValueEx(s, "IsPromoted", 0, winreg.REG_DWORD, valor)
                    except OSError:
                        pass
        except OSError:
            pass
