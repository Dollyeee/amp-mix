"""Nucleo do app sem janela: tratamento da voz (offline), estado, perfis, apelidos,
teto de volume e religar sozinho. Config numa pasta de teste; audio no Steam Streaming
Speakers (inaudivel)."""
import json
import os
import sys
import time

import numpy as np

import comum
from comum import check
import amplificador as a

foto = comum.Foto()
try:
    # ---- tratamento da voz (offline) ----
    m = a.Motor()
    m.limitador, m.ganho_db = False, 0
    t = np.arange(48000) / 48000

    def rms_db(x):
        return 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)

    def passar(sinal, bloco=480):
        return np.concatenate([m.processar(sinal[i:i + bloco].astype(np.float32)) for i in range(0, len(sinal), bloco)])

    def com_corte(f, corte):
        m.corte = corte
        m.atualizar_filtro()
        return rms_db(passar(0.2 * np.sin(2 * np.pi * f * t))[24000:])

    q50 = com_corte(50, False) - com_corte(50, True)
    q1k = abs(com_corte(1000, False) - com_corte(1000, True))
    check("corte de graves tira o ronco de 50 Hz", q50 > 8, f"-{q50:.1f} dB")
    check("corte de graves nao mexe na voz (1 kHz)", q1k < 0.5, f"{q1k:.2f} dB")
    m.corte = False
    m.eq = [0, 0, 9]; m.atualizar_filtro()
    ag = rms_db(passar(0.1 * np.sin(2 * np.pi * 8000 * t))[24000:]) - rms_db(0.1 * np.sin(2 * np.pi * 8000 * t))
    check("equalizador: agudos +9 dB em 8 kHz", 7 < ag < 10, f"+{ag:.1f} dB")
    m.eq = [0, 0, 0]; m.atualizar_filtro()
    check("equalizador plano desliga o filtro", m._filtro is None)
    m.gate, m.gate_db = True, -40
    ruido = (0.002 * np.random.randn(48000)).astype(np.float32)
    voz = (0.2 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
    corte_ruido = rms_db(ruido) - rms_db(passar(ruido)[24000:])
    perda_voz = abs(rms_db(voz) - rms_db(passar(voz)[24000:]))
    check("portao de ruido fecha no silencio", corte_ruido > 15, f"-{corte_ruido:.1f} dB")
    check("portao de ruido deixa a voz passar", perda_voz < 0.5, f"{perda_voz:.2f} dB")
    m.gate, m.comp = False, True
    baixo, alto = passar(0.02 * np.sin(2 * np.pi * 200 * t)), passar(0.5 * np.sin(2 * np.pi * 200 * t))
    dif = rms_db(alto[24000:]) - rms_db(baixo[24000:])
    check("ganho automatico aproxima voz baixa e alta (era 28 dB)", dif < 18, f"{dif:.1f} dB")
    m.comp = False
    m.corte = m.gate = m.comp = m.limitador = True
    m.atualizar_filtro()
    t0 = time.perf_counter()
    for _ in range(200):
        m.processar(voz[:480])
    custo = (time.perf_counter() - t0) / 200 * 1000
    check("custo por bloco de 10 ms com tudo ligado", custo < 2, f"{custo:.2f} ms")
    check("leitura de atalhos", (a.analisar_atalho("Ctrl+Alt+M"), a.analisar_atalho("Shift+F9"), a.analisar_atalho("Ctrl+??"))
          == ((3, 77), (4, 120), None))

    # ---- trocar a saida padrao: o padrao de chamadas so acompanha se era o mesmo aparelho ----
    # (por ~1 s o som do PC vai para o Steam Streaming Speakers, depois tudo volta)
    sistema = a.sistema
    saidas = sistema.listar_saidas()
    steam_id = next((i for i, nm in saidas if comum.STEAM in nm), None)
    principal = sistema._padrao(0, 0)
    outro = next((i for i, nm in saidas if i not in (steam_id, principal) and "cable" not in nm.lower()), None)
    igual = lambda x, y: (x or "").lower() == (y or "").lower()
    if steam_id and principal and outro and not igual(principal, steam_id):
        pol = sistema._politica()
        try:
            pol.SetDefaultEndpoint(outro, 2)  # chamadas num aparelho separado
            sistema.definir_saida_padrao(steam_id)
            check("trocar a saida mantem o aparelho separado de chamadas",
                  igual(sistema._padrao(0, 0), steam_id) and igual(sistema._padrao(0, 1), steam_id) and igual(sistema._padrao(0, 2), outro))
            for p in (0, 1, 2):
                pol.SetDefaultEndpoint(principal, p)  # um aparelho so para tudo
            sistema.definir_saida_padrao(steam_id)
            check("com um aparelho so, as chamadas acompanham a troca", all(igual(sistema._padrao(0, p), steam_id) for p in (0, 1, 2)))
        finally:
            foto.restaurar()
        check("saida padrao restaurada depois do teste", not [d for d in foto.diferencas() if d[0] == "padroes"])
    else:
        check("(sem saidas suficientes: teste do padrao de chamadas pulado)", True)

    # ---- nucleo real, isolado ----
    e0, s0, _ = a.listar_dispositivos()
    mic = next((d[1] for d in e0 if "cable" not in d[1].lower()), None)
    saida = next((d[1] for d in s0 if comum.STEAM in d[1]), None)
    cfgdir = comum.pasta_temporaria("nucleo")
    a.PASTA_CFG, a.ARQ_CONFIG = cfgdir, cfgdir / "config.json"
    a.ARQ_CONFIG.write_text(json.dumps({"entrada": mic, "saida": saida, "ligado": True}), encoding="utf-8")
    _orig = a.listar_dispositivos
    a.listar_dispositivos = lambda: (lambda e, s, _: (e, s, next(d for d in s if comum.STEAM in d[1])))(*_orig())
    n = a.Nucleo()
    n.chamar(n.preparar)
    e = n.chamar(n.estado)
    check("estado completo e serializavel", len(json.dumps(e)) > 100 and all(k in e for k in ("mic", "pc", "faixas", "nivelador")))
    check("quadros das abas serializaveis", all(json.dumps(n.chamar(n.quadro, aba)) for aba in ("mic", "mixer", "sons")))
    if mic:
        check("transmissao liga sozinha (config 'ligado')", comum.esperar(lambda: n.motor.rodando, 5), n.msg)
        time.sleep(0.5)
        check("microfone chegando (callbacks recentes)", time.monotonic() - n.motor.ultimo_cb < 1.0)
        for nome, valor in (("gate", True), ("comp", True), ("corte", True), ("eq2", 4)):
            n.chamar(n.ac_voz, nome, valor)
        check("tratamentos ligados sem derrubar o audio", n.motor.rodando and n.motor._filtro is not None
              and time.monotonic() - n.motor.ultimo_cb < 1.0)
        for nome, valor in (("gate", False), ("comp", False), ("corte", False), ("eq_zerar", 0)):
            n.chamar(n.ac_voz, nome, valor)
        n.motor._entrada.abort()  # queda simulada do microfone
        n.motor.ultimo_cb -= 10
        n._t_religar = 0
        n.chamar(n.sincronizar)
        check("religa sozinho depois de uma queda", comum.esperar(lambda: n.motor.rodando and time.monotonic() - n.motor.ultimo_cb < 1.0, 5), n.msg)
    else:
        check("(sem microfone conectado: testes de transmissao pulados)", True)
    n.chamar(n.ac_nivelador, "limite", 0)
    r = n.chamar(n.ac_nivelador, "ligado", True)
    check("teto de volume liga", r["ok"] and n.nivelador.ligado, r["msg"])
    n.chamar(n.ac_nivelador, "ligado", False)
    check("teto de volume desliga", not n.nivelador.ligado)
    padroes_antes = a.sistema.padroes()
    check("salvar perfil", n.chamar(n.ac_perfil, "salvar", "Teste")["ok"])
    check("aplicar perfil", n.chamar(n.ac_perfil, "aplicar", len(n.cfg["perfis"]) - 1)["ok"])
    check("aplicar perfil do jeito atual nao mexe nos padroes do Windows", a.sistema.padroes() == padroes_antes)
    check("apagar perfil", n.chamar(n.ac_perfil, "apagar", len(n.cfg["perfis"]) - 1)["ok"] and not n.cfg["perfis"])
    alvo = next(d["id"] for d in e["pc"]["todas"] if comum.STEAM in d["original"])
    n.chamar(n.ac_disp, alvo, "nome", "Teste apelido")
    n.chamar(n.ac_disp, alvo, "oculto", True)
    e2 = n.chamar(n.estado)
    item = next(d for d in e2["pc"]["todas"] if d["id"] == alvo)
    check("apelido de saida", item["apelido"] == "Teste apelido")
    check("saida oculta some da lista", all(d["id"] != alvo for d in e2["pc"]["saidas"]))
    check("saida oculta ainda tem nome nas mensagens", n._nome_saida(alvo) == "Teste apelido", n._nome_saida(alvo))
    n.chamar(n.ac_disp, alvo, "nome", "")
    n.chamar(n.ac_disp, alvo, "oculto", False)
    n.chamar(n.encerrar)
finally:
    foto.restaurar()
codigo = comum.resumo()
os._exit(codigo)
