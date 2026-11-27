"""AMP//MIX - microfone, mixer por programa e soundboard.

Microfone: captura, trata a voz (corte de graves, equalizador, redutor de
ruido, ganho automatico, ganho, limitador) e envia para o cabo virtual
VB-CABLE, que os outros programas enxergam como microfone ("CABLE Output").
Mixer: volume, mudo, dispositivo de saida e teto de volume de cada programa,
usando o mixer do proprio Windows. A interface e a pagina interface.html numa
janela nativa.
"""

import collections
import colorsys
import ctypes
import gc
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import winreg
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

# A biblioteca matematica do numpy reserva um buffer grande por nucleo do processador
# (~365 MB num processador de 12 threads). O app nao faz contas que precisem disso.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import comtypes
import numpy as np
import psutil
import sounddevice as sd

import atualizador
import clipe
import efeitos
import mixer
import redutor_ia
import sistema

try:  # copia o som de um programa para uma segunda saida (opcional)
    import duplicador
except Exception:
    duplicador = None

VERSAO = "3.2"
TITULO = "AMP//MIX"
TITULO_MINI = "AMP//MIX mini"
EVENTO_MOSTRAR = "AmplificadorMic_mostrar_janela"
MINI_TAM = (370, 540)  # mini-mixer, em pixels logicos
TAXA = 48000
TETO = 0.89  # -1 dBFS: o limitador nao deixa o sinal passar disso
ALVO_MS = 20  # atraso de seguranca entre captura e reproducao
MAX_MS = 90  # acima disso o buffer e encurtado (relogios dessincronizados)
# folga dos buffers do Windows: com o PC carregado o Python as vezes atrasa um bloco;
# com folga curta o Windows toca silencio no lugar ("pipocada" no microfone)
LAT_ENTRADA = 0.04
LAT_SAIDA = 0.04
TRANSICAO = 240  # 5 ms de transicao suave quando o buffer pula ou falta audio
GANHO_MAX_DB = 40
N_ONDA = 2048  # amostras guardadas para o osciloscopio / espectro
N_PONTOS = 150  # pontos enviados para o osciloscopio
N_BANDAS = 40
N_FIR = 512  # tamanho do filtro (corte de graves + equalizador)
SOM_MAX_S = 60  # duracao maxima de um efeito do soundboard

PASTA_CFG = Path(os.environ.get("APPDATA") or Path.home()) / "AmplificadorMic"
ARQ_CONFIG = PASTA_CFG / "config.json"

ATALHOS_PADRAO = {
    "mudo": "Ctrl+Alt+M",
    "proxima_saida": "Ctrl+Alt+S",
    "ganho_mais": "Ctrl+Alt+Up",
    "ganho_menos": "Ctrl+Alt+Down",
    "transmitir": "",
    "parar_sons": "",
    "salvar_clipe": "Ctrl+Alt+C",
    "falar": "",  # aperte para falar: tecla segurada (lida direto do teclado/mouse, nao e um atalho registrado)
}
# se o atalho padrao ja for de outro programa, tenta estes (so enquanto a pessoa nao escolher um)
ATALHOS_ALTERNATIVOS = {
    "mudo": ["Ctrl+Alt+Shift+M", "Ctrl+Alt+F10"],
    "proxima_saida": ["Ctrl+Alt+Shift+S", "Ctrl+Alt+F11"],
    "ganho_mais": ["Ctrl+Alt+Shift+Up"],
    "ganho_menos": ["Ctrl+Alt+Shift+Down"],
    "salvar_clipe": ["Ctrl+Alt+Shift+C", "Ctrl+Alt+F9"],
}
TECLAS_MOUSE = {"MOUSE3": 0x04, "MOUSE4": 0x05, "MOUSE5": 0x06}  # botao do meio e os laterais
EFEITOS_VOZ = [(t, efeitos.EfeitoVoz.NOMES[t]) for t in efeitos.EfeitoVoz.TIPOS]
PASTA_CLIPES_NOME = "AMP-MIX Clipes"


def recurso(nome):
    """Caminho de um arquivo empacotado (funciona no .exe e no .py)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, nome)


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------
def listar_dispositivos():
    """Retorna (entradas, saidas, padrao) WASAPI; itens (indice, nome, canais)."""
    wasapi = next(
        (i for i, h in enumerate(sd.query_hostapis()) if "WASAPI" in h["name"]), None
    )
    entradas, saidas = [], []
    for i, d in enumerate(sd.query_devices()):
        if wasapi is not None and d["hostapi"] != wasapi:
            continue
        if d["max_input_channels"] > 0:
            entradas.append((i, d["name"], d["max_input_channels"]))
        if d["max_output_channels"] > 0:
            saidas.append((i, d["name"], d["max_output_channels"]))
    padrao = sd.query_hostapis(wasapi)["default_output_device"] if wasapi is not None else -1
    return entradas, saidas, next((s for s in saidas if s[0] == padrao), None)


def nome_simples(nome):
    """Tira o prefixo numerico que o Windows as vezes poe ('4- fifine' -> 'fifine')."""
    return re.sub(r"\(\d+- ", "(", nome).strip().lower()


class Buffer:
    """Fila circular mono entre o callback de captura e o de reproducao."""

    def __init__(self, tamanho):
        self.dados = np.zeros(tamanho, dtype=np.float32)
        self.tam = tamanho
        self.r = 0
        self.w = 0
        self.cheio = 0
        self.pulos = 0  # quantas vezes o atraso foi encurtado
        self.trava = threading.Lock()

    def escrever(self, x, limite, alvo):
        with self.trava:
            n = len(x)
            fim = self.w + n
            if fim <= self.tam:
                self.dados[self.w:fim] = x
            else:
                k = self.tam - self.w
                self.dados[self.w:] = x[:k]
                self.dados[: n - k] = x[k:]
            self.w = fim % self.tam
            self.cheio += n
            if self.cheio > limite:  # descarta o mais antigo para voltar ao alvo
                novo_r = (self.r + self.cheio - alvo) % self.tam
                k = min(TRANSICAO, alvo)  # emenda o trecho velho no novo sem estalo
                rampa = np.linspace(0.0, 1.0, k, dtype=np.float32)
                emenda = self._trecho(self.r, k) * (1 - rampa) + self._trecho(novo_r, k) * rampa
                self._gravar(novo_r, emenda)
                self.r, self.cheio = novo_r, alvo
                self.pulos += 1

    def _trecho(self, pos, n):
        idx = (pos + np.arange(n)) % self.tam
        return self.dados[idx]

    def _gravar(self, pos, x):
        self.dados[(pos + np.arange(len(x))) % self.tam] = x

    def ler(self, n):
        with self.trava:
            if self.cheio < n:
                return None
            fim = self.r + n
            if fim <= self.tam:
                saida = self.dados[self.r:fim].copy()
            else:
                saida = np.concatenate(
                    (self.dados[self.r:], self.dados[: fim - self.tam])
                )
            self.r = fim % self.tam
            self.cheio -= n
            return saida


class Saida:
    """Um dispositivo de reproducao alimentado por um Buffer mono."""

    def __init__(self, dispositivo):
        self.buffer = Buffer(TAXA * 2)
        self._preparado = False
        self._ultimo = 0.0  # ultima amostra tocada (para descer ate o silencio sem estalo)
        self.faltas = 0  # quantas vezes faltou audio no buffer
        try:
            extra = sd.WasapiSettings(auto_convert=True)
        except Exception:
            extra = None
        self.stream = sd.OutputStream(
            device=dispositivo[0], channels=min(2, dispositivo[2]), samplerate=TAXA,
            dtype="float32", latency=LAT_SAIDA, callback=self._cb, extra_settings=extra,
        )
        self.stream.start()

    def escrever(self, x):
        self.buffer.escrever(x, TAXA * MAX_MS // 1000, TAXA * ALVO_MS // 1000)

    def _cb(self, outdata, frames, tempo, status):
        if not self._preparado:
            if self.buffer.cheio < frames + TAXA * ALVO_MS // 1000:
                outdata.fill(0)
                return
            bloco = self.buffer.ler(frames)
            if bloco is None:
                outdata.fill(0)
                return
            self._preparado = True
            k = min(TRANSICAO, frames)  # volta do silencio subindo aos poucos
            bloco[:k] *= np.linspace(0.0, 1.0, k, dtype=np.float32)
        else:
            bloco = self.buffer.ler(frames)
            if bloco is None:  # faltou audio: toca o que sobrou, desce suave ate o silencio e reacumula
                self._preparado = False
                self.faltas += 1
                resto = self.buffer.ler(min(self.buffer.cheio, frames)) if self.buffer.cheio else None
                resto = resto if resto is not None else np.zeros(0, dtype=np.float32)
                ultimo = float(resto[-1]) if len(resto) else self._ultimo
                cauda = np.float32(ultimo) * np.linspace(1.0, 0.0, frames - len(resto), dtype=np.float32)
                bloco = np.concatenate((resto, cauda))
        self._ultimo = float(bloco[-1])
        outdata[:] = bloco[:, None]

    def fechar(self):
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass


def _biquad(tipo, freq, ganho_db=0.0, q=0.707):
    """Coeficientes (b0, b1, b2, a1, a2) normalizados (formulas do RBJ Cookbook)."""
    w = 2 * math.pi * freq / TAXA
    cs, sn = math.cos(w), math.sin(w)
    A = 10 ** (ganho_db / 40)
    if tipo == "passa_altas":
        alfa = sn / (2 * q)
        b = ((1 + cs) / 2, -(1 + cs), (1 + cs) / 2)
        a = (1 + alfa, -2 * cs, 1 - alfa)
    elif tipo == "pico":
        alfa = sn / (2 * q)
        b = (1 + alfa * A, -2 * cs, 1 - alfa * A)
        a = (1 + alfa / A, -2 * cs, 1 - alfa / A)
    else:
        alfa = sn / 2 * math.sqrt(2)
        r = 2 * math.sqrt(A) * alfa
        if tipo == "prateleira_baixa":
            b = (A * ((A + 1) - (A - 1) * cs + r), 2 * A * ((A - 1) - (A + 1) * cs), A * ((A + 1) - (A - 1) * cs - r))
            a = ((A + 1) + (A - 1) * cs + r, -2 * ((A - 1) + (A + 1) * cs), (A + 1) + (A - 1) * cs - r)
        else:  # prateleira_alta
            b = (A * ((A + 1) + (A - 1) * cs + r), -2 * A * ((A - 1) + (A + 1) * cs), A * ((A + 1) + (A - 1) * cs - r))
            a = ((A + 1) - (A - 1) * cs + r, 2 * ((A - 1) - (A + 1) * cs), (A + 1) - (A - 1) * cs - r)
    return b[0] / a[0], b[1] / a[0], b[2] / a[0], a[1] / a[0], a[2] / a[0]


def _resposta_impulso(biquads):
    """Resposta ao impulso da cascata de filtros, usada como filtro FIR sem atraso."""
    h = np.zeros(N_FIR)
    h[0] = 1.0
    for b0, b1, b2, a1, a2 in biquads:
        y = np.zeros(N_FIR)
        x1 = x2 = y1 = y2 = 0.0
        for i in range(N_FIR):
            x0 = h[i]
            y0 = b0 * x0 + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            y[i] = y0
            x2, x1, y2, y1 = x1, x0, y1, y0
        h = y
    return h.astype(np.float32)


class Motor:
    def __init__(self):
        self.ganho_db = 12.0
        self.limitador = True
        self.mudo = False
        self.ia = False  # redutor de ruido com IA (RNNoise): limpa inclusive durante a fala
        self.prob_voz = 0.0
        self._redutor = None  # criado na primeira vez que a IA e ligada; dura ate o app fechar
        self.gate = False  # portao de ruido: fecha o microfone no silencio
        self.gate_db = -45.0
        self.comp = False  # ganho automatico (compressor)
        self.corte = False  # corte de graves (ronco, vento, batidas na mesa)
        self.eq = [0.0, 0.0, 0.0]  # graves, medios, agudos em dB
        self.chiado = False  # removedor de chiado: tira o fundo constante, inclusive durante a fala
        self._chiado = efeitos.RedutorChiado()
        self.efeito = efeitos.EfeitoVoz()  # grave, fina, robo, eco (efeito.tipo)
        self.ptt = False  # aperte para falar: o microfone so abre com a tecla segurada
        self.falando = False  # a tecla do aperte para falar esta segurada agora
        self._g_aberto = 1.0  # 0 = fechado (mudo / aperte para falar), com rampa curta entre os dois
        self.estouros = 0  # blocos do microfone que o Windows perdeu (diagnostico)
        self.anel_voz = None  # clipe: ultimos segundos do que saiu no microfone (clipe.Anel)
        self.monitor = False  # retorno: ouvir a propria voz
        self.pico_entrada = 0.0
        self.pico_saida = 0.0
        self.limitando = False
        self.gate_aberto = True
        self.comp_db = 0.0
        self.ultimo_cb = 0.0
        self.onda_ent = np.zeros(N_ONDA, dtype=np.float32)
        self.onda_sai = np.zeros(N_ONDA, dtype=np.float32)
        self._reducao = 1.0
        self._filtro = None  # [resposta, cauda] ou None quando tudo esta plano
        self._g_gate = 1.0
        self._hold = 0.0
        self._env_db = -90.0
        self._g_ant = 1.0
        self._vozes = []  # efeitos do soundboard tocando: [amostras, posicao]
        self._vozes_retorno = []  # audio que toca so no fone (teste de voz)
        self._trava_vozes = threading.Lock()
        self._grav = []  # teste de voz: blocos gravados
        self._grav_resta = 0
        self._grav_total = 1
        self._entrada = None
        self._cabo = None
        self._retorno = None

    @property
    def rodando(self):
        return self._entrada is not None

    @property
    def reducao_db(self):
        """Quanto o limitador esta abaixando o sinal agora (dB, positivo)."""
        return -20.0 * math.log10(max(self._reducao, 1e-4)) if self.rodando else 0.0

    # --- tratamento da voz -------------------------------------------------
    def atualizar_filtro(self):
        biquads = []
        if self.corte:
            biquads.append(_biquad("passa_altas", 95))
        for tipo, freq, db in (("prateleira_baixa", 220, self.eq[0]), ("pico", 1500, self.eq[1]),
                               ("prateleira_alta", 4500, self.eq[2])):
            if abs(db) > 0.1:
                biquads.append(_biquad(tipo, freq, db, 0.9))
        self._filtro = [_resposta_impulso(biquads), np.zeros(N_FIR - 1, dtype=np.float32)] if biquads else None

    def _dinamica(self, x, ganho):
        """Ganho amostra a amostra do redutor de ruido e do ganho automatico."""
        n = len(x)
        k = max(1, n // 48)  # blocos de ~1 ms
        m = n // k
        picos = np.abs(x[: k * m]).reshape(k, m).max(axis=1)
        dt = m / TAXA
        g = np.empty(k)
        g_gate, hold, env = self._g_gate, self._hold, self._env_db
        abre = 10 ** (self.gate_db / 20)
        red = 0.0
        for i in range(k):
            p = float(picos[i])
            if self.gate:
                if p >= abre:
                    hold = 0.22  # segura aberto entre as palavras
                alvo = 1.0 if hold > 0 else 0.05
                hold -= dt
                g_gate += (alvo - g_gate) * (1 - math.exp(-dt / (0.004 if alvo > g_gate else 0.12)))
            else:
                g_gate, hold = 1.0, 0.0
            total = g_gate
            if self.comp:
                nivel = 20 * math.log10(max(p * ganho * g_gate, 1e-6))
                env += (nivel - env) * (1 - math.exp(-dt / (0.006 if nivel > env else 0.25)))
                red = max(0.0, env + 24.0) * (1 - 1 / 3.5)  # acima de -24 dB, razao 3.5:1
                total *= 10 ** ((7.0 - red) / 20)  # +7 dB de compensacao
            g[i] = total
        self._g_gate, self._hold, self._env_db = g_gate, hold, env
        self.gate_aberto = g_gate > 0.5
        self.comp_db = red
        centros = (np.arange(k) + 0.5) * m
        curva = np.interp(np.arange(n), np.concatenate(([-1.0], centros)), np.concatenate(([self._g_ant], g)))
        self._g_ant = float(g[-1])
        return curva.astype(np.float32)

    def ligar_ia(self, ligar):
        """Liga/desliga o redutor com IA. Levanta erro se a biblioteca nao carregar."""
        if ligar and self._redutor is None:
            self._redutor = redutor_ia.RedutorIA()  # nunca e destruido com o audio rodando
        self.ia = bool(ligar)

    def processar(self, x):
        """x: mono float32. Devolve a voz tratada, amplificada e limitada."""
        redutor = self._redutor
        if self.ia and redutor is not None:
            x = redutor.processar(x)
            self.prob_voz = redutor.voz
        chiado = self._chiado
        if self.chiado:
            x = chiado.processar(x)
        filtro = self._filtro
        if filtro is not None:
            junto = np.concatenate((filtro[1], x))
            x = np.convolve(junto, filtro[0], "valid").astype(np.float32)
            filtro[1] = junto[-(N_FIR - 1):]
        ganho = 10.0 ** (self.ganho_db / 20.0)
        n = len(x)
        if (self.gate or self.comp) and n:
            y = x * (self._dinamica(x, ganho) * np.float32(ganho))
        else:
            self.gate_aberto, self.comp_db = True, 0.0
            y = x * np.float32(ganho)
        efeito = self.efeito
        if efeito.tipo and n:
            y = efeito.processar(y)
        if self.limitador and n:
            pico = float(np.max(np.abs(y)))
            alvo = min(1.0, TETO / pico) if pico > 0 else 1.0
            if alvo < self._reducao:
                novo = alvo  # ataque imediato
            else:  # liberacao suave (~300 ms)
                novo = self._reducao + (alvo - self._reducao) * (
                    1.0 - math.exp(-n / (TAXA * 0.3))
                )
            y *= np.linspace(self._reducao, novo, n, dtype=np.float32)
            self._reducao = novo
            self.limitando = novo < 0.98
            np.clip(y, -TETO, TETO, out=y)
        else:
            self._reducao = 1.0
            self.limitando = False
            np.clip(y, -1.0, 1.0, out=y)
        return y

    # --- soundboard --------------------------------------------------------
    def tocar(self, amostras):
        with self._trava_vozes:
            self._vozes = self._vozes + [[amostras, 0]]

    def parar_sons(self):
        with self._trava_vozes:
            self._vozes = []

    @property
    def sons_tocando(self):
        return len(self._vozes)

    def _misturar_sons(self, n, lista="_vozes"):
        if not getattr(self, lista):
            return None
        with self._trava_vozes:
            mistura = np.zeros(n, dtype=np.float32)
            vivas = []
            for voz in getattr(self, lista):
                trecho = voz[0][voz[1]: voz[1] + n]
                mistura[: len(trecho)] += trecho
                voz[1] += n
                if voz[1] < len(voz[0]):
                    vivas.append(voz)
            setattr(self, lista, vivas)
        return mistura

    # --- teste de voz: grava alguns segundos e toca de volta so no fone -----
    def gravar_teste(self, segundos):
        self._grav = []
        self._grav_total = self._grav_resta = int(segundos * TAXA)

    @property
    def teste(self):
        """(fase, progresso 0..1): fase '' | 'gravando' | 'ouvindo'."""
        if self._grav_resta > 0:
            return "gravando", 1 - self._grav_resta / self._grav_total
        vozes = self._vozes_retorno
        if vozes:
            return "ouvindo", min(1.0, vozes[0][1] / max(len(vozes[0][0]), 1))
        return "", 0.0

    def _guardar_teste(self, y):
        self._grav.append(y.copy())
        self._grav_resta -= len(y)
        if self._grav_resta <= 0:
            gravado, self._grav = np.concatenate(self._grav), []
            with self._trava_vozes:
                self._vozes_retorno = self._vozes_retorno + [[gravado, 0]]

    # --- fluxo de audio ----------------------------------------------------
    @property
    def aberto(self):
        """O microfone deixa a voz passar (nao esta mudo nem esperando a tecla do aperte para falar)."""
        return not self.mudo and (not self.ptt or self.falando)

    def _portao_voz(self, y):
        """Abre/fecha a voz (mudo, aperte para falar) com rampa de 5 ms, sem estalo."""
        alvo = 1.0 if self.aberto else 0.0
        g0 = self._g_aberto
        if g0 == alvo:
            return y if alvo else np.zeros_like(y)
        k = min(len(y), TRANSICAO)
        rampa = np.full(len(y), alvo, dtype=np.float32)
        rampa[:k] = np.linspace(g0, alvo, k, dtype=np.float32)
        self._g_aberto = alvo
        return y * rampa

    def _cb_entrada(self, indata, frames, tempo, status):
        self.ultimo_cb = time.monotonic()
        if status and status.input_overflow:
            self.estouros += 1
        mono = indata.mean(axis=1) if indata.shape[1] > 1 else indata[:, 0]
        mono = mono.astype(np.float32)
        self.pico_entrada = max(self.pico_entrada, float(np.max(np.abs(mono))))
        y = self._portao_voz(self.processar(mono))
        som = self._misturar_sons(len(y))
        saida = y if som is None else np.clip(y + som, -1.0, 1.0)
        anel = self.anel_voz
        if anel is not None:
            anel.escrever(saida)
        self.pico_saida = max(self.pico_saida, float(np.max(np.abs(saida))))
        n = min(len(y), N_ONDA)
        self.onda_ent = np.concatenate((self.onda_ent[n:], mono[-n:]))
        self.onda_sai = np.concatenate((self.onda_sai[n:], saida[-n:]))
        self._cabo.escrever(saida)
        if self._grav_resta > 0:
            self._guardar_teste(y)
        retorno = self._retorno
        if retorno is not None:  # no fone: a voz so se o retorno estiver ligado; os efeitos sempre
            fone = saida if self.monitor else (som if som is not None else np.zeros_like(y))
            teste = self._misturar_sons(len(y), "_vozes_retorno")
            retorno.escrever(fone if teste is None else np.clip(fone + teste, -1.0, 1.0))

    def iniciar(self, entrada, saida):
        """entrada/saida: tuplas (indice, nome, canais) de listar_dispositivos."""
        self.parar()
        self._reducao = self._g_gate = self._g_ant = 1.0
        self._hold, self._env_db = 0.0, -90.0
        self.atualizar_filtro()
        try:
            extra = sd.WasapiSettings(auto_convert=True)
        except Exception:
            extra = None
        try:
            self._cabo = Saida(saida)
            self._entrada = sd.InputStream(
                device=entrada[0], channels=min(2, entrada[2]), samplerate=TAXA,
                dtype="float32", latency=LAT_ENTRADA, callback=self._cb_entrada,
                extra_settings=extra,
            )
            self.ultimo_cb = time.monotonic()
            self._entrada.start()
        except Exception:
            self.parar()
            raise

    def abrir_retorno(self, dispositivo):
        """Abre a saida para o fone (retorno da voz e efeitos do soundboard)."""
        if self._retorno is None and self.rodando and dispositivo:
            self._retorno = Saida(dispositivo)

    def fechar_retorno(self):
        retorno, self._retorno = self._retorno, None
        if retorno is not None:
            retorno.fechar()

    def parar(self):
        entrada, self._entrada = self._entrada, None
        if entrada is not None:
            try:
                entrada.stop()
                entrada.close()
            except Exception:
                pass
        cabo, self._cabo = self._cabo, None
        if cabo is not None:
            cabo.fechar()
        self.fechar_retorno()
        self.parar_sons()
        self._grav, self._grav_resta, self._vozes_retorno = [], 0, []
        self._reducao = 1.0
        self.pico_entrada = self.pico_saida = 0.0
        self.limitando = False
        self.onda_ent = np.zeros(N_ONDA, dtype=np.float32)
        self.onda_sai = np.zeros(N_ONDA, dtype=np.float32)


_JANELA_FFT = np.hanning(N_ONDA).astype(np.float32)
_LIMITES = np.geomspace(60, 16000, N_BANDAS + 1) * N_ONDA / TAXA
_BANDAS = [(int(a), max(int(a) + 1, int(b))) for a, b in zip(_LIMITES[:-1], _LIMITES[1:])]


def espectro(onda):
    """N_BANDAS valores 0..1 (escala de dB) para o analisador de espectro."""
    mag = np.abs(np.fft.rfft(onda * _JANELA_FFT)) / (N_ONDA / 4)
    picos = np.array([mag[a:b].max() for a, b in _BANDAS])
    return np.clip((20 * np.log10(picos + 1e-7) + 72) / 60, 0, 1)


def carregar_som(caminho):
    """Le um arquivo de audio como mono float32 em 48 kHz."""
    import soundfile as sf

    dados, taxa = sf.read(caminho, dtype="float32", always_2d=True)
    mono = dados.mean(axis=1)[: taxa * SOM_MAX_S]
    if taxa != TAXA and len(mono) > 1:
        n = int(len(mono) * TAXA / taxa)
        mono = np.interp(np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono)
    return np.ascontiguousarray(mono, dtype=np.float32)


# ---------------------------------------------------------------------------
# Tema (segue a cor de destaque do Windows)
# ---------------------------------------------------------------------------
def _rgb(c):
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def mix(a, b, t):
    """Mistura a cor a com b (t=0 -> a, t=1 -> b)."""
    ra, ga, ba = _rgb(a)
    rb, gb, bb = _rgb(b)
    return "#%02x%02x%02x" % (
        round(ra + (rb - ra) * t), round(ga + (gb - ga) * t), round(ba + (bb - ba) * t)
    )


def ler_destaque_windows():
    """Cor de destaque do Windows como '#rrggbb' (ou None)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as k:
            v = winreg.QueryValueEx(k, "AccentColor")[0]  # 0xAABBGGRR
        return "#%02x%02x%02x" % (v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF)
    except Exception:
        return None


def montar_tema(destaque):
    r, g, b = (v / 255 for v in _rgb(destaque or "#00e5ff"))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    if s < 0.12:  # destaque cinza: usa ciano
        h, s = 0.52, 1.0
    neon = "#%02x%02x%02x" % tuple(
        round(v * 255) for v in colorsys.hls_to_rgb(h, min(max(l, 0.62), 0.70), max(s, 0.95))
    )
    perto_ciano = min(abs(h - 0.51), 1 - abs(h - 0.51)) < 0.10
    sec = "#ff2bd6" if perto_ciano else "#00f0ff"
    fundo = mix("#07080d", neon, 0.035)
    painel = mix("#0e1018", neon, 0.05)
    return {
        "fundo": fundo,
        "painel": painel,
        "campo": mix(painel, neon, 0.07),
        "borda": mix(painel, neon, 0.30),
        "neon": neon,
        "sec": sec,
        "texto": "#e8eefa",
        "fraco": mix("#6f7c95", neon, 0.15),
    }


# ---------------------------------------------------------------------------
# Atalhos de teclado globais
# ---------------------------------------------------------------------------
_TECLAS = {
    "SPACE": 0x20, "PAGEUP": 0x21, "PAGEDOWN": 0x22, "END": 0x23, "HOME": 0x24, "LEFT": 0x25,
    "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "INSERT": 0x2D, "DELETE": 0x2E, "PAUSE": 0x13,
    "CAPSLOCK": 0x14,
}
_MODS = {"ALT": 1, "CTRL": 2, "SHIFT": 4, "WIN": 8}


def analisar_atalho(combo):
    """'Ctrl+Alt+M' -> (modificadores, tecla virtual) ou None se invalido."""
    mods, tecla = 0, None
    for parte in (p.strip().upper() for p in combo.split("+") if p.strip()):
        if parte in _MODS:
            mods |= _MODS[parte]
        elif len(parte) == 1 and parte.isalnum():
            tecla = ord(parte)
        elif re.fullmatch(r"F([1-9]|1\d|2[0-4])", parte):
            tecla = 0x6F + int(parte[1:])
        elif re.fullmatch(r"NUM\d", parte):
            tecla = 0x60 + int(parte[3])
        elif parte in _TECLAS:
            tecla = _TECLAS[parte]
        else:
            return None
    return (mods, tecla) if tecla else None


class Atalhos(threading.Thread):
    """Registra atalhos globais e chama `disparar(nome)` quando sao apertados."""

    WM_HOTKEY, WM_APP = 0x0312, 0x8000

    def __init__(self, disparar, ao_mudar=None):
        super().__init__(name="atalhos", daemon=True)
        self._disparar = disparar
        self._ao_mudar = ao_mudar  # avisado depois de (re)registrar: a tela mostra o que ficou valendo
        self._pendente = {}
        self._tid = None
        self.falhas = set()  # nomes cujo atalho o Windows recusou (ja em uso)
        self.efetivos = {}  # nome -> combinacao que ficou valendo
        self.start()

    def definir(self, mapa):
        """mapa: nome -> combinacao (ou lista de combinacoes, em ordem de preferencia)."""
        self._pendente = dict(mapa)
        if self._tid:
            ctypes.windll.user32.PostThreadMessageW(self._tid, self.WM_APP, 0, 0)

    def run(self):
        u = ctypes.windll.user32
        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        registrados = {}
        msg = wintypes.MSG()
        u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # cria a fila de mensagens
        u.PostThreadMessageW(self._tid, self.WM_APP, 0, 0)
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_HOTKEY:
                nome = registrados.get(msg.wParam)
                if nome:
                    try:
                        self._disparar(nome)
                    except Exception:
                        pass
            elif msg.message == self.WM_APP:
                for ident in registrados:
                    u.UnregisterHotKey(None, ident)
                registrados, falhas, efetivos = {}, set(), {}
                for ident, (nome, combos) in enumerate(self._pendente.items(), 1):
                    combos = [combos] if isinstance(combos, str) else list(combos)
                    tentou = False
                    for combo in combos:
                        par = analisar_atalho(combo) if combo else None
                        if not par:
                            continue
                        tentou = True
                        if u.RegisterHotKey(None, ident, par[0] | 0x4000, par[1]):  # 0x4000: sem repeticao
                            registrados[ident] = nome
                            efetivos[nome] = combo
                            break
                    else:
                        if tentou:
                            falhas.add(nome)
                self.falhas, self.efetivos = falhas, efetivos
                if self._ao_mudar:
                    try:
                        self._ao_mudar()
                    except Exception:
                        pass


def mostrar_no_explorer(caminho):
    """Abre a pasta com o arquivo ja selecionado."""
    try:
        subprocess.Popen(f'explorer /select,"{caminho}"')
    except Exception:
        pass


def teclas_para_falar(combo):
    """'Mouse4', 'V', 'Ctrl+Space'... -> lista de teclas virtuais que precisam estar seguradas."""
    combo = (combo or "").strip()
    if combo.upper() in TECLAS_MOUSE:
        return [TECLAS_MOUSE[combo.upper()]]
    par = analisar_atalho(combo) if combo else None
    if not par:
        return []
    mods, tecla = par
    return [vk for bit, vk in ((2, 0x11), (1, 0x12), (4, 0x10), (8, 0x5B)) if mods & bit] + [tecla]


class SegurarParaFalar(threading.Thread):
    """Aperte para falar: confere ~66 vezes por segundo se a tecla (ou botao do mouse) esta
    segurada. Nao registra atalho: a tecla continua funcionando no jogo normalmente."""

    def __init__(self, motor, ler_combo, ao_mudar=None):
        super().__init__(name="aperte-para-falar", daemon=True)
        self._motor, self._ler_combo, self._ao_mudar = motor, ler_combo, ao_mudar
        self._fim = threading.Event()
        self.start()

    def run(self):
        estado = ctypes.windll.user32.GetAsyncKeyState
        estado.restype = ctypes.c_short
        while not self._fim.wait(0.015):
            m = self._motor
            if not m.ptt:
                if m.falando:
                    m.falando = False
                continue
            teclas = teclas_para_falar(self._ler_combo())
            segurando = bool(teclas) and all(estado(vk) & 0x8000 for vk in teclas)
            if segurando != m.falando:
                m.falando = segurando
                if self._ao_mudar:
                    try:
                        self._ao_mudar()
                    except Exception:
                        pass

    def parar(self):
        self._fim.set()


# ---------------------------------------------------------------------------
# Nucleo: todo o estado do app, sempre acessado pela mesma thread
# ---------------------------------------------------------------------------
class Nucleo:
    """Estado e acoes. Tudo roda numa unica thread (via `chamar`), porque os
    objetos de audio do Windows (COM) so podem ser usados por quem os criou.
    Os metodos `ac_*` sao as acoes que a interface pode pedir."""

    def __init__(self):
        self._exe = ThreadPoolExecutor(1, thread_name_prefix="nucleo", initializer=self._com)
        self.motor = Motor()
        self.cfg = {}
        self.entradas, self.saidas, self.saida_fone = [], [], None  # dispositivos do amplificador
        self.entrada = self.saida = ""
        self.quer_mic = False  # o usuario quer a transmissao ligada (religa sozinho se cair)
        self.todas_saidas = []  # [(id, nome original)] saidas de som do Windows
        self.saidas_pc = []  # [(id, nome exibido)] as que o usuario nao escondeu
        self.saida_pc = ""
        self.entrada_pc = ""
        self.id_cabo_mic = ""  # id do "CABLE Output" (microfone virtual)
        self.destinos = []  # [(id, nome)] saidas possiveis para cada programa
        self.faixas = []
        self.mestre = None
        self.rotas = {}  # chave da faixa -> id do dispositivo fixado ('' = padrao)
        self.roteador = None
        self.nivelador = None
        self.dups = {}  # chave -> duplicadores ativos (programa copiado para outra saida)
        self.sons = {}  # caminho -> amostras decodificadas
        self.atalhos = None
        self.voicemeeter = False  # Voicemeeter instalado: os dois disputam o roteamento
        # atualizacao automatica: nova = versao publicada mais recente; pronta = ja baixada
        self.atualizacao = {"nova": "", "pronta": False, "status": "", "erro": False}
        self.msg = "pronto"
        self.erro = False
        self.rev = 1  # aumenta sempre que algo muda (a interface recarrega o estado)
        self.oculto = False
        self.mini_visivel = False  # mini-mixer que abre ao clicar no icone da bandeja
        self.destaque = ler_destaque_windows()
        self.tema = montar_tema(self.destaque)
        self.ao_mudar = None  # avisado quando o estado muda (atualiza a bandeja)
        self.avisar = None  # notificacao do Windows (texto): o App liga na bandeja
        self.historico = collections.deque(maxlen=400)  # o que aconteceu (vai no diagnostico)
        self.novidades = None  # {"versao", "texto"} depois de uma atualizacao: a tela mostra
        self.cfg_existia = False  # havia configuracao antes desta abertura (nao e a primeira vez)
        self.quedas = 0  # quantas vezes a transmissao caiu e foi religada (diagnostico)
        self.mic_sumiu = False  # o microfone escolhido esta desconectado agora
        self.gravador = None  # clipe.GravadorClipe quando "guardar os ultimos 30 s" esta ligado
        self.ultimo_clipe = ""
        self._auto = None  # perfil automatico em uso: {"indice", "programa", "antes", "visto"}
        self._avisos = {}
        self._assin = None
        self._sujo = False
        self._t_religar = 0.0

    @staticmethod
    def _com():
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)

    def chamar(self, funcao, *args):
        """Executa na thread do nucleo e devolve o resultado."""
        return self._exe.submit(funcao, *args).result()

    # --- ciclo de vida -----------------------------------------------------
    def preparar(self):
        self.cfg_existia = ARQ_CONFIG.exists()
        try:
            self.cfg = json.loads(ARQ_CONFIG.read_text(encoding="utf-8"))
        except Exception:
            self.cfg = {}
        self._registrar(f"AMP//MIX {VERSAO} abrindo ({'executável' if atualizador.empacotado() else 'código-fonte'})")
        cfg, m = self.cfg, self.motor
        m.ganho_db = min(max(float(cfg.get("ganho_db", 12.0)), 0.0), GANHO_MAX_DB)
        m.limitador = bool(cfg.get("limitador", True))
        voz = cfg.setdefault("voz", {})
        m.gate, m.comp, m.corte = bool(voz.get("gate")), bool(voz.get("comp")), bool(voz.get("corte"))
        if voz.get("ia"):
            try:
                m.ligar_ia(True)
            except Exception:
                pass
        m.gate_db = min(max(float(voz.get("gate_db", -45.0)), -70.0), -15.0)
        m.eq = [min(max(float(v), -12.0), 12.0) for v in (voz.get("eq") or [0, 0, 0])][:3]
        m.chiado = bool(voz.get("chiado"))
        m.efeito.tipo = str(voz.get("efeito") or "")
        m.ptt = bool(cfg.get("ptt"))
        for chave, vazio in (("disp", {}), ("perfis", []), ("prog_ocultos", []), ("sons", []),
                             ("duplicar", {}), ("nivelador", {}), ("abaixar", {}), ("clipe", {})):
            if not isinstance(cfg.get(chave), type(vazio)):
                cfg[chave] = vazio
        cfg["atalhos"] = {**ATALHOS_PADRAO, **(cfg.get("atalhos") or {})}
        self.roteador = mixer.Roteador()
        self.nivelador = mixer.Nivelador()
        self.nivelador.limite = 10 ** (float(cfg["nivelador"].get("limite_db", -12.0)) / 20)
        ab = cfg["abaixar"]
        self.nivelador.fonte = str(ab.get("fonte") or "discord.exe")
        self.nivelador.quanto = 10 ** (min(max(float(ab.get("db", -12.0)), -30.0), -3.0) / 20)
        self._ligar_clipe(bool(cfg["clipe"].get("ligado")))
        # se o microfone escolhido estiver desligado agora (headset sem fio), mantem a escolha
        # e religa quando ele voltar, em vez de trocar por outro microfone
        salvo = bool(cfg.get("entrada") and cfg.get("saida"))
        self._listar_audio(manter=salvo)
        if salvo and cfg.get("ligado", True):
            self.quer_mic = True
            if self._selecao():
                self._ligar()
            else:
                self._t_religar = time.monotonic()
                falta = self.entrada if not any(d[1] == self.entrada for d in self.entradas) else self.saida
                self.erro, self.msg = True, f"desconectado: {falta}. Religo sozinho quando voltar"
                self.mic_sumiu = True  # o App avisa assim que a bandeja existir
                self._registrar(self.msg)
        self.sincronizar()
        self.nivelador.ligar(bool(cfg["nivelador"].get("ligado")))
        self.nivelador.ligar_abaixar(bool(ab.get("ligado")))
        self._registrar_atalhos()

    def encerrar(self):
        self._salvar()
        if self.nivelador is not None:
            self.nivelador.ligar(False)  # devolve os volumes originais
            self.nivelador.ligar_abaixar(False)
        if self._auto:
            self._aplicar_perfil(self._auto["antes"])  # perfil automatico: deixa como estava antes
        if self.gravador is not None:
            self.gravador.parar()
        for lista in self.dups.values():
            for d in lista:
                d.parar()
        self.motor.parar()

    # --- historico e avisos ------------------------------------------------
    def _registrar(self, texto):
        self.historico.append(time.strftime("%Y-%m-%d %H:%M:%S ") + str(texto))

    def _avisar(self, texto, chave=None):
        """Notificacao do Windows (a mesma chave nao repete em menos de 20 s)."""
        self._registrar("aviso: " + texto)
        chave = chave or texto
        agora = time.monotonic()
        if agora - self._avisos.get(chave, -99) < 20 or not self.avisar:
            return
        self._avisos[chave] = agora
        try:
            self.avisar(texto)
        except Exception:
            pass

    def _salvar(self):
        self._sujo = False
        m = self.motor
        self.cfg.update(
            entrada=self.entrada, saida=self.saida, ligado=self.quer_mic,
            ganho_db=round(m.ganho_db, 1), limitador=m.limitador, ptt=m.ptt,
            voz={"ia": m.ia, "gate": m.gate, "gate_db": m.gate_db, "comp": m.comp, "corte": m.corte, "eq": m.eq,
                 "chiado": m.chiado, "efeito": m.efeito.tipo},
        )
        try:
            PASTA_CFG.mkdir(parents=True, exist_ok=True)
            ARQ_CONFIG.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _mudou(self, salvar=True):
        self.rev += 1
        if salvar:
            self._sujo = True
        if self.ao_mudar:
            try:
                self.ao_mudar()
            except Exception:
                pass

    def _ok(self, msg=None):
        if msg is not None:
            self.erro, self.msg = False, msg
        return {"ok": not self.erro, "msg": self.msg if msg is not None or self.erro else ""}

    def _falha(self, msg):
        self.erro, self.msg = True, msg
        self._registrar("erro: " + str(msg))
        return {"ok": False, "msg": msg}

    # --- dispositivos do amplificador --------------------------------------
    def _listar_audio(self, manter=False):
        """Relê os dispositivos. Com manter=True nao troca a escolha do usuario."""
        for lista in self.dups.values():  # reiniciar o PortAudio derruba as copias: para antes
            for d in lista:  # (a proxima sincronizacao as liga de novo)
                d.parar()
        self.dups.clear()
        try:  # faz o PortAudio reler a lista de dispositivos
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
        self.entradas, self.saidas, self.saida_fone = listar_dispositivos()
        nomes_e = [d[1] for d in self.entradas]
        nomes_s = [d[1] for d in self.saidas]
        atual_e = self.entrada or self.cfg.get("entrada", "")
        atual_s = self.saida or self.cfg.get("saida", "")
        cabo = next((n for n in nomes_s if "cable input" in n.lower()), None)
        if manter and atual_e and atual_s:
            self.entrada, self.saida = atual_e, atual_s
            return
        # nunca sugerir o proprio cabo como microfone (causaria realimentacao)
        reais = [n for n in nomes_e if "cable output" not in n.lower()] or nomes_e
        if atual_e in nomes_e:
            self.entrada = atual_e
        else:
            self.entrada = self._mic_padrao(reais) if reais else ""
        self.saida = atual_s if atual_s in nomes_s else (cabo or "")
        self.erro = False
        self.msg = "pronto" if cabo else (
            'VB-CABLE não encontrado: instale-o e escolha "CABLE Input" na saída'
        )

    @staticmethod
    def _mic_padrao(nomes):
        try:
            nome = sd.query_devices(sd.default.device[0])["name"]
            return next((n for n in nomes if n.startswith(nome[:25])), nomes[0])
        except Exception:
            return nomes[0]

    def _selecao(self):
        e = next((d for d in self.entradas if d[1] == self.entrada), None)
        s = next((d for d in self.saidas if d[1] == self.saida), None)
        return (e, s) if e and s else None

    def _ligar(self):
        sel = self._selecao()
        if not sel:
            self.erro = True
            self.msg = "escolha o microfone e a saída"
            return False
        try:
            self.motor.iniciar(*sel)
            if self.motor.monitor:
                self.motor.abrir_retorno(self.saida_fone)
            self.erro = False
            destino = "CABLE Output" if "cable input" in sel[1][1].lower() else sel[1][1]
            self.msg = f'transmitindo: use "{destino}" como microfone nos apps'
            return True
        except Exception as e:
            self.erro = True
            self.msg = f"erro ao abrir o áudio: {e}"
            return False

    def _vigiar_mic(self):
        """Religa a transmissao sozinho se o microfone ou o cabo cair."""
        m = self.motor
        if not self.quer_mic:
            self.mic_sumiu = False
            return
        if m.rodando and time.monotonic() - m.ultimo_cb < 2.0:
            self.mic_sumiu = False  # religou por outro caminho (a pessoa escolheu outro microfone)
            return
        agora = time.monotonic()
        if agora - self._t_religar < 3.0:
            return
        self._t_religar = agora
        caiu = m.rodando
        m.parar()
        self._listar_audio(manter=True)
        if self._selecao():
            ok = self._ligar()
            if ok and caiu:
                self.quedas += 1
                self.msg = "o áudio caiu e a transmissão foi religada"
                self._registrar(self.msg)
            if ok and self.mic_sumiu:
                self.mic_sumiu = False
                self._avisar(f"Microfone de volta ({self.entrada}): a transmissão foi religada.", "mic-voltou")
        else:
            falta = self.entrada if not any(d[1] == self.entrada for d in self.entradas) else self.saida
            self.erro, self.msg = True, f"desconectado: {falta}. Religo sozinho quando voltar"
            if not self.mic_sumiu:
                self.mic_sumiu = True
                self._avisar(f"Desconectado: {falta}. O AMP//MIX religa sozinho quando ele voltar.", "mic-sumiu")
        self._mudou(salvar=False)

    # --- acoes: microfone --------------------------------------------------
    def ac_alternar_mic(self):
        if self.motor.rodando or self.quer_mic and not self._selecao():
            self.quer_mic = False
            self.motor.parar()
            self.erro, self.msg = False, "transmissão parada"
        else:
            self.quer_mic = True
            self._listar_audio(manter=True)
            self._ligar()
        self._mudou()
        return self._ok(self.msg) if not self.erro else self._falha(self.msg)

    def ac_ganho(self, db):
        db = min(max(round(float(db) * 2) / 2, 0.0), GANHO_MAX_DB)
        if db != self.motor.ganho_db:
            self.motor.ganho_db = db
            self._mudou()
        return self._ok()

    def ac_alternar_limitador(self):
        self.motor.limitador = not self.motor.limitador
        self._mudou()
        return self._ok()

    def ac_alternar_mudo(self):
        self.motor.mudo = not self.motor.mudo
        self._mudou(salvar=False)
        return self._ok()

    def ac_voz(self, nome, valor):
        """Liga/desliga ou ajusta um tratamento da voz."""
        m = self.motor
        if nome == "ia":
            try:
                m.ligar_ia(bool(valor))
            except Exception as e:
                return self._falha(f"o redutor com IA não carregou: {e}")
        elif nome in ("gate", "comp", "corte"):
            setattr(m, nome, bool(valor))
        elif nome == "chiado":
            if valor and not m.chiado:
                m._chiado = efeitos.RedutorChiado()  # objeto novo: aprende o fundo do zero
            m.chiado = bool(valor)
        elif nome == "efeito":
            novo = efeitos.EfeitoVoz()  # troca o objeto inteiro: a thread de audio nunca ve um meio-termo
            novo.tipo = str(valor or "")
            m.efeito = novo
            self._mudou()
            nome_ef = efeitos.EfeitoVoz.NOMES.get(novo.tipo, "")
            return self._ok(f"efeito de voz: {nome_ef}" if novo.tipo else "efeito de voz desligado")
        elif nome == "gate_db":
            m.gate_db = min(max(float(valor), -70.0), -15.0)
        elif nome in ("eq0", "eq1", "eq2"):
            m.eq[int(nome[2])] = min(max(float(valor), -12.0), 12.0)
        elif nome == "eq_zerar":
            m.eq = [0.0, 0.0, 0.0]
        if nome in ("corte", "eq0", "eq1", "eq2", "eq_zerar"):
            m.atualizar_filtro()
        self._mudou()
        return self._ok()

    def ac_retorno(self):
        m = self.motor
        m.monitor = not m.monitor
        if m.monitor and m.rodando:
            try:
                m.abrir_retorno(self.saida_fone)
            except Exception as e:
                m.monitor = False
                self._mudou(salvar=False)
                return self._falha(f"não consegui abrir o retorno: {e}")
        elif not m.monitor and not m.sons_tocando:
            m.fechar_retorno()
        self._mudou(salvar=False)
        if m.monitor and not m.rodando:
            return self._ok("retorno ligado: você vai se ouvir quando iniciar a transmissão")
        return self._ok("retorno ligado: você está se ouvindo" if m.monitor else "retorno desligado")

    def ac_escolher(self, tipo, nome):
        if tipo == "entrada":
            self.entrada = nome
        else:
            self.saida = nome
        if self.motor.rodando or self.quer_mic:
            self._ligar()
        self._mudou()
        return self._ok(self.msg) if not self.erro else self._falha(self.msg)

    def ac_recarregar(self):
        era_rodando = self.motor.rodando
        self.motor.parar()
        self._listar_audio()
        if era_rodando and self._selecao():
            self._ligar()
        self._assin = None
        self.sincronizar()
        self._mudou(salvar=False)
        if self.erro:
            return self._falha(self.msg)
        return self._ok(self.msg if era_rodando else "dispositivos atualizados")

    def ac_mic_padrao(self):
        """Torna o microfone virtual o padrao do Windows (ou desfaz)."""
        if not self.id_cabo_mic:
            return self._falha("VB-CABLE não encontrado")
        try:
            if self.entrada_pc == self.id_cabo_mic.lower():
                anterior = self.cfg.get("mic_anterior")
                validos = [i for i, _ in sistema.listar_entradas() if i != self.id_cabo_mic]
                alvo = anterior if anterior in validos else (validos[0] if validos else None)
                if not alvo:
                    return self._falha("não há outro microfone para voltar")
                sistema.definir_padrao(alvo)
                msg = "microfone padrão do Windows voltou ao anterior"
            else:
                self.cfg["mic_anterior"] = next(
                    (i for i, _ in sistema.listar_entradas() if i.lower() == self.entrada_pc), None)
                sistema.definir_padrao(self.id_cabo_mic)
                msg = "microfone virtual agora é o padrão do Windows (fica mudo com o app fechado)"
        except Exception as e:
            return self._falha(f"não consegui trocar o microfone padrão: {e}")
        self._sujo = True
        self.sincronizar()
        return self._ok(msg)

    # --- acoes: saida do Windows -------------------------------------------
    def _nome(self, id_disp, original):
        return (self.cfg["disp"].get(id_disp) or {}).get("nome") or original

    def _nome_saida(self, id_disp):
        """Nome de qualquer saida, inclusive as ocultas da lista (com o apelido, se houver)."""
        if not id_disp:
            return "padrão do Windows"
        alvo = id_disp.lower()
        return (next((n for i, n in self.destinos if i.lower() == alvo), None)
                or next((self._nome(i, n) for i, n in self.todas_saidas if i.lower() == alvo), None)
                or "outra saída")

    def _nome_programa(self, chave):
        """Nome de um programa pela chave (cs2.exe -> o nome que o Windows mostra, ou 'Cs2')."""
        nome = next((f.nome for f in self.faixas if f.chave == chave), None)
        if nome:
            return nome
        base = (chave or "").rsplit(".", 1)[0]
        return {"discord": "Discord"}.get(base, base[:1].upper() + base[1:])

    def _id_saida(self, id_minusculo):
        """Id original de uma saida (inclusive oculta) a partir do id em minusculas, ou ''."""
        if not id_minusculo:
            return ""
        return next((i for i, _ in list(self.destinos) + list(self.todas_saidas) if i.lower() == id_minusculo), "")

    def ac_saida_pc(self, id_dispositivo):
        if (id_dispositivo or "").lower() == self.saida_pc:
            return self._ok()  # ja e a saida atual: nao mexe em nada
        try:
            sistema.definir_saida_padrao(id_dispositivo)
            nome = next((self._nome(i, n) for i, n in self.todas_saidas if i == id_dispositivo), "")
            resultado = self._ok(f"som do PC agora sai em: {nome}")
        except Exception as e:
            resultado = self._falha(f"não consegui trocar a saída do Windows: {e}")
        self.sincronizar()
        return resultado

    def ac_proxima_saida(self):
        """Alterna entre as saidas visiveis (fone -> TV -> ...)."""
        ids = [i for i, _ in self.saidas_pc]
        if len(ids) < 2:
            return self._falha("deixe pelo menos duas saídas visíveis para alternar")
        atual = next((k for k, i in enumerate(ids) if i.lower() == self.saida_pc), -1)
        return self.ac_saida_pc(ids[(atual + 1) % len(ids)])

    def ac_disp(self, id_disp, campo, valor):
        """Apelido ('nome') ou visibilidade ('oculto') de uma saida."""
        dados = self.cfg["disp"].setdefault(id_disp, {})
        if campo == "nome":
            dados["nome"] = str(valor).strip()[:40]
        elif campo == "oculto":
            dados["oculto"] = bool(valor)
        if not dados.get("nome") and not dados.get("oculto"):
            self.cfg["disp"].pop(id_disp, None)
        self._assin = None
        self._sujo = True
        self.sincronizar()
        return self._ok()

    def ac_mestre(self, campo, valor=None):
        if self.mestre is None:
            return self._falha("sem dispositivo de saída padrão")
        if campo == "vol":
            self.nivelador.definir_volume(self.mestre, valor)
        else:
            self.mestre.definir_mudo(not self.mestre.mudo())
            self.sincronizar()
        return self._ok()

    # --- acoes: programas --------------------------------------------------
    def _faixa(self, chave):
        return next((f for f in self.faixas if f.chave == chave), None)

    def ac_faixa_volume(self, chave, valor):
        faixa = self._faixa(chave)
        if faixa:
            self.nivelador.definir_volume(faixa, valor)
        return self._ok()

    def ac_faixa_mudo(self, chave):
        faixa = self._faixa(chave)
        if faixa:
            faixa.definir_mudo(not faixa.mudo())
            self.sincronizar()
        return self._ok()

    def _rotear(self, faixa, id_dispositivo):
        for pid in faixa.pids:
            self.roteador.definir(pid, id_dispositivo or None)

    def ac_faixa_destino(self, chave, id_dispositivo):
        faixa = self._faixa(chave)
        if not faixa:
            return self._ok()
        nome = self._nome_saida(id_dispositivo)
        try:
            self._rotear(faixa, id_dispositivo)
            resultado = self._ok(f"{faixa.nome} agora sai em: {nome}")
        except Exception as e:
            resultado = self._falha(f"não consegui mudar a saída de {faixa.nome}: {e}")
        self.sincronizar()
        return resultado

    def ac_faixa_ocultar(self, chave, ocultar):
        ocultos = set(self.cfg["prog_ocultos"])
        (ocultos.add if ocultar else ocultos.discard)(chave)
        self.cfg["prog_ocultos"] = sorted(ocultos)
        self._mudou()
        return self._ok()

    def ac_faixa_duplicar(self, chave, id_dispositivo):
        """Copia o som do programa tambem para outra saida ('' desliga)."""
        if duplicador is None:
            return self._falha("duplicar para outra saída não está disponível nesta versão")
        for d in self.dups.pop(chave, []):
            d.parar()
        if id_dispositivo:
            self.cfg["duplicar"][chave] = id_dispositivo
        else:
            self.cfg["duplicar"].pop(chave, None)
        self._sujo = True
        erro = self._manter_duplicados()
        self._mudou()
        if erro:
            return self._falha(erro)
        faixa = self._faixa(chave)
        nome = self._nome_saida(id_dispositivo)
        return self._ok(f"{faixa.nome if faixa else chave} também sai em: {nome}" if id_dispositivo
                        else "cópia para a segunda saída desligada")

    def _sd_da_saida(self, id_dispositivo):
        """Indice do sounddevice para um id de saida do Windows."""
        original = next((n for i, n in self.todas_saidas if i == id_dispositivo), None)
        if not original:
            return None
        alvo = nome_simples(original)
        return next((d for d in self.saidas if nome_simples(d[1]) == alvo), None)

    def _manter_duplicados(self):
        """Liga/desliga as copias conforme os programas aparecem e somem."""
        if duplicador is None:
            return None
        erro = None
        for chave in list(self.dups):
            faixa = self._faixa(chave)
            vivos = [d for d in self.dups[chave] if d.ativo]
            if chave not in self.cfg["duplicar"] or faixa is None or len(vivos) < len(self.dups[chave]):
                for d in self.dups.pop(chave):
                    d.parar()
        for chave, id_disp in self.cfg["duplicar"].items():
            faixa = self._faixa(chave)
            if faixa is None or chave in self.dups or not faixa.pids:
                continue
            disp = self._sd_da_saida(id_disp)
            if not disp:
                continue
            criados = []
            for pid in sorted(faixa.pids)[:2]:
                try:
                    d = duplicador.Duplicador(pid, disp[0])
                    d.iniciar()
                    criados.append(d)
                except Exception as e:
                    erro = f"não consegui copiar {faixa.nome} para a segunda saída: {e}"
            if criados:
                self.dups[chave] = criados
        return erro

    # --- acoes: nivelador e perfis -----------------------------------------
    def ac_nivelador(self, campo, valor):
        dados = self.cfg["nivelador"]
        if campo == "ligado":
            dados["ligado"] = bool(valor)
            self.nivelador.ligar(bool(valor))
            msg = "teto de volume ligado: quem passar do limite é abaixado na hora" if valor else \
                "teto de volume desligado"
        else:
            dados["limite_db"] = min(max(float(valor), -40.0), 0.0)
            self.nivelador.limite = 10 ** (dados["limite_db"] / 20)
            msg = None
        self._mudou()
        return self._ok(msg)

    def ac_abaixar(self, campo, valor):
        """Abaixar os outros programas enquanto alguem fala (no Discord, por padrao)."""
        dados, nv = self.cfg["abaixar"], self.nivelador
        msg = None
        if campo == "ligado":
            dados["ligado"] = bool(valor)
            nv.ligar_abaixar(bool(valor))
            nome = self._nome_programa(nv.fonte)
            msg = (f"quando alguém falar no {nome}, os outros programas abaixam" if valor
                   else "abaixar ao falarem: desligado")
        elif campo == "fonte":
            dados["fonte"] = nv.fonte = str(valor or "discord.exe").lower()
        elif campo == "db":
            dados["db"] = min(max(float(valor), -30.0), -3.0)
            nv.quanto = 10 ** (dados["db"] / 20)
        self._mudou()
        return self._ok(msg)

    # --- perfis ------------------------------------------------------------
    def _capturar_perfil(self, nome):
        """O estado atual (saida do PC; volume, mudo e saida de cada programa) como um perfil."""
        return {
            "nome": nome,
            "saida": next((i for i, _ in self.todas_saidas if i.lower() == self.saida_pc), None),
            "faixas": {
                f.chave: {"vol": round(self.nivelador.volume_base(f), 3), "mudo": f.mudo(),
                          "destino": self._id_saida(self.rotas.get(f.chave))}
                for f in self.faixas
            },
        }

    def _aplicar_perfil(self, perfil):
        saida = perfil.get("saida")
        if saida and saida.lower() != self.saida_pc and any(i == saida for i, _ in self.todas_saidas):
            sistema.definir_saida_padrao(saida)
        destinos = {i for i, _ in self.destinos} | {i for i, _ in self.todas_saidas}  # ocultas inclusive
        for chave, dados in (perfil.get("faixas") or {}).items():
            faixa = self._faixa(chave)
            if not faixa:
                continue
            self.nivelador.definir_volume(faixa, dados.get("vol", 1.0))
            faixa.definir_mudo(bool(dados.get("mudo")))
            if self.roteador.disponivel and (not dados.get("destino") or dados["destino"] in destinos):
                self._rotear(faixa, dados.get("destino"))

    def ac_perfil(self, acao, valor=None):
        perfis = self.cfg["perfis"]
        if acao == "salvar":
            nome = str(valor or "").strip()[:24]
            if not nome:
                return self._falha("dê um nome ao perfil")
            antigo = next((p for p in perfis if p["nome"].lower() == nome.lower()), None)
            perfil = self._capturar_perfil(nome)
            if antigo and antigo.get("auto"):
                perfil["auto"] = antigo["auto"]
            self.cfg["perfis"] = [p for p in perfis if p is not antigo] + [perfil]
            self._mudou()
            return self._ok(f'perfil "{nome}" salvo')
        if acao == "auto":  # valor = [indice, programa ('' = sem automatico)]
            indice, programa = (list(valor or []) + [None, ""])[:2]
            if not isinstance(indice, int) or not 0 <= indice < len(perfis):
                return self._falha("perfil não encontrado")
            programa = str(programa or "").lower()
            for k, p in enumerate(perfis):
                if programa and p.get("auto") == programa and k != indice:
                    p.pop("auto", None)  # um programa liga um perfil so
            if programa:
                perfis[indice]["auto"] = programa
            else:
                perfis[indice].pop("auto", None)
            self._mudou()
            nome_prog = self._nome_programa(programa)
            return self._ok(f'perfil "{perfis[indice]["nome"]}" entra sozinho quando {nome_prog} abrir, e sai quando fechar'
                            if programa else f'perfil "{perfis[indice]["nome"]}": automático desligado')
        if not isinstance(valor, int) or not 0 <= valor < len(perfis):
            return self._falha("perfil não encontrado")
        perfil = perfis[valor]
        if acao == "apagar":
            perfis.pop(valor)
            if self._auto and self._auto["indice"] == valor:
                self._auto = None
            self._mudou()
            return self._ok(f'perfil "{perfil["nome"]}" apagado')
        try:
            self._aplicar_perfil(perfil)
            self._auto = None  # escolhido a mao: o automatico nao desfaz depois
            resultado = self._ok(f'perfil "{perfil["nome"]}" aplicado')
        except Exception as e:
            resultado = self._falha(f"não consegui aplicar o perfil: {e}")
        self.sincronizar()
        return resultado

    def _perfis_automaticos(self):
        """Programa de um perfil abriu: guarda como estava e aplica o perfil. Fechou (5 s sem
        aparecer): volta ao que era antes."""
        presentes = {f.chave for f in self.faixas}
        agora = time.monotonic()
        a = self._auto
        if a:
            if a["programa"] in presentes:
                a["visto"] = agora
            elif agora - a["visto"] > 5:
                self._auto = None
                try:
                    self._aplicar_perfil(a["antes"])
                except Exception as e:
                    self._registrar(f"erro desfazendo o perfil automático: {e}")
                self._avisar(f'{a["nome_prog"]} fechou: voltei ao que estava antes do perfil "{a["nome"]}".')
                self._mudou(salvar=False)
            return
        for k, p in enumerate(self.cfg["perfis"]):
            prog = p.get("auto")
            if prog and prog in presentes:
                nome_prog = self._nome_programa(prog)
                antes = self._capturar_perfil("antes")
                try:
                    self._aplicar_perfil(p)
                except Exception as e:
                    self._registrar(f"erro aplicando o perfil automático: {e}")
                    return
                self._auto = {"indice": k, "programa": prog, "antes": antes, "visto": agora,
                              "nome": p["nome"], "nome_prog": nome_prog}
                self._avisar(f'{nome_prog} abriu: perfil "{p["nome"]}" aplicado. Ele sai sozinho quando o programa fechar.')
                self._mudou(salvar=False)
                return

    # --- acoes: soundboard -------------------------------------------------
    def ac_som_adicionar(self, caminhos):
        novos = 0
        for caminho in caminhos or []:
            if any(s["caminho"] == caminho for s in self.cfg["sons"]):
                continue
            self.cfg["sons"].append({"id": uuid.uuid4().hex[:8], "nome": Path(caminho).stem[:28],
                                     "caminho": caminho, "vol": 0.8, "atalho": ""})
            novos += 1
        self._mudou()
        return self._ok(f"{novos} efeito(s) adicionado(s)" if novos else None)

    def ac_som_editar(self, ident, campo, valor):
        som = next((s for s in self.cfg["sons"] if s["id"] == ident), None)
        if not som:
            return self._ok()
        if campo == "remover":
            self.cfg["sons"].remove(som)
        elif campo == "nome":
            som["nome"] = str(valor).strip()[:28] or som["nome"]
        elif campo == "vol":
            som["vol"] = min(max(float(valor), 0.0), 1.5)
        elif campo == "atalho":
            som["atalho"] = str(valor)
        if campo in ("atalho", "remover"):
            self._registrar_atalhos()
        self._mudou()
        return self._ok()

    def ac_som_tocar(self, ident):
        som = next((s for s in self.cfg["sons"] if s["id"] == ident), None)
        if not som:
            return self._ok()
        m = self.motor
        if not m.rodando:
            return self._falha("inicie a transmissão para tocar efeitos no microfone")
        try:
            if som["caminho"] not in self.sons:
                self.sons[som["caminho"]] = carregar_som(som["caminho"])
            m.abrir_retorno(self.saida_fone)  # para voce tambem ouvir o efeito
            m.tocar(self.sons[som["caminho"]] * np.float32(som.get("vol", 0.8)))
        except Exception as e:
            return self._falha(f'não consegui tocar "{som["nome"]}": {e}')
        return self._ok()

    def ac_som_parar(self):
        self.motor.parar_sons()
        return self._ok()

    # --- clipes: ultimos 30 s do som do PC (e da sua voz) -------------------
    def _ligar_clipe(self, ligar):
        if ligar and self.gravador is None:
            self.gravador = clipe.GravadorClipe()
            self.gravador.iniciar()
            self.motor.anel_voz = clipe.Anel() if self.cfg.get("clipe", {}).get("voz", True) else None
        elif not ligar and self.gravador is not None:
            self.gravador.parar()
            self.gravador = None
            self.motor.anel_voz = None

    def ac_clipe(self, campo, valor):
        dados = self.cfg["clipe"]
        msg = None
        if campo == "ligado":
            dados["ligado"] = bool(valor)
            self._ligar_clipe(bool(valor))
            combo = (self.atalhos.efetivos.get("salvar_clipe") if self.atalhos else "") or self.cfg["atalhos"].get("salvar_clipe")
            msg = (f"guardando os últimos {clipe.SEGUNDOS} s do som do PC: {combo or 'defina o atalho'} salva o clipe"
                   if valor else "clipes desligados: nada mais é guardado")
        elif campo == "voz":
            dados["voz"] = bool(valor)
            if self.gravador is not None:
                self.motor.anel_voz = clipe.Anel() if valor else None
        self._mudou()
        return self._ok(msg)

    def pasta_clipes(self):
        return Path(sistema.pasta_documentos()) / PASTA_CLIPES_NOME

    def ac_salvar_clipe(self):
        g = self.gravador
        if g is None:
            return self._falha('ligue "Guardar os últimos 30 s" nos Ajustes para salvar clipes')
        try:
            pasta = self.pasta_clipes()
            pasta.mkdir(parents=True, exist_ok=True)
            caminho = pasta / time.strftime("clipe %Y-%m-%d %H-%M-%S.wav")
            duracao = g.salvar(caminho, voz=self.motor.anel_voz)
        except Exception as e:
            return self._falha(f"não consegui salvar o clipe: {e}")
        self.ultimo_clipe = str(caminho)
        self._registrar(f"clipe salvo: {caminho.name} ({duracao:.0f} s)")
        self._mudou(salvar=False)
        return self._ok(f"clipe de {duracao:.0f} s salvo em Documentos\\{PASTA_CLIPES_NOME}")

    def ac_som_ultimo_clipe(self):
        """O ultimo clipe salvo vira um efeito do soundboard."""
        if not self.ultimo_clipe or not os.path.exists(self.ultimo_clipe):
            return self._falha("ainda não há clipe salvo nesta sessão")
        return self.ac_som_adicionar([self.ultimo_clipe])

    def ac_abrir_clipes(self):
        pasta = self.pasta_clipes()
        pasta.mkdir(parents=True, exist_ok=True)
        os.startfile(str(pasta))
        return self._ok()

    # --- aperte para falar ---------------------------------------------------
    def ac_ptt(self, ligar):
        m = self.motor
        tecla = self.cfg["atalhos"].get("falar", "")
        m.ptt = bool(ligar)
        self._mudou()
        if ligar and not teclas_para_falar(tecla):
            return self._falha('aperte para falar ligado, mas falta escolher a tecla (em "Atalhos", logo abaixo)')
        return self._ok(f"aperte para falar: o microfone só abre segurando {tecla}" if ligar
                        else "aperte para falar desligado: o microfone fica sempre aberto")

    # --- acoes: ajustes ----------------------------------------------------
    def _registrar_atalhos(self):
        if self.atalhos is None:
            return
        mapa = {}
        for nome, combo in self.cfg["atalhos"].items():
            if nome == "falar":
                continue  # lida segurada pela SegurarParaFalar, sem registrar (o jogo continua recebendo)
            padrao = combo and combo == ATALHOS_PADRAO.get(nome)
            mapa[nome] = [combo] + (ATALHOS_ALTERNATIVOS.get(nome, []) if padrao else [])
        for som in self.cfg["sons"]:
            if som.get("atalho"):
                mapa["som:" + som["id"]] = som["atalho"]
        self.atalhos.definir(mapa)

    def ac_atalho(self, nome, combo):
        combo = str(combo or "")
        valido = teclas_para_falar(combo) if nome == "falar" else analisar_atalho(combo)
        if combo and not valido:
            return self._falha("combinação de teclas inválida")
        if nome in self.cfg["atalhos"]:
            self.cfg["atalhos"][nome] = combo
        self._registrar_atalhos()
        self._mudou()
        return self._ok()

    def disparar_atalho(self, nome):
        """Executa a acao de um atalho. Devolve o texto a notificar (ou None)."""
        m = self.motor
        if nome == "mudo":
            self.ac_alternar_mudo()
            return "Microfone mudo" if m.mudo else "Microfone aberto"
        if nome == "transmitir":
            return self.ac_alternar_mic()["msg"]
        if nome == "proxima_saida":
            return self.ac_proxima_saida()["msg"]
        if nome in ("ganho_mais", "ganho_menos"):
            self.ac_ganho(m.ganho_db + (2 if nome == "ganho_mais" else -2))
            return None
        if nome == "salvar_clipe":
            return self.ac_salvar_clipe()["msg"]
        if nome == "parar_sons":
            m.parar_sons()
        elif nome.startswith("som:"):
            resultado = self.ac_som_tocar(nome[4:])
            return None if resultado["ok"] else resultado["msg"]
        return None

    def ac_inicio(self, ligar):
        try:
            sistema.definir_inicio_com_windows(bool(ligar))
        except Exception as e:
            return self._falha(f"não consegui alterar a inicialização: {e}")
        self._mudou(salvar=False)
        return self._ok("o app vai abrir junto com o Windows, na bandeja" if ligar
                        else "o app não abre mais com o Windows")

    def definir_atualizacao(self, **campos):
        self.atualizacao.update(campos)
        self._mudou(salvar=False)

    def ac_teste_voz(self):
        """Grava 5 s da voz ja tratada (como os amigos ouvem) e toca de volta so no fone."""
        m = self.motor
        if not m.rodando:
            return self._falha("inicie a transmissão para testar a voz")
        if m.teste[0]:
            return self._ok()
        try:
            m.abrir_retorno(self.saida_fone)
        except Exception as e:
            return self._falha(f"não consegui abrir o fone para o teste: {e}")
        m.gravar_teste(5)
        return self._ok("gravando 5 segundos: fale normalmente. Depois toca de volta só no seu fone")

    def ac_icone_visivel(self, ligar):
        try:
            achou = sistema.definir_icone_visivel(sys.executable, bool(ligar))
        except Exception as e:
            return self._falha(f"não consegui mudar o ícone: {e}")
        self._mudou(salvar=False)
        if not achou:
            return self._falha("o Windows ainda não registrou o ícone; tente de novo em alguns segundos")
        return self._ok("ícone fica sempre visível na barra de tarefas" if ligar
                        else "ícone volta para dentro da setinha da barra de tarefas")

    # --- diagnostico ---------------------------------------------------------
    def texto_diagnostico(self):
        """Tudo o que ajuda a achar um problema, em texto. Fica no PC: a pessoa manda se quiser."""
        import platform
        m, cfg, nv = self.motor, self.cfg, self.nivelador
        nomes_saida = dict(self.todas_saidas)
        nomes_entrada = dict(sistema.listar_entradas())
        papeis = ("sons", "multimídia", "chamadas")
        L = []
        t = L.append
        t(f"AMP//MIX {VERSAO} · diagnóstico de {time.strftime('%d/%m/%Y %H:%M:%S')}")
        t(f"Executável: {'sim' if atualizador.empacotado() else 'não (código-fonte)'} · Windows {platform.version()} "
          f"· {os.cpu_count()} núcleos · Python {platform.python_version()}")
        try:
            eu = psutil.Process()
            t(f"Memória do app: {eu.memory_info().private / 2**20:.0f} MB · prioridade {eu.nice()} · "
              f"processador do PC agora: {psutil.cpu_percent(0.3):.0f}%")
        except Exception:
            pass
        t("")
        t("== MICROFONE")
        t(f"Transmitindo: {'sim' if m.rodando else 'não'} (quer ligado: {self.quer_mic}) · mudo: {m.mudo} · "
          f"aperte para falar: {m.ptt} (tecla: {cfg['atalhos'].get('falar') or 'nenhuma'})")
        t(f"Entrada: {self.entrada or '-'}")
        t(f"Saída: {self.saida or '-'}")
        t(f"Ganho: +{m.ganho_db:.1f} dB · limitador: {m.limitador} · IA: {m.ia} · chiado: {m.chiado} · portão: {m.gate} "
          f"({m.gate_db:.0f} dB) · ganho automático: {m.comp} · corte de graves: {m.corte} · EQ: {m.eq} · "
          f"efeito: {m.efeito.tipo or 'nenhum'} · retorno: {m.monitor}")
        cabo = m._cabo
        t(f"Saúde do áudio: quedas religadas {self.quedas} · blocos perdidos na captura {m.estouros} · "
          f"faltas no buffer {cabo.faltas if cabo else '-'} · atraso encurtado {cabo.buffer.pulos if cabo else '-'}")
        t(f"Mensagem atual: {self.msg}")
        t("")
        t("== DISPOSITIVOS DO WINDOWS")
        for fluxo, lista in ((0, nomes_saida), (1, nomes_entrada)):
            rotulo = "Saída padrão" if fluxo == 0 else "Microfone padrão"
            partes = []
            for papel, nome_papel in enumerate(papeis):
                ident = sistema._padrao(fluxo, papel) or ""
                partes.append(f"{nome_papel}: {lista.get(ident, ident or '-')}")
            t(f"{rotulo} → " + " · ".join(partes))
        t("Saídas: " + " | ".join(n for _, n in self.todas_saidas))
        t("Microfones: " + " | ".join(nomes_entrada.values()))
        t(f"Dispositivos do amplificador (PortAudio): entradas {[d[1] for d in self.entradas]}; "
          f"saídas {[d[1] for d in self.saidas]}")
        t(f"VB-CABLE: {'sim' if any('cable input' in d[1].lower() for d in self.saidas) else 'NÃO ENCONTRADO'} · "
          f"Voicemeeter instalado: {self.voicemeeter}")
        t("")
        t("== MIXER")
        t(f"Teto de volume: {nv.ligado} ({cfg['nivelador'].get('limite_db', -12)} dB) · abaixar ao falarem: {nv.abaixar} "
          f"(fonte {nv.fonte}, {cfg['abaixar'].get('db', -12)} dB)")
        for f in self.faixas:
            t(f"  {f.nome} [{f.chave}] vol {nv.volume_base(f):.2f} mudo {f.mudo()} tocando {f.ativo} "
              f"saída {self._nome_saida(self._id_saida(self.rotas.get(f.chave)))} cópia {cfg['duplicar'].get(f.chave, '-')}")
        t(f"Perfis: {[(p['nome'], p.get('auto', '')) for p in cfg['perfis']]} · automático agora: "
          f"{self._auto['nome'] if self._auto else '-'}")
        t("")
        t("== ATALHOS")
        efet = self.atalhos.efetivos if self.atalhos else {}
        falhas = self.atalhos.falhas if self.atalhos else set()
        for nome, combo in cfg["atalhos"].items():
            t(f"  {nome}: {combo or '-'} → valendo {efet.get(nome, '-')}{' (EM USO POR OUTRO PROGRAMA)' if nome in falhas else ''}")
        t(f"Efeitos do soundboard: {len(cfg['sons'])} · clipes: {bool(self.gravador)} "
          f"({'erro: ' + self.gravador.erro if self.gravador and self.gravador.erro else 'ok'})")
        t(f"Iniciar com o Windows: {sistema.inicia_com_windows()} · atualização: {self.atualizacao}")
        t("")
        t("== O QUE ACONTECEU (mais recente por último)")
        L.extend(self.historico)
        return "\n".join(L) + "\n"

    def ac_diagnostico(self):
        try:
            pasta = Path(sistema.pasta_area_de_trabalho())
            caminho = pasta / time.strftime("AMP-MIX diagnóstico %Y-%m-%d %H%M.txt")
            caminho.write_text(self.texto_diagnostico(), encoding="utf-8")
        except Exception as e:
            return self._falha(f"não consegui gerar o diagnóstico: {e}")
        self._registrar(f"diagnóstico salvo: {caminho}")
        mostrar_no_explorer(caminho)
        return self._ok(f"diagnóstico salvo na Área de Trabalho ({caminho.name}): mande esse arquivo para quem cuida do app")

    @staticmethod
    def _meus_pids():
        """O app e os processos que ele abriu (navegador embutido): ficam fora do mixer."""
        try:
            eu = psutil.Process()
            return {eu.pid} | {filho.pid for filho in eu.children(recursive=True)}
        except Exception:
            return {os.getpid()}

    def ac_opcao(self, nome, valor):
        if nome in ("aba", "so_ativos", "ver_ocultos", "auto_atualizar"):
            self.cfg[nome] = valor
            self._sujo = True
        elif nome == "novidades_lidas":
            self.novidades = None
            self._mudou(salvar=False)
        return self._ok()

    def definir_novidades(self, versao, texto):
        self.novidades = {"versao": versao, "texto": texto}
        self._registrar(f"atualizado para {versao}")
        self._mudou(salvar=False)

    # --- leitura -----------------------------------------------------------
    def sincronizar(self):
        """Relê o Windows (dispositivos, programas, cor) e avisa se algo mudou."""
        cfg = self.cfg
        self._vigiar_mic()
        todas = sistema.listar_saidas()
        self.voicemeeter = sistema.voicemeeter_instalado(todas)
        self.todas_saidas = [s for s in todas if "vb-audio virtual cable" not in s[1].lower()]
        self.saida_pc = (sistema.saida_padrao() or "").lower()
        self.entrada_pc = (sistema.entrada_padrao() or "").lower()
        self.id_cabo_mic = next((i for i, n in sistema.listar_entradas() if n.lower().startswith("cable output")), "")
        self.saidas_pc = [
            (i, self._nome(i, n)) for i, n in self.todas_saidas
            if not (cfg["disp"].get(i) or {}).get("oculto") or i.lower() == self.saida_pc
        ]
        self.destinos = self.saidas_pc + [
            (d, "Microfone virtual (amigos ouvem)") for d, n in todas if n.lower().startswith("cable input")
        ]
        self.faixas = mixer.listar_faixas(ignorar=self._meus_pids())
        try:
            self.mestre = mixer.Mestre()
        except Exception:
            self.mestre = None
        self.nivelador.definir_fontes(self.faixas, self.mestre)
        if self._auto or any(p.get("auto") for p in cfg["perfis"]):
            self._perfis_automaticos()
        rotas = {}
        for f in self.faixas:
            pode = self.roteador.disponivel and f.pids
            rotas[f.chave] = self.roteador.obter(next(iter(f.pids))) if pode else ""
        self.rotas = rotas
        self._manter_duplicados()
        destaque = ler_destaque_windows()
        if destaque != self.destaque:
            self.destaque = destaque
            self.tema = montar_tema(destaque)
        m, nv = self.motor, self.nivelador
        assin = (
            tuple(self.saidas_pc), self.saida_pc, self.entrada_pc, self.destaque, m.rodando, m.mudo,
            m.ganho_db, self.voicemeeter, self.quer_mic,
            self.mestre and (round(nv.volume_base(self.mestre), 2), self.mestre.mudo()),
            tuple((f.chave, round(nv.volume_base(f), 2), f.mudo(), f.ativo, rotas[f.chave]) for f in self.faixas),
            tuple(sorted(self.dups)),
        )
        if assin != self._assin:
            self._assin = assin
            self._mudou(salvar=False)
        if self._sujo:
            self._salvar()

    def estado(self):
        m, cfg, nv = self.motor, self.cfg, self.nivelador
        ocultos = set(cfg["prog_ocultos"])
        return {
            "rev": self.rev,
            "versao": VERSAO,
            "tema": self.tema,
            "msg": self.msg,
            "erro": self.erro,
            "aba": cfg.get("aba", "mic"),
            "so_ativos": bool(cfg.get("so_ativos", False)),
            "ver_ocultos": bool(cfg.get("ver_ocultos", False)),
            "voicemeeter": self.voicemeeter,
            "mic": {
                "rodando": m.rodando, "quer": self.quer_mic, "mudo": m.mudo, "limitador": m.limitador,
                "ganho": m.ganho_db, "ganho_max": GANHO_MAX_DB,
                "ia": m.ia, "ia_ok": redutor_ia.disponivel(),
                "gate": m.gate, "gate_db": m.gate_db, "comp": m.comp, "corte": m.corte, "eq": m.eq,
                "chiado": m.chiado, "efeito": m.efeito.tipo, "efeitos": EFEITOS_VOZ,
                "ptt": m.ptt, "tecla_falar": cfg["atalhos"].get("falar", ""),
                "retorno": m.monitor,
                "entradas": [d[1] for d in self.entradas],
                "saidas": [d[1] for d in self.saidas],
                "entrada": self.entrada, "saida": self.saida,
                "cabo": any("cable input" in d[1].lower() for d in self.saidas),
                "padrao": bool(self.id_cabo_mic) and self.entrada_pc == self.id_cabo_mic.lower(),
            },
            "pc": {
                "saidas": [{"id": i, "nome": n} for i, n in self.saidas_pc],
                "todas": [{"id": i, "original": n, "apelido": (cfg["disp"].get(i) or {}).get("nome", ""),
                           "oculto": bool((cfg["disp"].get(i) or {}).get("oculto"))} for i, n in self.todas_saidas],
                "atual": next((i for i, _ in self.saidas_pc if i.lower() == self.saida_pc), ""),
                "mestre": {"vol": round(nv.volume_base(self.mestre), 3), "mudo": self.mestre.mudo()}
                if self.mestre else None,
            },
            "nivelador": {"ligado": nv.ligado, "limite_db": float(cfg["nivelador"].get("limite_db", -12.0))},
            "abaixar": {"ligado": nv.abaixar, "fonte": nv.fonte, "db": float(cfg["abaixar"].get("db", -12.0)),
                        "fonte_nome": self._nome_programa(nv.fonte)},

            "perfis": [{"nome": p["nome"], "auto": p.get("auto", ""),
                        "auto_nome": self._nome_programa(p["auto"]) if p.get("auto") else "",
                        "ativo": bool(self._auto and self._auto["indice"] == k)}
                       for k, p in enumerate(cfg["perfis"])],
            "clipe": {"ligado": self.gravador is not None, "voz": bool(cfg["clipe"].get("voz", True)),
                      "segundos": clipe.SEGUNDOS, "ultimo": os.path.basename(self.ultimo_clipe),
                      "erro": (self.gravador.erro or "") if self.gravador else ""},
            "novidades": self.novidades,
            "destinos": [{"id": i, "nome": n} for i, n in self.destinos],
            "duplicar": duplicador is not None,
            "faixas": [
                {
                    "chave": f.chave, "nome": f.nome, "vol": round(nv.volume_base(f), 3), "mudo": f.mudo(),
                    "ativo": f.ativo, "sistema": f.sistema, "oculto": f.chave in ocultos,
                    "roteavel": bool(self.roteador.disponivel and f.pids),
                    "destino": self._id_saida(self.rotas.get(f.chave)),
                    "copia": cfg["duplicar"].get(f.chave, ""), "copiando": f.chave in self.dups,
                }
                for f in self.faixas
            ],
            "sons": [{"id": s["id"], "nome": s["nome"], "vol": s.get("vol", 0.8), "atalho": s.get("atalho", ""),
                      "existe": os.path.exists(s["caminho"])} for s in cfg["sons"]],
            "atalhos": cfg["atalhos"],
            "atalhos_falhos": sorted(self.atalhos.falhas) if self.atalhos else [],
            "atalhos_efetivos": dict(self.atalhos.efetivos) if self.atalhos else {},
            "inicio": sistema.inicia_com_windows(),
            "icone_visivel": sistema.icone_visivel(sys.executable),
            "atualizacao": {**self.atualizacao, "auto": bool(cfg.get("auto_atualizar", True)),
                            "empacotado": atualizador.empacotado(), "pagina": atualizador.PAGINA},
        }

    def quadro(self, aba):
        """Dados que mudam a cada quadro: medidores, onda, espectro e picos."""
        m = self.motor
        q = {"rev": self.rev, "oculto": self.oculto, "rodando": m.rodando, "limitando": m.limitando,
             "sons": m.sons_tocando, "falando": m.falando}
        if aba == "mini":
            q["oculto"] = not self.mini_visivel
            if not self.mini_visivel:
                return q
        if aba in ("mixer", "mini"):
            nv = self.nivelador
            q["picos"] = {f.chave: round(f.pico(), 4) for f in self.faixas}
            if self.mestre:
                q["picos"]["~mestre"] = round(self.mestre.pico(), 4)
            if nv.gerenciando:
                q["red"] = {c: round(nv.reducao_db(c), 1) for c, v in nv.fator.items() if v < 0.995}
            q["abaixando"] = nv.voz_agora
            return q
        if aba != "mic":
            return q
        q["pe"], q["ps"] = round(m.pico_entrada, 5), round(m.pico_saida, 5)
        m.pico_entrada = m.pico_saida = 0.0
        q["gr"] = round(m.reducao_db, 2)
        fase, progresso = m.teste
        q["teste"] = [fase, round(progresso, 3)]
        q["gate"] = m.gate_aberto
        q["voz"] = round(m.prob_voz, 2) if m.ia else None
        q["comp"] = round(m.comp_db, 1)
        q["chiado"] = round(m._chiado.reducao_db, 1) if m.chiado else None
        if m.rodando:
            passo = 10
            q["oe"] = np.round(m.onda_ent[-N_PONTOS * passo::passo], 3).tolist()
            q["os"] = np.round(m.onda_sai[-N_PONTOS * passo::passo], 3).tolist()
            q["fft"] = np.round(espectro(m.onda_sai), 3).tolist()
        return q

    def icones(self, chaves):
        return {f.chave: mixer.icone_exe(f.caminho) for f in self.faixas if f.chave in chaves}


class Api:
    """O que a pagina pode chamar (pywebview.api.*). So repassa ao nucleo."""

    def __init__(self, nucleo):
        self._n = nucleo
        self._app = None

    def estado(self):
        return self._n.chamar(self._n.estado)

    def quadro(self, aba):
        q = self._n.chamar(self._n.quadro, aba)
        if aba != "mini" and self._app is not None:
            q["eco"] = self._app.economia()  # janela sem foco ou coberta: a tela anima menos
        return q

    def icones(self, chaves):
        return self._n.chamar(self._n.icones, set(chaves))

    def c(self, acao, args=None):
        """Executa a acao `ac_<acao>` do nucleo."""
        funcao = getattr(self._n, "ac_" + str(acao), None)
        if funcao is None:
            return {"ok": False, "msg": f"ação desconhecida: {acao}"}
        try:
            return self._n.chamar(funcao, *(args or []))
        except Exception as e:
            self._n._registrar(f"erro na ação {acao}{tuple(args or [])}: {e!r}")
            return {"ok": False, "msg": f"erro: {e}"}

    def escolher_sons(self):
        """Abre o seletor de arquivos e adiciona os efeitos escolhidos."""
        try:
            caminhos = self._app.escolher_arquivos()
        except Exception as e:
            return {"ok": False, "msg": f"não consegui abrir o seletor: {e}"}
        return self._n.chamar(self._n.ac_som_adicionar, list(caminhos or []))

    def procurar_atualizacao(self):
        """Consulta o GitHub agora (e baixa, se houver versao nova)."""
        self._app.verificar_atualizacao(manual=True)
        dados = self._n.atualizacao
        return {"ok": not dados["erro"], "msg": dados["status"]}

    def reiniciar_para_atualizar(self):
        self._app.reiniciar()
        return {"ok": True, "msg": ""}

    def mini_fechar(self):
        self._app.ocultar_mini()

    def abrir_principal(self):
        self._app.ocultar_mini()
        self._app.mostrar()


# ---------------------------------------------------------------------------
# Roda do mouse em cima do icone da bandeja: volume geral
# ---------------------------------------------------------------------------
class _MSLLHOOK(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _IdIcone(ctypes.Structure):  # NOTIFYICONIDENTIFIER
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("guidItem", ctypes.c_byte * 16)]


def _pixels_reais():
    """Esta thread passa a ver coordenadas em pixels reais (o app nao usa a escala do Windows,
    mas o retangulo do icone da bandeja vem sempre em pixels reais)."""
    try:
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # por monitor v2
    except Exception:
        pass


class RodaNaBandeja:
    """O Windows nao conta ao icone da bandeja que a roda girou. Uma checagem leve (7x por segundo)
    ve se o cursor esta em cima do icone; so entao um gancho de mouse de baixo nivel liga e olha a
    roda, e desliga sozinho quando o cursor sai. Fora disso ele nem existe (nao pesa no mouse dos
    jogos). `ao_rolar(passos)`: +1 por clique para cima."""

    def __init__(self, icone, ao_rolar):
        self.icone, self.ao_rolar = icone, ao_rolar
        self._ate = 0.0
        self._tid = None
        self._trava = threading.Lock()
        self._fila = collections.deque()
        self._tem = threading.Event()
        self._ret = (0.0, None)
        self._fim = threading.Event()
        threading.Thread(target=self._aplicar, name="roda-bandeja", daemon=True).start()
        threading.Thread(target=self._vigiar, name="roda-vigia", daemon=True).start()

    def _vigiar(self):
        _pixels_reais()
        while not self._fim.wait(0.15):
            if self._tid is None:
                try:
                    if self.cursor_em_cima():
                        self.passou_por_cima()
                except Exception:
                    pass

    def parar(self):
        self._fim.set()

    def passou_por_cima(self):
        """Chamado quando o icone recebe WM_MOUSEMOVE."""
        self._ate = time.monotonic() + 2.5
        with self._trava:
            if self._tid is None:
                self._tid = -1
                threading.Thread(target=self._gancho, name="roda-gancho", daemon=True).start()

    def _retangulo(self):
        agora = time.monotonic()
        if agora - self._ret[0] < 0.5:
            return self._ret[1]
        r = wintypes.RECT()
        sh = ctypes.windll.shell32
        sh.Shell_NotifyIconGetRect.argtypes = [ctypes.POINTER(_IdIcone), ctypes.POINTER(wintypes.RECT)]
        sh.Shell_NotifyIconGetRect.restype = ctypes.c_long
        ok = False
        # o pystray passa o numero do icone num campo de nome errado ("hID"), entao o Windows o registra
        # como 0; o id do objeto fica de reserva para uma versao corrigida
        for uid in (0, id(self.icone) & 0xFFFFFFFF):
            ident = _IdIcone(ctypes.sizeof(_IdIcone), self.icone._hwnd, uid)
            if sh.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(r)) == 0 and r.right > r.left:
                ok = True
                break
        self._ret = (agora, r if ok else None)
        return self._ret[1]

    def cursor_em_cima(self, p=None):
        """p: posicao em pixels reais (a do gancho); sem p, le o cursor (a thread precisa de _pixels_reais)."""
        r = self._retangulo()
        if r is None:
            return False
        if p is None:
            p = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
        return r.left <= p.x < r.right and r.top <= p.y < r.bottom

    def _gancho(self):
        _pixels_reais()
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        TIPO = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        u.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        u.CallNextHookEx.restype = ctypes.c_ssize_t
        u.SetWindowsHookExW.argtypes = [ctypes.c_int, TIPO, ctypes.c_void_p, wintypes.DWORD]
        u.SetWindowsHookExW.restype = ctypes.c_void_p
        u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        k.GetModuleHandleW.restype = ctypes.c_void_p

        def chamada(codigo, wparam, lparam):
            if codigo == 0 and wparam == 0x020A:  # WM_MOUSEWHEEL
                dados = ctypes.cast(lparam, ctypes.POINTER(_MSLLHOOK)).contents  # posicao em pixels reais
                if not self.cursor_em_cima(dados.pt):
                    return u.CallNextHookEx(None, codigo, wparam, lparam)
                delta = ctypes.c_short(dados.mouseData >> 16).value
                self._fila.append(delta / 120)
                self._tem.set()
                self._ate = time.monotonic() + 2.5
                return 1  # a rodada era para o icone: nao passa adiante
            return u.CallNextHookEx(None, codigo, wparam, lparam)

        proc = TIPO(chamada)  # referencia viva enquanto o gancho existir
        gancho = u.SetWindowsHookExW(14, proc, k.GetModuleHandleW(None), 0)  # WH_MOUSE_LL
        self._tid = k.GetCurrentThreadId()
        msg = wintypes.MSG()
        u.SetTimer(None, 0, 300, None)
        try:
            while gancho and u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0113 and time.monotonic() > self._ate and not self.cursor_em_cima():  # WM_TIMER
                    break
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            if gancho:
                u.UnhookWindowsHookEx(gancho)
            with self._trava:
                self._tid = None

    def _aplicar(self):
        """Fora do gancho (que precisa responder na hora): soma as rodadas e muda o volume."""
        while True:
            self._tem.wait()
            self._tem.clear()
            passos = 0.0
            while self._fila:
                passos += self._fila.popleft()
            if passos:
                try:
                    self.ao_rolar(passos)
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Janela + bandeja
# ---------------------------------------------------------------------------
class App:
    def __init__(self, nucleo, na_bandeja=False):
        import webview

        self.n = nucleo
        self.webview = webview
        self.bandeja = None
        self.saindo = False
        self.avisou = False
        self._icones = {}
        self._estado_icone = None
        self._trava_atualizacao = threading.Lock()
        self._eco, self._t_eco = 0, 0.0
        self.roda = None
        self._titulo_volume_ate = 0.0
        api = Api(nucleo)
        api._app = self
        nucleo.oculto = na_bandeja
        self.janela = webview.create_window(
            TITULO, recurso("interface.html"), js_api=api,
            width=660, height=self._altura(), min_size=(640, 520), hidden=na_bandeja,
            background_color=nucleo.tema["fundo"], text_select=False,
        )
        self.janela.events.closing += self._ao_fechar
        # mini-mixer: janelinha sem borda que aparece junto do relogio
        self.mini = webview.create_window(
            TITULO_MINI, recurso("mini.html"), js_api=api, width=MINI_TAM[0], height=MINI_TAM[1],
            x=0, y=0,  # posicao manual: sem isso o Windows centraliza a janela ao mostrar
            frameless=True, easy_drag=False, on_top=True, hidden=True, resizable=False,
            background_color=nucleo.tema["fundo"], text_select=False,
        )
        self.mini.events.closing += self._ao_fechar_mini
        self._t_mini = self._t_mostrou = 0.0
        self._criar_bandeja()
        nucleo.avisar = self._notificar
        threading.Thread(target=self._ouvir_outra_copia, name="instancia", daemon=True).start()
        nucleo.atalhos = Atalhos(self._atalho, lambda: nucleo.chamar(nucleo._mudou, False))
        nucleo.chamar(nucleo._registrar_atalhos)
        self.falar = SegurarParaFalar(nucleo.motor, lambda: nucleo.cfg.get("atalhos", {}).get("falar", ""),
                                      ao_mudar=self._atualizar_bandeja_seguro)

    def _notificar(self, texto):
        if self.bandeja is not None:
            try:
                self.bandeja.notify(texto, TITULO)
            except Exception:
                pass

    def _atualizar_bandeja_seguro(self):
        if self.bandeja is not None:
            try:
                self._atualizar_bandeja()
            except Exception:
                pass

    def economia(self):
        """0: janela em primeiro plano; 1: aberta mas sem foco; 2: coberta, minimizada ou escondida.
        A tela anima menos (1) ou para de animar (2): com um jogo na frente ela so gastava processador."""
        agora = time.monotonic()
        if agora - self._t_eco < 0.25:
            return self._eco
        self._t_eco = agora
        eco = 0
        try:
            u = self._user32()
            u.GetForegroundWindow.restype = ctypes.c_void_p
            u.IsIconic.argtypes = u.IsWindowVisible.argtypes = [ctypes.c_void_p]
            u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
            u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            hwnd, fg = self._hwnd(), u.GetForegroundWindow()
            if not hwnd or not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
                eco = 2
            elif fg and fg != hwnd:
                eco = 1
                classe = ctypes.create_unicode_buffer(64)
                u.GetClassNameW(fg, classe, 64)
                if classe.value not in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                    a, b = wintypes.RECT(), wintypes.RECT()
                    u.GetWindowRect(hwnd, ctypes.byref(a))
                    u.GetWindowRect(fg, ctypes.byref(b))
                    if b.left <= a.left and b.top <= a.top and b.right >= a.right and b.bottom >= a.bottom:
                        eco = 2  # a janela da frente (jogo em tela cheia, janela maximizada) cobre esta
        except Exception:
            eco = 0
        self._eco = eco
        return eco

    def _rolar_volume(self, passos):
        """Roda do mouse no icone da bandeja: volume geral, 2% por clique."""
        n = self.n

        def mudar():
            if n.mestre is None:
                return None
            novo = min(max(n.nivelador.volume_base(n.mestre) + 0.02 * passos, 0.0), 1.0)
            n.ac_mestre("vol", round(novo, 2))
            n._mudou(salvar=False)
            return novo

        novo = n.chamar(mudar)
        if novo is not None and self.bandeja is not None:
            self._titulo_volume_ate = time.monotonic() + 2.0
            self.bandeja.title = f"{TITULO} · volume geral {round(novo * 100)}%"

    @staticmethod
    def _altura():
        """Altura da janela em pixels logicos, limitada ao que cabe na tela."""
        try:
            u = ctypes.windll.user32
            escala = u.GetDpiForSystem() / 96.0
            util = u.GetSystemMetrics(17) / escala  # area util, sem a barra de tarefas
            return int(max(560, min(860, util - 16)))
        except Exception:
            return 760

    def rodar(self):
        self.webview.start(self._depois_de_abrir)
        self.saindo = True
        self.n.chamar(self.n.encerrar)
        if self.bandeja is not None:
            try:
                self.bandeja.stop()
            except Exception:
                pass

    def _depois_de_abrir(self):
        for _ in range(50):  # espera a janela existir para pintar a barra de titulo
            if self._hwnd():
                break
            time.sleep(0.1)
        gc.freeze()  # o que ja carregou nao entra mais nas faxinas da memoria (pausas menores)
        self._barra_titulo()
        self._vigiar_foco_mini()
        threading.Thread(target=self._icone_visivel_na_primeira_vez, daemon=True).start()
        threading.Thread(target=self._novidades_da_versao, daemon=True).start()
        if self.n.mic_sumiu:  # o microfone escolhido nao estava conectado quando o app abriu
            self.n.chamar(lambda: self.n._avisar(
                f"Microfone desconectado: {self.n.entrada}. O AMP//MIX religa sozinho quando ele voltar.", "mic-sumiu"))
        if self.n.oculto:  # abriu direto na bandeja (inicio com o Windows)
            time.sleep(4)
            if self.n.oculto:
                self._memoria(True)
        tema = self.n.tema
        proxima_checagem = time.monotonic() + 20  # depois, a cada 6 horas
        while not self.saindo:
            time.sleep(1.5)
            try:
                self.n.chamar(self.n.sincronizar)
            except Exception:
                pass
            if self.n.tema is not tema:
                tema = self.n.tema
                self._barra_titulo()
            if time.monotonic() >= proxima_checagem:
                proxima_checagem = time.monotonic() + 6 * 3600
                if self.n.cfg.get("auto_atualizar", True):
                    threading.Thread(target=self.verificar_atualizacao, daemon=True).start()

    def _novidades_da_versao(self):
        """Primeira abertura depois de uma atualizacao: mostra o que mudou (notas da versao no GitHub)."""
        n = self.n
        vista = n.cfg.get("versao_vista")
        if vista == VERSAO:
            return
        n.cfg["versao_vista"] = VERSAO
        n._sujo = True
        if not atualizador.empacotado() or not (vista or n.cfg_existia):
            return  # instalacao nova (ou rodando pelo codigo): nao ha o que contar
        try:
            texto = atualizador.notas_da_versao(VERSAO)
        except Exception:
            texto = ""
        n.chamar(n.definir_novidades, VERSAO, texto or "Veja o que mudou na página do AMP//MIX no GitHub.")
        self._notificar(f"AMP//MIX atualizado para a versão {VERSAO}. Abra a janela para ver o que mudou.")

    def _icone_visivel_na_primeira_vez(self):
        """Na primeira vez que este executavel roda, tira o icone de dentro da setinha.
        Depois disso respeita o que a pessoa escolher (no app ou no Windows)."""
        exe, n = sys.executable, self.n
        if not atualizador.empacotado() or n.cfg.get("icone_auto") == exe:
            return
        for _ in range(30):  # o Windows registra o icone alguns segundos depois de ele aparecer
            if self.saindo:
                return
            if sistema.icone_visivel(exe) is not None:
                break
            time.sleep(1)
        else:
            return  # Windows 10: nao ha esse registro
        try:
            sistema.definir_icone_visivel(exe, True)
        except Exception:
            return

        def marcar():
            n.cfg["icone_auto"] = exe
            n._mudou()
        n.chamar(marcar)

    def _ouvir_outra_copia(self):
        """Se o app for aberto de novo (atalho, Menu Iniciar), mostra esta janela."""
        k = ctypes.windll.kernel32
        k.CreateEventW.restype = ctypes.c_void_p
        k.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_bool, ctypes.c_wchar_p]
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        evento = k.CreateEventW(None, False, False, EVENTO_MOSTRAR)
        if not evento:
            return
        while not self.saindo:
            if k.WaitForSingleObject(evento, 1000) == 0:
                self.mostrar()

    def verificar_atualizacao(self, manual=False):
        """Consulta o GitHub; se houver versao nova, baixa para trocar na proxima abertura."""
        n = self.n
        if not self._trava_atualizacao.acquire(blocking=False):
            return
        try:
            info = atualizador.consultar()
            if not atualizador.mais_nova(info["versao"], VERSAO):
                n.chamar(lambda: n.definir_atualizacao(nova="", pronta=False, erro=False,
                                                       status=f"você já está na versão mais recente ({VERSAO})"))
                return
            if not atualizador.empacotado():
                n.chamar(lambda: n.definir_atualizacao(nova=info["versao"], pronta=False, erro=False,
                                                       status=f"versão {info['versao']} disponível no GitHub"))
                return
            if atualizador.pendente() != info["versao"]:
                n.chamar(lambda: n.definir_atualizacao(nova=info["versao"], pronta=False, erro=False,
                                                       status=f"baixando a versão {info['versao']}…"))
                atualizador.baixar(info)
            ja_avisado = n.atualizacao["pronta"] and n.atualizacao["nova"] == info["versao"]
            n.chamar(lambda: n.definir_atualizacao(
                nova=info["versao"], pronta=True, erro=False,
                status=f"versão {info['versao']} baixada: entra na próxima vez que o app abrir"))
            if not ja_avisado and self.bandeja is not None:
                try:
                    self.bandeja.notify(f"Versão {info['versao']} baixada. Ela entra na próxima vez que o app "
                                        "abrir, ou agora pelo menu do ícone.", TITULO)
                except Exception:
                    pass
        except Exception as e:
            if manual or n.atualizacao["nova"]:
                n.chamar(lambda: n.definir_atualizacao(erro=True, status=f"não consegui atualizar: {e}"))
        finally:
            self._trava_atualizacao.release()

    def reiniciar(self):
        """Fecha e reabre o app (a versao baixada assume na abertura)."""
        if atualizador.empacotado():
            atualizador.reabrir(args=[a for a in sys.argv[1:] if a != "--bandeja"], esperar_pid=os.getpid())
        self.sair()

    @staticmethod
    def _hwnd():
        return App._hwnd_janela(TITULO)

    def _barra_titulo(self):
        """Pinta a barra de titulo nativa do Windows com as cores do tema."""
        try:
            hwnd, dwm, tema = self._hwnd(), ctypes.windll.dwmapi, self.n.tema

            def attr(a, v):
                dwm.DwmSetWindowAttribute(hwnd, a, ctypes.byref(ctypes.c_int(v)), 4)

            def cor(c):
                r, g, b = _rgb(c)
                return r | (g << 8) | (b << 16)

            attr(20, 1)  # modo escuro
            attr(35, cor(tema["fundo"]))  # fundo da barra
            attr(34, cor(tema["borda"]))  # borda da janela
            attr(36, cor(tema["texto"]))  # texto do titulo
        except Exception:
            pass

    def escolher_arquivos(self):
        wv = self.webview
        tipo = wv.FileDialog.OPEN if hasattr(wv, "FileDialog") else wv.OPEN_DIALOG
        return self.janela.create_file_dialog(
            tipo, allow_multiple=True, file_types=("Áudio (*.wav;*.mp3;*.ogg;*.flac)", "Todos os arquivos (*.*)"))

    def _atalho(self, nome):
        texto = self.n.chamar(self.n.disparar_atalho, nome)
        sempre = nome == "salvar_clipe"  # quem esta jogando precisa saber que o clipe foi salvo
        if texto and self.bandeja is not None and (self.n.oculto or sempre):
            try:
                self.bandeja.notify(texto, TITULO)
            except Exception:
                pass

    # --- bandeja (icone ao lado do relogio) -------------------------------
    def _criar_bandeja(self):
        try:
            import pystray
            from PIL import Image

            self.bandeja = pystray.Icon("AmplificadorMic", self._icone(), TITULO, menu=pystray.Menu(self._menu))
            try:  # roda do mouse em cima do icone muda o volume geral
                from pystray._util import win32 as pw
                self.roda = RodaNaBandeja(self.bandeja, self._rolar_volume)
                original = self.bandeja._message_handlers[pw.WM_NOTIFY]

                def ao_notificar(wparam, lparam, original=original):
                    if lparam == 0x0200:  # WM_MOUSEMOVE: o cursor esta em cima do icone
                        self.roda.passou_por_cima()
                    return original(wparam, lparam)

                self.bandeja._message_handlers[pw.WM_NOTIFY] = ao_notificar
            except Exception:
                self.roda = None
            self.bandeja.run_detached()
            self.n.ao_mudar = self._atualizar_bandeja
        except Exception:
            self.bandeja = None

    def _cor_bandeja(self):
        """Cor do simbolo na bandeja: a do tema NEON (se existir), senao o destaque do Windows."""
        arq = Path(os.environ.get("APPDATA", "")) / "NEON Explorer" / "tema-windows" / "barra.json"
        try:
            cor = json.loads(arq.read_text(encoding="utf-8"))["colors"]["b"]
            if re.fullmatch(r"#[0-9a-fA-F]{6}", cor):
                return cor
        except Exception:
            pass
        return self.n.tema["neon"]

    def _icone(self):
        """Simbolo do microfone (sem moldura, como os icones do sistema) com uma bolinha de estado:
        verde no ar, vermelha no mudo, azul esperando a tecla do aperte para falar, laranja com o
        microfone desconectado, cinza parado."""
        from PIL import Image, ImageDraw

        m, n = self.n.motor, self.n
        if m.rodando:
            situacao = "mudo" if m.mudo else ("espera" if m.ptt and not m.falando else "no_ar")
        else:
            situacao = "falta" if n.quer_mic else "parado"
        estado = situacao, n.voicemeeter, self._cor_bandeja()
        self._estado_icone = estado
        if estado not in self._icones:
            T, cor = 256, estado[2]
            img = Image.new("RGBA", (T, T), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            g = 22  # espessura do traco
            d.rounded_rectangle((88, 20, 168, 150), radius=40, outline=cor, width=g)
            d.arc((48, 66, 208, 206), start=0, end=180, fill=cor, width=g)
            d.line((128, 204, 128, 236), fill=cor, width=g)
            d.line((84, 236, 172, 236), fill=cor, width=g)
            ponto = {"no_ar": "#2bff88", "mudo": "#ff3358", "parado": "#8a93a8", "falta": "#ff9f1a",
                     "espera": "#3da9ff"}[estado[0]]
            d.ellipse((160, 156, 252, 248), fill=(0, 0, 0, 0))  # recorte em volta da bolinha
            d.ellipse((172, 168, 240, 236), fill=ponto)
            if estado[1]:  # conflito com o Voicemeeter
                d.ellipse((0, 0, 92, 92), fill="#fcee0a")
                d.rectangle((38, 14, 54, 56), fill="#141000")
                d.rectangle((38, 64, 54, 78), fill="#141000")
            self._icones[estado] = img.resize((64, 64), Image.LANCZOS)
        return self._icones[estado]

    def _atualizar_bandeja(self):
        m, n = self.n.motor, self.n
        if m.rodando:
            estado = "microfone mudo" if m.mudo else (
                ("falando" if m.falando else "aperte para falar") if m.ptt else "no ar")
        else:
            estado = "microfone desconectado: religa sozinho" if n.quer_mic else "microfone parado"
        titulo = f"{TITULO} · {estado}" + (" · (!) conflito com o Voicemeeter" if n.voicemeeter else "")
        if self.bandeja.title != titulo and time.monotonic() > self._titulo_volume_ate:
            self.bandeja.title = titulo
        anterior = self._estado_icone
        icone = self._icone()
        if self._estado_icone != anterior:
            self.bandeja.icon = icone
        self.bandeja.update_menu()

    def _menu(self):
        from pystray import Menu
        from pystray import MenuItem as Item

        n, m = self.n, self.n.motor

        def acao(funcao, *args):
            return lambda icone, item: n.chamar(funcao, *args)

        yield Item("Mini-mixer (clique no ícone)", lambda icone, item: self.alternar_mini(), default=True)
        yield Item("Abrir a janela completa", lambda icone, item: self.mostrar())
        if n.voicemeeter:
            yield Item("(!) Voicemeeter instalado: conflito de roteamento", lambda icone, item: self.mostrar())
        yield Menu.SEPARATOR
        yield Item("Som do PC sai em:", None, enabled=False)
        for id_disp, nome in n.saidas_pc:
            yield Item(
                nome, acao(n.ac_saida_pc, id_disp), radio=True,
                checked=lambda item, d=id_disp: d.lower() == n.saida_pc,
            )
        if n.cfg.get("perfis"):
            yield Item("Perfis", Menu(*[
                Item(p["nome"], acao(n.ac_perfil, "aplicar", k)) for k, p in enumerate(n.cfg["perfis"])
            ]))
        yield Item("Teto de volume (nivelador)", acao(lambda: n.ac_nivelador("ligado", not n.nivelador.ligado)),
                   checked=lambda item: bool(n.nivelador and n.nivelador.ligado))
        yield Menu.SEPARATOR
        yield Item("Abaixar os outros quando falarem", acao(lambda: n.ac_abaixar("ligado", not n.nivelador.abaixar)),
                   checked=lambda item: bool(n.nivelador and n.nivelador.abaixar))
        yield Menu.SEPARATOR
        yield Item("Amplificador de microfone ligado", acao(n.ac_alternar_mic), checked=lambda item: m.rodando)
        yield Item("Microfone mudo", acao(n.ac_alternar_mudo), checked=lambda item: m.mudo)
        yield Item("Aperte para falar", acao(lambda: n.ac_ptt(not m.ptt)), checked=lambda item: m.ptt)
        yield Item("Efeito de voz", Menu(*[
            Item(nome, acao(n.ac_voz, "efeito", tipo), radio=True, checked=lambda item, t=tipo: m.efeito.tipo == t)
            for tipo, nome in EFEITOS_VOZ
        ]))
        yield Item("Ganho do microfone", Menu(*[
            Item(f"+{db} dB" if db else "0 dB (sem ganho)", acao(n.ac_ganho, db), radio=True,
                 checked=lambda item, db=db: abs(m.ganho_db - db) < 0.01)
            for db in (0, 6, 12, 18, 24, 30, 36)
        ]))
        yield Menu.SEPARATOR
        if n.gravador is not None:
            yield Item(f"Salvar clipe (últimos {clipe.SEGUNDOS} s)", lambda icone, item: self._atalho("salvar_clipe"))
        yield Item("Gerar diagnóstico", lambda icone, item: self._notificar(n.chamar(n.ac_diagnostico)["msg"]))
        if n.atualizacao["pronta"] and atualizador.empacotado():
            yield Item(f"Reiniciar para atualizar (v{n.atualizacao['nova']})", lambda icone, item: self.reiniciar())
        yield Item("Sair", lambda icone, item: self.sair())

    # --- mini-mixer --------------------------------------------------------
    @staticmethod
    def _user32():
        u = ctypes.windll.user32
        u.FindWindowW.restype = ctypes.c_void_p
        u.GetDpiForWindow.argtypes = [ctypes.c_void_p]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        return u

    @classmethod
    def _hwnd_janela(cls, titulo):
        """A janela do app com esse titulo. O Windows pode criar uma janela auxiliar com o mesmo
        titulo (TabProxyWindow), entao confere o tipo: as do app sao 'WindowsForms10...'."""
        u = cls._user32()
        u.FindWindowExW.restype = ctypes.c_void_p
        u.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        hwnd, classe = None, ctypes.create_unicode_buffer(64)
        for _ in range(20):
            hwnd = u.FindWindowExW(None, hwnd, None, titulo)
            if not hwnd:
                return None
            u.GetClassNameW(hwnd, classe, 64)
            if classe.value.startswith("WindowsForms"):
                return hwnd
        return None

    def _posicionar_mini(self):
        """Antes de mostrar: tira o mini-mixer da barra de tarefas (e do Alt+Tab) e o coloca no canto,
        para ele ja aparecer no lugar certo, sem pular nem piscar."""
        u = self._user32()
        hwnd = self._hwnd_janela(TITULO_MINI)
        if not hwnd:
            return None
        estilo = u.GetWindowLongPtrW(hwnd, -20)
        if not estilo & 0x80:  # WS_EX_TOOLWINDOW: janela de ferramenta, sem botao na barra
            u.SetWindowLongPtrW(hwnd, -20, (estilo | 0x80) & ~0x40000)
        escala = escala_da_tela()
        area = wintypes.RECT()
        u.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # area util, sem a barra de tarefas
        larg, alt = round(MINI_TAM[0] * escala), round(MINI_TAM[1] * escala)
        # barra de tarefas escondida automaticamente: deixa o espaco onde ela aparece
        folga = 12 if area.bottom < u.GetSystemMetrics(1) else 60
        x, y = area.right - larg - round(12 * escala), area.bottom - alt - round(folga * escala)
        u.SetWindowPos(hwnd, ctypes.c_void_p(-1), x, y, larg, alt, 0x0010)  # sempre por cima, sem ativar
        return hwnd

    def alternar_mini(self):
        """Clique no icone da bandeja: abre (ou fecha) o mini-mixer no canto da tela."""
        if self.n.mini_visivel:
            return self.ocultar_mini()
        if time.monotonic() - self._t_mini < 0.4:
            return  # o proprio clique no icone acabou de fecha-lo (perdeu o foco)
        try:
            self.n.mini_visivel = True
            self._t_mostrou = time.monotonic()
            hwnd = self._posicionar_mini()
            self.mini.show()
            if hwnd:
                self._user32().SetForegroundWindow(hwnd)
        except Exception:
            self.n.mini_visivel = False

    def _vigiar_foco_mini(self):
        """Fecha o mini-mixer quando a pessoa clica fora dele (o Windows avisa que ele deixou de ser
        a janela ativa). Inclui o clique no proprio icone: ai o clique so confirma o fechamento."""
        try:
            from System import EventHandler

            def perdeu_foco(remetente, evento):
                if self.n.mini_visivel and time.monotonic() - self._t_mostrou > 0.25:
                    threading.Thread(target=self.ocultar_mini, daemon=True).start()

            for _ in range(100):  # a janela do mini-mixer e criada logo depois da principal
                if self.mini.native is not None:
                    break
                time.sleep(0.05)
            self._evento_foco = EventHandler(perdeu_foco)  # guarda a referencia (o .NET so guarda fraca)
            self.mini.native.Deactivate += self._evento_foco
        except Exception:
            pass

    def ocultar_mini(self):
        if self.n.mini_visivel:
            self.n.mini_visivel = False
            self._t_mini = time.monotonic()
            try:
                self.mini.hide()
            except Exception:
                pass

    def _ao_fechar_mini(self):
        if self.saindo:
            return True
        threading.Thread(target=self.ocultar_mini, daemon=True).start()
        return False

    def _memoria(self, baixa):
        """Na bandeja: pede ao navegador embutido para liberar memoria (e volta ao normal ao abrir)."""
        try:
            from System import Action
            from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel as Nivel

            alvo = Nivel.Low if baixa else Nivel.Normal
            for janela in (self.janela,):  # o mini-mixer e pequeno e precisa abrir na hora
                form = janela.native
                controle = getattr(form, "webview", None) if form is not None else None
                if controle is None:
                    continue

                def ajustar(controle=controle):
                    if controle.CoreWebView2 is not None:
                        controle.CoreWebView2.MemoryUsageTargetLevel = alvo

                form.Invoke(Action(ajustar))
        except Exception:
            pass
        if baixa:
            try:
                k = ctypes.windll.kernel32
                k.GetCurrentProcess.restype = ctypes.c_void_p
                k.SetProcessWorkingSetSize(ctypes.c_void_p(k.GetCurrentProcess()), ctypes.c_size_t(-1),
                                           ctypes.c_size_t(-1))
            except Exception:
                pass

    def mostrar(self):
        self.n.oculto = False
        threading.Thread(target=self._memoria, args=(False,), daemon=True).start()
        try:
            self.janela.show()
            self.janela.restore()
            ctypes.windll.user32.SetForegroundWindow(self._hwnd())
        except Exception:
            pass

    def _ocultar(self):
        self.n.oculto = True
        self.janela.hide()
        time.sleep(1.0)
        if self.n.oculto:
            self._memoria(True)
        if not self.avisou:
            self.avisou = True
            try:
                self.bandeja.notify(
                    "Continuo rodando aqui na bandeja. Clique com o botão direito para "
                    "trocar a saída de som ou sair.", TITULO,
                )
            except Exception:
                pass

    def _ao_fechar(self):
        """Botao X: esconde na bandeja (o 'Sair' do menu encerra de verdade)."""
        if self.saindo or self.bandeja is None:
            return True
        threading.Thread(target=self._ocultar, daemon=True).start()
        return False

    def sair(self):
        self.saindo = True
        for janela in (self.mini, self.janela):
            try:
                janela.destroy()
            except Exception:
                pass


def escala_da_tela():
    """Escala da tela configurada no Windows (1.5 = 150%). O app roda sem escala automatica, entao
    o Windows nao a informa pelas funcoes normais; ela fica no registro do usuario."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop\WindowMetrics") as k:
            dpi = int(winreg.QueryValueEx(k, "AppliedDPI")[0])
        if 72 <= dpi <= 480:
            return dpi / 96.0
    except (OSError, ValueError):
        pass
    try:
        return (ctypes.windll.user32.GetDpiForSystem() or 96) / 96.0
    except Exception:
        return 1.0


def ja_aberto():
    """True se outra copia do app ja estiver rodando (duas dobrariam o audio)."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    ja_aberto.mutex = k32.CreateMutexW(None, False, "AmplificadorMic_instancia_unica")
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def chamar_copia_aberta():
    """Pede para a copia que ja esta rodando mostrar a janela. False se nao conseguiu."""
    k = ctypes.windll.kernel32
    k.OpenEventW.restype = ctypes.c_void_p
    k.OpenEventW.argtypes = [ctypes.c_uint, ctypes.c_bool, ctypes.c_wchar_p]
    k.SetEvent.argtypes = [ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    evento = k.OpenEventW(0x0002, False, EVENTO_MOSTRAR)  # EVENT_MODIFY_STATE
    if not evento:
        return False
    try:
        return bool(k.SetEvent(evento))
    finally:
        k.CloseHandle(evento)


def prioridade_de_audio():
    """O som passa por funcoes Python, que dividem a vez (GIL) com a tela e a leitura do Windows.
    Com o PC carregado (jogo aberto), uma thread comum do app podia ficar sem processador
    segurando essa vez, e o bloco de audio chegava atrasado. Prioridade alta (o app usa ~1% de
    CPU, nao tira nada do jogo) e trocas de vez mais curtas resolvem isso."""
    try:
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.SetPriorityClass(k.GetCurrentProcess(), 0x80)  # HIGH_PRIORITY_CLASS
    except Exception:
        pass
    sys.setswitchinterval(0.001)


def principal():
    na_bandeja = "--bandeja" in sys.argv
    for arg in sys.argv[1:]:  # reinicio para atualizar: espera a copia anterior fechar
        if arg.startswith("--esperar="):
            atualizador.esperar_processo(arg.split("=", 1)[1])
    if atualizador.aplicar_pendente():
        return
    if ja_aberto():
        if not na_bandeja and not chamar_copia_aberta():
            ctypes.windll.user32.MessageBoxW(None, "O AMP//MIX já está aberto (veja a bandeja).", TITULO, 0x40)
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AmplificadorMic")
    except Exception:
        pass
    prioridade_de_audio()
    nucleo = Nucleo()
    nucleo.chamar(nucleo.preparar)
    App(nucleo, na_bandeja).rodar()
    os._exit(0)


if __name__ == "__main__":
    principal()
