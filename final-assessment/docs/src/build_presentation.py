"""Собирает презентацию docs/presentation.pdf: 13 слайдов формата 16:9.

Запуск: python docs/src/build_presentation.py
"""

from __future__ import annotations

from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Frame, Paragraph, Spacer, Table, TableStyle

from common import (
    ACCENT, BAD, DOCS, FIGURES, FONT, FONT_BOLD, GOOD, GRID, HEADER_FILL, INK, MUTED, ORANGE,
    register_fonts,
)

OUT = DOCS / "presentation.pdf"
W, H = 960, 540
MARGIN = 48
TOP = H - 104          # верхняя граница области содержимого
BOTTOM = 44

register_fonts()

TEXT = ParagraphStyle("text", fontName=FONT, fontSize=17, leading=25, textColor=INK, spaceAfter=9)
SMALL = ParagraphStyle("small", parent=TEXT, fontSize=14, leading=20, spaceAfter=6)
BULLET = ParagraphStyle("bullet", parent=TEXT, leftIndent=20, bulletIndent=4)
BULLET_SMALL = ParagraphStyle("bullet_small", parent=SMALL, leftIndent=18, bulletIndent=4)
CELL = ParagraphStyle("cell", fontName=FONT, fontSize=13.5, leading=18, textColor=INK)
CELL_HEAD = ParagraphStyle("cell_head", parent=CELL, fontName=FONT_BOLD)
NOTE = ParagraphStyle("note", fontName=FONT, fontSize=12, leading=16, textColor=MUTED)

pdf = canvas.Canvas(str(OUT), pagesize=(W, H))
pdf.setTitle("Виртуальный датчик температуры ротора")
pdf.setAuthor("Тимушев Сергей Алексеевич")
slide_number = 0


def start(title: str) -> None:
    """Начинает слайд: заголовок, линия под ним, номер слайда."""
    global slide_number
    if slide_number:
        pdf.showPage()
    slide_number += 1
    pdf.setFillColor(INK)
    pdf.setFont(FONT_BOLD, 26)
    pdf.drawString(MARGIN, H - 66, title)
    pdf.setStrokeColor(ACCENT)
    pdf.setLineWidth(2.5)
    pdf.line(MARGIN, H - 82, MARGIN + 72, H - 82)
    pdf.setFillColor(MUTED)
    pdf.setFont(FONT, 11)
    pdf.drawRightString(W - MARGIN, 22, str(slide_number))


def flow(items: list, x: float, y_top: float, width: float, height: float) -> None:
    """Размещает абзацы и таблицы в прямоугольнике."""
    frame = Frame(x, y_top - height, width, height, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, showBoundary=0)
    rest = list(items)
    frame.addFromList(rest, pdf)
    if rest:
        raise ValueError(f"Слайд {slide_number}: содержимое не поместилось")


def bullets(items: list[str], style=BULLET) -> list:
    return [Paragraph(item, style, bulletText="•") for item in items]


def image(name: str, x: float, y_top: float, width: float, max_height: float, folder=FIGURES) -> float:
    """Рисует картинку, вписывая ее в заданные размеры. Возвращает нижнюю границу."""
    path = str(folder / name)
    pixel_w, pixel_h = ImageReader(path).getSize()
    scale = min(width / pixel_w, max_height / pixel_h)
    w, h = pixel_w * scale, pixel_h * scale
    pdf.drawImage(path, x + (width - w) / 2, y_top - h, w, h)
    return y_top - h


def table(rows: list[list[str]], widths: list[float], total: float) -> Table:
    data = [[Paragraph(cell, CELL_HEAD if i == 0 else CELL) for cell in row] for i, row in enumerate(rows)]
    scale = total / sum(widths)
    block = Table(data, colWidths=[w * scale for w in widths])
    block.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_FILL),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, GRID),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    return block


def tile(x: float, y_top: float, width: float, value: str, label: str, color=INK) -> None:
    """Плитка с крупным числом и подписью."""
    pdf.setStrokeColor(GRID)
    pdf.setLineWidth(1)
    pdf.roundRect(x, y_top - 96, width, 96, 8, stroke=1, fill=0)
    pdf.setFillColor(color)
    pdf.setFont(FONT_BOLD, 30)
    pdf.drawString(x + 14, y_top - 46, value)
    pdf.setFillColor(MUTED)
    pdf.setFont(FONT, 12.5)
    for i, line in enumerate(label.split("\n")):
        pdf.drawString(x + 14, y_top - 68 - i * 15, line)


FULL = W - 2 * MARGIN

# 1. Титул
slide_number = 1
pdf.setFillColor(INK)
pdf.setFont(FONT_BOLD, 34)
pdf.drawString(MARGIN, 348, "Виртуальный датчик температуры ротора")
pdf.drawString(MARGIN, 304, "тягового электродвигателя")
pdf.setFont(FONT, 19)
pdf.setFillColor(MUTED)
pdf.drawString(MARGIN, 262, "для диагностического ПО электромобиля")
pdf.setStrokeColor(ACCENT)
pdf.setLineWidth(3)
pdf.line(MARGIN, 232, MARGIN + 90, 232)
pdf.setFont(FONT, 15)
pdf.drawString(MARGIN, 196, "Итоговая аттестация курса «Инженер-архитектор в сфере искусственного интеллекта»")
pdf.drawString(MARGIN, 172, "Тимушев Сергей Алексеевич, Университет Иннополис")

# 2. Проблема
start("Проблема")
flow(bullets([
    "Температура ротора тягового двигателя в серийном автомобиле <b>не измеряется</b>: ротор вращается, датчик на нем дорог и ненадежен.",
    "Перегрев магнитов снижает момент, сильный перегрев размагничивает их необратимо.",
    "Блок управления оценивает температуру ротора внутри себя, но <b>диагностическому оборудованию она недоступна</b>.",
    "Датчики статора проверяются только на выход за диапазон. Датчик, ушедший на 20 °C, не обнаруживается.",
]) + [Spacer(1, 10), Paragraph(
    "<b>Задача:</b> по сигналам из шины CAN в реальном времени оценивать температуру ротора и проверять "
    "правдоподобие датчиков статора. Без изменения прошивки, на стороне диагностического ПО.", TEXT)],
    MARGIN, TOP, FULL, TOP - BOTTOM)

# 3. Требования
start("Требования и метрики успеха")
flow([table([
    ["Метрика", "Порог"],
    ["Средняя абсолютная ошибка (MAE) оценки ротора", "не более 5 °C"],
    ["95-й процентиль ошибки", "не более 10 °C"],
    ["Полнота обнаружения ухода датчика на 15 °C и более", "не менее 0,90"],
    ["Доля ложных срабатываний проверки датчика", "не более 0,05"],
    ["Время инференса на один отсчет", "менее 50 мс"],
    ["Достоверная оценка после подключения", "не позже 5 минут"],
], [5.4, 2.0], FULL), Spacer(1, 16)] + bullets([
    "Только сигналы, доступные в автомобиле: без составляющих тока и напряжения по осям d и q.",
    "Модель работает локально на любом компьютере диагноста: без сети и тяжелых библиотек.",
], BULLET_SMALL), MARGIN, TOP, FULL, TOP - BOTTOM)

# 4. Данные
start("Данные")
tile_w = (FULL - 3 * 16) / 4
for i, (value, label) in enumerate([
    ("1,33 млн", "строк, частота 2 Гц"),
    ("69", "сессий записи,\n185 часов"),
    ("0", "пропусков\nи дубликатов"),
    ("0,8 %", "строк с ротором\nгорячее 100 °C"),
]):
    tile(MARGIN + i * (tile_w + 16), TOP, tile_w, value, label)
left = 400
flow(bullets([
    "Открытый датасет университета Падерборна: стенд, температура ротора измерена напрямую.",
    "Найдены сбои датчиков жидкости и воздуха: показания проваливаются, двигатель не реагирует.",
    "Правило очистки подобрано по данным, исправлено 1020 значений, ни одна строка не удалена.",
    "Слои в PostgreSQL: raw, cleaned, enriched, features.",
], BULLET_SMALL), MARGIN, TOP - 116, left - 16, TOP - 116 - BOTTOM)
image("sensor_glitch.png", MARGIN + left, TOP - 120, FULL - left, 250)

# 5. Архитектура
start("Архитектура")
image("architecture.png", MARGIN, TOP + 6, FULL, TOP - BOTTOM + 6, folder=DOCS)

# 6. Главная идея
start("Главная идея: модели нужна память")
bottom = image("baseline_session.png", MARGIN, TOP + 4, 520, 300)
flow(bullets([
    "Модель без памяти: при постоянных оборотах прогноз стоит на месте, а ротор час греется и час остывает.",
    "Решение: скользящие средние сигналов с постоянными времени от 1 до 40 минут.",
    "Сглаживание задано в секундах, поэтому модель не зависит от частоты данных.",
    "Один и тот же код считает признаки при обучении, в потоке и в API.",
], BULLET_SMALL), MARGIN + 540, TOP, FULL - 540, TOP - BOTTOM)
flow([Paragraph("Базовая модель на худшей тестовой сессии: ошибка 18,8 °C", NOTE)], MARGIN, bottom - 8, 520, 40)

# 7. Эксперименты
start("Эксперименты: четыре алгоритма")
flow([table([
    ["Алгоритм", "MAE, °C", "p95, °C"],
    ["Нейронная сеть", "2,56", "8,1"],
    ["Градиентный бустинг", "3,17", "9,9"],
    ["Случайный лес", "3,74", "12,3"],
    ["Линейная регрессия", "4,34", "13,2"],
    ["Базовая, без памяти", "9,50", "25,5"],
], [3.6, 1.3, 1.3], 400), Spacer(1, 12),
    Paragraph("Перекрестная проверка на 54 сессиях, подбор гиперпараметров для каждого алгоритма.", NOTE),
    Spacer(1, 10)] + bullets([
    "Память важнее алгоритма: признаки дают выигрыш в 2-3 раза, выбор алгоритма 1,8 °C.",
], BULLET_SMALL), MARGIN, TOP, 400, TOP - BOTTOM)
image("feature_sets.png", MARGIN + 424, TOP - 10, FULL - 424, 300)

# 8. Гипотезы
start("Проверка гипотез")
flow([table([
    ["Гипотеза", "Результат"],
    ["Сглаженные признаки снижают ошибку", "Подтверждена: на 5,2-6,4 °C"],
    ["Отказ от осей d и q стоит не больше 1 °C", "Частично: 0,4-0,6 °C у нелинейных моделей, 1,4 °C у линейной"],
    ["Бустинг точнее линейной регрессии", "Подтверждена: на 1,4 °C"],
    ["Температуры статора во входах помогают", "Частично: линейной модели на 1,8 °C, бустингу нет"],
    ["Точность сохраняется при 0,2 Гц вместо 2 Гц", "Подтверждена: разница меньше 0,01 °C"],
], [3.6, 4.4], FULL), Spacer(1, 14),
    Paragraph("Сравнение по ошибкам на сессиях: критерий Уилкоксона с поправкой Холма и бутстреп. "
              "Каждая гипотеза проверена на трех алгоритмах.", NOTE)],
    MARGIN, TOP, FULL, TOP - BOTTOM)

# 9. Финальная модель
start("Финальная модель: результат на тесте")
tile_w = (FULL - 3 * 16) / 4
for i, (value, label, color) in enumerate([
    ("3,83 °C", "MAE при требовании\nне более 5 °C", GOOD),
    ("9,26 °C", "95-й процентиль,\nтребование 10 °C", GOOD),
    ("в 2,7 раза", "точнее базовой\nмодели (10,47 °C)", INK),
    ("1,5 КБ", "файл модели ONNX,\n0,07 мс на отсчет", INK),
]):
    tile(MARGIN + i * (tile_w + 16), TOP, tile_w, value, label, color)
image("test_sessions.png", MARGIN, TOP - 112, 500, 230)
flow(bullets([
    "Линейная регрессия с регуляризацией: 133 числа, читается целиком.",
    "Выбрана до теста: лучшая наибольшая ошибка и переносимость.",
    "Нейронная сеть на тесте точнее (2,36 °C) и остается претендентом для A/B-теста.",
], BULLET_SMALL), MARGIN + 520, TOP - 116, FULL - 520, TOP - 116 - BOTTOM)

# 10. Проверка датчиков
start("Проверка датчиков статора")
bottom = image("sensor_fault.png", MARGIN, TOP + 4, 500, 300)
flow(bullets([
    "Модель предсказывает показание датчика по двум другим с ошибкой 0,4-0,8 °C.",
    "Смещение от 10 °C находится <b>всегда</b>, за 3-7 секунд.",
    "Ложных срабатываний 2,8 % при допустимых 5 %.",
    "Слабое место: залипание находится в 64 % случаев.",
    "При срабатывании оценку ротора дает резервная модель без датчиков статора.",
], BULLET_SMALL), MARGIN + 520, TOP, FULL - 520, TOP - BOTTOM)
flow([Paragraph("Внесено смещение датчика обмотки на 15 °C. Неисправности искусственные: настоящих в датасете нет.", NOTE)],
     MARGIN, bottom - 8, 500, 44)

# 11. Демонстрация
start("Система в работе")
image("interface.jpg", MARGIN, TOP + 6, 440, TOP - BOTTOM + 6, folder=DOCS)
flow(bullets([
    "Имитатор автомобиля шлет сигналы в Kafka.",
    "Обработчик считает оценку и фиксирует смещение только после записи в PostgreSQL.",
    "Оценки приходят в интерфейс по WebSocket.",
    "На 25-й минуте внесено смещение датчика: проверка сработала через 7,5 секунды, включилась резервная модель.",
    "Запись для демонстрации взята из тестовых сессий, типичная по ошибке.",
    "Все запускается одной командой Docker Compose.",
], BULLET_SMALL), MARGIN + 464, TOP, FULL - 464, TOP - BOTTOM)

# 12. Ограничения
start("Ограничения и что дальше")
half = (FULL - 32) / 2
flow([Paragraph("<b>Ограничения</b>", TEXT)] + bullets([
    "Один стендовый двигатель: для другого нужны записи с измеренной температурой ротора.",
    "Первые 20 минут после подключения оценка менее точна. Требование в 5 минут не выполнено.",
    "Неисправности датчиков внесены искусственно.",
    "Мало данных выше 100 °C.",
], BULLET_SMALL), MARGIN, TOP, half, TOP - BOTTOM)
flow([Paragraph("<b>Следующие шаги</b>", TEXT)] + bullets([
    "Сглаженные температуры статора в признаках: убрать запаздывание при сбросе оборотов.",
    "Нейронная сеть как следующая версия в A/B-тесте.",
    "Начальное состояние признаков по температурам статора: быстрее выходить на точность.",
    "Проверка датчиков статора переносится на автомобиль без измерения ротора.",
], BULLET_SMALL), MARGIN + half + 32, TOP, half, TOP - BOTTOM)

# 13. Итог
start("Итог")
tile_w = (FULL - 2 * 16) / 3
for i, (value, label, color) in enumerate([
    ("3,83 °C", "ошибка оценки ротора\nна независимых сессиях", GOOD),
    ("100 %", "смещений датчика от 10 °C\nобнаружено", GOOD),
    ("5 из 6", "требований по метрикам\nвыполнено", INK),
]):
    tile(MARGIN + i * (tile_w + 16), TOP, tile_w, value, label, color)
flow(bullets([
    "Полный цикл: требования, слои данных, эксперименты, потоковая обработка, API, интерфейс, контейнеры.",
    "Все шесть блоков задания реализованы. 191 тест, покрытие 89 %.",
    "Честно показано, что не получилось: время выхода на точность и залипание датчика.",
    "Модель работает локально на компьютере диагноста и переносится в диагностическое ПО.",
]), MARGIN, TOP - 122, FULL, TOP - 122 - BOTTOM)

pdf.showPage()
pdf.save()
print(f"Сохранено: {OUT.name}, слайдов: {slide_number}")
