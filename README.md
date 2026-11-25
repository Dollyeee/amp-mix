# AMP//MIX

Amplificador de microfone e mixer por programa para Windows, com tema neon que segue a cor de destaque do sistema.

## Instalar

1. Baixe **Instalar-AMP-MIX.exe** na [última versão](../../releases/latest).
2. Abra o arquivo. O Windows pode mostrar o aviso do SmartScreen (o app não é assinado): clique em **Mais informações → Executar assim mesmo**.
3. O instalador copia o app, cria os atalhos e, se faltar, baixa do site oficial e instala o **VB-CABLE** (o cabo virtual que vira o "microfone amplificado"). O Windows pede permissão de administrador só para esse driver.

Depois disso o app **se atualiza sozinho**: ele procura versões novas no GitHub, baixa em segundo plano e troca na próxima vez que abrir (ou na hora, pelo aviso na tela ou pelo menu do ícone).

Requisitos: Windows 10 (versão 2004 ou mais nova) ou Windows 11.

## O que ele faz

**Microfone**
- Ganho de até +40 dB com limitador (a voz não distorce).
- Redutor de ruído, ganho automático, corte de graves e equalizador de 3 bandas.
- Retorno opcional (ouvir a própria voz no fone).
- A voz tratada sai no **CABLE Output**: escolha esse microfone no Discord, no jogo ou no OBS, ou deixe o app torná-lo o microfone padrão do Windows.
- Se o microfone ou o fone desconectar, a transmissão volta sozinha quando ele reaparecer.

**Mixer**
- Troca a saída de som do PC (fone, TV, caixa) com um clique, com apelidos e opção de esconder dispositivos.
- Volume, mudo e saída de cada programa; um programa também pode tocar em uma segunda saída ao mesmo tempo.
- **Teto de volume**: abaixa na hora o programa que passar do limite (vídeo que abre alto, alguém gritando na chamada) e devolve o volume aos poucos.
- Perfis ("Jogo", "Filme"…) que trazem de volta saída e volumes.

**Sons**
- Soundboard: efeitos que tocam dentro do microfone virtual, com atalho de teclado.

**No dia a dia**
- Ícone na bandeja com mini-mixer (clique no ícone) e menu rápido.
- Atalhos de teclado globais (mutar, trocar a saída, ganho).
- Pode iniciar junto com o Windows, escondido na bandeja.

Se o **Voicemeeter** estiver instalado, o app mostra um aviso: os dois disputam o roteamento do som.

## Para quem mantém o projeto

- Rodar pelo código: `pip install -r requirements.txt` e `python amplificador.py`.
- Gerar os executáveis: `compilar.bat` (app) e depois `compilar_instalador.bat` (instalador).
- **Publicar uma versão nova**: aumente `VERSAO` em `amplificador.py` e rode `publicar.bat "o que mudou"`. O script compila, envia o código, cria a versão no GitHub com os dois executáveis, e os apps instalados se atualizam sozinhos.
