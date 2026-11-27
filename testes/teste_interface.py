"""Teste de ponta a ponta do AMP//MIX: clica na interface de verdade (eventos no navegador embutido)
e confere o efeito no app e no Windows. Audio isolado no Steam Streaming Speakers (inaudivel), o
"programa" do mixer e um tom proprio (tom_teste.exe) e a configuracao fica numa pasta de teste.
O que o teste muda no Windows (microfone padrao, volume geral, iniciar com o Windows, icone) e
desfeito por ele mesmo e conferido no fim contra uma foto tirada antes."""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from ctypes import c_void_p, wintypes

import numpy as np
import psutil
import soundfile as sf

import comum
from comum import STEAM, check, esperar
import amplificador as a
import sistema

PROJ = str(comum.PROJ)
foto = comum.Foto()
_orig = a.listar_dispositivos


def listar_isolado():
    e, s, _ = _orig()
    return e, s, next(d for d in s if STEAM in d[1])  # "fone" do teste = dispositivo inaudivel


a.listar_dispositivos = listar_isolado
e0, s0, _ = _orig()
mic = next((d[1] for d in e0 if "cable" not in d[1].lower()), "")
saida_teste = next(d[1] for d in s0 if STEAM in d[1])
tmp = comum.pasta_temporaria("interface")
a.PASTA_CFG, a.ARQ_CONFIG = tmp, tmp / "config.json"
a.ARQ_CONFIG.write_text(json.dumps({"entrada": mic, "saida": saida_teste, "ligado": True, "aba": "mic"}), encoding="utf-8")
TOM = comum.tom_isolado(segundos=400)
a.sistema.pasta_area_de_trabalho = a.sistema.pasta_documentos = lambda: str(tmp)  # diagnostico e clipes na pasta de teste
a.mostrar_no_explorer = lambda caminho: None
efeito = tmp / "efeito_teste.wav"
t = np.arange(48000) / 48000
sf.write(efeito, (0.3 * np.sin(2 * np.pi * 300 * t)).astype(np.float32), 48000)

n = a.Nucleo()
n.chamar(n.preparar)
comum.isolar_nivelador(n)  # o teto e o abaixar so mexem no tom de teste
a.ja_aberto()  # segura a "instancia unica" (para o teste da segunda copia)
app = a.App(n)
economia_real = app.economia
app.economia = lambda: 0  # o teste roda atras de outras janelas: a tela precisa desenhar mesmo assim
u = ctypes.windll.user32
u.FindWindowW.restype = c_void_p
u.IsWindowVisible.argtypes = [c_void_p]
u.SetForegroundWindow.argtypes = [c_void_p]

HELPERS = r"""
Element.prototype.setPointerCapture = function(){};
window.T = {
  clicar(sel){ const e = typeof sel === 'string' ? document.querySelector(sel) : sel; if (!e) return 'nao achei ' + sel; e.click(); return 'ok'; },
  ev(el, tipo, x, y, b){ el.dispatchEvent(new PointerEvent(tipo, {bubbles:true, cancelable:true, clientX:x, clientY:y, pointerId:7, buttons:b, isPrimary:true})); },
  arrastar(sel, fx){ const el = typeof sel === 'string' ? document.querySelector(sel) : sel; if (!el) return 'nao achei ' + sel;
    const r = el.getBoundingClientRect(), x = r.left + r.width * fx, y = r.top + r.height / 2;
    T.ev(el, 'pointerdown', x, y, 1); T.ev(el, 'pointermove', x, y, 1); T.ev(el, 'pointerup', x, y, 0); return 'ok'; },
  giro(db){ const s = document.querySelector('#giro svg').getBoundingClientRect(), g = document.querySelector('#giro');
    const ang = (135 + 270 * db / 40) * Math.PI / 180, x = s.left + s.width / 2 + 60 * Math.cos(ang), y = s.top + s.height / 2 + 60 * Math.sin(ang);
    T.ev(g, 'pointerdown', x, y, 1); T.ev(g, 'pointerup', x, y, 0); return 'ok'; },
  roda(sel, dy){ document.querySelector(sel).dispatchEvent(new WheelEvent('wheel', {bubbles:true, cancelable:true, deltaY:dy})); return 'ok'; },
  tecla(code, key, mods){ document.dispatchEvent(new KeyboardEvent('keydown', Object.assign({bubbles:true, cancelable:true, code:code, key:key}, mods || {}))); return 'ok'; },
  pop(texto){ const it = [...document.querySelectorAll('#pop button')]; const b = it.find(x => x.textContent.includes(texto));
    if (!b) return 'sem item "' + texto + '": ' + it.map(x => x.textContent).join(' | '); b.click(); return 'ok'; },
  linha(chave){ const d = faixasDom.get(chave); return d ? d.el : null; },
  valor(sel, v){ const e = document.querySelector(sel); e.value = v; e.dispatchEvent(new Event('change', {bubbles:true})); return 'ok'; },
};
'helpers ok'
"""


def js(cod, janela=None):
    return (janela or app.janela).evaluate_js(cod)


def faixa_tom():
    return next((f for f in n.faixas if f.chave == comum.EXE_TOM), None)


def roteiro():
    m = n.motor
    try:
        time.sleep(6)
        check("janela abriu sem erro de script", js("window.__erros || ''") == "", js("window.__erros || ''"))
        check("helpers injetados", js(HELPERS) == "helpers ok")
        check("transmissao ligou sozinha (config 'ligado')", m.rodando, n.msg)
        check("app nao lista os proprios processos", all(os.getpid() not in f.pids for f in n.faixas))

        # ===== MICROFONE =====
        js("trocarAba('mic', true)")
        time.sleep(0.6)
        js("T.clicar('#predef button[data-db=\"18\"]')")
        check("ganho: atalho +18", esperar(lambda: m.ganho_db == 18), m.ganho_db)
        js("T.giro(30)")
        check("ganho: arrastar o botao giratorio ate 30", esperar(lambda: abs(m.ganho_db - 30) <= 0.5), m.ganho_db)
        time.sleep(0.5)
        js("T.roda('#giro', -100)")
        check("ganho: roda do mouse (+1)", esperar(lambda: abs(m.ganho_db - 31) <= 0.5), m.ganho_db)
        time.sleep(0.5)
        js("T.tecla('ArrowRight', 'ArrowRight')")
        check("ganho: seta do teclado (+0,5)", esperar(lambda: abs(m.ganho_db - 31.5) <= 0.01), m.ganho_db)
        time.sleep(0.5)
        js("T.clicar('#predef button[data-db=\"12\"]')")
        esperar(lambda: m.ganho_db == 12)
        for sel, attr in (("#ch-lim", "limitador"), ("#ch-mudo", "mudo"), ("#ch-comp", "comp"), ("#ch-corte", "corte")):
            antes = getattr(m, attr)
            js(f"T.clicar('{sel}')")
            mudou = esperar(lambda: getattr(m, attr) != antes)
            js(f"T.clicar('{sel}')")
            voltou = esperar(lambda: getattr(m, attr) == antes)
            check(f"chave {sel[4:]}: liga e desliga (cliques seguidos)", mudou and voltou)
        js("T.clicar('#ch-corte'); T.clicar('#ch-corte')")
        time.sleep(1.0)
        check("duplo clique rapido numa chave volta ao estado inicial", m.corte is False, m.corte)
        js("T.clicar('#ch-ia')")
        check("redutor com IA liga", esperar(lambda: m.ia and m._redutor is not None))
        time.sleep(1.0)
        q = n.chamar(n.quadro, "mic")
        check("IA processando o microfone (probabilidade de voz chega na tela)", q.get("voz") is not None, q.get("voz"))
        js("T.clicar('#ch-ia')")
        check("redutor com IA desliga", esperar(lambda: not m.ia))
        js("T.clicar('#ch-chiado')")
        check("tirar chiado liga", esperar(lambda: m.chiado))
        js("T.clicar('#ch-chiado')")
        check("tirar chiado desliga", esperar(lambda: not m.chiado))
        js("T.clicar('#sel-efeito')")
        r = js("T.pop('Robô')")
        check("efeito de voz pela lista (Robô)", r == "ok" and esperar(lambda: m.efeito.tipo == "robo"), r)
        check("lista de efeito mostra o escolhido", esperar(lambda: js("document.querySelector('#sel-efeito .t').textContent") == "Robô"))
        js("T.clicar('#sel-efeito')"); js("T.pop('Nenhum')")
        check("efeito de voz desliga", esperar(lambda: m.efeito.tipo == ""))
        js("T.clicar('#ch-ptt')")
        check("aperte para falar sem tecla: liga e pede a tecla", esperar(lambda: m.ptt) and esperar(lambda: "ESCOLHA A TECLA" in (js("document.querySelector('#st-ptt').textContent") or "")))
        js("T.clicar('#ch-ptt')")
        check("aperte para falar desliga", esperar(lambda: not m.ptt))
        js("T.clicar('#ch-gate')")
        esperar(lambda: m.gate)
        js("T.arrastar('#b-gate', 0.5)")
        check("portao: limiar pela barra (~-42 dB)", esperar(lambda: abs(m.gate_db - (-42.5)) <= 1.5), m.gate_db)
        js("T.clicar('#ch-gate')")
        esperar(lambda: not m.gate)
        js("T.arrastar('#b-eq2', 0.75)")
        check("equalizador: agudos +6 dB pela barra", esperar(lambda: abs(m.eq[2] - 6) <= 1), m.eq)
        time.sleep(0.4)  # uma pessoa nao clica em ZERAR 40 ms depois de soltar a barra
        js("T.clicar('#eq-zerar')")
        check("equalizador: zerar", esperar(lambda: m.eq == [0.0, 0.0, 0.0]), m.eq)
        js("T.clicar('#ch-ret')")
        check("retorno liga (abre a saida do fone)", esperar(lambda: m.monitor and m._retorno is not None))
        js("T.clicar('#ch-ret')")
        check("retorno desliga (fecha a saida do fone)", esperar(lambda: not m.monitor and m._retorno is None))
        js("T.clicar('#teste-voz')")
        check("teste de voz: grava", esperar(lambda: m.teste[0] == "gravando", 2))
        check("teste de voz: botao mostra a contagem", esperar(lambda: "GRAVANDO" in (js("document.querySelector('#st-teste').textContent") or ""), 3))
        check("teste de voz: toca de volta depois de 5 s", esperar(lambda: m.teste[0] == "ouvindo", 7))
        tam = len(m._vozes_retorno[0][0]) if m._vozes_retorno else 0
        check("teste de voz: gravou 5 s", abs(tam - 5 * 48000) < 2000, tam)
        check("teste de voz: termina", esperar(lambda: m.teste[0] == "", 7))
        js("T.clicar('#recarregar')")
        check("atualizar dispositivos mantem a transmissao", esperar(lambda: m.rodando, 5), n.msg)
        js("T.clicar('#forca')")
        check("botao principal: para a transmissao", esperar(lambda: not m.rodando and not n.quer_mic))
        js("T.clicar('#forca')")
        check("botao principal: volta a transmitir", esperar(lambda: m.rodando, 5), n.msg)
        js("T.clicar('#sel-ent')")
        itens = js("document.querySelectorAll('#pop.aberto button').length")
        check("lista de microfones abre com todos os dispositivos", itens == len(n.entradas), f"{itens} de {len(n.entradas)}")
        js(f"T.pop({json.dumps(n.entrada)})")
        check("escolher o mesmo microfone fecha a lista sem mudar nada", esperar(lambda: js("document.querySelector('#pop.aberto') === null")) and m.rodando)
        padrao_antes = sistema.entrada_padrao()
        js("T.clicar('#ch-padrao')")
        check("microfone virtual vira o padrao do Windows", esperar(lambda: (sistema.entrada_padrao() or "").lower() == n.id_cabo_mic.lower(), 5))
        js("T.clicar('#ch-padrao')")
        check("e volta para o microfone padrao anterior", esperar(lambda: sistema.entrada_padrao() == padrao_antes, 5), sistema.entrada_padrao())

        # ===== MIXER =====
        js("trocarAba('mixer', true)")
        check("tom de teste aparece como programa no mixer", esperar(lambda: faixa_tom() is not None and js("T.linha('tom_teste.exe') !== null"), 8))
        f = faixa_tom()
        linha = "T.linha('tom_teste.exe')"
        js(f"T.arrastar({linha}.querySelector('.barra'), 0.3)")
        check("volume do programa pela barra (30%)", esperar(lambda: abs(f.volume() - 0.3) <= 0.02), round(f.volume(), 3))
        js(f"T.arrastar({linha}.querySelector('.barra'), 1.0)")
        esperar(lambda: f.volume() > 0.98)
        js(f"T.clicar({linha}.querySelector('.mu'))")
        check("mudo do programa", esperar(lambda: f.mudo()))
        js(f"T.clicar({linha}.querySelector('.mu'))")
        esperar(lambda: not f.mudo())
        id_steam = next(i for i, nm in n.todas_saidas if STEAM in nm)
        pid = next(iter(f.pids))
        js(f"T.clicar({linha}.querySelector('.sel'))")
        r = js("T.pop('Steam Streaming')")
        check("saida do programa: escolher outro dispositivo", r == "ok" and esperar(lambda: n.roteador.obter(pid) == id_steam.lower(), 4), r)
        js(f"T.clicar({linha}.querySelector('.sel'))")
        js("T.pop('Padrão do Windows')")
        check("saida do programa: voltar ao padrao", esperar(lambda: n.roteador.obter(pid) == "", 4))
        js(f"T.clicar({linha}.querySelector('.cp'))")
        r = js("T.pop('Também em: Alto-falantes (Steam')")
        check("copia para segunda saida: liga", r == "ok" and esperar(lambda: any(d.ativo for d in n.dups.get('tom_teste.exe', [])), 5), r)
        check("copia: captura o som do programa", esperar(lambda: any(d.pico > 0.1 for d in n.dups.get('tom_teste.exe', [])), 3))
        js(f"T.clicar({linha}.querySelector('.cp'))")
        js("T.pop('Não copiar')")
        check("copia: desliga", esperar(lambda: 'tom_teste.exe' not in n.dups, 4))
        js(f"T.clicar({linha}.querySelector('.oc'))")
        check("ocultar programa", esperar(lambda: "tom_teste.exe" in n.cfg["prog_ocultos"] and js("T.linha('tom_teste.exe') === null")))
        js("T.clicar('#ver-ocultos')")
        check("mostrar ocultos", esperar(lambda: js("T.linha('tom_teste.exe') !== null && T.linha('tom_teste.exe').classList.contains('escondida')")))
        js(f"T.clicar({linha}.querySelector('.oc'))")
        check("desocultar programa", esperar(lambda: "tom_teste.exe" not in n.cfg["prog_ocultos"]))
        js("T.clicar('#ver-ocultos')")
        js("T.clicar('#filtro')")
        ativos = sum(1 for x in n.faixas if x.ativo and x.chave not in n.cfg["prog_ocultos"])
        check("filtro 'so tocando'", esperar(lambda: js("document.querySelectorAll('#faixas .faixa:not(.saindo)').length") == ativos), ativos)
        js("T.clicar('#filtro')")
        atual = n.saida_pc
        js("T.clicar('#saidas .disp.atual')")
        time.sleep(0.6)
        check("clicar na saida atual nao muda nada", n.saida_pc == atual)
        js("T.clicar('#editar-saidas')")
        sel_inp = f"#editor-saidas input[placeholder*=\"{STEAM}\"]"
        js(f"T.valor('{sel_inp}', 'Steam teste')")
        check("apelido de saida", esperar(lambda: (n.cfg['disp'].get(id_steam) or {}).get('nome') == 'Steam teste' and any(nm == 'Steam teste' for _, nm in n.saidas_pc)))
        js(f"T.valor('{sel_inp}', '')")
        esperar(lambda: id_steam not in n.cfg["disp"])
        js(f"T.clicar(document.querySelector('{sel_inp}').previousElementSibling)")
        check("ocultar saida", esperar(lambda: all(i != id_steam for i, _ in n.saidas_pc)))
        time.sleep(0.5)
        js(f"T.clicar(document.querySelector('{sel_inp}').previousElementSibling)")
        check("mostrar saida de novo", esperar(lambda: any(i == id_steam for i, _ in n.saidas_pc)))
        js("T.clicar('#editar-saidas')")
        if n.mestre:
            orig = n.mestre.volume()
            js("T.arrastar('#b-mestre', 0.5)")
            check("volume geral pela barra", esperar(lambda: abs(n.mestre.volume() - 0.5) <= 0.02), round(n.mestre.volume(), 3))
            n.chamar(n.ac_mestre, "vol", orig)
            check("volume geral restaurado", esperar(lambda: abs(n.mestre.volume() - orig) <= 0.01))
        js("T.clicar('#ch-teto')")
        esperar(lambda: n.nivelador.ligado)
        js("T.arrastar('#b-teto', 0.5)")
        check("teto de volume (-20 dB) abaixa o tom alto", esperar(lambda: abs(f.volume() - 0.2) <= 0.05, 3), round(f.volume(), 3))
        check("teto aparece na linha do programa", esperar(lambda: "TETO" in (js(f"{linha}.querySelector('.nm small').textContent") or ""), 3))
        js("T.clicar('#ch-teto')")
        check("teto desligado devolve o volume", esperar(lambda: f.volume() > 0.98, 3), round(f.volume(), 3))
        js("T.clicar('#sel-fonte')")
        itens = js("[...document.querySelectorAll('#pop button')].map(b => b.textContent).join('|')") or ""
        js("fecharPop()")
        check("abaixar: lista de quem fala traz os programas abertos", "Python" in itens, itens[:120])
        n.chamar(n.ac_abaixar, "fonte", comum.EXE_TOM)  # "Python" pode ser outro programa seu: escolhe pelo identificador
        check("abaixar: quem fala aparece na tela", esperar(lambda: js("document.querySelector('#sel-fonte .t').textContent") == f.nome))
        js("T.arrastar('#b-abaixar', 0.5)")
        check("abaixar: quanto, pela barra (~-16 dB)", esperar(lambda: abs(n.cfg["abaixar"].get("db", 0) + 16.5) <= 1.5), n.cfg["abaixar"].get("db"))
        js("T.clicar('#ch-abaixar')")
        check("abaixar ao falarem liga", esperar(lambda: n.nivelador.abaixar))
        check("tela mostra que alguem esta falando (o tom toca sem parar)", esperar(lambda: "FALANDO" in (js("document.querySelector('#st-abaixar').textContent") or ""), 3))
        js("T.clicar('#ch-abaixar')")
        check("abaixar ao falarem desliga", esperar(lambda: not n.nivelador.abaixar))
        n.chamar(n.ac_abaixar, "fonte", "discord.exe")
        js("T.valor('#perfil-nome', 'Teste UI'); T.clicar('#perfil-salvar')")
        check("salvar perfil", esperar(lambda: any(p["nome"] == "Teste UI" for p in n.cfg["perfis"])))
        check("perfil aparece na tela", esperar(lambda: js("[...document.querySelectorAll('#perfis .perfil')].some(p => p.textContent.includes('Teste UI'))")))
        js("T.clicar([...document.querySelectorAll('#perfis .perfil')].find(p => p.textContent.includes('Teste UI')).firstChild)")
        check("aplicar perfil", esperar(lambda: "aplicado" in n.msg), n.msg)
        js("T.clicar([...document.querySelectorAll('#perfis .perfil')].find(p => p.textContent.includes('Teste UI')).children[1])")
        itens = js("[...document.querySelectorAll('#pop button')].map(b => b.textContent).join('|')") or ""
        js("fecharPop()")
        check("perfil automatico: o raio lista os programas", "Sem automático" in itens and "Quando abrir: Python" in itens, itens[:120])
        k = next(i for i, p in enumerate(n.cfg["perfis"]) if p["nome"] == "Teste UI")
        n.chamar(n.ac_perfil, "auto", [k, comum.EXE_TOM])
        check("perfil automatico: o programa aparece no perfil", esperar(lambda: "Python" in (js("[...document.querySelectorAll('#perfis .perfil')].find(p => p.textContent.includes('Teste UI')).firstChild.textContent") or "")))
        check("perfil automatico entra (o programa ja esta aberto)", esperar(lambda: n._auto is not None, 5))
        check("perfil ativo aparece destacado", esperar(lambda: js("!!document.querySelector('#perfis .perfil.ativo')"), 3))
        js("T.clicar([...document.querySelectorAll('#perfis .perfil')].find(p => p.textContent.includes('Teste UI')).lastChild)")
        check("apagar perfil", esperar(lambda: not any(p["nome"] == "Teste UI" for p in n.cfg["perfis"])))

        # ===== SONS =====
        js("trocarAba('sons', true)")
        n.chamar(n.ac_som_adicionar, [str(efeito)])
        check("efeito aparece na grade", esperar(lambda: js("document.querySelectorAll('#pads .pad').length") == 1))
        js("T.clicar('#pads .pad .toca')")
        check("clicar no efeito toca no microfone", esperar(lambda: m.sons_tocando > 0, 2))
        js("T.clicar('#pads .pad .eng')")
        check("engrenagem abre o editor", esperar(lambda: js("document.querySelector('#editor-som').classList.contains('ver')")))
        sid = n.cfg["sons"][0]["id"]
        js("T.valor('#som-nome', 'Buzina')")
        check("renomear efeito", esperar(lambda: n.cfg["sons"][0]["nome"] == "Buzina"))
        js("T.arrastar('#b-som', 0.5)")
        check("volume do efeito", esperar(lambda: abs(n.cfg["sons"][0]["vol"] - 0.75) <= 0.05), n.cfg["sons"][0]["vol"])
        js("T.clicar('#som-tecla'); T.tecla('KeyJ', 'j', {ctrlKey:true, altKey:true})")
        check("atalho do efeito (Ctrl+Alt+J)", esperar(lambda: n.cfg["sons"][0]["atalho"] == "Ctrl+Alt+J"))
        time.sleep(0.5)
        check("atalho do efeito registrado no Windows", "som:" + sid not in n.atalhos.falhas, n.atalhos.falhas)
        js("T.clicar('#som-parar')")
        check("parar todos os efeitos", esperar(lambda: m.sons_tocando == 0))
        js("T.clicar('#som-remover')")
        check("remover efeito", esperar(lambda: not n.cfg["sons"]))

        # ===== AJUSTES =====
        js("trocarAba('ajustes', true)")
        time.sleep(0.6)
        js("T.clicar(document.querySelectorAll('#atalhos .tecla')[0]); T.tecla('KeyK', 'k', {ctrlKey:true, altKey:true})")
        check("capturar atalho novo (mudo = Ctrl+Alt+K)", esperar(lambda: n.cfg["atalhos"]["mudo"] == "Ctrl+Alt+K"))
        time.sleep(0.5)
        js("T.clicar(document.querySelectorAll('#atalhos .tecla')[0]); T.tecla('KeyM', 'm', {ctrlKey:true, altKey:true})")
        check("voltar o atalho de mudo para Ctrl+Alt+M", esperar(lambda: n.cfg["atalhos"]["mudo"] == "Ctrl+Alt+M"))
        js("T.clicar(document.querySelectorAll('#atalhos .tecla')[0]); T.tecla('KeyQ', 'q', {})")
        time.sleep(0.4)
        check("tecla sem Ctrl/Alt/Shift e recusada", n.cfg["atalhos"]["mudo"] == "Ctrl+Alt+M")
        js("T.tecla('Escape', 'Escape', {})")
        time.sleep(1.0)
        check("atalhos padrao registrados no Windows (com alternativa se ocupado)", not n.atalhos.falhas, n.atalhos.falhas)
        efetivo = n.atalhos.efetivos.get("mudo", "")
        print("     atalho de mudo valendo:", efetivo, flush=True)
        if efetivo != "Ctrl+Alt+M":
            check("tela avisa que o atalho padrao esta ocupado", esperar(lambda: "já é usado" in (js("document.querySelector('#atalhos .atalho small') && document.querySelector('#atalhos .atalho small').textContent") or "")))
        antes_mudo = m.mudo
        shift = "Shift" in efetivo
        vk_tecla = 0x4D if efetivo.endswith("+M") else 0x79  # M ou F10
        teclas = ((0x11, 0), (0x12, 0)) + (((0x10, 0),) if shift else ()) + ((vk_tecla, 0), (vk_tecla, 2)) + (((0x10, 2),) if shift else ()) + ((0x12, 2), (0x11, 2))
        for vk, fl in teclas:
            u.keybd_event(vk, 0, fl, 0)
        real = esperar(lambda: m.mudo != antes_mudo, 1.5)
        if real:
            for vk, fl in teclas:
                u.keybd_event(vk, 0, fl, 0)
            esperar(lambda: m.mudo == antes_mudo, 1.5)
        check(f"atalho global {efetivo} apertado de verdade muta", real, "teclas simuladas podem ser bloqueadas neste ambiente" if not real else "")
        # mesma mensagem que o Windows manda quando o atalho e apertado
        k = ctypes.windll.user32
        k.PostThreadMessageW(n.atalhos._tid, 0x0312, 1, 0)
        via_msg = esperar(lambda: m.mudo != antes_mudo, 1.5)
        k.PostThreadMessageW(n.atalhos._tid, 0x0312, 1, 0)
        esperar(lambda: m.mudo == antes_mudo, 1.5)
        check("atalho global: mensagem do Windows chega e muta/desmuta", via_msg)
        inicio_antes = sistema.inicia_com_windows()
        js("T.clicar('#ch-inicio')")
        check("iniciar com o Windows: grava o comando certo", esperar(lambda: sistema.inicia_com_windows() != inicio_antes))
        if sistema.inicia_com_windows():
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as kk:
                check("comando de inicio abre escondido na bandeja", winreg.QueryValueEx(kk, "AmplificadorMic")[0] == sistema.comando_inicio())
        js("T.clicar('#ch-inicio')")
        check("iniciar com o Windows: volta ao que era", esperar(lambda: sistema.inicia_com_windows() == inicio_antes))
        js("T.clicar('#ch-auto')")
        check("desligar atualizacao automatica", esperar(lambda: n.cfg.get("auto_atualizar") is False))
        js("T.clicar('#ch-auto')")
        esperar(lambda: n.cfg.get("auto_atualizar") is True)
        vis = sistema.icone_visivel(sys.executable)
        if vis is None:
            check("icone sempre visivel: sem registro -> opcao travada com explicacao", js("document.querySelector('#ch-icone').classList.contains('travada') && document.querySelector('#nota-icone').style.display === ''"))
        else:
            js("T.clicar('#ch-icone')")
            check("icone sempre visivel: alterna", esperar(lambda: sistema.icone_visivel(sys.executable) == (not vis)))
            time.sleep(0.6)  # ritmo de uma pessoa clicando
            js("T.clicar('#ch-icone')")
            check("icone sempre visivel: volta", esperar(lambda: sistema.icone_visivel(sys.executable) == vis))
        js("T.clicar('#atu-bt')")
        check("procurar atualizacao responde", esperar(lambda: bool(n.atualizacao["status"]), 15), n.atualizacao["status"])
        check("texto de status de atualizacao sem HTML injetado", js("document.querySelector('#atu-txt').children.length") == 1)
        js("T.clicar('#ch-clipe')")
        check("clipes: guardar os ultimos 30 s liga", esperar(lambda: n.gravador is not None and n.gravador.ativo, 3))
        check("clipes: tela mostra o atalho de salvar", esperar(lambda: "Ctrl+Alt" in (js("document.querySelector('#st-clipe').textContent") or ""), 3))
        time.sleep(1.5)
        r = n.chamar(n.disparar_atalho, "salvar_clipe")
        check("clipes: o atalho salva o arquivo", n.ultimo_clipe and os.path.exists(n.ultimo_clipe), r)
        js("trocarAba('sons', true)")
        check("clipes: aba sons mostra o ultimo", esperar(lambda: os.path.basename(n.ultimo_clipe) in (js("document.querySelector('#clipe-txt').textContent") or "")))
        js("T.clicar('#clipe-add')")
        check("clipes: o ultimo vira efeito do soundboard", esperar(lambda: any(s["caminho"] == n.ultimo_clipe for s in n.cfg["sons"])))
        sid = next(s["id"] for s in n.cfg["sons"] if s["caminho"] == n.ultimo_clipe)
        n.chamar(n.ac_som_editar, sid, "remover", 0)
        js("trocarAba('ajustes', true)")
        js("T.clicar('#ch-clipe')")
        check("clipes: desliga e para de guardar", esperar(lambda: n.gravador is None, 3))
        js("T.clicar('#diag-bt')")
        check("diagnostico pelo botao gera o arquivo", esperar(lambda: any(tmp.glob("AMP-MIX diagn*")), 5))
        n.chamar(n.definir_novidades, "9.9", "• primeira novidade\n• segunda novidade")
        check("novidades da versao aparecem no topo", esperar(lambda: js("document.body.classList.contains('notas') && document.querySelector('#notas-txt').textContent.includes('segunda novidade')")))
        js("T.clicar('#notas-x')")
        check("novidades fecham no X", esperar(lambda: n.novidades is None and js("!document.body.classList.contains('notas')")))

        # ===== MINI-MIXER E BANDEJA =====
        app.bandeja()  # o clique no icone da bandeja chama o item padrao
        check("clique no icone abre o mini-mixer", esperar(lambda: n.mini_visivel and u.IsWindowVisible(c_void_p(a.App._hwnd_janela(a.TITULO_MINI))), 3))
        time.sleep(2)
        check("mini-mixer lista saidas e volumes", (js("document.querySelectorAll('.linha').length", app.mini) or 0) >= 2 and (js("document.querySelectorAll('.disp').length", app.mini) or 0) >= 2)
        antes_mudo = m.mudo
        js("document.querySelector('#mic').click()", app.mini)
        check("mini-mixer: botao do microfone muta", esperar(lambda: m.mudo != antes_mudo))
        js("document.querySelector('#mic').click()", app.mini)
        esperar(lambda: m.mudo == antes_mudo)
        js("Element.prototype.setPointerCapture=function(){}; (function(){const b=linhas.get('tom_teste.exe').barra, r=b.getBoundingClientRect(), o={bubbles:true,clientX:r.left+r.width*0.4,clientY:r.top+r.height/2,pointerId:7,buttons:1}; b.dispatchEvent(new PointerEvent('pointerdown',o)); b.dispatchEvent(new PointerEvent('pointerup',Object.assign({},o,{buttons:0})));})()", app.mini)
        check("mini-mixer: volume do programa", esperar(lambda: abs(f.volume() - 0.4) <= 0.03), round(f.volume(), 3))
        n.chamar(n.ac_faixa_volume, "tom_teste.exe", 1.0)
        check("com o mini-mixer na frente, a janela principal anima menos", esperar(lambda: economia_real() == 1, 2), economia_real())
        u.SetForegroundWindow(c_void_p(a.App._hwnd_janela(a.TITULO)))  # outra janela ganha o foco, como um clique fora
        check("mini-mixer fecha ao perder o foco", esperar(lambda: not n.mini_visivel, 2))
        check("janela principal na frente: anima normal", esperar(lambda: economia_real() == 0, 2), economia_real())
        ponte = a.Api(n)
        ponte._app = app
        check("tela recebe o nivel de economia", ponte.quadro("mic").get("eco") == 0)

        # roda do mouse em cima do icone da bandeja: volume geral
        roda = app.roda
        a._pixels_reais()  # o retangulo do icone vem em pixels reais: o cursor do teste tambem
        antes_pos = wintypes.POINT(); u.GetCursorPos(ctypes.byref(antes_pos))
        ret = roda._retangulo() if roda else None
        altura = u.GetSystemMetrics(1)
        if ret is not None and ret.top >= altura - 4:  # barra que se esconde sozinha: um movimento ate a borda a mostra
            u.SetCursorPos((ret.left + ret.right) // 2, altura - 40)
            for _ in range(10):
                u.mouse_event(0x0001, 0, 8, 0, 0); time.sleep(0.03)
            time.sleep(1.2)
            roda._ret = (0.0, None)
            ret = roda._retangulo()
        if ret is None or ret.right - ret.left < 4 or ret.bottom > altura + 2:
            u.SetCursorPos(antes_pos.x, antes_pos.y)
            check("(icone da bandeja escondido: teste da roda pulado)", True)
        else:
            vol0 = n.mestre.volume()
            u.SetCursorPos((ret.left + ret.right) // 2, (ret.top + ret.bottom) // 2)
            esperar(lambda: roda._tid not in (None, -1), 2)  # o vigia liga o gancho sozinho
            time.sleep(0.2)
            sobe = 120 if vol0 < 0.9 else -120
            u.mouse_event(0x0800, 0, 0, sobe, 0)  # MOUSEEVENTF_WHEEL
            mudou = esperar(lambda: abs(n.mestre.volume() - (vol0 + 0.02 * sobe / 120)) < 0.006, 3)
            u.mouse_event(0x0800, 0, 0, -sobe, 0)
            voltou = esperar(lambda: abs(n.mestre.volume() - vol0) < 0.006, 3)
            u.SetCursorPos(antes_pos.x, antes_pos.y)
            check("roda do mouse no icone muda o volume geral (2% por clique)", mudou and voltou, f"{vol0:.2f} -> {n.mestre.volume():.2f}")
        itens = list(app._menu())
        check("menu da bandeja monta sem erro", len(itens) >= 8, len(itens))
        for it in itens:
            try:
                it.checked
            except Exception as ex:
                check("menu da bandeja: estado dos itens", False, ex)
                break

        # ===== JANELA: fechar para a bandeja e reabrir pela segunda copia =====
        hw = c_void_p(a.App._hwnd_janela(a.TITULO))  # a janela de verdade (nao a auxiliar de mesmo titulo)
        app._ao_fechar()
        check("X esconde na bandeja (nao fecha)", esperar(lambda: not u.IsWindowVisible(hw) and n.oculto))
        p = subprocess.Popen([sys.executable, os.path.join(PROJ, "amplificador.py")])
        check("abrir o app de novo traz a janela de volta", esperar(lambda: u.IsWindowVisible(hw) and not n.oculto, 8))
        check("a segunda copia fecha sozinha", esperar(lambda: p.poll() is not None, 8), p.poll())
        n.chamar(n.sincronizar)
        check("configuracao salva no disco", json.loads(a.ARQ_CONFIG.read_text(encoding="utf-8")).get("voz", {}).get("ia") is False)
        check("sem erros de script no fim", js("window.__erros || ''") == "", js("window.__erros || ''"))
    except Exception:
        check("roteiro terminou sem excecao", False, traceback.format_exc()[-600:])
    finally:
        try:
            if TOM is not None:
                n.roteador.definir(TOM.pid, None)  # o tom volta a seguir o padrao
        except Exception:
            pass
        comum.parar_tons()
        foto.restaurar()  # antes de fechar a janela: depois disso o processo termina
        difs = foto.diferencas()
        check("Windows igual ao de antes do teste (padroes, volume, inicio, icones)", not difs, difs)
        codigo = comum.resumo()
        try:
            app.sair()
        except Exception:
            pass
        time.sleep(1)
        os._exit(codigo)


fio = threading.Thread(target=roteiro, daemon=True)
fio.start()
app.rodar()
fio.join(30)  # o roteiro termina o processo com o codigo certo (0 = tudo passou)
