"""Clipes: guarda sempre os ultimos segundos do som do PC (e da sua voz) para salvar com um atalho.

O som do PC vem da captura "loopback" da saida padrao do Windows (o que voce esta ouvindo).
Quando nada toca, o Windows nao entrega pacotes: o tempo sem som vira silencio no anel,
para o clipe manter o ritmo de verdade.
"""
import ctypes
import threading
import time
from ctypes import byref

import comtypes
import numpy as np

import duplicador as D

TAXA = 48000
SEGUNDOS = 30


class Anel:
    """Ultimos `segundos` de audio (canais fixos), em 16 bits para gastar pouca memoria."""

    def __init__(self, segundos=SEGUNDOS, canais=1):
        self.tam = int(segundos * TAXA)
        self.dados = np.zeros((self.tam, canais), np.int16)
        self.pos = 0  # total de amostras ja escritas
        self._trava = threading.Lock()

    def escrever(self, x):
        x = np.asarray(x, np.float32)
        if x.ndim == 1:
            x = x[:, None]
        if x.shape[1] != self.dados.shape[1]:
            x = np.repeat(x.mean(axis=1, keepdims=True), self.dados.shape[1], axis=1)
        x = (np.clip(x, -1.0, 1.0) * 32767).astype(np.int16)[-self.tam:]
        with self._trava:
            idx = (self.pos + np.arange(len(x))) % self.tam
            self.dados[idx] = x
            self.pos += len(x)

    def silencio(self, n):
        if n > 0:
            self.escrever(np.zeros((min(n, self.tam), self.dados.shape[1]), np.float32))

    def ultimos(self, n=None):
        """As ultimas n amostras em ordem (float32)."""
        with self._trava:
            n = min(n or self.tam, self.pos, self.tam)
            idx = (self.pos - n + np.arange(n)) % self.tam
            return self.dados[idx].astype(np.float32) / 32767


class GravadorClipe:
    """Captura continua do som do PC (loopback da saida padrao, ou de `dispositivo`)."""

    def __init__(self, segundos=SEGUNDOS, dispositivo=None):
        self.anel = Anel(segundos, canais=2)
        self.dispositivo = dispositivo  # id do Windows; None = segue a saida padrao
        self.erro = None
        self._fim = threading.Event()
        self._thread = None

    @property
    def ativo(self):
        return self._thread is not None and self._thread.is_alive()

    def iniciar(self):
        if not self.ativo:
            self._fim.clear()
            self._thread = threading.Thread(target=self._trabalho, name="clipe", daemon=True)
            self._thread.start()

    def parar(self):
        self._fim.set()
        if self._thread is not None:
            self._thread.join(3)
        self._thread = None

    def _abrir(self, enum):
        dev = enum.GetDevice(self.dispositivo) if self.dispositivo else enum.GetDefaultAudioEndpoint(0, 1)
        cli = dev.Activate(D.IAudioClient._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(D.IAudioClient)
        fmt = D.WAVEFORMATEX(3, 2, TAXA, TAXA * 8, 8, 32, 0)  # float32 estereo 48 kHz (o Windows converte)
        flags = D.AUDCLNT_STREAMFLAGS_LOOPBACK | D.AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | D.AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
        cli.Initialize(0, flags, 2_000_000, 0, byref(fmt), None)  # 200 ms de folga
        cap = cli.GetService(byref(D.IAudioCaptureClient._iid_)).QueryInterface(D.IAudioCaptureClient)
        cli.Start()
        return dev.GetId(), cli, cap

    def _trabalho(self):
        from pycaw.pycaw import AudioUtilities
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        cli = None
        try:
            enum = AudioUtilities.GetDeviceEnumerator()
            while not self._fim.is_set():
                try:
                    atual, cli, cap = self._abrir(enum)
                    self.erro = None
                except Exception as e:
                    self.erro = D._txt(e)
                    self._fim.wait(3)
                    continue
                t0, recebido, conferido = time.monotonic(), 0, time.monotonic()
                while not self._fim.wait(0.02):
                    try:
                        while cap.GetNextPacketSize():
                            p, n, flags, _, _ = cap.GetBuffer()
                            if n:
                                if p and not flags & D.AUDCLNT_BUFFERFLAGS_SILENT:
                                    x = np.frombuffer(ctypes.string_at(p, n * 8), dtype=np.float32).reshape(-1, 2)
                                    self.anel.escrever(x)
                                else:
                                    self.anel.silencio(n)
                                recebido += n
                            cap.ReleaseBuffer(n)
                    except Exception:
                        break  # dispositivo sumiu: reabre
                    agora = time.monotonic()
                    falta = int((agora - t0) * TAXA) - recebido
                    if falta > TAXA // 10:  # nada tocando: o tempo passa como silencio
                        self.anel.silencio(falta - TAXA // 20)
                        recebido += falta - TAXA // 20
                    if not self.dispositivo and agora - conferido > 2:
                        conferido = agora
                        try:
                            if enum.GetDefaultAudioEndpoint(0, 1).GetId() != atual:
                                break  # a saida padrao mudou: segue a nova
                        except Exception:
                            break
                try:
                    cli.Stop()
                except Exception:
                    pass
                cli = None
        finally:
            comtypes.CoUninitialize()

    def salvar(self, caminho, voz=None, segundos=None):
        """Grava o clipe em WAV (16 bits, estereo). `voz`: Anel mono do microfone, misturado junto.
        Devolve a duracao em segundos."""
        import soundfile as sf
        n = int((segundos or SEGUNDOS) * TAXA)
        pc = self.anel.ultimos(n)
        if voz is not None:
            v = voz.ultimos(len(pc))
            if len(v):
                k = min(len(v), len(pc))
                pc[-k:] += 0.9 * v[-k:]  # alinhados pelo fim (os dois terminam "agora")
        pico = float(np.max(np.abs(pc))) if len(pc) else 0.0
        if pico > 0.99:
            pc *= 0.99 / pico
        sf.write(str(caminho), pc, TAXA, subtype="PCM_16")
        return len(pc) / TAXA
