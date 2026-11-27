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
    comum.isolar_nivelador(n)  # o teto e o abaixar so mexem nos tons de teste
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

        # ---- abaixar quando alguem fala: "fala_teste.exe" faz o papel do Discord
        n.chamar(n.ac_abaixar, "fonte", comum.EXE_FALA)
        n.chamar(n.ac_abaixar, "db", -12)  # 10^(-12/20) = 0.25
        r = n.chamar(n.ac_abaixar, "ligado", True)
        check("abaixar ao falarem liga", r["ok"] and n.nivelador.abaixar, r["msg"])
        time.sleep(0.5)
        check("sem ninguem falando, o jogo fica no volume dele", faixa.volume() > 0.98, round(faixa.volume(), 3))
        fala = comum.tom_isolado(segundos=6, amplitude=0.3, nome=comum.EXE_FALA, freq=300)
        t0 = time.perf_counter()
        desceu = comum.esperar(lambda: (n.chamar(n.sincronizar) or True) and faixa.volume() < 0.3, 6, 0.05)
        check("alguem fala: o jogo desce ~12 dB", desceu and abs(faixa.volume() - 0.25) < 0.05,
              f"{faixa.volume():.2f} em {time.perf_counter() - t0:.1f} s")
        fonte = next((f for f in n.faixas if f.chave == comum.EXE_FALA), None)
        check("quem fala nao abaixa", fonte is not None and fonte.volume() > 0.98)
        est = n.chamar(n.estado)
        check("tela mostra o volume escolhido do jogo (1.0), nao o abaixado", [f["vol"] for f in est["faixas"] if f["chave"] == faixa.chave] == [1.0])
        if fala:
            fala.kill()
        check("parou de falar: o jogo volta sozinho", comum.esperar(lambda: faixa.volume() > 0.95, 5, 0.1), round(faixa.volume(), 3))
        n.chamar(n.ac_abaixar, "ligado", False)

        # ---- perfil automatico: quando fala_teste.exe abre, o jogo vai a 40%; quando fecha, volta
        n.chamar(n.ac_perfil, "salvar", "Auto teste")
        k = len(n.cfg["perfis"]) - 1
        n.cfg["perfis"][k]["faixas"] = {faixa.chave: {"vol": 0.4, "mudo": False, "destino": ""}}
        n.cfg["perfis"][k]["saida"] = None
        n.chamar(n.ac_perfil, "auto", [k, comum.EXE_FALA])
        avisos = []
        n.avisar = avisos.append
        fala = comum.tom_isolado(segundos=60, amplitude=0.05, nome=comum.EXE_FALA, freq=300)
        entrou = comum.esperar(lambda: (n.chamar(n.sincronizar) or True) and n._auto is not None, 8, 0.3)
        check("programa abriu: perfil automatico entra", entrou and abs(faixa.volume() - 0.4) < 0.03, round(faixa.volume(), 3))
        if fala:
            fala.kill()
        saiu = comum.esperar(lambda: (n.chamar(n.sincronizar) or True) and n._auto is None, 12, 0.5)
        check("programa fechou: tudo volta como estava", saiu and faixa.volume() > 0.98, round(faixa.volume(), 3))
        check("os dois momentos sao avisados", len(avisos) == 2 and "abriu" in avisos[0] and "fechou" in avisos[1], avisos)
        n.chamar(n.ac_perfil, "apagar", k)

        # ---- clipe: guarda o som do PC (aqui, o do Steam Streaming Speakers, onde o tom toca)
        import clipe
        id_steam_cap = next(i for i, nm in a.sistema.listar_saidas() if comum.STEAM in nm)
        g = clipe.GravadorClipe(segundos=5, dispositivo=id_steam_cap)
        g.iniciar()
        time.sleep(2.5)
        caminho = comum.pasta_temporaria("clipe") / "clipe.wav"
        dur = g.salvar(caminho, segundos=2)
        g.parar()
        import numpy as np
        import soundfile as sf
        x, taxa = sf.read(str(caminho))
        nivel = 20 * np.log10(np.sqrt(np.mean(x[:, 0] ** 2)) + 1e-9)
        check("clipe grava o som que tocou no PC", taxa == 48000 and x.shape == (96000, 2) and nivel > -20, f"{dur:.1f} s, {nivel:.1f} dB")
    n.chamar(n.encerrar)
finally:
    comum.parar_tons()
    foto.restaurar()
os._exit(comum.resumo())
