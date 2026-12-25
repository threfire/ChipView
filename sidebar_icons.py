"""在 24 × 24 的统一坐标系绘制工作区图标。"""

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageTk


# 折线以圆头衔接，坐标保留 2px 外边距。
STROKES = {
    'editor': [(7, 6, 1.5, 12, 7, 18), (17, 6, 22.5, 12, 17, 18), (14, 3, 10, 21)],
    'wave': [(1, 13, 6, 13, 10, 4, 14, 20, 18, 11, 23, 11)],
    'monitor': [(3, 4, 21, 4, 21, 18, 3, 18, 3, 4),
                (6, 14, 9, 11, 12, 13, 16, 8, 18, 10), (12, 18, 12, 22), (8, 22, 16, 22)],
    'explorer': [(3, 7, 3, 21, 16, 21), (8, 3, 16, 3, 21, 8, 21, 17, 8, 17, 8, 3),
                 (16, 3, 16, 8, 21, 8)],
    'file': [(5, 2, 14, 2, 19, 7, 19, 22, 5, 22, 5, 2), (14, 2, 14, 7, 19, 7)],
    'folder': [(2, 19, 2, 5, 9, 5, 11, 8, 21, 8, 21, 19, 2, 19)],
    'connection': [(8.5, 3, 8.5, 8), (15.5, 3, 15.5, 8), (4, 8, 20, 8),
                   (6, 8, 6, 13, 10, 17, 14, 17, 18, 13, 18, 8), (12, 17, 12, 22)],
    'variables': [(7, 3, 5, 4, 5, 10, 2, 12, 5, 14, 5, 20, 7, 21),
                  (17, 3, 19, 4, 19, 10, 22, 12, 19, 14, 19, 20, 17, 21), (9, 9, 15, 15), (15, 9, 9, 15)],
    'flash': [(14, 2, 4, 14, 11, 14, 10, 22, 20, 10, 13, 10, 14, 2)],
    'download': [(12, 2, 12, 15), (6.5, 10, 12, 15.5, 17.5, 10), (3, 16, 3, 21, 21, 21, 21, 16)],
    'save': [(4, 3, 16, 3, 21, 8, 21, 21, 3, 21, 3, 3, 4, 3), (8, 3, 8, 9, 15, 9, 15, 3),
             (7, 21, 7, 14, 17, 14, 17, 21)],
    'analysis': [(3, 13, 3, 16), (7.5, 7, 7.5, 19), (12, 3, 12, 21), (16.5, 9, 16.5, 17), (21, 6, 21, 14)],
    'agent': [],
    'debug': [],
    'play': [(6, 3, 20, 12, 6, 21, 6, 3)],
    'pause': [(8, 4, 8, 20), (16, 4, 16, 20)],
    'once': [(4, 4, 16, 12, 4, 20, 4, 4), (20, 4, 20, 20)],
    'build': [(4, 18, 12, 10), (7, 5, 12, 3, 21, 12, 17, 16, 7, 5), (14, 12, 6, 21, 3, 18, 4, 17)],
    'search': [(15, 15, 21, 21)],
    'close': [(4, 4, 20, 20), (4, 20, 20, 4)],
    'minimize': [(4, 12, 20, 12)],
    'chevron-down': [(5, 9, 12, 16, 19, 9)],
    'chevron-up': [(5, 15, 12, 8, 19, 15)],
    'left': [(15, 5, 8, 12, 15, 19)],
    'right': [(9, 5, 16, 12, 9, 19)],
    'tree-right': [(7, 6, 16, 12, 7, 18)],
    'tree-down': [(5, 7, 12, 14, 19, 7)],
    'plus': [(4, 12, 20, 12), (12, 4, 12, 20)],
    'refresh': [(15, 8, 21, 8, 21, 2), (3, 22, 3, 16, 9, 16)],
    'follow': [(12, 1, 12, 6), (12, 18, 12, 23), (1, 12, 6, 12), (18, 12, 23, 12)],
    'expand': [(4, 10, 4, 4, 10, 4), (14, 4, 20, 4, 20, 10),
               (4, 14, 4, 20, 10, 20), (14, 20, 20, 20, 20, 14)],
    'layout': [(9, 4, 9, 20)],
    'left-pane': [],
    'right-pane': [],
    'trash': [(3, 6, 21, 6), (6, 6, 7, 21, 17, 21, 18, 6), (9, 6, 9, 3, 15, 3, 15, 6)],
    'pan': [(2, 12, 22, 12), (12, 2, 12, 22), (5, 9, 2, 12, 5, 15), (19, 9, 22, 12, 19, 15),
            (9, 5, 12, 2, 15, 5), (9, 19, 12, 22, 15, 19)],
    'box': [(8, 3, 3, 3, 3, 8), (16, 3, 21, 3, 21, 8), (3, 16, 3, 21, 8, 21),
            (16, 21, 21, 21, 21, 16), (9, 12, 15, 12), (12, 9, 12, 15)],
    'appearance': [(3, 7, 8, 7), (14, 7, 21, 7), (3, 17, 12, 17), (18, 17, 21, 17)],
    'bell': [(6, 18, 18, 18, 16, 16, 16, 11, 15, 7, 12, 5, 9, 7, 8, 11, 8, 16, 6, 18),
             (10, 20, 11, 21, 13, 21, 14, 20)],
}


def render_icon(name, color, size):
    size = max(1, int(size))
    if name in ('agent', 'agent-active'):
        source = Image.open(Path(__file__).resolve().parent / 'assets' / 'agent.png').convert('RGBA')
        # 120×84 原图中仅对两眼及连线着色，保留头部轮廓和身体。
        face = (27, 24, 93, 47)
        if name == 'agent-active':
            mask = source.crop(face).convert('L').point(lambda value: 255 - value)
        tint = tuple(bytes.fromhex(color.lstrip('#')))
        pixels = []
        rgba = source.get_flattened_data() if hasattr(source, 'get_flattened_data') else source.getdata()
        for red, green, blue, alpha in rgba:
            luminance = (red * 299 + green * 587 + blue * 114) // 1000
            if luminance < 160:
                pixels.append((*tint, alpha * (255 - luminance) // 255))
            else:
                pixels.append((red, green, blue, alpha))
        source.putdata(pixels)
        if name == 'agent-active':
            source.paste('#00bd52', face, mask)
        return source.resize((size, size), Image.Resampling.LANCZOS)
    scale = 6
    image = Image.new('RGBA', (size * scale,) * 2)
    draw = ImageDraw.Draw(image)
    unit = size * scale / 24
    width = max(1, round(1.65 * unit))

    def coords(values):
        return tuple(round(v * unit) for v in values)

    def line(points):
        points = coords(points)
        draw.line(points, fill=color, width=width, joint='curve')
        r = max(.5, (width - 1) / 2)
        for x, y in zip(points[::2], points[1::2]):
            draw.ellipse((x-r, y-r, x+r, y+r), fill=color)

    def rect(box):
        draw.rounded_rectangle(coords(box), radius=2 * unit, outline=color, width=width)

    def ring(box):
        draw.ellipse(coords(box), outline=color, width=width)

    def circle(box):
        draw.ellipse(coords(box), fill=color)

    for path in STROKES.get(name, ()):
        line(path)
    if name == 'agent':
        draw.rounded_rectangle(coords((5, 7, 19, 20)), radius=3 * unit, outline=color, width=width)
        line((12, 3, 12, 6))
        circle(coords((10.5, 1.5, 13.5, 4.5)))
        circle(coords((8, 11, 10, 13)))
        circle(coords((14, 11, 16, 13)))
        line((9, 16, 15, 16))
    elif name == 'memory':
        rect((5, 5, 19, 19))
        for i in (8, 12, 16):
            line((2, i, 5, i))
            line((19, i, 22, i))
            line((i, 2, i, 5))
            line((i, 19, i, 22))
        line((9, 9, 15, 9, 15, 15, 9, 15, 9, 9))
        circle((11, 11, 13, 13))
    elif name == 'debug':
        # A compact bug silhouette keeps the debugger distinct from the memory chip.
        ring((8, 8, 16, 19))
        line((10, 8, 10, 6, 14, 6, 14, 8))
        line((9, 5, 7, 3))
        line((15, 5, 17, 3))
        line((8, 11, 5, 9))
        line((8, 15, 5, 15))
        line((8, 18, 5, 20))
        line((16, 11, 19, 9))
        line((16, 15, 19, 15))
        line((16, 18, 19, 20))
        line((12, 10, 12, 17))
    elif name == 'search':
        ring((3, 3, 16.5, 16.5))
    elif name == 'follow':
        ring((3, 3, 21, 21))
        draw.ellipse(coords((10, 10, 14, 14)), fill=color)
    elif name == 'refresh':
        for start in (25, 205):
            draw.arc(coords((2.5, 2.5, 21.5, 21.5)), start, start + 129, fill=color, width=width)
    elif name in ('stop', 'maximize'):
        rect((4, 4, 20, 20))
    elif name == 'layout':
        rect((1.5, 3, 22.5, 21))
    elif name in ('left-pane', 'right-pane'):
        rect((2.5, 3.5, 21.5, 20.5))
        divider = 8 if name == 'left-pane' else 16
        line((divider, 4, divider, 20))
        fill = (3.5, 4.5, 7, 19.5) if name == 'left-pane' else (17, 4.5, 20.5, 19.5)
        draw.rounded_rectangle(coords(fill), radius=unit, fill=color)
    elif name == 'appearance':
        ring((7, 3, 15, 11))
        ring((11, 13, 19, 21))
    elif name == 'dot':
        circle((5, 5, 19, 19))
    elif name not in STROKES:
        raise KeyError(name)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def make_icon(master, name, color, size=22):
    return ImageTk.PhotoImage(render_icon(name, color, size), master=master)


def make_bell_icon(master, color, unread=False, size=18, badge_color='#e74856'):
    image = render_icon('bell', color, size)
    if unread:
        draw = ImageDraw.Draw(image)
        radius = max(1.5, size * .14)
        center = size - radius - 1
        draw.ellipse((center - radius, 1, center + radius, 1 + radius * 2),
                     fill=badge_color, outline=badge_color)
    return ImageTk.PhotoImage(image, master=master)


def make_file_icon(master, extension, size=16):
    styles = {
        '.c': ('#519aba', 'C'), '.h': ('#8dc891', 'H'),
        '.cpp': ('#519aba', '+'), '.hpp': ('#8dc891', '#'),
        '.py': ('#e6c64a', 'P'), '.s': ('#7fb069', 'S'), '.asm': ('#7fb069', 'A'),
        '.json': ('#dcb67a', '{'), '.md': ('#42a5f5', 'M'), '.txt': ('#a0a0a0', 'T'),
        '.yaml': ('#cb9a45', 'Y'), '.yml': ('#cb9a45', 'Y'),
        '.toml': ('#9cdcfe', 'T'), '.ini': ('#9cdcfe', 'I'),
    }
    color, glyph = styles.get(extension.lower(), ('#858585', ''))
    image = render_icon('file', color, size)
    if glyph:
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.truetype('segoeui.ttf', max(5, size // 3))
        except OSError:
            font = ImageFont.load_default()
        draw.text((round(size * .38), round(size * .53)), glyph, fill=color, font=font)
    return ImageTk.PhotoImage(image, master=master)



def make_tree_file_icon(master, extension, size=16):
    icon = ImageTk.getimage(make_file_icon(master, extension, size))
    slot = size + 4
    image = Image.new('RGBA', (slot, size))
    image.alpha_composite(icon, (2, 0))
    return ImageTk.PhotoImage(image, master=master)


def make_tree_chevron_icon(master, arrow_color, opened=False, size=16):
    scale = 4
    slot = size + 4
    image = Image.new('RGBA', (slot * scale, size * scale))
    draw = ImageDraw.Draw(image)
    points = ((5, 3), (12, 8), (5, 13)) if not opened else ((5, 5), (9, 10), (13, 5))
    points = [(x * scale, y * scale) for x, y in points]
    width = max(5, round(1.8 * scale))
    draw.line(points, fill=arrow_color, width=width, joint='curve')
    for x, y in (points[0], points[-1]):
        draw.ellipse((x - width // 2, y - width // 2, x + width // 2, y + width // 2),
                     fill=arrow_color)
    image = image.resize((slot, size), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(image, master=master)



def make_icon_opacity(master, name, color, size=16, opacity=1.0):
    image = render_icon(name, color, size)
    alpha = image.getchannel('A').point(lambda value: round(value * opacity))
    image.putalpha(alpha)
    return ImageTk.PhotoImage(image, master=master)
