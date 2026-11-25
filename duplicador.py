"""Duplicador: captura o audio de UM processo (WASAPI process loopback) e toca
numa segunda saida.

    d = Duplicador(pid, indice_sounddevice, volume=1.0)
    d.iniciar()      # levanta RuntimeError com mensagem legivel se falhar
    d.pico           # 0..1
    d.parar()        # idempotente

Requer Windows 10 2004 (build 19041) ou mais novo. Tudo que e COM acontece numa
thread propria (MTA); iniciar()/parar() podem ser chamados de qualquer thread.
"""
import ctypes
import threading
import time
from ctypes import POINTER, byref, c_longlong, c_ubyte, c_uint32, c_uint64, c_ulong, c_ushort, c_void_p, c_wchar_p, wintypes

import comtypes
import numpy as np
import sounddevice as sd
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

TAXA = 48000
CANAIS = 2
PRE_MS = 20        # quanto acumula antes de comecar a tocar (apos ficar vazio)
MAX_MS = 150       # acima disso descarta o audio mais antigo (deriva de clock)
ALVO_MS = 40       # nivel para o qual volta depois de descartar
ESPERA_MS = 10     # timeout da espera pelo evento de captura

# ---------------------------------------------------------------- COM / WASAPI
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
VT_BLOB = 65
DISPOSITIVO_VIRTUAL = "VAD\\Process_Loopback"   # VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", c_ushort), ("nChannels", c_ushort), ("nSamplesPerSec", c_ulong),
                ("nAvgBytesPerSec", c_ulong), ("nBlockAlign", c_ushort), ("wBitsPerSample", c_ushort),
                ("cbSize", c_ushort)]


class _ParamsAtivacao(ctypes.Structure):
    """AUDIOCLIENT_ACTIVATION_PARAMS (tipo + AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS)."""
    _fields_ = [("ActivationType", c_ulong),      # 1 = PROCESS_LOOPBACK
                ("TargetProcessId", c_ulong),
                ("ProcessLoopbackMode", c_ulong)]  # 0 = INCLUDE_TARGET_PROCESS_TREE


class _PropVariantBlob(ctypes.Structure):
    """PROPVARIANT restrito ao caso VT_BLOB (24 bytes em x64, 16 em x86)."""
    _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort),
                ("cbSize", c_ulong), ("pBlobData", c_void_p), ("_pad", c_void_p)]


class IAudioClient(IUnknown):
    _iid_ = GUID("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Initialize", (["in"], c_ulong, "ShareMode"), (["in"], c_ulong, "StreamFlags"),
                  (["in"], c_longlong, "hnsBufferDuration"), (["in"], c_longlong, "hnsPeriodicity"),
                  (["in"], POINTER(WAVEFORMATEX), "pFormat"), (["in"], POINTER(GUID), "AudioSessionGuid")),
        COMMETHOD([], HRESULT, "GetBufferSize", (["out"], POINTER(c_uint32), "n")),
        COMMETHOD([], HRESULT, "GetStreamLatency", (["out"], POINTER(c_longlong), "t")),
        COMMETHOD([], HRESULT, "GetCurrentPadding", (["out"], POINTER(c_uint32), "n")),
        COMMETHOD([], HRESULT, "IsFormatSupported", (["in"], c_ulong, "ShareMode"),
                  (["in"], POINTER(WAVEFORMATEX), "pFormat"), (["out"], POINTER(c_void_p), "ppClosest")),
        COMMETHOD([], HRESULT, "GetMixFormat", (["out"], POINTER(c_void_p), "ppFormat")),
        COMMETHOD([], HRESULT, "GetDevicePeriod", (["out"], POINTER(c_longlong), "d"), (["out"], POINTER(c_longlong), "m")),
        COMMETHOD([], HRESULT, "Start"),
        COMMETHOD([], HRESULT, "Stop"),
        COMMETHOD([], HRESULT, "Reset"),
        COMMETHOD([], HRESULT, "SetEventHandle", (["in"], c_void_p, "h")),
        COMMETHOD([], HRESULT, "GetService", (["in"], POINTER(GUID), "riid"), (["out"], POINTER(POINTER(IUnknown)), "ppv")),
    ]


class IAudioCaptureClient(IUnknown):
    _iid_ = GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetBuffer", (["out"], POINTER(c_void_p), "ppData"), (["out"], POINTER(c_uint32), "nFrames"),
                  (["out"], POINTER(c_ulong), "flags"), (["out"], POINTER(c_uint64), "devPos"), (["out"], POINTER(c_uint64), "qpcPos")),
        COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "nFrames")),
        COMMETHOD([], HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "n")),
    ]


class IActivateAudioInterfaceAsyncOperation(IUnknown):
    _iid_ = GUID("{72A22D78-CDE4-431D-B8CC-843A71199B6D}")
    _methods_ = [COMMETHOD([], HRESULT, "GetActivateResult", (["out"], POINTER(ctypes.c_long), "hr"),
                           (["out"], POINTER(POINTER(IUnknown)), "ppv"))]


class IActivateAudioInterfaceCompletionHandler(IUnknown):
    _iid_ = GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
    _methods_ = [COMMETHOD([], HRESULT, "ActivateCompleted",
                           (["in"], POINTER(IActivateAudioInterfaceAsyncOperation), "op"))]


class IAgileObject(IUnknown):
    """Interface marcadora: sem ela o ActivateAudioInterfaceAsync devolve E_ILLEGAL_METHOD_CALL."""
    _iid_ = GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")
    _methods_ = []


class _Handler(comtypes.COMObject):
    _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler, IAgileObject]

    def __init__(self):
        super().__init__()
        self.concluido = threading.Event()

    def ActivateCompleted(self, op):   # chamado numa thread do sistema
        self.concluido.set()
        return 0


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateEventW.argtypes = [c_void_p, wintypes.BOOL, wintypes.BOOL, c_wchar_p]
_k32.CreateEventW.restype = wintypes.HANDLE
_k32.SetEvent.argtypes = [wintypes.HANDLE]
_k32.SetEvent.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.WaitForMultipleObjects.argtypes = [wintypes.DWORD, POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
_k32.WaitForMultipleObjects.restype = wintypes.DWORD
_ole32 = ctypes.WinDLL("ole32")
_ole32.CoInitializeEx.argtypes = [c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoUninitialize.argtypes = []
_ole32.CoUninitialize.restype = None

_ativar = None


def _funcao_ativar():
    global _ativar
    if _ativar is None:
        try:
            f = ctypes.WinDLL("Mmdevapi").ActivateAudioInterfaceAsync
        except (OSError, AttributeError) as e:
            raise RuntimeError("Este Windows não tem captura de áudio por processo") from e
        f.argtypes = [c_wchar_p, POINTER(GUID), POINTER(_PropVariantBlob),
                      POINTER(IActivateAudioInterfaceCompletionHandler),
                      POINTER(POINTER(IActivateAudioInterfaceAsyncOperation))]
        f.restype = ctypes.c_long
        _ativar = f
    return _ativar


def _hr(hr, oque):
    if hr < 0:
        raise RuntimeError(f"{oque}: {ctypes.FormatError(hr).strip()} (0x{hr & 0xFFFFFFFF:08X})")


def _txt(e):
    """Mensagem curta para excecoes (COMError inclusive)."""
    if isinstance(e, comtypes.COMError):
        return f"{(e.text or ctypes.FormatError(e.hresult)).strip()} (0x{e.hresult & 0xFFFFFFFF:08X})"
    return str(e) or type(e).__name__


def _ativar_cliente(pid):
    """Devolve um IAudioClient que captura o audio de `pid` e dos processos filhos."""
    params = _ParamsAtivacao(1, pid, 0)
    pv = _PropVariantBlob()
    pv.vt, pv.cbSize, pv.pBlobData = VT_BLOB, ctypes.sizeof(params), ctypes.addressof(params)
    handler = _Handler()
    ph = handler.QueryInterface(IActivateAudioInterfaceCompletionHandler)
    op = POINTER(IActivateAudioInterfaceAsyncOperation)()
    _hr(_funcao_ativar()(DISPOSITIVO_VIRTUAL, byref(IAudioClient._iid_), byref(pv), ph, byref(op)),
        "Falha ao ativar a captura do processo")
    if not handler.concluido.wait(5):
        raise RuntimeError("Tempo esgotado ativando a captura do processo")
    hr, unk = op.GetActivateResult()
    _hr(hr, "Falha ao ativar a captura do processo")
    return unk.QueryInterface(IAudioClient)


def _inicializar(cliente):
    """Initialize com formato proprio (GetMixFormat nao existe neste cliente).
    Tenta float32 e cai para PCM 16 bits. Devolve o dtype numpy das amostras."""
    flags = (AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK |
             AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY)
    ultimo = None
    for tag, bits, dtype in ((3, 32, np.float32), (1, 16, np.int16)):
        bloco = CANAIS * bits // 8
        fmt = WAVEFORMATEX(tag, CANAIS, TAXA, TAXA * bloco, bloco, bits, 0)
        try:
            cliente.Initialize(0, flags, 200000, 0, byref(fmt), None)   # 0 = modo compartilhado, 20 ms
            return dtype
        except comtypes.COMError as e:
            ultimo = e
    raise RuntimeError("Falha ao inicializar a captura: " + _txt(ultimo))


# ---------------------------------------------------------------- Duplicador
class Duplicador:
    def __init__(self, pid: int, dispositivo_sd: int, volume: float = 1.0):
        self.pid = int(pid)
        self.dispositivo_sd = int(dispositivo_sd)
        self._volume = max(0.0, float(volume))
        self.erro = None
        self.descartes = 0          # vezes que o anel passou de MAX_MS (diagnostico)
        self.faltas = 0             # vezes que o anel esvaziou durante a reproducao (diagnostico)
        self._thread = None
        self._rodando = False
        self._ctl = threading.Lock()        # serializa iniciar/parar
        self._trava = threading.Lock()      # protege o anel
        self._cap = TAXA                    # capacidade do anel: 1 s
        self._anel = np.zeros((self._cap, CANAIS), np.float32)
        self._r = 0                         # indice de leitura
        self._n = 0                         # quadros disponiveis
        self._tocando = False               # False enquanto acumula PRE_MS
        self._pico = 0.0
        self._pico_t = 0.0
        self._h_parar = None

    # ---- propriedades
    @property
    def ativo(self) -> bool:
        t = self._thread
        return bool(self._rodando and t is not None and t.is_alive())

    @property
    def pico(self) -> float:
        # sem pacotes recentes (processo em silencio) o pico vale 0
        return self._pico if time.monotonic() - self._pico_t < 0.15 else 0.0

    @property
    def volume(self) -> float:
        return self._volume

    @volume.setter
    def volume(self, v):
        self._volume = max(0.0, float(v))

    @property
    def preenchimento_ms(self) -> float:
        """Audio aguardando no anel, em ms (diagnostico)."""
        return self._n * 1000.0 / TAXA

    # ---- controle
    def iniciar(self) -> None:
        with self._ctl:
            if self.ativo:
                return
            self._parar()
            self.erro = None
            self._r = self._n = 0
            self._tocando = False
            self._pico = 0.0
            self.descartes = self.faltas = 0
            self._h_parar = _k32.CreateEventW(None, True, False, None)
            pronto = threading.Event()
            self._thread = threading.Thread(target=self._trabalho, args=(pronto, self._h_parar),
                                            name=f"duplicador-{self.pid}", daemon=True)
            self._thread.start()
            if not pronto.wait(10):
                self._parar()
                raise RuntimeError("Tempo esgotado iniciando a duplicação de áudio")
            if self.erro:
                msg = self.erro
                self._parar()
                self.erro = msg
                raise RuntimeError(msg)

    def parar(self) -> None:
        with self._ctl:
            self._parar()

    def _parar(self):
        t, h = self._thread, self._h_parar
        self._thread = self._h_parar = None
        if h:
            _k32.SetEvent(h)
        if t is not None and t is not threading.current_thread():
            t.join(5)
        if h and (t is None or not t.is_alive()):
            _k32.CloseHandle(h)
        self._rodando = False

    # ---- anel
    def _escrever(self, bloco):
        k = len(bloco)
        if k >= self._cap:
            bloco, k = bloco[-self._cap + 1:], self._cap - 1
        with self._trava:
            if self._n + k > MAX_MS * TAXA // 1000:
                # a saida esta consumindo mais devagar que a captura: joga fora o mais antigo
                manter = max(0, min(self._n, ALVO_MS * TAXA // 1000 - k))
                self._r = (self._r + self._n - manter) % self._cap
                self._n = manter
                self.descartes += 1
            w = (self._r + self._n) % self._cap
            a = min(k, self._cap - w)
            self._anel[w:w + a] = bloco[:a]
            if a < k:
                self._anel[:k - a] = bloco[a:]
            self._n += k

    def _callback(self, saida, quadros, tempo, status):
        with self._trava:
            if not self._tocando and self._n >= PRE_MS * TAXA // 1000:
                self._tocando = True
            k = min(quadros, self._n) if self._tocando else 0
            if k:
                a = min(k, self._cap - self._r)
                if a < k:
                    dados = np.concatenate((self._anel[self._r:self._r + a], self._anel[:k - a]))
                else:
                    dados = self._anel[self._r:self._r + k].copy()
                self._r = (self._r + k) % self._cap
                self._n -= k
            if self._tocando and k < quadros:   # esvaziou: silencio e volta a acumular
                self._tocando = False
                if k:
                    self.faltas += 1
        saida.fill(0)
        if k:
            v = self._volume
            if v != 1.0:
                dados *= v
            np.clip(dados, -1.0, 1.0, out=dados)
            if saida.shape[1] == 1:
                saida[:k, 0] = dados.mean(axis=1)
            else:
                saida[:k, :2] = dados

    def _abrir_saida(self):
        try:
            info = sd.query_devices(self.dispositivo_sd)
        except Exception as e:
            raise RuntimeError(f"Dispositivo de saída inválido ({self.dispositivo_sd}): {_txt(e)}")
        maxc = int(info["max_output_channels"])
        if maxc < 1:
            raise RuntimeError(f"'{info['name']}' não é um dispositivo de saída")
        ultimo = None
        for canais in dict.fromkeys((min(2, maxc), maxc)):   # estereo/mono; se recusar, todos os canais
            try:
                s = sd.OutputStream(device=self.dispositivo_sd, samplerate=TAXA, channels=canais,
                                    dtype="float32", latency="low", callback=self._callback,
                                    extra_settings=sd.WasapiSettings(auto_convert=True))
                s.start()
                return s
            except Exception as e:
                ultimo = e
        raise RuntimeError(f"Não foi possível abrir a saída '{info['name']}': {_txt(ultimo)}")

    # ---- thread de captura (dona de todos os objetos COM e do stream de saida)
    def _trabalho(self, pronto, h_parar):
        com_ok = _ole32.CoInitializeEx(None, 0) >= 0     # 0 = COINIT_MULTITHREADED
        h_audio = h_proc = None
        cliente = captura = saida = None
        try:
            # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION: para notar quando o processo morre
            h_proc = _k32.OpenProcess(0x00100000 | 0x1000, False, self.pid)
            if not h_proc:
                if ctypes.get_last_error() != 5:          # 5 = acesso negado (processo elevado): segue sem o handle
                    raise RuntimeError(f"O processo {self.pid} não existe")
            elif _k32.WaitForSingleObject(h_proc, 0) == 0:
                raise RuntimeError(f"O processo {self.pid} já foi encerrado")
            cliente = _ativar_cliente(self.pid)
            dtype = _inicializar(cliente)
            h_audio = _k32.CreateEventW(None, False, False, None)
            cliente.SetEventHandle(h_audio)
            captura = cliente.GetService(byref(IAudioCaptureClient._iid_)).QueryInterface(IAudioCaptureClient)
            saida = self._abrir_saida()
            cliente.Start()
            self._rodando = True
            pronto.set()

            hs = [h_parar, h_audio] + ([h_proc] if h_proc else [])
            arr = (wintypes.HANDLE * len(hs))(*hs)
            escala = 1.0 / 32768.0
            while True:
                r = _k32.WaitForMultipleObjects(len(hs), arr, False, ESPERA_MS)
                if r == 0:
                    break
                if r == 2:
                    raise RuntimeError("O processo capturado foi encerrado")
                if r == 0xFFFFFFFF:
                    raise RuntimeError("Falha esperando o áudio do processo")
                if not saida.active:
                    raise RuntimeError("O dispositivo de saída parou (foi desconectado?)")
                # no timeout tambem drena: o evento so dispara enquanto o processo emite som
                while captura.GetNextPacketSize():
                    p, n, flags, _, _ = captura.GetBuffer()
                    if n and p and not flags & AUDCLNT_BUFFERFLAGS_SILENT:
                        bloco = np.frombuffer(ctypes.string_at(p, n * CANAIS * np.dtype(dtype).itemsize),
                                              dtype=dtype).reshape(-1, CANAIS)
                        if dtype is np.int16:
                            bloco = bloco.astype(np.float32) * escala
                        self._pico = min(1.0, float(np.abs(bloco).max()))
                    else:
                        bloco = np.zeros((n, CANAIS), np.float32)
                        self._pico = 0.0
                    self._pico_t = time.monotonic()
                    captura.ReleaseBuffer(n)
                    if n:
                        self._escrever(bloco)
        except Exception as e:
            self.erro = _txt(e)
        finally:
            self._rodando = False
            self._pico = 0.0
            if saida is not None:
                try:
                    saida.abort()
                    saida.close()
                except Exception:
                    pass
            if cliente is not None:
                try:
                    cliente.Stop()
                except Exception:
                    pass
            # solta os ponteiros COM ANTES do CoUninitialize
            captura = cliente = None
            for h in (h_audio, h_proc):
                if h:
                    _k32.CloseHandle(h)
            if com_ok:
                _ole32.CoUninitialize()
            pronto.set()
