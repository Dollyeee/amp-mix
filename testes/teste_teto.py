"""Teto de volume e copia para outra saida com audio de verdade: um tom (tom_teste.exe)
no Steam Streaming Speakers, inaudivel."""
import os
import time

import comum
from comum import check
import amplificador as a

foto = comum.Foto()
tom = comum.tom_isolado(segundos=60)
try:
    if not check("tom de teste tocando", tom is not None, "precisa do Steam Streaming Speakers"):
        raise SystemExit
    a.Nucleo._ligar = lambda self: False  # este teste nao abre o microfone
    cfgdir = comum.pasta_temporaria("teto")
    a.PASTA_CFG, a.ARQ_CONFIG = cfgdir, cfgdir / "config.json"
    n = a.Nucleo()
    n.chamar(n.preparar)
    faixa = None
    for _ in range(30):
        n.chamar(n.sincronizar)
        faixa = next((f for f in n.faixas if tom.pid in f.pids), None)
        if faixa and faixa.pico() > 0.1:
            break
        time.sleep(0.2)
    if check("tom aparece como programa no mixer", faixa is not None):
        n.chamar(n.ac_faixa_volume, faixa.chave, 1.0)
        n.chamar(n.ac_nivelador, "limite", -20)  # pico 0.5 com limite 0.1 -> volume ~0.2
        t0 = time.perf_counter()
        n.chamar(n.ac_nivelador, "ligado", True)
        reagiu = None
        while time.perf_counter() - t0 < 1.0:
            if reagiu is None and faixa.volume() < 0.5:
                reagiu = (time.perf_counter() - t0) * 1000
            time.sleep(0.002)
        check("teto abaixa o som alto na hora", reagiu is not None and reagiu < 300, f"{reagiu:.0f} ms" if reagiu else "nao reagiu")
        check("teto chega no volume certo (~0.20)", abs(faixa.volume() - 0.2) <= 0.05, round(faixa.volume(), 3))
        est = n.chamar(n.estado)
        check("tela mostra o volume escolhido, nao o abaixado", [f["vol"] for f in est["faixas"] if f["chave"] == faixa.chave] == [1.0])
        n.chamar(n.ac_nivelador, "ligado", False)
        check("teto desligado devolve o volume", comum.esperar(lambda: faixa.volume() > 0.98, 1), round(faixa.volume(), 3))

        id_steam = next(i for i, nm in n.todas_saidas if comum.STEAM in nm)
        r = n.chamar(n.ac_faixa_duplicar, faixa.chave, id_steam)
        check("copia para segunda saida liga (mensagem com o nome da saida)", r["ok"] and comum.STEAM in r["msg"], r["msg"])
        check("copia captura o som do programa", comum.esperar(lambda: any(d.ativo and d.pico > 0.1 for d in n.dups.get(faixa.chave, [])), 3))
        n.chamar(n.ac_recarregar)  # reiniciar o PortAudio derruba as copias; a releitura religa

        def religou():
            n.chamar(n.sincronizar)
            return any(d.ativo for d in n.dups.get(faixa.chave, []))

        check("copia volta sozinha depois de recarregar os dispositivos", comum.esperar(religou, 4, 0.3))
        r = n.chamar(n.ac_faixa_duplicar, faixa.chave, "")
        check("copia desliga", r["ok"] and not n.dups)
    n.chamar(n.encerrar)
finally:
    comum.parar_tons()
    foto.restaurar()
os._exit(comum.resumo())
