"""Redutor de ruido com IA (RNNoise).

Diferente do "portao de ruido", que so fecha o microfone nas pausas, a rede
neural do RNNoise separa voz de ruido o tempo todo: tira ventilador, chiado e
boa parte do teclado inclusive enquanto voce fala. Trabalha em quadros de
10 ms a 48 kHz, o mesmo formato do resto do app.
"""

import ctypes
import importlib.util
import os
import sys
from ctypes import POINTER, c_float, c_int, c_void_p

import numpy as np

QUADRO = 480  # 10 ms a 48 kHz
ESCALA = 32768.0  # o RNNoise espera amostras na escala de 16 bits

_lib = None
erro_carga = None


def _caminho():
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "rnnoise.dll")
    spec = importlib.util.find_spec("pyrnnoise")  # so localiza o pacote, nao o importa
    if spec is None or not spec.origin:
        return None
    return os.path.join(os.path.dirname(spec.origin), "rnnoise.dll")


def _carregar():
    global _lib, erro_carga
    if _lib is not None or erro_carga:
        return _lib
    try:
        caminho = _caminho()
        if not caminho or not os.path.exists(caminho):
            raise OSError("biblioteca do redutor com IA (rnnoise.dll) não encontrada")
        lib = ctypes.CDLL(caminho)
        lib.rnnoise_create.argtypes = [c_void_p]
        lib.rnnoise_create.restype = c_void_p
        lib.rnnoise_destroy.argtypes = [c_void_p]
        lib.rnnoise_process_frame.argtypes = [c_void_p, POINTER(c_float), POINTER(c_float)]
        lib.rnnoise_process_frame.restype = c_float
        lib.rnnoise_get_frame_size.restype = c_int
        if lib.rnnoise_get_frame_size() != QUADRO:
            raise OSError("versão inesperada do RNNoise")
        _lib = lib
    except Exception as e:
        erro_carga = str(e)
    return _lib


def disponivel():
    return _carregar() is not None


class RedutorIA:
    """Um canal mono. `processar` aceita blocos de qualquer tamanho."""

    def __init__(self):
        lib = _carregar()
        if lib is None:
            raise RuntimeError(erro_carga or "redutor com IA indisponível")
        self._lib = lib
        self._estado = lib.rnnoise_create(None)
        self._quadro = np.zeros(QUADRO, dtype=np.float32)
        self._ptr = self._quadro.ctypes.data_as(POINTER(c_float))
        self._entrada = np.zeros(0, dtype=np.float32)
        self._saida = np.zeros(0, dtype=np.float32)
        self.voz = 0.0  # probabilidade de haver voz no ultimo quadro (0..1)

    def _um_quadro(self, x):
        self._quadro[:] = x
        self._quadro *= ESCALA
        self.voz = float(self._lib.rnnoise_process_frame(self._estado, self._ptr, self._ptr))
        return self._quadro * np.float32(1.0 / ESCALA)

    def processar(self, x):
        n = len(x)
        if n == QUADRO and not len(self._entrada) and not len(self._saida):
            return self._um_quadro(x)  # caso comum: blocos de exatamente 10 ms, sem atraso extra
        self._entrada = np.concatenate((self._entrada, x.astype(np.float32, copy=False)))
        partes = [self._saida]
        while len(self._entrada) >= QUADRO:
            partes.append(self._um_quadro(self._entrada[:QUADRO]))
            self._entrada = self._entrada[QUADRO:]
        self._saida = np.concatenate(partes)
        if len(self._saida) < n:  # blocos de tamanho diferente: atrasa ate 10 ms uma unica vez
            self._saida = np.concatenate((np.zeros(n - len(self._saida), dtype=np.float32), self._saida))
        bloco, self._saida = self._saida[:n], self._saida[n:]
        return bloco

    def fechar(self):
        if self._estado:
            self._lib.rnnoise_destroy(self._estado)
            self._estado = None

    def __del__(self):
        try:
            self.fechar()
        except Exception:
            pass
