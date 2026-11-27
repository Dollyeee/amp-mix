"""Tratamentos extras da voz, em tempo real e com blocos de qualquer tamanho.

- RedutorChiado: tira o chiado / ruido de fundo constante do microfone, inclusive enquanto
  a pessoa fala (subtracao espectral; aprende o fundo nos momentos mais baixos).
- EfeitoVoz: grave, fina, robo e eco, para zoar na chamada.
"""
import numpy as np

TAXA = 48000


class RedutorChiado:
    """Subtracao espectral com o fundo estimado por estatistica de minimo.

    Para cada faixa de frequencia, o fundo e o nivel mais baixo dos ultimos ~1,5 s
    (a fala sempre tem pausas e silabas nesse tempo; o chiado nao para). Faixas perto
    desse fundo sao atenuadas ate o piso; as bem acima dele (a voz) passam inteiras.
    Janelas de 512 com metade sobreposta: ~11 ms de atraso.
    """

    N, PASSO = 512, 256
    _SUB, _NSUB = 35, 8  # 8 trechos de 35 quadros (~0,19 s cada) = janela de ~1,5 s

    def __init__(self, forca=2.4, piso_db=-25.0):  # ~13 dB a menos de chiado, voz intacta
        jan = np.hanning(self.N + 1)[:-1]  # Hann periodica: com 50% de sobreposicao soma 1
        self.janela = np.sqrt(jan).astype(np.float32)  # raiz na analise e na sintese
        self.forca = forca
        self.piso = 10 ** (piso_db / 20)
        self.reiniciar()

    def reiniciar(self):
        self._quadro = np.zeros(self.N, np.float32)
        self._fila = np.zeros(0, np.float32)
        self._acum = np.zeros(self.N, np.float32)
        self._saida = np.zeros(self.PASSO, np.float32)
        self._ps = self._ganho = None
        self._minimos, self._atual, self._conta = [], None, 0
        self.reducao_db = 0.0  # quanto esta tirando agora (media, para a tela)

    def _fundo(self):
        """Minimo de cada faixa nos ultimos ~1,5 s."""
        self._atual = self._ps.copy() if self._atual is None else np.minimum(self._atual, self._ps)
        self._conta += 1
        fundo = self._atual
        for m in self._minimos:
            fundo = np.minimum(fundo, m)
        if self._conta >= self._SUB:
            self._minimos = (self._minimos + [self._atual])[-self._NSUB:]
            self._atual, self._conta = None, 0
        return fundo

    def processar(self, x):
        n = len(x)
        self._fila = np.concatenate((self._fila, np.asarray(x, np.float32)))
        prontos = []
        while len(self._fila) >= self.PASSO:
            novo, self._fila = self._fila[:self.PASSO], self._fila[self.PASSO:]
            self._quadro = np.concatenate((self._quadro[self.PASSO:], novo))
            X = np.fft.rfft(self._quadro * self.janela)
            p = X.real * X.real + X.imag * X.imag
            if self._ps is None:
                self._ps, self._ganho = p.copy(), np.ones_like(p)
            self._ps = 0.6 * self._ps + 0.4 * p
            fundo = self._fundo()
            g = 1.0 - self.forca * np.sqrt(fundo / np.maximum(self._ps, 1e-14))
            g = np.convolve(np.clip(g, self.piso, 1.0), (0.25, 0.5, 0.25), "same")
            self._ganho = np.where(g > self._ganho, g, 0.7 * self._ganho + 0.3 * g)  # abre rapido, fecha suave
            y = np.fft.irfft(X * self._ganho, self.N).astype(np.float32) * self.janela
            self._acum += y
            prontos.append(self._acum[:self.PASSO].copy())
            self._acum = np.concatenate((self._acum[self.PASSO:], np.zeros(self.PASSO, np.float32)))
        if prontos:
            self._saida = np.concatenate([self._saida] + prontos)
            self.reducao_db = float(-20 * np.log10(max(float(np.mean(self._ganho)), 1e-3)))
        y, self._saida = self._saida[:n], self._saida[n:]
        if len(y) < n:  # so no comeco
            y = np.concatenate((np.zeros(n - len(y), np.float32), y))
        return y


class EfeitoVoz:
    """Efeitos divertidos. tipo: '' (nenhum), 'grave', 'fina', 'robo', 'eco'."""

    TIPOS = ("", "grave", "fina", "robo", "eco")
    NOMES = {"": "Nenhum", "grave": "Voz grave", "fina": "Voz fina", "robo": "Robô", "eco": "Eco"}
    _TOM = {"grave": 0.78, "fina": 1.35}  # razao de frequencia (~ -4 e +5 semitons)
    _JANELA = 1600  # 33 ms: tamanho dos "graos" do deslocador de tom
    _ECO_ATRASO, _ECO_VOLTA = int(0.28 * TAXA), 0.4

    def __init__(self):
        self._tipo = ""
        self._buf = np.zeros(1 << 14, np.float32)
        self._eco = np.zeros(1 << 15, np.float32)
        self._robo = np.zeros(240, np.float32)
        self._pos = 0
        self._atraso = 0.0
        self._fase = 0

    @property
    def tipo(self):
        return self._tipo

    @tipo.setter
    def tipo(self, valor):
        valor = valor if valor in self.TIPOS else ""
        if valor != self._tipo:
            self._buf[:] = 0
            self._eco[:] = 0
            self._robo[:] = 0
            self._atraso = 0.0
        self._tipo = valor

    def processar(self, x):
        t = self._tipo
        if not t:
            return x
        x = np.asarray(x, np.float32)
        if t in self._TOM:
            y = self._deslocar_tom(x, self._TOM[t])
        elif t == "robo":
            y = self._robotizar(x)
        else:
            y = self._ecoar(x)
        self._pos += len(x)
        return y.astype(np.float32)

    def _deslocar_tom(self, x, razao):
        """Duas leituras de uma linha de atraso que anda mais rapido/devagar que a escrita,
        com cruzamento suave (os pesos somam 1 e valem 0 onde a leitura pula)."""
        L, J, n = len(self._buf), self._JANELA, len(x)
        k = np.arange(n)
        self._buf[(self._pos + k) % L] = x
        d = np.mod(self._atraso + (1.0 - razao) * (k + 1), J)
        self._atraso = float(d[-1])
        y = np.zeros(n, np.float32)
        for desloc in (0.0, J / 2):
            dd = np.mod(d + desloc, J)
            lido = (self._pos + k) - (dd + 2.0)  # +2: nunca le uma amostra que ainda nao chegou
            i0 = np.floor(lido).astype(np.int64)
            fr = (lido - i0).astype(np.float32)
            a, b = self._buf[i0 % L], self._buf[(i0 + 1) % L]
            y += (a + (b - a) * fr) * np.sin(np.pi * dd / J).astype(np.float32) ** 2
        return y

    def _robotizar(self, x):
        """Modulacao em anel (50 Hz) e um pente metalico curto (5 ms)."""
        n = len(x)
        fase = (self._fase + np.arange(n)) / TAXA
        self._fase = (self._fase + n) % TAXA
        r = x * np.sin(2 * np.pi * 50 * fase).astype(np.float32) * 1.5
        junto = np.concatenate((self._robo, r))
        self._robo = junto[-240:]
        return r + 0.5 * junto[:n]

    def _ecoar(self, x):
        """Eco com volta: y[n] = x[n] + 0.4 * y[n - 280 ms]."""
        L, n = len(self._eco), len(x)
        k = self._pos + np.arange(n)
        y = x + self._ECO_VOLTA * self._eco[(k - self._ECO_ATRASO) % L]
        self._eco[k % L] = y
        return y
