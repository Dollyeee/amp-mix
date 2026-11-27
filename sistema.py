"""Saida de som padrao do Windows: listar dispositivos, ler e trocar o padrao."""

import ctypes
import winreg
from ctypes import POINTER, c_int, c_void_p, c_wchar_p

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

_CHAVE = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
_PREFIXO = "{0.0.0.00000000}."
_P_DESCRICAO = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"
_P_INTERFACE = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Activate"),
        COMMETHOD([], HRESULT, "OpenPropertyStore"),
        COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_void_p), "id")),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints"),
        COMMETHOD(
            [], HRESULT, "GetDefaultAudioEndpoint",
            (["in"], c_int, "fluxo"), (["in"], c_int, "papel"),
            (["out"], POINTER(POINTER(IMMDevice)), "dispositivo"),
        ),
    ]


class IPolicyConfig(IUnknown):
    """Interface nao documentada que o proprio Windows usa para trocar o padrao."""

    _iid_ = GUID("{F8679F50-850A-41CF-9C72-430F290290C8}")
    _methods_ = [
        COMMETHOD([], HRESULT, nome)
        for nome in (
            "GetMixFormat", "GetDeviceFormat", "ResetDeviceFormat", "SetDeviceFormat",
            "GetProcessingPeriod", "SetProcessingPeriod", "GetShareMode", "SetShareMode",
            "GetPropertyValue", "SetPropertyValue",
        )
    ] + [
        COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], c_wchar_p, "id"), (["in"], c_int, "papel")),
    ]


_CLSID_ENUMERADOR = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_CLSID_POLITICA = GUID("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")


def listar_entradas():
    """Dispositivos de gravacao ativos: lista de (id, nome), em ordem alfabetica."""
    return _listar(_CHAVE.replace("Render", "Capture"), "{0.0.1.00000000}.")


def listar_saidas():
    """Dispositivos de reproducao ativos: lista de (id, nome), em ordem alfabetica."""
    return _listar(_CHAVE, _PREFIXO)


def _listar(chave, prefixo):
    saidas = []
    _PREFIXO = prefixo
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, chave) as raiz:
            for n in range(winreg.QueryInfoKey(raiz)[0]):
                guid = winreg.EnumKey(raiz, n)
                try:
                    with winreg.OpenKey(raiz, guid) as k:
                        if winreg.QueryValueEx(k, "DeviceState")[0] != 1:
                            continue
                    with winreg.OpenKey(raiz, guid + r"\Properties") as p:
                        descricao = winreg.QueryValueEx(p, _P_DESCRICAO)[0]
                        interface = winreg.QueryValueEx(p, _P_INTERFACE)[0]
                except OSError:
                    continue
                saidas.append((_PREFIXO + guid, f"{descricao} ({interface})"))
    except OSError:
        pass
    return sorted(saidas, key=lambda s: s[1].lower())


_CHAVE_VOICEMEETER = r"Microsoft\Windows\CurrentVersion\Uninstall\VB:Voicemeeter {17359A74-1236-5467}"


def voicemeeter_instalado(saidas=None):
    """True se o Voicemeeter (qualquer edicao) esta instalado nesta maquina.

    Olha o registro de desinstalacao e, por garantia, os dispositivos de audio
    que o driver dele cria ("Voicemeeter Input" etc.).
    """
    for raiz in ("SOFTWARE\\WOW6432Node\\", "SOFTWARE\\"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, raiz + _CHAVE_VOICEMEETER):
                return True
        except OSError:
            pass
    if saidas is None:
        saidas = listar_saidas()
    return any("voicemeeter" in nome.lower() for _, nome in saidas)


def saida_padrao():
    """Id do dispositivo de reproducao padrao (ou None)."""
    return _padrao(0)


def entrada_padrao():
    """Id do dispositivo de gravacao (microfone) padrao (ou None)."""
    return _padrao(1)


def _padrao(fluxo, papel=0):
    """papel: 0 = sons/console, 1 = multimidia, 2 = comunicacao (chamadas)."""
    try:
        enum = comtypes.CoCreateInstance(_CLSID_ENUMERADOR, IMMDeviceEnumerator, comtypes.CLSCTX_ALL)
        ponteiro = enum.GetDefaultAudioEndpoint(fluxo, papel).GetId()
        try:
            return ctypes.wstring_at(ponteiro)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(c_void_p(ponteiro))
    except Exception:
        return None


def _politica():
    return comtypes.CoCreateInstance(_CLSID_POLITICA, IPolicyConfig, comtypes.CLSCTX_ALL)


def definir_saida_padrao(id_dispositivo):
    """Torna o dispositivo o padrao de sons e multimidia.

    O padrao de comunicacao (chamadas) so acompanha se ja era o mesmo aparelho: quem
    separou um headset para chamadas continua com ele; quem usa um aparelho so (fone,
    TV) troca tudo junto. Serve para reproducao e para gravacao: o id diz o tipo.
    """
    fluxo = 1 if id_dispositivo.startswith("{0.0.1.") else 0
    principal, chamadas = _padrao(fluxo, 0), _padrao(fluxo, 2)
    junto = not chamadas or not principal or chamadas.lower() == principal.lower()
    politica = _politica()
    for papel in (0, 1, 2) if junto else (0, 1):
        politica.SetDefaultEndpoint(id_dispositivo, papel)


definir_padrao = definir_saida_padrao


def _pasta_conhecida(guid, reserva):
    """Pasta do Windows (Area de Trabalho, Documentos), mesmo se a pessoa mudou de lugar ou usa OneDrive."""
    try:
        ponteiro = c_void_p()
        sh = ctypes.windll.shell32
        sh.SHGetKnownFolderPath.argtypes = [POINTER(GUID), ctypes.c_uint, c_void_p, POINTER(c_void_p)]
        if sh.SHGetKnownFolderPath(ctypes.byref(GUID(guid)), 0, None, ctypes.byref(ponteiro)) == 0:
            try:
                return ctypes.wstring_at(ponteiro)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(ponteiro)
    except Exception:
        pass
    import os
    return os.path.join(os.path.expanduser("~"), reserva)


def pasta_area_de_trabalho():
    return _pasta_conhecida("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "Desktop")


def pasta_documentos():
    return _pasta_conhecida("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "Documents")


def padroes():
    """Todos os padroes do Windows: {(fluxo, papel): id}. Para guardar e restaurar depois."""
    return {(f, p): _padrao(f, p) for f in (0, 1) for p in (0, 1, 2)}


def restaurar_padroes(guardados):
    """Volta cada papel ao dispositivo guardado por padroes(). Devolve os que mudaram."""
    mudou = []
    politica = None
    for (fluxo, papel), alvo in guardados.items():
        atual = _padrao(fluxo, papel)
        if alvo and (atual or "").lower() != alvo.lower():
            politica = politica or _politica()
            politica.SetDefaultEndpoint(alvo, papel)
            mudou.append((fluxo, papel))
    return mudou

# --- icone sempre visivel na barra de tarefas (Windows 11) ------------------
_CHAVE_ICONES = r"Control Panel\NotifyIconSettings"


def _entradas_icone(exe):
    """Chaves do registro em que o Windows guarda o icone da bandeja deste executavel."""
    import os

    alvo = os.path.normcase(os.path.abspath(exe))
    achadas = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _CHAVE_ICONES) as raiz:
            for n in range(winreg.QueryInfoKey(raiz)[0]):
                nome = winreg.EnumKey(raiz, n)
                try:
                    with winreg.OpenKey(raiz, nome) as k:
                        caminho = winreg.QueryValueEx(k, "ExecutablePath")[0]
                except OSError:
                    continue
                if os.path.normcase(str(caminho)) == alvo:
                    achadas.append(nome)
    except OSError:
        pass
    return achadas


def icone_visivel(exe):
    """True se o icone fica fora da setinha; None se o Windows nao tem esse registro (Windows 10)."""
    nomes = _entradas_icone(exe)
    if not nomes:
        return None
    for nome in nomes:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _CHAVE_ICONES + "\\" + nome) as k:
                if winreg.QueryValueEx(k, "IsPromoted")[0] == 1:
                    return True
        except OSError:
            pass
    return False


def definir_icone_visivel(exe, visivel):
    """Mostra (ou esconde na setinha) o icone. Devolve False se o Windows ainda nao o registrou."""
    nomes = _entradas_icone(exe)
    for nome in nomes:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _CHAVE_ICONES + "\\" + nome, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "IsPromoted", 0, winreg.REG_DWORD, 1 if visivel else 0)
    return bool(nomes)


# --- iniciar com o Windows --------------------------------------------------
_CHAVE_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_NOME_RUN = "AmplificadorMic"


def comando_inicio():
    """Linha de comando que abre o app escondido na bandeja."""
    import os
    import sys

    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --bandeja'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "amplificador.py")
    return f'"{pythonw}" "{script}" --bandeja'


def inicia_com_windows():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _CHAVE_RUN) as k:
            return bool(winreg.QueryValueEx(k, _NOME_RUN)[0])
    except OSError:
        return False


def definir_inicio_com_windows(ligar):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _CHAVE_RUN, 0, winreg.KEY_SET_VALUE) as k:
        if ligar:
            winreg.SetValueEx(k, _NOME_RUN, 0, winreg.REG_SZ, comando_inicio())
        else:
            try:
                winreg.DeleteValue(k, _NOME_RUN)
            except OSError:
                pass
