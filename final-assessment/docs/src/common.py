"""Общее для сборки отчета и презентации: шрифты, цвета, пути."""

from pathlib import Path

import matplotlib
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

DOCS = Path(__file__).resolve().parents[1]
FIGURES = DOCS / "figures"

INK = colors.HexColor("#0b0b0b")
MUTED = colors.HexColor("#52514e")
ACCENT = colors.HexColor("#2a78d6")
ORANGE = colors.HexColor("#eb6834")
GRID = colors.HexColor("#d9d8d1")
HEADER_FILL = colors.HexColor("#eef3fa")
GOOD = colors.HexColor("#006300")
BAD = colors.HexColor("#b3261e")

FONT = "DejaVuSans"
FONT_BOLD = "DejaVuSans-Bold"


def register_fonts() -> None:
    """Подключает шрифт с кириллицей. Он поставляется вместе с matplotlib,
    поэтому сборка не зависит от шрифтов операционной системы."""
    folder = Path(matplotlib.__file__).parent / "mpl-data" / "fonts" / "ttf"
    pdfmetrics.registerFont(TTFont(FONT, str(folder / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_BOLD, str(folder / "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=FONT_BOLD, italic=FONT, boldItalic=FONT_BOLD)
