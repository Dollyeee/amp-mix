"""Gera o site (GitHub Pages, pasta docs/): demonstracao interativa a partir da interface real
do app, fotos de cada aba e a imagem de compartilhamento.

Uso: python gerar_site.py   (precisa do Microsoft Edge, que ja vem no Windows)
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

RAIZ = Path(__file__).resolve().parent
DOCS = RAIZ / "docs"
ASSETS = DOCS / "assets"
EDGE = next((p for p in (Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
                          Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe") if p.exists()), None)

FONTES = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
          '<link href="https://fonts.googleapis.com/css2?family=Chakra+Petch:wght@500;600;700'
          '&family=JetBrains+Mono:wght@500;700&display=swap" rel="stylesheet">'
          '<style>:root{--mono:"Cascadia Mono","JetBrains Mono",Consolas,monospace;'
          '--disp:Bahnschrift,"Chakra Petch","Segoe UI",sans-serif}</style>')


def montar_demo(origem, destino):
    """Copia uma tela do app ligando-a aos dados de exemplo (demo-api.js)."""
    html = (RAIZ / origem).read_text(encoding="utf-8")
    html = html.replace("</head>", FONTES + "\n</head>", 1)
    i = html.index("<script>")
    html = html[:i] + '<script src="demo-api.js"></script>\n' + html[i:]
    (DOCS / destino).write_text(html, encoding="utf-8")


def foto(pagina, nome, largura, altura, recorte=None):
    """Captura a pagina no Edge sem janela (2x para ficar nitido) e salva em WebP.
    recorte=(l, a): corta o canto superior esquerdo (o Edge sem janela tem largura minima)."""
    arquivo, _, ancora = pagina.partition("#")
    endereco = (DOCS / arquivo).as_uri() + "?foto" + (f"#{ancora}" if ancora else "")
    with tempfile.TemporaryDirectory() as perfil:
        png = Path(perfil) / "foto.png"
        subprocess.run([str(EDGE), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio",
                        f"--user-data-dir={perfil}", "--force-device-scale-factor=2",
                        f"--window-size={largura},{altura}", "--virtual-time-budget=6000",
                        f"--screenshot={png}", endereco], check=True, timeout=120,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        img = Image.open(png).convert("RGB")
    if recorte:
        img = img.crop((0, 0, recorte[0] * 2, recorte[1] * 2))
    img.save(ASSETS / f"{nome}.webp", quality=88, method=6)
    print(f"  {nome}.webp  {img.size[0]}x{img.size[1]}")
    return img


def compartilhamento(tela, mini):
    """Imagem 1200x630 que aparece quando o link e compartilhado."""
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), "#0c0a15")
    brilho = Image.new("RGB", (W, H), "#0c0a15")
    d = ImageDraw.Draw(brilho)
    d.ellipse((-200, -260, 520, 380), fill="#3a1a6e")
    d.ellipse((760, 330, 1380, 900), fill="#06414a")
    img = Image.blend(img, brilho.filter(ImageFilter.GaussianBlur(120)), 0.9)
    d = ImageDraw.Draw(img)
    for x in range(0, W, 40):
        d.line((x, 0, x, H), fill="#15112a")
    for y in range(0, H, 40):
        d.line((0, y, W, y), fill="#15112a")
    fonte = lambda tam, peso="bahnschrift.ttf": ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / peso), tam)
    titulo = fonte(96)
    titulo.set_variation_by_name("Bold")
    x = 64
    for parte, cor in (("AMP", "#9d4dff"), ("//", "#00f0ff"), ("MIX", "#ffffff")):
        d.text((x, 150), parte, font=titulo, fill=cor)
        x += d.textlength(parte, font=titulo)
    texto = fonte(34)
    d.text((66, 275), "Microfone mais alto, sem ruído.", font=texto, fill="#e8eefa")
    d.text((66, 322), "Mixer por programa e soundboard.", font=texto, fill="#e8eefa")
    pequeno = fonte(24)
    d.text((66, 410), "GRÁTIS · WINDOWS 10 E 11 · ATUALIZA SOZINHO", font=pequeno, fill="#00f0ff")
    janela = tela.resize((430, int(tela.height * 430 / tela.width)), Image.LANCZOS).crop((0, 0, 430, 560))
    sombra = Image.new("RGBA", (janela.width + 60, janela.height + 60), (0, 0, 0, 0))
    ImageDraw.Draw(sombra).rectangle((30, 30, janela.width + 30, janela.height + 30), fill=(157, 77, 255, 150))
    sombra = sombra.filter(ImageFilter.GaussianBlur(22))
    img.paste(sombra, (700, 20), sombra)
    img.paste(janela, (730, 50))
    ImageDraw.Draw(img).rectangle((730, 50, 730 + janela.width - 1, 50 + janela.height - 1), outline="#9d4dff", width=2)
    img.save(ASSETS / "compartilhar.png", optimize=True)
    print("  compartilhar.png  1200x630")


def main():
    if EDGE is None:
        sys.exit("Microsoft Edge nao encontrado")
    ASSETS.mkdir(parents=True, exist_ok=True)
    montar_demo("interface.html", "demo.html")
    montar_demo("mini.html", "demo-mini.html")
    sys.path.insert(0, str(RAIZ))
    from criar_icone import desenhar
    icone = desenhar()
    icone.resize((256, 256), Image.LANCZOS).save(ASSETS / "icone.png", optimize=True)
    icone.resize((64, 64), Image.LANCZOS).save(ASSETS / "favicon.png", optimize=True)
    print("fotos:")
    mic = foto("demo.html#mic", "tela-microfone", 660, 1000)
    foto("demo.html#mic@560", "tela-voz", 660, 1000)
    foto("demo.html#mixer", "tela-mixer", 660, 1000)
    foto("demo.html#sons", "tela-sons", 660, 860)
    foto("demo.html#ajustes", "tela-ajustes", 660, 1000)
    moldura = DOCS / "_foto-mini.html"
    moldura.write_text('<!doctype html><body style="margin:0;background:#0c0a15">'
                       '<iframe src="demo-mini.html?foto" style="width:370px;height:540px;border:0;display:block"></iframe>',
                       encoding="utf-8")
    try:
        mini = foto("_foto-mini.html", "tela-mini", 600, 600, recorte=(370, 540))
    finally:
        moldura.unlink()
    compartilhamento(mic, mini)


if __name__ == "__main__":
    main()
