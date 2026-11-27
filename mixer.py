"""Mixer por programa: usa as sessoes de audio do proprio Windows.

Cada programa que toca som vira uma Faixa com volume, mudo e medidor. O
Roteador escolhe em qual dispositivo cada programa toca (o mesmo recurso da
tela "Mixer de volume" das Configuracoes do Windows).
"""

import ctypes
import os
import struct
from ctypes import HRESULT, POINTER, WINFUNCTYPE, byref, c_int, c_uint, c_void_p, c_wchar_p

import comtypes
import psutil
from comtypes import GUID
from pycaw.pycaw import (
    AudioUtilities, IAudioMeterInformation, IAudioSessionControl2,
    IAudioSessionManager2, ISimpleAudioVolume,
)

CHAVE_SISTEMA = "~sistema"
_nomes = {}  # pid -> (chave, nome de exibicao)


def _descricao_exe(caminho):
    """Campo 'Descricao do arquivo' do executavel (ex.: 'Google Chrome')."""
    try:
        ver = ctypes.windll.version
        tam = ver.GetFileVersionInfoSizeW(caminho, None)
        if not tam:
            return None
        buf = ctypes.create_string_buffer(tam)
        if not ver.GetFileVersionInfoW(caminho, 0, tam, buf):
            return None
        p, n = c_void_p(), c_uint()
        if not ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", byref(p), byref(n)) or n.value < 4:
            return None
        idioma, pagina = struct.unpack("HH", ctypes.string_at(p.value, 4))
        bloco = f"\\StringFileInfo\\{idioma:04x}{pagina:04x}\\FileDescription"
        if ver.VerQueryValueW(buf, bloco, byref(p), byref(n)) and n.value:
            return ctypes.wstring_at(p.value, n.value).rstrip("\0").strip() or None
    except Exception:
        pass
    return None


def _identificar(pid):
    """(chave, nome de exibicao, caminho do executavel) de um processo."""
    if pid in _nomes:
        return _nomes[pid]
    try:
        proc = psutil.Process(pid)
        exe = proc.name()
        try:
            caminho = proc.exe()
            descricao = _descricao_exe(caminho)
        except Exception:
            caminho, descricao = "", None
        base = os.path.splitext(exe)[0]
        resultado = (exe.lower(), descricao or base, caminho)
    except Exception:
        resultado = (f"pid{pid}", f"Processo {pid}", "")
    if len(_nomes) > 500:
        _nomes.clear()
    _nomes[pid] = resultado
    return resultado


_icones = {}  # caminho -> data URL (ou None)


def icone_exe(caminho, tam=48):
    """Icone do executavel como data URL PNG (None se nao der para extrair)."""
    if not caminho:
        return None
    if caminho in _icones:
        return _icones[caminho]
    resultado = None
    try:
        import base64
        import io
        from ctypes import wintypes

        from PIL import Image

        class SHFILEINFOW(ctypes.Structure):
            _fields_ = [("hIcon", c_void_p), ("iIcon", c_int), ("dwAttributes", wintypes.DWORD),
                        ("szDisplayName", ctypes.c_wchar * 260), ("szTypeName", ctypes.c_wchar * 80)]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        shell32, user32, gdi32 = ctypes.windll.shell32, ctypes.windll.user32, ctypes.windll.gdi32
        shell32.SHGetFileInfoW.argtypes = [c_wchar_p, wintypes.DWORD, c_void_p, c_uint, c_uint]
        shell32.SHGetFileInfoW.restype = c_void_p
        user32.GetDC.argtypes, user32.GetDC.restype = [c_void_p], c_void_p
        user32.ReleaseDC.argtypes = [c_void_p, c_void_p]
        user32.DestroyIcon.argtypes = [c_void_p]
        user32.DrawIconEx.argtypes = [c_void_p, c_int, c_int, c_void_p, c_int, c_int, c_uint, c_void_p, c_uint]
        gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [c_void_p], c_void_p
        gdi32.CreateDIBSection.argtypes = [c_void_p, c_void_p, c_uint, POINTER(c_void_p), c_void_p, c_uint]
        gdi32.CreateDIBSection.restype = c_void_p
        gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [c_void_p, c_void_p], c_void_p
        gdi32.DeleteObject.argtypes = [c_void_p]
        gdi32.DeleteDC.argtypes = [c_void_p]

        info = SHFILEINFOW()
        if shell32.SHGetFileInfoW(caminho, 0, byref(info), ctypes.sizeof(info), 0x100) and info.hIcon:
            tela = user32.GetDC(None)
            mem = gdi32.CreateCompatibleDC(tela)
            cab = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), tam, -tam, 1, 32, 0, 0, 0, 0, 0, 0)
            bits = c_void_p()
            bmp = gdi32.CreateDIBSection(mem, byref(cab), 0, byref(bits), None, 0)
            antigo = gdi32.SelectObject(mem, bmp)
            user32.DrawIconEx(mem, 0, 0, info.hIcon, tam, tam, 0, None, 3)
            dados = ctypes.string_at(bits, tam * tam * 4)
            gdi32.SelectObject(mem, antigo)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, tela)
            user32.DestroyIcon(info.hIcon)
            img = Image.frombuffer("RGBA", (tam, tam), dados, "raw", "BGRA", 0, 1)
            if img.getextrema()[3][1] == 0:  # icone antigo sem canal alfa
                img.putalpha(255)
            saida = io.BytesIO()
            img.save(saida, "PNG")
            resultado = "data:image/png;base64," + base64.b64encode(saida.getvalue()).decode()
    except Exception:
        resultado = None
    _icones[caminho] = resultado
    return resultado


class Faixa:
    """Todas as sessoes de audio de um mesmo programa."""

    def __init__(self, chave, nome, caminho=""):
        self.chave = chave
        self.nome = nome
        self.caminho = caminho
        self.pids = set()
        self.ativo = False
        self._volumes = []
        self._medidores = []

    @property
    def sistema(self):
        return self.chave == CHAVE_SISTEMA

    def volume(self):
        try:
            return max(v.GetMasterVolume() for v in self._volumes)
        except Exception:
            return 1.0

    def definir_volume(self, valor):
        valor = min(max(float(valor), 0.0), 1.0)
        for v in self._volumes:
            try:
                v.SetMasterVolume(valor, None)
            except Exception:
                pass

    aplicar = definir_volume

    def mudo(self):
        try:
            return all(v.GetMute() for v in self._volumes)
        except Exception:
            return False

    def definir_mudo(self, mudo):
        for v in self._volumes:
            try:
                v.SetMute(1 if mudo else 0, None)
            except Exception:
                pass

    def pico(self):
        pico = 0.0
        for m in self._medidores:
            try:
                pico = max(pico, m.GetPeakValue())
            except Exception:
                pass
        return pico


def listar_faixas(ignorar=()):
    """Uma Faixa por programa com sessao de audio aberta, em ordem alfabetica.

    `ignorar`: pids que nao entram na lista (o proprio app e seus processos filhos).
    """
    faixas = {}
    try:
        dispositivos = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(0, 1)
        total = dispositivos.GetCount()
    except Exception:
        return []
    for n in range(total):
        try:
            gerente = dispositivos.Item(n).Activate(
                IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None
            ).QueryInterface(IAudioSessionManager2)
            sessoes = gerente.GetSessionEnumerator()
            quantas = sessoes.GetCount()
        except Exception:
            continue
        for k in range(quantas):
            try:
                ctl = sessoes.GetSession(k).QueryInterface(IAudioSessionControl2)
                estado = ctl.GetState()
                if estado == 2:  # sessao expirada
                    continue
                pid = ctl.GetProcessId()
                if pid and pid in ignorar:
                    continue
                if pid == 0 or ctl.IsSystemSoundsSession() == 0:
                    chave, nome, caminho = CHAVE_SISTEMA, "Sons do sistema", ""
                else:
                    chave, nome, caminho = _identificar(pid)
                faixa = faixas.get(chave)
                if faixa is None:
                    faixa = faixas[chave] = Faixa(chave, nome, caminho)
                if pid:
                    faixa.pids.add(pid)
                faixa.ativo = faixa.ativo or estado == 1
                faixa._volumes.append(ctl.QueryInterface(ISimpleAudioVolume))
                faixa._medidores.append(ctl.QueryInterface(IAudioMeterInformation))
            except Exception:
                continue
    return sorted(faixas.values(), key=lambda f: (f.sistema, f.nome.lower()))


class Mestre:
    """Volume geral do dispositivo de saida padrao do Windows."""

    chave = "~mestre"

    def __init__(self):
        from pycaw.pycaw import IAudioEndpointVolume

        disp = AudioUtilities.GetDeviceEnumerator().GetDefaultAudioEndpoint(0, 1)
        self._vol = disp.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(
            IAudioEndpointVolume)
        self._med = disp.Activate(IAudioMeterInformation._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(
            IAudioMeterInformation)

    def volume(self):
        try:
            return float(self._vol.GetMasterVolumeLevelScalar())
        except Exception:
            return 1.0

    def definir_volume(self, valor):
        try:
            self._vol.SetMasterVolumeLevelScalar(min(max(float(valor), 0.0), 1.0), None)
        except Exception:
            pass

    aplicar = definir_volume

    def mudo(self):
        try:
            return bool(self._vol.GetMute())
        except Exception:
            return False

    def definir_mudo(self, mudo):
        try:
            self._vol.SetMute(1 if mudo else 0, None)
        except Exception:
            pass

    def pico(self):
        try:
            return self._med.GetPeakValue()
        except Exception:
            return 0.0


class Nivelador:
    """Mexe sozinho no volume de cada programa, numa thread propria (a cada ~15 ms).

    - Teto (`ligado`): abaixa na hora o programa que passar do limite. O medidor do
      Windows le o som ANTES do volume do programa, entao basta manter
      volume <= limite / pico. Quem esta em silencio e conferido com menos frequencia.
      O volume geral serve de rede de seguranca para um programa que acabou de abrir.
    - Abaixar ao falarem (`abaixar`): enquanto o programa `fonte` (o Discord) toca voz,
      os outros descem `quanto` e voltam devagar quando a voz para.
    Os dois partem do volume escolhido pelo usuario (`base`), que e o que a tela mostra.
    """

    PASSO = 0.015
    SOLTURA = 0.45  # segundos para o volume voltar depois do pico
    FOLGA_MESTRE = 1.25
    LIMIAR_VOZ = 0.02  # pico na fonte que conta como alguem falando (~ -34 dB)
    SEGURA_VOZ = 0.35  # continua abaixado entre uma palavra e outra
    DESCE, SOBE = 0.06, 0.6  # constantes de tempo para abaixar e para voltar

    def __init__(self):
        import threading

        self.ligado = False
        self.limite = 0.25  # pico maximo (0..1) depois do volume
        self.abaixar = False
        self.fonte = "discord.exe"  # quem fala: os outros abaixam
        self.quanto = 10 ** (-12 / 20)
        self.voz_agora = False  # alguem falando na fonte agora (para a tela)
        self.faixas = []
        self.mestre = None
        self.base = {}  # chave -> volume escolhido pelo usuario
        self.fator = {}  # chave -> quanto esta sendo abaixado agora (1 = nada)
        self._env = {}
        self._aplicado = {}
        self._quente = {}
        self._mult = {}
        self._duck, self._t_voz, self._t_duck = 1.0, 0.0, 0.0
        self._fim = False
        threading.Thread(target=self._laco, name="nivelador", daemon=True).start()

    @property
    def gerenciando(self):
        return self.ligado or self.abaixar

    def definir_fontes(self, faixas, mestre):
        """Chamado a cada releitura do Windows (os objetos de audio mudam)."""
        for f in list(faixas) + ([mestre] if mestre else []):
            atual = f.volume()
            if f.chave not in self.base or not self.gerenciando:
                self.base[f.chave] = atual
            elif self.fator.get(f.chave, 1.0) > 0.99 and abs(atual - self._aplicado.get(f.chave, atual)) > 0.02:
                self.base[f.chave] = atual  # o usuario mexeu no volume por fora do app
            self._aplicado[f.chave] = atual
        self.faixas, self.mestre = faixas, mestre

    def volume_base(self, fonte):
        return self.base.get(fonte.chave, fonte.volume()) if self.gerenciando else fonte.volume()

    def definir_volume(self, fonte, valor):
        valor = min(max(float(valor), 0.0), 1.0)
        self.base[fonte.chave] = valor
        if not self.gerenciando:
            fonte.aplicar(valor)
            self._aplicado[fonte.chave] = valor
        else:
            self._mult.pop(fonte.chave, None)  # a thread reaplica ja na proxima volta

    def _mudar_modo(self, antes):
        if self.gerenciando and not antes:  # comecou a mexer: guarda o volume de cada um
            for f in list(self.faixas) + ([self.mestre] if self.mestre else []):
                self.base[f.chave] = self._aplicado[f.chave] = f.volume()
            self._env.clear()
            self._mult.clear()
        elif antes and not self.gerenciando:
            self.restaurar()

    def ligar(self, ligado):
        if ligado == self.ligado:
            return
        antes = self.gerenciando
        if ligado:
            self._env.clear()
        self.ligado = ligado
        self._mult.clear()
        self._mudar_modo(antes)

    def ligar_abaixar(self, ligado):
        if ligado == self.abaixar:
            return
        antes = self.gerenciando
        self.abaixar = ligado
        self._duck, self.voz_agora = 1.0, False
        self._mult.clear()
        self._mudar_modo(antes)

    def restaurar(self):
        """Devolve todos os volumes ao valor escolhido pelo usuario."""
        import time

        time.sleep(self.PASSO * 2)  # deixa a thread terminar a volta atual
        for f in list(self.faixas) + ([self.mestre] if self.mestre else []):
            if f.chave in self.base and abs(f.volume() - self.base[f.chave]) > 0.005:
                f.aplicar(self.base[f.chave])
            self.fator[f.chave] = 1.0

    def reducao_db(self, chave):
        import math

        fator = self.fator.get(chave, 1.0) if self.gerenciando else 1.0
        return -20.0 * math.log10(max(fator, 1e-3)) if fator < 0.995 else 0.0

    def _nivelar(self, fonte, limite, mult, agora, dt):
        """limite: teto (None = sem teto); mult: quanto abaixar por alguem estar falando (1 = nada)."""
        c = fonte.chave
        base = self.base.get(c)
        if base is None:
            return
        alvo = base * mult
        if limite is not None:
            pico = fonte.pico()
            if pico > 0.001:
                self._quente[c] = agora
            env = max(pico, self._env.get(c, 0.0) * (2.718281828 ** (-dt / self.SOLTURA)))
            self._env[c] = env
            if env > 1e-4:
                alvo = min(alvo, limite / env)
        if base > 0.0:
            alvo = max(alvo, 0.01)
        atual = self._aplicado.get(c, base)
        if abs(alvo - atual) > 0.01 * max(atual, 0.05):
            fonte.aplicar(alvo)
            self._aplicado[c] = alvo
        self.fator[c] = alvo / base if base > 0 else 1.0

    def _abaixamento(self, agora):
        """Quanto os outros programas descem agora porque alguem esta falando na fonte."""
        import math

        if not self.abaixar:
            self._duck, self.voz_agora = 1.0, False
            return 1.0
        pico = max((f.pico() for f in self.faixas if f.chave == self.fonte), default=0.0)
        if pico > self.LIMIAR_VOZ:
            self._t_voz = agora
        self.voz_agora = agora - self._t_voz < self.SEGURA_VOZ
        alvo = self.quanto if self.voz_agora else 1.0
        dt = min(agora - self._t_duck, 0.2) if self._t_duck else self.PASSO
        self._t_duck = agora
        tau = self.DESCE if alvo < self._duck else self.SOBE
        self._duck += (alvo - self._duck) * (1 - math.exp(-dt / tau))
        if abs(self._duck - alvo) < 0.003:
            self._duck = alvo
        return self._duck

    def _laco(self):
        import time

        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        volta, ultimos = 0, {}
        while not self._fim:
            time.sleep(self.PASSO)
            if not self.gerenciando:
                self._t_duck = 0.0
                continue
            volta += 1
            agora = time.monotonic()
            try:
                duck = self._abaixamento(agora)
                limite = self.limite if self.ligado else None
                for f in self.faixas:
                    mult = 1.0 if f.chave == self.fonte else duck
                    mudou = abs(mult - self._mult.get(f.chave, -1.0)) > 0.002
                    quente = limite is not None and agora - self._quente.get(f.chave, 0.0) < 2.0
                    if not (mudou or quente) and volta % 4:
                        continue  # em silencio e sem mudanca: confere 1 a cada 4 voltas
                    self._nivelar(f, limite, mult, agora, agora - ultimos.get(f.chave, agora - self.PASSO))
                    self._mult[f.chave] = mult
                    ultimos[f.chave] = agora
                if self.mestre is not None and limite is not None:
                    c = self.mestre.chave
                    self._nivelar(self.mestre, min(1.0, self.limite * self.FOLGA_MESTRE), 1.0, agora,
                                  agora - ultimos.get(c, agora - self.PASSO))
                    ultimos[c] = agora
            except Exception:
                pass


class Roteador:
    """Dispositivo de saida por programa (interface interna do Windows 10/11)."""

    _CLASSE = "Windows.Media.Internal.AudioPolicyConfig"
    _IIDS = ("{ab3d4648-e242-459f-b02f-541c70306324}", "{2a59116d-6c4f-45e0-a74f-707e3fef9258}")
    _PREFIXO = "\\\\?\\SWD#MMDEVAPI#"
    _SUFIXO = "#{e6327cad-dcec-4949-ae8a-991e976a79d2}"

    def __init__(self):
        self.disponivel = False
        try:
            cb = ctypes.WinDLL("combase")
            cb.WindowsCreateString.argtypes = [c_wchar_p, c_uint, POINTER(c_void_p)]
            cb.WindowsDeleteString.argtypes = [c_void_p]
            cb.WindowsGetStringRawBuffer.argtypes = [c_void_p, POINTER(c_uint)]
            cb.WindowsGetStringRawBuffer.restype = c_wchar_p
            cb.RoGetActivationFactory.argtypes = [c_void_p, POINTER(GUID), POINTER(c_void_p)]
            self._cb = cb
            classe = self._hstring(self._CLASSE)
            self._fabrica = c_void_p()
            for iid in self._IIDS:
                hr = cb.RoGetActivationFactory(classe, byref(GUID(iid)), byref(self._fabrica))
                if hr == 0 and self._fabrica:
                    break
            cb.WindowsDeleteString(classe)
            if not self._fabrica:
                return
            vtbl = ctypes.cast(ctypes.cast(self._fabrica, POINTER(c_void_p))[0], POINTER(c_void_p))
            # IInspectable (6) + 19 metodos que nao usamos
            self._definir = WINFUNCTYPE(HRESULT, c_void_p, c_uint, c_int, c_int, c_void_p)(vtbl[25])
            self._obter = WINFUNCTYPE(HRESULT, c_void_p, c_uint, c_int, c_int, POINTER(c_void_p))(vtbl[26])
            self.disponivel = True
        except Exception:
            self.disponivel = False

    def _hstring(self, texto):
        h = c_void_p()
        self._cb.WindowsCreateString(texto, len(texto), byref(h))
        return h

    def obter(self, pid):
        """Id '{0.0.0.00000000}.{guid}' do dispositivo fixado para o processo, ou ''."""
        if not self.disponivel:
            return ""
        try:
            h = c_void_p()
            self._obter(self._fabrica, pid, 0, 1, byref(h))
            if not h:
                return ""
            texto = self._cb.WindowsGetStringRawBuffer(h, None) or ""
            self._cb.WindowsDeleteString(h)
            if texto.startswith(self._PREFIXO):
                texto = texto[len(self._PREFIXO):].split("#")[0]
            return texto.lower()
        except Exception:
            return ""

    def definir(self, pid, id_dispositivo):
        """Fixa o processo num dispositivo; None/'' volta a seguir o padrao do Windows."""
        if not self.disponivel:
            raise RuntimeError("roteamento por programa indisponível nesta versão do Windows")
        h = self._hstring(self._PREFIXO + id_dispositivo + self._SUFIXO) if id_dispositivo else c_void_p()
        try:
            for papel in (0, 1):  # console e multimidia
                self._definir(self._fabrica, pid, 0, papel, h)
        finally:
            if h:
                self._cb.WindowsDeleteString(h)
