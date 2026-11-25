"""Gera icone.ico (microfone neon em fundo escuro chanfrado)."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

T = 1024
CIANO = (0, 240, 255, 255)
MAGENTA = (255, 43, 214, 255)
FUNDO = (10, 11, 18, 255)


def chanfro(m, c):
    return [(m + c, m), (T - m, m), (T - m, T - m - c), (T - m - c, T - m), (m, T - m), (m, m + c)]


def desenhar():
    base = Image.new("RGBA", (T, T), (0, 0, 0, 0))
    ImageDraw.Draw(base).polygon(chanfro(36, 170), fill=FUNDO)

    neon = Image.new("RGBA", (T, T), (0, 0, 0, 0))
    d = ImageDraw.Draw(neon)
    d.line(chanfro(48, 165) + [chanfro(48, 165)[0]], fill=(157, 77, 255, 255), width=20, joint="curve")
    g = 54  # espessura do traco
    d.rounded_rectangle((392, 170, 632, 590), radius=120, outline=CIANO, width=g, fill=(0, 70, 85, 255))
    d.arc((282, 300, 742, 740), start=0, end=180, fill=CIANO, width=g)
    d.line((512, 735, 512, 850), fill=CIANO, width=g)
    d.line((382, 850, 642, 850), fill=CIANO, width=g)
    d.line((730, 250, 900, 250), fill=MAGENTA, width=50)  # "+" de ganho
    d.line((815, 165, 815, 335), fill=MAGENTA, width=50)

    brilho = neon.filter(ImageFilter.GaussianBlur(26))
    mascara = Image.new("L", (T, T), 0)
    ImageDraw.Draw(mascara).polygon(chanfro(36, 170), fill=255)
    img = Image.alpha_composite(base, Image.composite(brilho, Image.new("RGBA", (T, T), (0, 0, 0, 0)), mascara))
    return Image.alpha_composite(img, neon)


if __name__ == "__main__":
    destino = Path(__file__).with_name("icone.ico")
    desenhar().save(destino, sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print("icone salvo em", destino)
