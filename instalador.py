"""Instalador (e desinstalador) do AMP//MIX.

Uso:
    Instalar AMP-MIX.exe                      janela de instalacao
    Instalar AMP-MIX.exe --silencioso         instala com os padroes, sem janela (saida 0/1)
    Instalar AMP-MIX.exe --teste-seco <pasta> so copia o programa para <pasta> e registra
                                              no log o que FARIA (nada de registro, atalhos,
                                              UAC ou downloads). Com --janela mostra a janela.
    Desinstalar AMP-MIC.exe --desinstalar     janela de desinstalacao (aceita --silencioso)

O driver VB-CABLE nao vai dentro do instalador (a licenca nao permite redistribuir):
ele e baixado do site oficial na hora, e a assinatura digital e conferida antes de rodar.
"""

import ctypes
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import winreg
import zipfile
from ctypes import wintypes

import comtypes

import sistema

# --- identidade ---------------------------------------------------------------
NOME_APP = "AMP//MIX"
NOME_PASTA = "AMP-MIC"
NOME_EXE = "AmplificadorMic.exe"
NOME_DESINSTALADOR = "Desinstalar AMP-MIC.exe"
NOME_ATALHO = "AMP-MIX.lnk"
ATALHOS_ANTIGOS = ("AMP-MIC.lnk",)  # nome anterior do app: apagados ao instalar e desinstalar
EDITOR = "AMP//MIX"
DESCRICAO_ATALHO = "AMP//MIX - microfone, mixer e soundboard"

CHAVE_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NOME_RUN = "AmplificadorMic"
CHAVE_DESINSTALAR = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AMP-MIC"

# --- VB-CABLE / WebView2 --------------------------------------------------------
URL_VBCABLE = "https://vb-audio.com/Cable/"
RE_VBCABLE = re.compile(
    r"https://download\.vb-audio\.com/Download_CABLE/VBCABLE_Driver_Pack(\d+)\.zip", re.I
)
SETUP_VBCABLE = "VBCABLE_Setup_x64.exe"
ASSINANTES_VBCABLE = ("BUREL VINCENT", "VB-Audio")
CHAVE_VBCABLE = r"Microsoft\Windows\CurrentVersion\Uninstall\VB:VBCABLE {87459874-1236-4469}"
CHAVE_MMDEVICES = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"
PROP_INTERFACE = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"
AVISO_VBCABLE = (
    "A parte do microfone precisa do VB-CABLE: baixe e instale em vb-audio.com/Cable "
    "(o resto do AMP//MIX funciona sem ele)."
)

URL_WEBVIEW2 = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
GUID_WEBVIEW2 = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
ASSINANTES_MICROSOFT = ("CN=Microsoft Corporation",)

AGENTE = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
SEM_JANELA = 0x08000000  # CREATE_NO_WINDOW

CONGELADO = bool(getattr(sys, "frozen", False))
PASTA_RECURSOS = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


# ==============================================================================
# Utilidades
# ==============================================================================
def _ambiente_limpo(extra=None):
    """Ambiente para processos filhos, sem os rastros que o PyInstaller deixa."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith("_PYI_")
        and k.upper() not in ("_MEIPASS2", "TCL_LIBRARY", "TK_LIBRARY", "PSMODULEPATH")
    }
    if extra:
        env.update(extra)
    return env


def _rodar(args, timeout=60, extra_env=None):
    """Roda um programa de linha de comando escondido; devolve (codigo, saida)."""
    try:
        p = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            creationflags=SEM_JANELA,
            env=_ambiente_limpo(extra_env),
        )
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as erro:
        return -1, str(erro)


def _sistema32(nome):
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", nome)


def _powershell(script, extra_env=None, timeout=120):
    exe = _sistema32(r"WindowsPowerShell\v1.0\powershell.exe")
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script
    return _rodar(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        timeout=timeout,
        extra_env=extra_env,
    )


def _pasta_conhecida(guid):
    """SHGetKnownFolderPath: respeita pastas redirecionadas (OneDrive etc.)."""
    ponteiro = ctypes.c_wchar_p()
    try:
        funcao = ctypes.windll.shell32.SHGetKnownFolderPath
        funcao.argtypes = [ctypes.POINTER(comtypes.GUID), wintypes.DWORD, wintypes.HANDLE,
                           ctypes.POINTER(ctypes.c_wchar_p)]
        funcao.restype = ctypes.c_long
        if funcao(ctypes.byref(comtypes.GUID(guid)), 0, None, ctypes.byref(ponteiro)) != 0:
            return None
        return ponteiro.value
    except Exception:
        return None
    finally:
        if ponteiro:
            ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(ponteiro, ctypes.c_void_p))


def pasta_instalacao():
    base = os.environ.get("LOCALAPPDATA") or _pasta_conhecida(
        "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}"
    ) or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "Programs", NOME_PASTA)


def pasta_config():
    base = os.environ.get("APPDATA") or _pasta_conhecida(
        "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}"
    ) or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(base, "AmplificadorMic")


def pasta_area_de_trabalho():
    return _pasta_conhecida("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}") or os.path.join(
        os.path.expanduser("~"), "Desktop"
    )


def pasta_menu_iniciar():
    caminho = _pasta_conhecida("{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}")
    if caminho:
        return caminho
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs")


class Relator:
    """Recebe o andamento. Esta versao grava em arquivo e/ou no console."""

    def __init__(self, arquivo=None, console=True):
        self.arquivo = arquivo
        self.console = console and sys.stdout is not None
        self.avisos = 0
        if arquivo:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(arquivo)), exist_ok=True)
                with open(arquivo, "w", encoding="utf-8") as f:
                    f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  " + NOME_APP + "\n")
            except OSError:
                self.arquivo = None

    def log(self, texto, nivel="info"):
        if nivel in ("aviso", "erro"):
            self.avisos += 1
        marca = {"ok": "[ok]   ", "aviso": "[aviso]", "erro": "[ERRO] ", "seco": "[faria]"}.get(
            nivel, "       "
        )
        linha = f"{marca} {texto}"
        if self.arquivo:
            try:
                with open(self.arquivo, "a", encoding="utf-8") as f:
                    f.write(linha + "\n")
            except OSError:
                pass
        if self.console:
            try:
                print(linha, flush=True)
            except Exception:
                pass

    def prog(self, fracao):
        pass

    def status(self, texto):
        pass


# ==============================================================================
# Programa em execucao
# ==============================================================================
def app_em_execucao():
    _, saida = _rodar([_sistema32("tasklist.exe"), "/FI", f"IMAGENAME eq {NOME_EXE}", "/FO", "CSV", "/NH"])
    return NOME_EXE.lower() in saida.lower()


def fechar_app(r):
    """Fecha o AMP//MIX se estiver aberto. Devolve True se nao sobrou nada rodando."""
    if not app_em_execucao():
        return True
    r.log(f"O {NOME_APP} está aberto: fechando para continuar...")
    taskkill = _sistema32("taskkill.exe")
    _rodar([taskkill, "/IM", NOME_EXE, "/T"], timeout=15)  # pede com educacao
    for _ in range(6):
        time.sleep(0.5)
        if not app_em_execucao():
            break
    else:
        _rodar([taskkill, "/IM", NOME_EXE, "/T", "/F"], timeout=15)
    for _ in range(20):
        if not app_em_execucao():
            r.log(f"{NOME_APP} fechado.", "ok")
            return True
        time.sleep(0.5)
    r.log(f"Não consegui fechar o {NOME_APP}. Feche-o pela bandeja (Sair) e tente de novo.", "erro")
    return False


def abrir_app(exe):
    try:
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    except Exception:
        pass
    subprocess.Popen(
        [exe],
        cwd=os.path.dirname(exe),
        env=_ambiente_limpo(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        close_fds=True,
    )


# ==============================================================================
# Atalhos (.lnk)
# ==============================================================================
def criar_atalho(caminho_lnk, alvo, argumentos="", descricao=DESCRICAO_ATALHO):
    """Cria um .lnk. Usa COM direto (unicode de ponta a ponta: acentos e espacos ok)."""
    os.makedirs(os.path.dirname(caminho_lnk), exist_ok=True)
    try:
        from comtypes.persist import IPersistFile
        from comtypes.shelllink import IShellLinkW, ShellLink

        elo = comtypes.CoCreateInstance(ShellLink._reg_clsid_, IShellLinkW, comtypes.CLSCTX_INPROC_SERVER)
        elo.SetPath(alvo)
        elo.SetArguments(argumentos)
        elo.SetWorkingDirectory(os.path.dirname(alvo))
        elo.SetIconLocation(alvo, 0)
        elo.SetDescription(descricao)
        elo.QueryInterface(IPersistFile).Save(caminho_lnk, True)
    except Exception:
        # plano B: WScript.Shell pelo PowerShell; caminhos vao por variavel de ambiente
        codigo, saida = _powershell(
            "$a=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AMPMIC_LNK);"
            "$a.TargetPath=$env:AMPMIC_ALVO;$a.Arguments=$env:AMPMIC_ARGS;"
            "$a.WorkingDirectory=$env:AMPMIC_DIR;$a.IconLocation=$env:AMPMIC_ALVO+',0';"
            "$a.Description=$env:AMPMIC_DESC;$a.Save()",
            {
                "AMPMIC_LNK": caminho_lnk,
                "AMPMIC_ALVO": alvo,
                "AMPMIC_ARGS": argumentos,
                "AMPMIC_DIR": os.path.dirname(alvo),
                "AMPMIC_DESC": descricao,
            },
        )
        if codigo != 0 or not os.path.isfile(caminho_lnk):
            raise OSError(f"não foi possível criar o atalho ({saida.strip()[:200]})")


def remover_arquivo(caminho):
    """True se o arquivo existia e foi apagado."""
    try:
        os.remove(caminho)
        return True
    except FileNotFoundError:
        return False


# ==============================================================================
# Registro
# ==============================================================================
def comando_run(exe):
    return f'"{exe}" --bandeja'


def registrar_inicio(exe):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, CHAVE_RUN, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, NOME_RUN, 0, winreg.REG_SZ, comando_run(exe))


def ler_inicio():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CHAVE_RUN) as k:
            return str(winreg.QueryValueEx(k, NOME_RUN)[0])
    except OSError:
        return None


def remover_inicio():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CHAVE_RUN, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, NOME_RUN)
        return True
    except OSError:
        return False


def _tamanho_kb(pasta):
    total = 0
    for raiz, _, arquivos in os.walk(pasta):
        for nome in arquivos:
            try:
                total += os.path.getsize(os.path.join(raiz, nome))
            except OSError:
                pass
    return max(1, total // 1024)


def registrar_desinstalacao(pasta, chave=CHAVE_DESINSTALAR, tamanho_kb=None):
    exe = os.path.join(pasta, NOME_EXE)
    desinstalador = os.path.join(pasta, NOME_DESINSTALADOR)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, chave, 0, winreg.KEY_SET_VALUE) as k:
        for nome, valor in (
            ("DisplayName", NOME_APP),
            ("DisplayIcon", exe),
            ("Publisher", EDITOR),
            ("InstallLocation", pasta),
            ("InstallDate", time.strftime("%Y%m%d")),
            ("UninstallString", f'"{desinstalador}" --desinstalar'),
            ("QuietUninstallString", f'"{desinstalador}" --desinstalar --silencioso'),
        ):
            winreg.SetValueEx(k, nome, 0, winreg.REG_SZ, valor)
        for nome, valor in (
            ("NoModify", 1),
            ("NoRepair", 1),
            ("EstimatedSize", int(tamanho_kb if tamanho_kb is not None else _tamanho_kb(pasta))),
        ):
            winreg.SetValueEx(k, nome, 0, winreg.REG_DWORD, valor)


def remover_desinstalacao(chave=CHAVE_DESINSTALAR):
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, chave)
        return True
    except OSError:
        return False


def pasta_registrada(chave=CHAVE_DESINSTALAR):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, chave) as k:
            return str(winreg.QueryValueEx(k, "InstallLocation")[0]) or None
    except OSError:
        return None


# ==============================================================================
# Downloads e assinatura digital
# ==============================================================================
def _abrir_url(url, timeout=30):
    pedido = urllib.request.Request(url, headers={"User-Agent": AGENTE, "Accept": "*/*"})
    return urllib.request.urlopen(pedido, timeout=timeout)


def baixar_texto(url, limite=4 * 1024 * 1024):
    with _abrir_url(url) as resposta:
        return resposta.read(limite).decode("utf-8", "replace")


def baixar_arquivo(url, destino, r=None, rotulo="", limite=300 * 1024 * 1024):
    with _abrir_url(url) as resposta, open(destino, "wb") as f:
        total = int(resposta.headers.get("Content-Length") or 0)
        lido = 0
        while True:
            bloco = resposta.read(256 * 1024)
            if not bloco:
                break
            lido += len(bloco)
            if lido > limite:
                raise OSError("arquivo maior que o esperado")
            f.write(bloco)
            if r:
                if total:
                    r.status(f"Baixando {rotulo}... {lido * 100 // total}%")
                else:
                    r.status(f"Baixando {rotulo}... {lido // 1024} KB")
    if r:
        r.status("")
    return lido


def assinatura(arquivo):
    """(status, titular) da assinatura Authenticode, via Get-AuthenticodeSignature."""
    codigo, saida = _powershell(
        "$s=Get-AuthenticodeSignature -LiteralPath $env:AMPMIC_ARQ;"
        "'STATUS='+$s.Status;'TITULAR='+$s.SignerCertificate.Subject",
        {"AMPMIC_ARQ": arquivo},
    )
    status = re.search(r"^STATUS=(.*)$", saida, re.M)
    titular = re.search(r"^TITULAR=(.*)$", saida, re.M)
    if codigo != 0 or not status:
        return "Erro", saida.strip()[:200]
    return status.group(1).strip(), (titular.group(1).strip() if titular else "")


def assinatura_confere(arquivo, assinantes):
    """(True/False, descricao). So aceita status Valid e titular esperado."""
    status, titular = assinatura(arquivo)
    confere = status == "Valid" and any(a.lower() in titular.lower() for a in assinantes)
    nome = re.match(r"CN=([^,]+)", titular)
    return confere, f"{status or 'sem resposta'}; {nome.group(1) if nome else titular or 'sem titular'}"


# ==============================================================================
# Execucao elevada (UAC)
# ==============================================================================
class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def rodar_elevado(exe, parametros, pasta):
    """ShellExecute 'runas' e espera terminar.

    Devolve ("ok", codigo_de_saida), ("recusado", None) ou ("erro", codigo_do_windows).
    """
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL

    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40 | 0x100 | 0x400  # NOCLOSEPROCESS | NOASYNC | FLAG_NO_UI
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = parametros
    info.lpDirectory = pasta
    info.nShow = 1
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        erro = ctypes.get_last_error()
        return ("recusado", None) if erro == 1223 else ("erro", erro)
    if not info.hProcess:
        return "ok", 0
    try:
        kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
        codigo = wintypes.DWORD(0)
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(codigo))
        return "ok", codigo.value
    finally:
        kernel32.CloseHandle(info.hProcess)


# ==============================================================================
# VB-CABLE
# ==============================================================================
def vbcable_instalado():
    """Devolve o motivo (texto) se o VB-CABLE esta instalado, ou None."""
    for fluxo in ("Render", "Capture"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, CHAVE_MMDEVICES + "\\" + fluxo) as raiz:
                for n in range(winreg.QueryInfoKey(raiz)[0]):
                    guid = winreg.EnumKey(raiz, n)
                    try:
                        with winreg.OpenKey(raiz, guid) as k:
                            if winreg.QueryValueEx(k, "DeviceState")[0] != 1:
                                continue
                        with winreg.OpenKey(raiz, guid + r"\Properties") as p:
                            nome = str(winreg.QueryValueEx(p, PROP_INTERFACE)[0])
                    except OSError:
                        continue
                    if "vb-audio virtual cable" in nome.lower():
                        return f'dispositivo de áudio ativo "{nome}"'
        except OSError:
            pass
    for vista in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + CHAVE_VBCABLE, 0, winreg.KEY_READ | vista
            ):
                return "registro de desinstalação do VB-CABLE"
        except OSError:
            pass
    return None


def link_vbcable():
    """Endereco do pacote mais novo, lido da pagina oficial."""
    pagina = baixar_texto(URL_VBCABLE)
    achados = {int(m.group(1)): m.group(0) for m in RE_VBCABLE.finditer(pagina)}
    if not achados:
        raise OSError("não achei o link do pacote na página oficial")
    return achados[max(achados)]


def baixar_vbcable(pasta, r):
    """Baixa, extrai e confere a assinatura. Devolve o caminho do instalador verificado."""
    link = link_vbcable()
    r.log(f"Baixando {link}")
    pacote = os.path.join(pasta, "vbcable.zip")
    tamanho = baixar_arquivo(link, pacote, r, "VB-CABLE", limite=50 * 1024 * 1024)
    r.log(f"Baixado ({tamanho // 1024} KB). Extraindo...")
    destino = os.path.join(pasta, "vbcable")
    with zipfile.ZipFile(pacote) as z:
        z.extractall(destino)
    setup = None
    for raiz, _, arquivos in os.walk(destino):
        for nome in arquivos:
            if nome.lower() == SETUP_VBCABLE.lower():
                setup = os.path.join(raiz, nome)
    if not setup:
        raise OSError(f"o pacote não contém {SETUP_VBCABLE}")
    confere, descricao = assinatura_confere(setup, ASSINANTES_VBCABLE)
    if not confere:
        raise PermissionError(f"assinatura digital de {SETUP_VBCABLE} não confere ({descricao})")
    r.log(f"Assinatura digital conferida: {descricao}", "ok")
    return setup


def _restaurar_padroes(r, saida_antes, entrada_antes, segundos=12):
    """O VB-CABLE vira o padrao sozinho ao ser instalado: volta ao que era."""
    restaurou = set()
    for _ in range(segundos):
        for rotulo, ler, antes in (
            ("saída de som", sistema.saida_padrao, saida_antes),
            ("microfone", sistema.entrada_padrao, entrada_antes),
        ):
            if not antes:
                continue
            atual = ler()
            if atual and atual != antes:
                try:
                    sistema.definir_padrao(antes)
                    if rotulo not in restaurou:
                        restaurou.add(rotulo)
                        r.log(f"O VB-CABLE tinha virado o padrão de {rotulo}: restaurei o seu.", "ok")
                except Exception as erro:
                    r.log(f"Não consegui restaurar o padrão de {rotulo} ({erro}). "
                          "Confira em Configurações > Sistema > Som.", "aviso")
        time.sleep(1)
    if not restaurou:
        r.log("Dispositivos de som padrão conferidos: continuam os mesmos.", "ok")


def cuidar_vbcable(r, seco=False):
    """Instala o VB-CABLE se faltar. Nunca derruba a instalacao: devolve True/False."""
    motivo = vbcable_instalado()
    if motivo:
        r.log(f"VB-CABLE já instalado ({motivo}).", "ok")
        return True
    if seco:
        r.log("VB-CABLE não encontrado.", "info")
        r.log(f"baixar o pacote mais novo listado em {URL_VBCABLE}, extrair numa pasta temporária", "seco")
        r.log(f"conferir a assinatura de {SETUP_VBCABLE} (Valid + BUREL VINCENT / VB-Audio)", "seco")
        r.log(f"anotar os dispositivos padrão (saída={sistema.saida_padrao()}, "
              f"microfone={sistema.entrada_padrao()})", "seco")
        r.log(f'rodar "{SETUP_VBCABLE} -i -h" como administrador (UAC) e esperar terminar', "seco")
        r.log("restaurar os dispositivos padrão de saída e de microfone", "seco")
        return True

    r.log("VB-CABLE não encontrado: baixando do site oficial (vb-audio.com)...")
    pasta = tempfile.mkdtemp(prefix="ampmic_")
    try:
        try:
            setup = baixar_vbcable(pasta, r)
        except PermissionError as erro:
            r.log(f"VB-CABLE NÃO instalado: {erro}. Por segurança, nada foi executado.", "erro")
            r.log(AVISO_VBCABLE, "aviso")
            return False
        except Exception as erro:
            r.status("")
            r.log(f"VB-CABLE NÃO instalado: o download falhou ({erro}).", "aviso")
            r.log(AVISO_VBCABLE, "aviso")
            return False

        saida_antes, entrada_antes = sistema.saida_padrao(), sistema.entrada_padrao()
        r.log("Instalando o driver VB-CABLE: o Windows vai pedir permissão de administrador...")
        r.status("Aguardando a instalação do VB-CABLE...")
        resultado, codigo = rodar_elevado(setup, "-i -h", os.path.dirname(setup))
        r.status("")
        if resultado == "recusado":
            r.log("VB-CABLE NÃO instalado: a permissão de administrador foi recusada.", "aviso")
            r.log(AVISO_VBCABLE, "aviso")
            return False
        if resultado == "erro":
            r.log(f"VB-CABLE NÃO instalado: não consegui iniciar o instalador (erro {codigo}).", "aviso")
            r.log(AVISO_VBCABLE, "aviso")
            return False

        r.status("Conferindo o VB-CABLE...")
        motivo = None
        for _ in range(30):
            motivo = vbcable_instalado()
            if motivo:
                break
            time.sleep(1)
        _restaurar_padroes(r, saida_antes, entrada_antes)
        r.status("")
        if motivo:
            r.log(f"VB-CABLE instalado ({motivo}).", "ok")
            return True
        r.log(f"O instalador do VB-CABLE terminou (código {codigo}), mas o dispositivo ainda não "
              "apareceu. Reinicie o computador; se continuar faltando, instale por vb-audio.com/Cable.",
              "aviso")
        return False
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


# ==============================================================================
# WebView2
# ==============================================================================
def webview2_instalado():
    """Devolve a versao do runtime WebView2, ou None."""
    caminhos = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients"),
    )
    for raiz, caminho in caminhos:
        try:
            with winreg.OpenKey(raiz, caminho + "\\" + GUID_WEBVIEW2) as k:
                versao = str(winreg.QueryValueEx(k, "pv")[0]).strip()
                if versao and versao != "0.0.0.0":
                    return versao
        except OSError:
            pass
    return None


def cuidar_webview2(r, seco=False):
    versao = webview2_instalado()
    if versao:
        r.log(f"WebView2 já instalado (versão {versao}).", "ok")
        return True
    if seco:
        r.log("WebView2 não encontrado.", "info")
        r.log(f"baixar o instalador da Microsoft ({URL_WEBVIEW2}), conferir a assinatura "
              "(Valid + Microsoft Corporation) e rodar com /silent /install", "seco")
        return True
    aviso = ("A janela do AMP//MIX precisa do WebView2: instale por "
             "developer.microsoft.com/microsoft-edge/webview2 (Evergreen Bootstrapper).")
    r.log("WebView2 não encontrado: baixando da Microsoft...")
    pasta = tempfile.mkdtemp(prefix="ampmic_")
    try:
        setup = os.path.join(pasta, "MicrosoftEdgeWebview2Setup.exe")
        try:
            baixar_arquivo(URL_WEBVIEW2, setup, r, "WebView2", limite=20 * 1024 * 1024)
        except Exception as erro:
            r.status("")
            r.log(f"WebView2 NÃO instalado: o download falhou ({erro}).", "aviso")
            r.log(aviso, "aviso")
            return False
        confere, descricao = assinatura_confere(setup, ASSINANTES_MICROSOFT)
        if not confere:
            r.log(f"WebView2 NÃO instalado: assinatura digital não confere ({descricao}). "
                  "Por segurança, nada foi executado.", "erro")
            r.log(aviso, "aviso")
            return False
        r.log(f"Assinatura digital conferida: {descricao}", "ok")
        r.status("Instalando o WebView2 (pode levar alguns minutos)...")
        try:
            processo = subprocess.run(
                [setup, "/silent", "/install"],
                cwd=pasta, env=_ambiente_limpo(), timeout=900,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            codigo = processo.returncode
        except (OSError, subprocess.SubprocessError) as erro:
            codigo = str(erro)
        r.status("")
        versao = webview2_instalado()
        if versao:
            r.log(f"WebView2 instalado (versão {versao}).", "ok")
            return True
        r.log(f"WebView2 NÃO instalado: o instalador da Microsoft terminou com {codigo}.", "aviso")
        r.log(aviso, "aviso")
        return False
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


# ==============================================================================
# Instalar
# ==============================================================================
def _copiar_com_tentativas(origem, destino, tentativas=10):
    """Copia para um arquivo temporario e troca de uma vez (nunca deixa um exe pela metade)."""
    provisorio = destino + ".novo"
    ultimo = None
    for _ in range(tentativas):
        try:
            shutil.copyfile(origem, provisorio)
            os.replace(provisorio, destino)
            return
        except OSError as erro:
            ultimo = erro
            time.sleep(0.7)
    try:
        os.remove(provisorio)
    except OSError:
        pass
    raise ultimo


def instalar(r, atalho_desktop=True, iniciar_windows=False, teste_seco=None):
    """Faz a instalacao. Devolve {"ok": bool, "exe": caminho, "avisos": n}.

    Com teste_seco=<pasta>: copia o programa para <pasta> e so registra o resto.
    """
    seco = teste_seco is not None
    pasta = os.path.abspath(teste_seco) if seco else pasta_instalacao()
    exe = os.path.join(pasta, NOME_EXE)
    origem = os.path.join(PASTA_RECURSOS, NOME_EXE)
    resultado = {"ok": False, "exe": exe, "avisos": 0}
    passos = 8
    feito = [0]

    def passo():
        feito[0] += 1
        r.prog(feito[0] / passos)

    if seco:
        r.log(f"TESTE SECO: só a cópia do programa é feita de verdade (em {pasta}).", "aviso")
        r.avisos -= 1

    # 1. arquivo embutido
    if not os.path.isfile(origem):
        r.log(f"O instalador está incompleto: {NOME_EXE} não veio embutido.", "erro")
        return resultado
    tamanho = os.path.getsize(origem)
    passo()

    # 2. fechar o programa
    if seco:
        if app_em_execucao():
            r.log(f"fechar o {NOME_APP}, que está aberto agora (taskkill /IM {NOME_EXE})", "seco")
    elif not fechar_app(r):
        return resultado
    passo()

    # 3. copiar
    try:
        os.makedirs(pasta, exist_ok=True)
        _copiar_com_tentativas(origem, exe)
        if os.path.getsize(exe) != tamanho:
            raise OSError("o arquivo copiado ficou com tamanho diferente")
    except OSError as erro:
        r.log(f"Não consegui copiar o programa para {pasta}: {erro}", "erro")
        return resultado
    r.log(f"Programa copiado para {exe} ({tamanho / 1048576:.1f} MB).", "ok")
    passo()

    # 4. desinstalador (copia deste instalador)
    desinstalador = os.path.join(pasta, NOME_DESINSTALADOR)
    if seco:
        r.log(f"copiar este instalador para {desinstalador}", "seco")
    elif not CONGELADO:
        r.log("Rodando pelo Python (sem .exe): o desinstalador não foi copiado.", "aviso")
    else:
        try:
            mesmo = os.path.exists(desinstalador) and os.path.samefile(sys.executable, desinstalador)
            if not mesmo:
                _copiar_com_tentativas(sys.executable, desinstalador, tentativas=3)
            r.log("Desinstalador copiado.", "ok")
        except OSError as erro:
            r.log(f"Não consegui copiar o desinstalador: {erro}", "aviso")
    passo()

    # 5. atalhos (os do nome antigo do app saem, para nao ficar duplicado)
    for base in (pasta_menu_iniciar(), pasta_area_de_trabalho()):
        for antigo in ATALHOS_ANTIGOS:
            caminho = os.path.join(base, antigo)
            if seco:
                if os.path.exists(caminho):
                    r.log(f"apagar atalho antigo: {caminho}", "seco")
                continue
            try:
                if remover_arquivo(caminho):
                    r.log(f"Atalho antigo removido ({antigo}).", "ok")
            except OSError:
                pass
    atalhos = [("Menu Iniciar", os.path.join(pasta_menu_iniciar(), NOME_ATALHO))]
    if atalho_desktop:
        atalhos.append(("Área de Trabalho", os.path.join(pasta_area_de_trabalho(), NOME_ATALHO)))
    for rotulo, caminho in atalhos:
        if seco:
            r.log(f"criar atalho ({rotulo}): {caminho} -> {exe}", "seco")
            continue
        try:
            criar_atalho(caminho, exe)
            r.log(f"Atalho criado ({rotulo}).", "ok")
        except Exception as erro:
            r.log(f"Não consegui criar o atalho ({rotulo}) em {caminho}: {erro}", "aviso")
    passo()

    # 6. registro: iniciar com o Windows + desinstalacao
    if iniciar_windows:
        if seco:
            r.log(f"gravar HKCU\\{CHAVE_RUN}\\{NOME_RUN} = {comando_run(exe)}", "seco")
        else:
            try:
                registrar_inicio(exe)
                r.log("Vai iniciar junto com o Windows (na bandeja).", "ok")
            except OSError as erro:
                r.log(f"Não consegui configurar o início com o Windows: {erro}", "aviso")
    if seco:
        r.log(f"gravar HKCU\\{CHAVE_DESINSTALAR} (DisplayName={NOME_APP}, "
              f'UninstallString="{desinstalador}" --desinstalar, EstimatedSize~{tamanho // 1024} KB)',
              "seco")
    else:
        try:
            registrar_desinstalacao(pasta)
            r.log("Registrado em Configurações > Aplicativos (para desinstalar depois).", "ok")
        except OSError as erro:
            r.log(f"Não consegui registrar a desinstalação: {erro}", "aviso")
    passo()

    # 7. WebView2
    try:
        cuidar_webview2(r, seco)
    except Exception as erro:
        r.log(f"WebView2: erro inesperado ({erro}).", "aviso")
    passo()

    # 8. VB-CABLE
    try:
        cuidar_vbcable(r, seco)
    except Exception as erro:
        r.log(f"VB-CABLE NÃO instalado: erro inesperado ({erro}).", "aviso")
        r.log(AVISO_VBCABLE, "aviso")
    passo()

    resultado["ok"] = True
    resultado["avisos"] = r.avisos
    if seco:
        r.log("Teste seco concluído.", "ok")
    elif r.avisos:
        r.log(f"{NOME_APP} instalado, com avisos (veja acima).", "aviso")
    else:
        r.log(f"{NOME_APP} instalado com sucesso.", "ok")
    return resultado


# ==============================================================================
# Desinstalar
# ==============================================================================
def pasta_para_desinstalar():
    pasta = pasta_registrada()
    if pasta and os.path.isdir(pasta):
        return pasta
    if CONGELADO and os.path.basename(sys.executable).lower() == NOME_DESINSTALADOR.lower():
        return os.path.dirname(sys.executable)
    return pasta_instalacao()


def desinstalar(r, remover_config=False):
    """Remove tudo o que o instalador pos. Devolve {"ok", "pasta"} (a pasta sai depois)."""
    pasta = pasta_para_desinstalar()
    exe = os.path.join(pasta, NOME_EXE)
    resultado = {"ok": False, "pasta": pasta}
    passos = 6
    feito = [0]

    def passo():
        feito[0] += 1
        r.prog(feito[0] / passos)

    if not fechar_app(r):
        return resultado
    passo()

    for rotulo, base in (("Menu Iniciar", pasta_menu_iniciar()),
                         ("Área de Trabalho", pasta_area_de_trabalho())):
        for nome in (NOME_ATALHO, *ATALHOS_ANTIGOS):
            try:
                if remover_arquivo(os.path.join(base, nome)):
                    r.log(f"Atalho removido ({rotulo}).", "ok")
            except OSError as erro:
                r.log(f"Não consegui remover o atalho ({rotulo}): {erro}", "aviso")
    passo()

    comando = ler_inicio()
    if comando is not None:
        alvo = re.match(r'\s*"([^"]+)"', comando)
        alvo = alvo.group(1) if alvo else ""
        nosso = os.path.normcase(os.path.abspath(alvo)) == os.path.normcase(exe) if alvo else True
        if nosso or not os.path.isfile(alvo):
            remover_inicio()
            r.log("Início com o Windows desligado.", "ok")
        else:
            r.log(f"O início com o Windows aponta para outra cópia ({alvo}): não mexi.", "info")
    passo()

    if remover_desinstalacao():
        r.log("Registro de desinstalação removido.", "ok")
    passo()

    if remover_config:
        cfg = pasta_config()
        if os.path.isdir(cfg):
            shutil.rmtree(cfg, ignore_errors=True)
            if os.path.isdir(cfg):
                r.log(f"Não consegui apagar todas as configurações em {cfg}.", "aviso")
            else:
                r.log("Configurações apagadas.", "ok")
    else:
        r.log("Suas configurações foram mantidas.", "info")
    passo()

    for nome in (NOME_EXE, NOME_EXE + ".novo", NOME_DESINSTALADOR + ".novo"):
        try:
            remover_arquivo(os.path.join(pasta, nome))
        except OSError as erro:
            r.log(f"Não consegui apagar {nome}: {erro}", "aviso")
    r.log("Programa removido. A pasta de instalação some ao fechar esta janela.", "ok")
    r.log("O driver VB-CABLE NÃO foi removido (outros programas podem usá-lo).", "info")
    passo()

    resultado["ok"] = True
    return resultado


def agendar_remocao(pasta):
    """Apaga a pasta de instalacao depois que este processo sair (ele mora nela).

    Um cmd solto tenta por ~30 s. So faz limpeza total se a pasta for mesmo a nossa
    (nome AMP-MIC); numa pasta com outro nome apaga apenas os nossos arquivos.
    """
    pasta = os.path.abspath(pasta)
    if not os.path.isdir(pasta):
        return
    if os.path.basename(pasta).lower() == NOME_PASTA.lower():
        acao = 'rd /s /q "%AMPMIC_RM%" 2>nul & if not exist "%AMPMIC_RM%" exit'
    else:
        acao = ('del /f /q "%AMPMIC_RM%\\%AMPMIC_UN%" 2>nul & rd "%AMPMIC_RM%" 2>nul & '
                'if not exist "%AMPMIC_RM%\\%AMPMIC_UN%" exit')
    linha = f'"{_sistema32("cmd.exe")}" /d /q /c "for /l %i in (1,1,30) do (ping -n 2 127.0.0.1 >nul & {acao})"'
    try:
        subprocess.Popen(
            linha,
            cwd=tempfile.gettempdir(),
            env=_ambiente_limpo({"AMPMIC_RM": pasta, "AMPMIC_UN": NOME_DESINSTALADOR}),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=SEM_JANELA | 0x00000200,  # + CREATE_NEW_PROCESS_GROUP
            close_fds=True,
        )
    except OSError:
        pass


# ==============================================================================
# Janela
# ==============================================================================
FUNDO = "#0b0c12"
PAINEL = "#12141d"
BORDA = "#262a3d"
TEXTO = "#e8e9f2"
APAGADO = "#8b8fa8"
ROXO = "#9d6bff"
ROXO_CLARO = "#b48cff"
CIANO = "#00f0ff"
VERDE = "#5be3a0"
AMARELO = "#ffc857"
VERMELHO = "#ff6b81"
FONTE = "Segoe UI"


class Janela:
    def __init__(self, modo="instalar", teste_seco=None):
        import tkinter as tk

        self.tk = tk
        self.modo = modo
        self.teste_seco = teste_seco
        self.fila = queue.Queue()
        self.trabalhando = False
        self.resultado = None
        self.pasta_a_remover = None

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        self.raiz = raiz = tk.Tk()
        raiz.withdraw()
        self.f = max(1.0, raiz.winfo_fpixels("1i") / 96.0)
        p = self.px
        raiz.title("Instalar AMP//MIX" if modo == "instalar" else "Desinstalar AMP//MIX")
        raiz.configure(bg=FUNDO)
        raiz.resizable(False, False)
        try:
            raiz.iconbitmap(os.path.join(PASTA_RECURSOS, "icone.ico"))
        except Exception:
            pass
        largura, altura = p(560), p(430)
        x = (raiz.winfo_screenwidth() - largura) // 2
        y = max(0, (raiz.winfo_screenheight() - altura) // 2 - p(30))
        raiz.geometry(f"{largura}x{altura}+{x}+{y}")
        raiz.protocol("WM_DELETE_WINDOW", self.fechar)

        # cabecalho
        topo = tk.Frame(raiz, bg=FUNDO)
        topo.pack(fill="x", padx=p(24), pady=(p(18), 0))
        for texto, cor in (("AMP", TEXTO), ("//", ROXO), ("MIC", CIANO)):
            tk.Label(topo, text=texto, bg=FUNDO, fg=cor, font=(FONTE, 20, "bold"),
                     padx=0, bd=0).pack(side="left")
        tk.Label(topo, text="INSTALAÇÃO" if modo == "instalar" else "DESINSTALAÇÃO",
                 bg=FUNDO, fg=APAGADO, font=(FONTE, 8, "bold")).pack(side="right", pady=(p(10), 0))
        linha = tk.Frame(raiz, bg=FUNDO, height=p(2))
        linha.pack(fill="x", padx=p(24), pady=(p(8), p(12)))
        tk.Frame(linha, bg=ROXO, height=p(2), width=p(64)).pack(side="left")
        tk.Frame(linha, bg=BORDA, height=p(2)).pack(side="left", fill="x", expand=True)

        if modo == "instalar":
            descricao = (
                "Instala o AMP//MIX na sua conta do Windows (não precisa de administrador). "
                "Se o driver de áudio VB-CABLE ainda não estiver no computador, ele é baixado "
                "do site oficial da VB-Audio e o Windows pedirá permissão para instalá-lo."
            )
        else:
            descricao = (
                "Remove o AMP//MIX, os atalhos e o início com o Windows. O driver VB-CABLE "
                "não é removido, porque outros programas podem usá-lo; se quiser tirá-lo, "
                "use o desinstalador da própria VB-Audio."
            )
        tk.Label(raiz, text=descricao, bg=FUNDO, fg=APAGADO, font=(FONTE, 9), justify="left",
                 anchor="w", wraplength=largura - p(48)).pack(fill="x", padx=p(24))

        # opcoes
        opcoes = tk.Frame(raiz, bg=FUNDO)
        opcoes.pack(fill="x", padx=p(24), pady=(p(12), p(10)))
        self.caixas = []
        if modo == "instalar":
            self.op_atalho = self._caixa(opcoes, "Criar atalho na Área de Trabalho", True)
            self.op_inicio = self._caixa(opcoes, "Iniciar com o Windows", False)
        else:
            self.op_config = self._caixa(opcoes, "Apagar também minhas configurações", False)

        # rodape (empacotado antes do log para nunca ser espremido)
        rodape = tk.Frame(raiz, bg=FUNDO)
        rodape.pack(side="bottom", fill="x", padx=p(24), pady=(p(10), p(16)))
        self.rotulo_status = tk.Label(rodape, text="", bg=FUNDO, fg=APAGADO, font=(FONTE, 9), anchor="w")
        self.rotulo_status.pack(side="left", fill="x", expand=True)
        self.botoes = tk.Frame(rodape, bg=FUNDO)
        self.botoes.pack(side="right")
        self.botao_principal = self._botao(
            "Instalar" if modo == "instalar" else "Desinstalar", self.iniciar, principal=True
        )
        self.botao_fechar = None

        self.barra = tk.Canvas(raiz, height=p(4), bg=PAINEL, highlightthickness=0, bd=0)
        self.barra.pack(side="bottom", fill="x", padx=p(24))
        self.barra_cheia = self.barra.create_rectangle(0, 0, 0, p(4), fill=ROXO, width=0)
        self.fracao = 0.0

        # log
        moldura = tk.Frame(raiz, bg=BORDA)
        moldura.pack(fill="both", expand=True, padx=p(24), pady=(0, p(8)))
        self.texto = tk.Text(
            moldura, bg=PAINEL, fg=TEXTO, font=("Consolas", 9), wrap="word", bd=0,
            highlightthickness=0, padx=p(10), pady=p(8), height=4, cursor="arrow",
            insertwidth=0, selectbackground=ROXO, spacing1=1, spacing3=1,
        )
        self.texto.pack(fill="both", expand=True, padx=1, pady=1)
        for nivel, cor in (("info", APAGADO), ("ok", VERDE), ("aviso", AMARELO),
                           ("erro", VERMELHO), ("seco", CIANO)):
            self.texto.tag_configure(nivel, foreground=cor, lmargin2=p(18))
        self.texto.configure(state="disabled")
        if modo == "instalar":
            self._escrever(f"Destino: {teste_seco or pasta_instalacao()}", "info")
            if teste_seco:
                self._escrever("Modo de teste seco: nada além da cópia será feito.", "seco")
        else:
            self._escrever(f"Pasta instalada: {pasta_para_desinstalar()}", "info")

        raiz.bind("<Return>", lambda e: self.botao_principal.acao())
        raiz.bind("<Escape>", lambda e: self.fechar())
        raiz.update_idletasks()
        self._titulo_escuro()
        raiz.deiconify()
        raiz.after(60, self._ler_fila)

    # --- pecas ------------------------------------------------------------------
    def px(self, n):
        return int(round(n * self.f))

    def _titulo_escuro(self):
        try:
            hwnd = ctypes.windll.user32.GetParent(self.raiz.winfo_id())
            valor = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(valor), 4)
            cor = ctypes.c_int(0x00120C0B)  # BGR de #0b0c12
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cor), 4)
        except Exception:
            pass

    def _caixa(self, pai, texto, marcada):
        """Caixa de selecao desenhada (a do tk nao combina com fundo escuro)."""
        tk, p = self.tk, self.px
        linha = tk.Frame(pai, bg=FUNDO, cursor="hand2")
        linha.pack(fill="x", pady=p(3))
        lado = p(16)
        tela = tk.Canvas(linha, width=lado, height=lado, bg=FUNDO, highlightthickness=0, bd=0)
        tela.pack(side="left")
        rotulo = tk.Label(linha, text=texto, bg=FUNDO, fg=TEXTO, font=(FONTE, 10))
        rotulo.pack(side="left", padx=(p(9), 0))
        estado = {"valor": bool(marcada), "ativa": True}

        def desenhar():
            tela.delete("all")
            cor = ROXO if estado["ativa"] else BORDA
            if estado["valor"]:
                tela.create_rectangle(0, 0, lado, lado, fill=cor, width=0)
                tela.create_line(lado * 0.22, lado * 0.52, lado * 0.43, lado * 0.72,
                                 lado * 0.79, lado * 0.29, fill=FUNDO, width=max(2, p(2)),
                                 capstyle="round", joinstyle="round")
            else:
                tela.create_rectangle(1, 1, lado - 1, lado - 1, outline=cor if not estado["ativa"] else APAGADO,
                                      width=1, fill=PAINEL)
            rotulo.configure(fg=TEXTO if estado["ativa"] else APAGADO)

        def alternar(_=None):
            if estado["ativa"]:
                estado["valor"] = not estado["valor"]
                desenhar()

        def travar():
            estado["ativa"] = False
            linha.configure(cursor="")
            desenhar()

        for peca in (linha, tela, rotulo):
            peca.bind("<Button-1>", alternar)
        desenhar()
        estado["travar"] = travar
        self.caixas.append(estado)
        return estado

    def _botao(self, texto, acao, principal=False):
        tk, p = self.tk, self.px
        normal, sobre, cor_texto = (ROXO, ROXO_CLARO, "#0b0c12") if principal else (PAINEL, BORDA, TEXTO)
        borda = tk.Frame(self.botoes, bg=normal if principal else BORDA)
        borda.pack(side="right", padx=(p(8), 0))
        botao = tk.Label(borda, text=texto, bg=normal, fg=cor_texto, font=(FONTE, 10, "bold"),
                         padx=p(18), pady=p(6), cursor="hand2")
        botao.pack(padx=1, pady=1)
        botao.ativo = True

        def clicar(_=None):
            if botao.ativo:
                acao()

        def ativar(ligado):
            botao.ativo = ligado
            botao.configure(bg=normal if ligado else PAINEL, fg=cor_texto if ligado else APAGADO,
                            cursor="hand2" if ligado else "")
            borda.configure(bg=(normal if principal else BORDA) if ligado else BORDA)

        botao.bind("<Button-1>", clicar)
        botao.bind("<Enter>", lambda e: botao.ativo and botao.configure(bg=sobre))
        botao.bind("<Leave>", lambda e: botao.ativo and botao.configure(bg=normal))
        botao.acao = clicar
        botao.ativar = ativar
        botao.moldura = borda
        return botao

    def _escrever(self, texto, nivel="info"):
        marca = {"ok": "✓ ", "aviso": "! ", "erro": "✕ ", "seco": "» "}.get(nivel, "· ")
        self.texto.configure(state="normal")
        self.texto.insert("end", marca + texto + "\n", nivel)
        self.texto.configure(state="disabled")
        self.texto.see("end")

    def _progresso(self, fracao):
        self.fracao = max(0.0, min(1.0, fracao))
        self.barra.coords(self.barra_cheia, 0, 0, int(self.barra.winfo_width() * self.fracao), self.px(4))

    # --- trabalho em segundo plano ----------------------------------------------
    def iniciar(self):
        if self.trabalhando or self.resultado is not None:
            return
        self.trabalhando = True
        self.botao_principal.ativar(False)
        for caixa in self.caixas:
            caixa["travar"]()
        self.rotulo_status.configure(text="Instalando..." if self.modo == "instalar" else "Removendo...")
        threading.Thread(target=self._trabalhar, daemon=True).start()

    def _trabalhar(self):
        janela = self

        class RelatorJanela(Relator):
            def log(self, texto, nivel="info"):
                super().log(texto, nivel)
                janela.fila.put(("log", texto, nivel))

            def prog(self, fracao):
                janela.fila.put(("prog", fracao))

            def status(self, texto):
                janela.fila.put(("status", texto))

        r = RelatorJanela(arquivo=_arquivo_de_log(self.teste_seco), console=False)
        comtypes.CoInitialize()
        try:
            if self.modo == "instalar":
                resultado = instalar(
                    r,
                    atalho_desktop=self.op_atalho["valor"],
                    iniciar_windows=self.op_inicio["valor"],
                    teste_seco=self.teste_seco,
                )
            else:
                resultado = desinstalar(r, remover_config=self.op_config["valor"])
        except Exception as erro:  # nunca deixar a janela presa
            r.log(f"Erro inesperado: {erro!r}", "erro")
            resultado = {"ok": False}
        finally:
            comtypes.CoUninitialize()
        self.fila.put(("fim", resultado))

    def _ler_fila(self):
        try:
            while True:
                item = self.fila.get_nowait()
                if item[0] == "log":
                    self._escrever(item[1], item[2])
                elif item[0] == "prog":
                    self._progresso(item[1])
                elif item[0] == "status":
                    if self.trabalhando:
                        self.rotulo_status.configure(
                            text=item[1] or ("Instalando..." if self.modo == "instalar" else "Removendo...")
                        )
                elif item[0] == "fim":
                    self._terminar(item[1])
        except queue.Empty:
            pass
        self.raiz.after(60, self._ler_fila)

    def _terminar(self, resultado):
        self.trabalhando = False
        self.resultado = resultado
        ok = bool(resultado.get("ok"))
        self.botao_principal.moldura.destroy()
        self.botao_fechar = self._botao("Fechar", self.fechar, principal=not ok)
        self.botao_principal = self.botao_fechar
        if self.modo == "instalar":
            if ok and not self.teste_seco:
                self.botao_principal = self._botao("Abrir AMP//MIX", self.abrir, principal=True)
            if ok:
                self._progresso(1.0)
                self.rotulo_status.configure(
                    text="Instalado, com avisos." if resultado.get("avisos") else "Instalação concluída.",
                    fg=AMARELO if resultado.get("avisos") else VERDE,
                )
            else:
                self.barra.itemconfigure(self.barra_cheia, fill=VERMELHO)
                self.rotulo_status.configure(text="A instalação não foi concluída.", fg=VERMELHO)
        else:
            if ok:
                self._progresso(1.0)
                self.pasta_a_remover = resultado.get("pasta")
                self.rotulo_status.configure(text="AMP//MIX removido.", fg=VERDE)
            else:
                self.barra.itemconfigure(self.barra_cheia, fill=VERMELHO)
                self.rotulo_status.configure(text="A remoção não foi concluída.", fg=VERMELHO)

    def abrir(self):
        try:
            abrir_app(self.resultado["exe"])
        except Exception as erro:
            self._escrever(f"Não consegui abrir o programa: {erro}", "erro")
            return
        self.raiz.destroy()

    def fechar(self):
        if self.trabalhando:
            self.rotulo_status.configure(text="Aguarde terminar para fechar...", fg=AMARELO)
            return
        self.raiz.destroy()

    def rodar(self):
        self.raiz.mainloop()
        if self.pasta_a_remover:
            agendar_remocao(self.pasta_a_remover)
        if self.resultado is None:
            return 1
        return 0 if self.resultado.get("ok") else 1


# ==============================================================================
# Entrada
# ==============================================================================
def _arquivo_de_log(teste_seco=None):
    if teste_seco:
        return os.path.join(os.path.abspath(teste_seco), "teste-seco.log")
    return os.path.join(tempfile.gettempdir(), "AMP-MIX-instalador.log")


def principal(argumentos=None):
    argumentos = list(sys.argv[1:] if argumentos is None else argumentos)
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    opcoes = {a.lower() for a in argumentos if a.startswith("--")}
    teste_seco = None
    for n, a in enumerate(argumentos):
        if a.lower() == "--teste-seco":
            if n + 1 >= len(argumentos) or argumentos[n + 1].startswith("--"):
                return 2
            teste_seco = os.path.abspath(argumentos[n + 1])

    if "--desinstalar" in opcoes:
        if "--silencioso" in opcoes:
            resultado = desinstalar(Relator(_arquivo_de_log()))
            if resultado["ok"]:
                agendar_remocao(resultado["pasta"])
            return 0 if resultado["ok"] else 1
        return Janela("desinstalar").rodar()

    if teste_seco and "--janela" not in opcoes:
        return 0 if instalar(Relator(_arquivo_de_log(teste_seco)), teste_seco=teste_seco)["ok"] else 1
    if "--silencioso" in opcoes:
        return 0 if instalar(Relator(_arquivo_de_log()))["ok"] else 1
    return Janela("instalar", teste_seco=teste_seco).rodar()


if __name__ == "__main__":
    sys.exit(principal())
