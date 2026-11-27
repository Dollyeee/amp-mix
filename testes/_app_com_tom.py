"""(usado por teste_pipocadas.py) O AMP//MIX inteiro - janela aberta na aba MIXER, releitura
do Windows, bandeja, atalhos - com um tom continuo no lugar da voz, saindo no Steam Streaming
Speakers (inaudivel). Config numa pasta de teste. Fecha sozinho depois de `seg` segundos."""
import json
import os
import sys
import threading
import time

import numpy as np

import comum
import amplificador as a

seg = float(sys.argv[1])
a.prioridade_de_audio()
_orig = a.listar_dispositivos
a.listar_dispositivos = lambda: (lambda e, s, _: (e, s, next(d for d in s if comum.STEAM in d[1])))(*_orig())
e0, s0, _ = _orig()
mic = next(d[1] for d in e0 if "cable" not in d[1].lower())
saida = next(d[1] for d in s0 if comum.STEAM in d[1])
cfgdir = comum.pasta_temporaria("pipocadas")
a.PASTA_CFG, a.ARQ_CONFIG = cfgdir, cfgdir / "config.json"
a.ARQ_CONFIG.write_text(json.dumps({"entrada": mic, "saida": saida, "ligado": True, "aba": "mixer", "ganho_db": 0}),
                        encoding="utf-8")
fase = [0]


def tom(self, x):
    n = len(x)
    t = (fase[0] + np.arange(n)) / a.TAXA
    fase[0] += n
    return (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


a.Motor.processar = tom
T0 = time.monotonic()
quando = []
_cb = a.Saida._cb


def cb_marcado(self, *args):
    antes = self.faltas
    _cb(self, *args)
    if self.faltas != antes:
        quando.append(round(time.monotonic() - T0, 2))


a.Saida._cb = cb_marcado
n = a.Nucleo()
n.chamar(n.preparar)
app = a.App(n)


def fim():
    time.sleep(seg)
    print(f"FALTAS {json.dumps(quando)}", flush=True)
    os._exit(0)


threading.Thread(target=fim, daemon=True).start()
app.rodar()
