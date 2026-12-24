from pathlib import Path

from PIL import Image


def make_icon():
    folder = Path(__file__).resolve().parent
    image = Image.open(folder / 'chipview.png').convert('RGBA')
    image.save(folder / 'chipview.ico',
               sizes=[(size, size) for size in (16, 20, 24, 32, 48, 64, 128, 256)])


if __name__ == '__main__':
    make_icon()
