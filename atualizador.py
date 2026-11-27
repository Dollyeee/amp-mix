"""Atualizacao automatica pelo GitHub Releases.

O app consulta a ultima versao publicada, baixa o novo executavel para o lado
do atual (AmplificadorMic.novo.exe) conferindo tamanho e SHA-256, e a troca
acontece na proxima abertura: o executavel em uso e renomeado (o Windows
permite renomear um programa aberto), o novo assume o nome e e reaberto.
So funciona na versao empacotada (.exe).
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

REPO = "Dollyeee/amp-mix"  # antes "amp-mic": o GitHub redireciona o nome antigo
API = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGINA = f"https://github.com/{REPO}/releases/latest"
NOME_EXE = "AmplificadorMic.exe"
AGENTE = "AMP-MIC-atualizador"


def empacotado():
    return bool(getattr(sys, "frozen", False))


def _caminhos():
    exe = os.path.abspath(sys.executable)
    base = os.path.splitext(exe)[0]
    return exe, base + ".novo.exe", base + ".novo.json", base + ".antigo.exe"


def versao_tupla(texto):
    return tuple(int(n) for n in re.findall(r"\d+", str(texto))[:4])


def mais_nova(candidata, atual):
    return versao_tupla(candidata) > versao_tupla(atual)


def consultar():
    """Ultima versao publicada: {versao, url, tamanho, sha256, notas} (levanta erro de rede)."""
    pedido = urllib.request.Request(API, headers={"User-Agent": AGENTE, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(pedido, timeout=15) as r:
        dados = json.loads(r.read().decode("utf-8"))
    arquivo = next((a for a in dados.get("assets", []) if a.get("name") == NOME_EXE), None)
    if not arquivo:
        raise RuntimeError("a versão publicada não tem o executável")
    resumo = str(arquivo.get("digest") or "")
    return {
        "versao": str(dados.get("tag_name", "")).lstrip("vV"),
        "url": arquivo["browser_download_url"],
        "tamanho": int(arquivo.get("size") or 0),
        "sha256": resumo.split(":", 1)[1].lower() if resumo.startswith("sha256:") else "",
        "notas": str(dados.get("body") or "")[:600],
    }


def notas_da_versao(versao):
    """Texto que acompanha a versao publicada (o que mudou), ou '' se nao houver."""
    url = f"https://api.github.com/repos/{REPO}/releases/tags/v{versao}"
    pedido = urllib.request.Request(url, headers={"User-Agent": AGENTE, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(pedido, timeout=15) as r:
        dados = json.loads(r.read().decode("utf-8"))
    return str(dados.get("body") or "").strip()[:2000]


def _sha256(caminho):
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def pendente():
    """Versao ja baixada esperando a troca (ou None)."""
    _, novo, ficha, _ = _caminhos()
    try:
        with open(ficha, encoding="utf-8") as f:
            dados = json.load(f)
        if os.path.getsize(novo) == dados["tamanho"]:
            return dados["versao"]
    except Exception:
        pass
    return None


def baixar(info, progresso=None):
    """Baixa o executavel novo e confere tamanho e SHA-256. Levanta erro se algo nao bater."""
    if not empacotado():
        raise RuntimeError("a atualização automática só funciona no executável")
    _, novo, ficha, _ = _caminhos()
    parcial = novo + ".baixando"
    pedido = urllib.request.Request(info["url"], headers={"User-Agent": AGENTE})
    h, total = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(pedido, timeout=30) as r, open(parcial, "wb") as f:
            for bloco in iter(lambda: r.read(1 << 18), b""):
                f.write(bloco)
                h.update(bloco)
                total += len(bloco)
                if progresso and info["tamanho"]:
                    progresso(total / info["tamanho"])
        if info["tamanho"] and total != info["tamanho"]:
            raise RuntimeError("o download veio incompleto")
        if info["sha256"] and h.hexdigest() != info["sha256"]:
            raise RuntimeError("o arquivo baixado não confere com o publicado")
        os.replace(parcial, novo)
        with open(ficha, "w", encoding="utf-8") as f:
            json.dump({"versao": info["versao"], "tamanho": total, "sha256": h.hexdigest()}, f)
    finally:
        if os.path.exists(parcial):
            try:
                os.remove(parcial)
            except OSError:
                pass


def reabrir(args=None, esperar_pid=None):
    """Abre o executavel de novo, sem herdar a pasta temporaria desta copia."""
    exe = _caminhos()[0]
    ambiente = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    linha = [exe] + [a for a in (args if args is not None else sys.argv[1:]) if not a.startswith("--esperar=")]
    if esperar_pid:
        linha.append(f"--esperar={esperar_pid}")
    subprocess.Popen(linha, env=ambiente, close_fds=True,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def esperar_processo(pid, limite=15.0):
    """Espera outro processo terminar (usado ao reiniciar para atualizar)."""
    import ctypes

    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    alca = k.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if alca:
        k.WaitForSingleObject(ctypes.c_void_p(alca), int(limite * 1000))
        k.CloseHandle(ctypes.c_void_p(alca))
        time.sleep(0.4)  # o processo "pai" do PyInstaller termina logo depois


def aplicar_pendente():
    """Na abertura: se ha uma versao baixada, troca os arquivos e reabre. True = saia agora."""
    if not empacotado():
        return False
    exe, novo, ficha, antigo = _caminhos()
    try:  # sobra da troca anterior
        if os.path.exists(antigo):
            os.remove(antigo)
    except OSError:
        pass
    try:
        with open(ficha, encoding="utf-8") as f:
            dados = json.load(f)
    except Exception:
        return False
    if os.path.exists(antigo):
        return False  # outra copia antiga ainda esta aberta: troca na proxima abertura
    try:
        if not os.path.exists(novo) or _sha256(novo) != dados["sha256"]:
            raise RuntimeError("arquivo baixado corrompido")
        os.rename(exe, antigo)
        try:
            os.rename(novo, exe)
        except OSError:
            os.rename(antigo, exe)  # desfaz
            raise
        os.remove(ficha)
        reabrir(esperar_pid=os.getpid())
        return True
    except Exception:
        for sobra in (novo, ficha):  # descarta o download ruim; baixa de novo depois
            try:
                os.remove(sobra)
            except OSError:
                pass
        return False
