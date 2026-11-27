"""Buffer entre captura e reproducao: emenda sem estalo quando o atraso e encurtado,
descida suave quando falta audio e volta subindo aos poucos. Sem dispositivos de audio."""
import sys

import numpy as np

import comum
from comum import check
import amplificador as A

T = A.TAXA


def tom(i, n):
    return (0.3 * np.sin(2 * np.pi * 440 * (i + np.arange(n)) / T)).astype(np.float32)


PASSO_TOM = 0.3 * 2 * np.pi * 440 / T  # maior variacao natural do tom entre duas amostras (~0.017)

# 1) relogios dessincronizados: escreve mais do que le, o buffer precisa pular
b = A.Buffer(T * 2)
pos, saida = 0, []
for k in range(40):
    b.escrever(tom(pos, 480), T * A.MAX_MS // 1000, T * A.ALVO_MS // 1000)
    pos += 480
    if k % 3:
        saida.append(b.ler(480))
x = np.concatenate([s for s in saida if s is not None])
salto = float(np.abs(np.diff(x)).max())
check("buffer encurta o atraso quando passa do limite", b.pulos >= 1, f"{b.pulos} pulo(s)")
check("emenda sem estalo (salto do tamanho do proprio tom)", salto < PASSO_TOM * 1.5, f"{salto:.4f}")

# 2) falta de audio: toca o que sobrou, desce ate o silencio, reacumula e volta subindo
s = A.Saida.__new__(A.Saida)
s.buffer, s._preparado, s._ultimo, s.faltas = A.Buffer(T * 2), False, 0.0, 0
out = np.zeros((480, 2), np.float32)
blocos, p = [], 0


def cb():
    s._cb(out, 480, None, None)
    blocos.append(out[:, 0].copy())


for _ in range(3):
    s.escrever(tom(p, 480)); p += 480
for _ in range(3):
    cb()
s.escrever(tom(p, 200)); p += 200  # chega so um pedaco
cb(); cb()
for _ in range(5):
    s.escrever(tom(p, 480)); p += 480
for _ in range(3):
    cb()
y = np.concatenate(blocos)
check("falta de audio e contada", s.faltas == 1, s.faltas)
check("falta desce ate o silencio", abs(blocos[3][-1]) < 1e-6, f"{blocos[3][-1]:.5f}")
check("nenhum estalo na falta nem na volta", float(np.abs(np.diff(y)).max()) < PASSO_TOM * 1.5, f"{float(np.abs(np.diff(y)).max()):.4f}")
check("folgas do Windows de 40 ms (contra pipocadas)", A.LAT_ENTRADA == 0.04 and A.LAT_SAIDA == 0.04, (A.LAT_ENTRADA, A.LAT_SAIDA))

sys.exit(comum.resumo())
