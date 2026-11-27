<p align="center"><img src="docs/assets/icone.png" width="96" alt=""></p>

<h1 align="center">AMP//MIX</h1>

<p align="center">
  Microfone mais alto, sem ruído. Mixer por programa e soundboard para Windows.<br>
  <b><a href="https://dollyeee.github.io/amp-mix/">Site e demonstração</a></b> ·
  <b><a href="https://github.com/Dollyeee/amp-mix/releases/latest/download/Instalar-AMP-MIX.exe">Baixar para Windows</a></b> ·
  <a href="https://github.com/Dollyeee/amp-mix/releases">Todas as versões</a>
</p>

<p align="center"><img src="docs/assets/compartilhar.png" width="820" alt="AMP//MIX: tela do microfone com sinal ao vivo, ganho e tratamento da voz"></p>

## Instalar

1. Baixe **[Instalar-AMP-MIX.exe](https://github.com/Dollyeee/amp-mix/releases/latest/download/Instalar-AMP-MIX.exe)**.
2. Abra o arquivo. O Windows pode mostrar o aviso do SmartScreen (o app não é assinado): clique em **Mais informações → Executar assim mesmo**.
3. O instalador copia o app, cria os atalhos e, se faltar, baixa do site oficial e instala o **VB-CABLE** (o cabo virtual que vira o "microfone amplificado"). O Windows pede permissão de administrador só para esse driver.
4. No Discord, jogo ou OBS, escolha **CABLE Output** como microfone.

Depois disso o app **se atualiza sozinho**: procura versões novas no GitHub, baixa em segundo plano, confere se o arquivo é idêntico ao publicado e troca na próxima vez que abrir.

Requisitos: Windows 10 (versão 2004 ou mais nova) ou Windows 11.

## O que ele faz

| | |
|---|---|
| **Microfone amplificado** | Até +40 dB com limitador. A voz tratada sai no **CABLE Output**, que os outros programas usam como microfone. |
| **Redutor de ruído com IA** | RNNoise: tira ventilador, chiado e teclado inclusive durante a fala. Nos testes, o ruído nas pausas caiu de −30 para −58 dB (ventilador) e de −36 para −75 dB (teclado). |
| **Tratamento da voz** | Tira-chiado (aprende o fundo constante do microfone e tira só ele, cerca de 13 dB a menos sem mexer na voz), portão de ruído, ganho automático, corte de graves, equalizador de 3 bandas, retorno e teste de voz (grava 5 s e toca de volta). |
| **Aperte para falar e efeitos** | O microfone só abre segurando uma tecla ou o botão lateral do mouse, em qualquer app. Efeitos de voz: grave, fina, robô e eco. |
| **Mixer por programa** | Volume, mudo e saída de cada programa; um programa pode tocar em duas saídas ao mesmo tempo. |
| **Teto de volume** | Abaixa na hora o programa que passar do limite (vídeo alto, grito na chamada) e devolve aos poucos. |
| **Abaixa quando falam** | Enquanto alguém fala no Discord (ou no programa escolhido), o jogo e a música descem e voltam quando a pessoa para. |
| **Fone ↔ TV** | Troca a saída do PC com um clique, com apelidos, dispositivos ocultos e perfis ("Jogo", "Filme"). Um perfil pode entrar sozinho quando um programa abre e sair quando ele fecha. |
| **Soundboard e clipes** | Efeitos que tocam dentro do microfone virtual, com atalho de teclado. Um atalho salva os últimos 30 s do som do PC (com a sua voz), e o clipe pode virar efeito. |
| **Bandeja** | Mini-mixer no clique do ícone, roda do mouse no ícone para o volume geral, atalhos globais, início com o Windows. Avisa quando o microfone desconecta e volta. |
| **Ajuda** | "Gerar diagnóstico" cria um arquivo na Área de Trabalho com tudo o que ajuda a achar um problema. |

<p align="center">
  <img src="docs/assets/tela-mixer.webp" width="270" alt="Aba Mixer">
  <img src="docs/assets/tela-voz.webp" width="270" alt="Tratamento da voz">
  <img src="docs/assets/tela-mini.webp" width="200" alt="Mini-mixer da bandeja">
</p>

Se o **Voicemeeter** estiver instalado, o app mostra um aviso: os dois disputam o roteamento do som.

## Para quem mantém o projeto

- Rodar pelo código: `pip install -r requirements.txt`, `pip install --no-deps pyrnnoise==0.4.6` e `python amplificador.py`.
- Gerar os executáveis: `compilar.bat` (app) e depois `compilar_instalador.bat` (instalador).
- **Testes**: `python testes\rodar.py` (uns 5 minutos; `--rede` inclui os downloads do instalador, `--carga` repete o teste de pipocadas com o processador a 100%). Precisa do VB-CABLE e do *Steam Streaming Speakers*, para onde vai todo o som dos testes. O app aberto é fechado e reaberto no fim. Uma janela de teste clica sozinha, então não use o teclado nesse tempo. O que os testes mudam no Windows é conferido e devolvido no fim.
- **Publicar uma versão nova**: aumente `VERSAO` em `amplificador.py` e rode `publicar.bat "o que mudou"`. O script compila, envia o código e cria a versão no GitHub com os dois executáveis; os apps instalados se atualizam sozinhos.
- **Site** (pasta `docs/`, publicado no GitHub Pages): `python gerar_site.py` refaz a demonstração a partir da interface atual e tira as fotos de cada aba.
