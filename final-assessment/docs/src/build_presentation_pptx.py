"""Заполняет презентацию по шаблону Университета Иннополис.

Запуск:
    python docs/src/build_presentation_pptx.py <заготовка.pptx> <фото_автомобиля> docs/presentation.pptx

Заготовка: шаблон курса, в котором слайды уже расставлены в нужном порядке:
титул, текст с фото, три карточки, текст с числами и рисунком (несколько раз),
нумерованный список, две колонки, крупный тезис, завершающий слайд.
Скрипт подставляет текст и рисунки проекта, оформление шаблона не меняется.
"""

from __future__ import annotations

import copy
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

DOCS = Path(__file__).resolve().parents[1]
FIGURES = DOCS / "figures"


def shape(slide, shape_id: int):
    for item in slide.shapes:
        if item.shape_id == shape_id:
            return item
    raise KeyError(f"На слайде нет фигуры {shape_id}")


def set_text(slide, shape_id: int, paragraphs, size: float | None = None, gap: float = 0.0) -> None:
    """Заменяет текст фигуры, сохраняя оформление первого фрагмента шаблона.

    paragraphs: строка или список строк, по абзацу на строку. Перевод строки
    внутри абзаца задается символом новой строки.
    """
    if isinstance(paragraphs, str):
        paragraphs = [paragraphs]
    frame = shape(slide, shape_id).text_frame
    first = frame.paragraphs[0]._p
    for extra in frame.paragraphs[1:]:
        extra._p.getparent().remove(extra._p)

    run_proto = copy.deepcopy(first.find(qn("a:r")))
    for child in list(first):
        if child.tag in (qn("a:r"), qn("a:br"), qn("a:fld")):
            first.remove(child)
    if size is not None:
        run_proto.find(qn("a:rPr")).set("sz", str(int(size * 100)))
    paragraph_proto = copy.deepcopy(first)

    def fill(paragraph, text: str) -> None:
        end = paragraph.find(qn("a:endParaRPr"))
        parts = text.split("\n")
        for index, part in enumerate(parts):
            run = copy.deepcopy(run_proto)
            run.find(qn("a:t")).text = part
            nodes = [run]
            if index < len(parts) - 1:
                nodes.append(paragraph.makeelement(qn("a:br"), {}))
            for node in nodes:
                if end is not None:
                    end.addprevious(node)
                else:
                    paragraph.append(node)

    fill(first, paragraphs[0])
    last = first
    for text in paragraphs[1:]:
        new = copy.deepcopy(paragraph_proto)
        fill(new, text)
        last.addnext(new)
        last = new
    if gap:
        for paragraph in frame.paragraphs[1:]:
            paragraph.space_before = Pt(gap)


def remove(slide, *shape_ids: int) -> None:
    for shape_id in shape_ids:
        element = shape(slide, shape_id)._element
        element.getparent().remove(element)


def place_picture(slide, path: Path, box, mode: str = "contain", rounded: bool = False):
    """Ставит рисунок в прямоугольник box = (x, y, ширина, высота) в дюймах.

    contain: рисунок вписывается целиком и центрируется.
    cover: рисунок заполняет прямоугольник, лишнее обрезается по краям.
    """
    x, y, width, height = (Inches(value) for value in box)
    pixel_w, pixel_h = Image.open(path).size
    image_ratio, box_ratio = pixel_w / pixel_h, width / height
    if mode == "contain":
        if image_ratio > box_ratio:
            w, h = width, int(width / image_ratio)
        else:
            w, h = int(height * image_ratio), height
        picture = slide.shapes.add_picture(str(path), x + (width - w) // 2, y + (height - h) // 2, Emu(w), Emu(h))
    else:
        picture = slide.shapes.add_picture(str(path), x, y, width, height)
        if image_ratio > box_ratio:
            crop = (1 - box_ratio / image_ratio) / 2
            picture.crop_left = picture.crop_right = crop
        else:
            crop = (1 - image_ratio / box_ratio) / 2
            picture.crop_top = picture.crop_bottom = crop
    if rounded:
        # Скругленные углы, как у фотографий в шаблоне. Радиус задается в долях
        # меньшей стороны, умноженных на 100000.
        picture.auto_shape_type = MSO_SHAPE.ROUNDED_RECTANGLE
        geometry = picture._element.spPr.find(qn("a:prstGeom"))
        adjust = geometry.find(qn("a:avLst"))
        if adjust is None:
            adjust = geometry.makeelement(qn("a:avLst"), {})
            geometry.append(adjust)
        adjust.append(adjust.makeelement(qn("a:gd"), {"name": "adj", "fmla": "val 4000"}))
    return picture


def swap_picture(slide, shape_id: int, path: Path, mode: str = "contain", rounded: bool = False):
    """Заменяет рисунок шаблона своим на том же месте."""
    old = shape(slide, shape_id)
    box = tuple(value / 914400 for value in (old.left, old.top, old.width, old.height))
    remove(slide, shape_id)
    return place_picture(slide, path, box, mode, rounded)


def widen(slide, shape_id: int, width: float) -> None:
    shape(slide, shape_id).width = Inches(width)


def main(base: Path, car_photo: Path, out: Path) -> None:
    deck = Presentation(str(base))
    s = list(deck.slides)
    assert len(s) == 14, "заготовка должна содержать 14 слайдов"

    # 1. Титул. Фотография шаблона остается.
    set_text(s[0], 15, "ВИРТУАЛЬНЫЙ ДАТЧИК\nТЕМПЕРАТУРЫ РОТОРА", size=40)
    set_text(s[0], 16, "Итоговая аттестация\nТимушев Сергей Алексеевич\ngithub.com/tsergey88/Inopolis")

    # 2. Проблема
    set_text(s[1], 56, "ПРОБЛЕМА")
    set_text(s[1], 57, "Чего не видит диагност")
    set_text(s[1], 58, [
        "Температура ротора тягового двигателя в серийном электромобиле не измеряется: ротор вращается.",
        "Блок управления оценивает ее внутри себя, но диагностическому оборудованию эта оценка недоступна.",
        "Датчики статора обычно проверяются только на выход за диапазон. Смещение показаний даже на 25 °C не обнаруживается.",
        "Задача: по сигналам из шины CAN оценивать температуру ротора и проверять датчики статора на стороне диагностического ПО.",
    ], gap=10)
    swap_picture(s[1], 55, car_photo, mode="cover", rounded=True)

    # 3. Требования
    set_text(s[2], 39, "ТРЕБОВАНИЯ")
    set_text(s[2], 44, "Метрики успеха")
    set_text(s[2], 45, [
        "Средняя ошибка оценки ротора: не более 5 °C",
        "95-й процентиль ошибки: не более 10 °C",
        "Смещение датчика на 15 °C и более: полнота обнаружения не менее 0,90",
        "Ложные срабатывания: не более 5 %",
        "Время расчета одного отсчета: менее 50 мс",
        "Достоверная оценка после подключения: не позже 5 минут",
    ], gap=10)
    set_text(s[2], 40, "Только сигналы автомобиля")
    set_text(s[2], 41, "Без составляющих тока и напряжения по осям d и q: в шине CAN они обычно недоступны.")
    set_text(s[2], 42, "Локальная работа")
    set_text(s[2], 43, "Модель выполняется на компьютере диагноста: без сети и тяжелых библиотек.")

    # 4. Данные
    set_text(s[3], 67, "ДАННЫЕ")
    set_text(s[3], 68, "Открытый датасет университета Падерборна: стендовые записи тягового двигателя, "
                       "температура ротора измерена напрямую. Найдены сбои датчиков жидкости и воздуха, "
                       "исправлено 1020 значений.")
    set_text(s[3], 69, "1,3 млн")
    set_text(s[3], 70, "строк, 185 часов\nзаписи при 2 Гц")
    set_text(s[3], 71, "69")
    set_text(s[3], 72, "сессий: 54 в обучении,\n15 в тесте")
    swap_picture(s[3], 66, FIGURES / "sensor_glitch.png")

    # 5. Архитектура: на слайде остаются заголовок и схема.
    set_text(s[4], 82, "АРХИТЕКТУРА")
    remove(s[4], 80, 81, 83, 84, 85, 86, 87)
    place_picture(s[4], DOCS / "architecture.png", (0.62, 1.55, 18.77, 9.1))

    # 6. Главная идея
    widen(s[5], 56, 16.0)
    set_text(s[5], 56, "ГЛАВНАЯ ИДЕЯ: МОДЕЛИ НУЖНА ПАМЯТЬ")
    set_text(s[5], 57, "Температура зависит от предыстории")
    set_text(s[5], 58, [
        "Модель без памяти: при постоянных оборотах прогноз стоит на месте, а ротор час греется и час остывает.",
        "Решение: скользящие средние сигналов с постоянными времени от 1 до 40 минут.",
        "Сглаживание задано в секундах, поэтому модель не зависит от частоты данных.",
        "Один и тот же код считает признаки при обучении, в потоке и в API.",
    ], gap=10)
    swap_picture(s[5], 55, FIGURES / "baseline_session.png")

    # 7. Эксперименты
    widen(s[6], 96, 16.0)
    set_text(s[6], 96, "ЭКСПЕРИМЕНТЫ: ЧЕТЫРЕ АЛГОРИТМА")
    set_text(s[6], 97, "Перекрестная проверка на 54 сессиях, гиперпараметры подобраны для каждого алгоритма. "
                       "Память важнее алгоритма: сглаженные признаки снижают ошибку в 2-3 раза, выбор алгоритма дает 1,8 °C.")
    set_text(s[6], 98, "2,56")
    set_text(s[6], 99, "°C: нейронная сеть\nс памятью")
    set_text(s[6], 100, "9,50")
    set_text(s[6], 101, "°C: линейная модель\nбез памяти")
    remove(s[6], *range(102, 117))
    swap_picture(s[6], 95, FIGURES / "feature_sets.png")

    # 8. Гипотезы
    set_text(s[7], 39, "ПРОВЕРКА ГИПОТЕЗ")
    set_text(s[7], 44, "Подтверждены")
    set_text(s[7], 45, [
        "Сглаженные признаки снижают ошибку: на 5,2-6,4 °C.",
        "Градиентный бустинг точнее линейной регрессии: на 1,4 °C.",
        "Точность сохраняется при частоте 0,2 Гц вместо 2 Гц: разница меньше 0,01 °C.",
    ], gap=12)
    set_text(s[7], 40, "Подтверждены частично")
    set_text(s[7], 41, "Отказ от осей d и q стоит 0,4-1,4 °C. Температуры статора помогают линейной модели, а бустингу нет.")
    set_text(s[7], 42, "Как проверяли")
    set_text(s[7], 43, "Сравнение по ошибкам на сессиях: парный критерий Уилкоксона с поправкой Холма и бутстреп, на трех алгоритмах.")

    # 9. Результат на тесте
    set_text(s[8], 67, "РЕЗУЛЬТАТ НА ТЕСТЕ")
    set_text(s[8], 68, "15 отложенных сессий, 52 часа: в обучении и выборе модели не участвовали. "
                       "Финальная модель: линейная регрессия из 133 чисел. Модель без памяти дает на тесте 10,47 °C.")
    set_text(s[8], 69, "3,83")
    set_text(s[8], 70, "°C: средняя ошибка,\nтребование 5 °C")
    set_text(s[8], 71, "9,26")
    set_text(s[8], 72, "°C: 95-й процентиль,\nтребование 10 °C")
    swap_picture(s[8], 66, FIGURES / "test_sessions.png")

    # 10. Проверка датчиков
    widen(s[9], 82, 16.0)
    set_text(s[9], 82, "ПРОВЕРКА ДАТЧИКОВ СТАТОРА")
    remove(s[9], 80)
    swap_picture(s[9], 81, FIGURES / "sensor_fault.png")
    set_text(s[9], 83, "Модель предсказывает показание датчика по двум другим. Смещение от 10 °C обнаруживается "
                       "за несколько секунд, оценку ротора тогда дает резервная модель. "
                       "Слабое место: залипание обнаруживается в 64 % случаев.")
    set_text(s[9], 84, "100 %")
    set_text(s[9], 85, "смещений от 10 °C\nобнаружено")
    set_text(s[9], 86, "2,8 %")
    set_text(s[9], 87, "ложных срабатываний\nпри допустимых 5 %")

    # 11. Система в работе
    set_text(s[10], 129, "СИСТЕМА В РАБОТЕ")
    set_text(s[10], 130, "Имитатор автомобиля отправляет сигналы в Kafka: стендовая запись в ускоренном времени.")
    set_text(s[10], 132, "Обработчик считает оценку и фиксирует смещение только после записи в PostgreSQL. "
                         "Признаки хранятся в PostgreSQL (история) и Redis (последние значения).")
    set_text(s[10], 134, "Оценки и запас до предела магнитов (каталоги VAC и E-Magnets UK) приходят в интерфейс по WebSocket.")
    set_text(s[10], 136, "Смещение датчика обмотки обнаружено за 7,5 секунды, включилась резервная модель.")
    # Текст каждого пункта выравнивается по середине своей строки списка.
    for shape_id, row_top in ((130, 2.07), (132, 4.06), (134, 6.06), (136, 8.06)):
        item = shape(s[10], shape_id)
        item.left, item.top, item.width, item.height = Inches(2.76), Inches(row_top), Inches(7.9), Inches(1.68)
        item.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    swap_picture(s[10], 128, DOCS / "interface.jpg", rounded=True)

    # 12. Ограничения и следующие шаги
    widen(s[11], 24, 16.0)
    set_text(s[11], 24, "ОГРАНИЧЕНИЯ И ЧТО ДАЛЬШЕ")
    set_text(s[11], 25, "Ограничения")
    set_text(s[11], 26, [
        "Один стендовый двигатель: для другого нужны записи с измеренной температурой ротора.",
        "После подключения оценка выходит на точность за 20-40 минут. Требование в 5 минут не выполнено.",
        "Неисправности датчиков внесены искусственно.",
        "Мало данных выше 100 °C.",
    ], gap=10)
    set_text(s[11], 27, "A/B-тест и следующие шаги")
    set_text(s[11], 28, [
        "A/B, этап 1 выполнен на записанных тестовых сессиях: финальная модель точнее версии v0 на всех 15, "
        "проверка диапазона не обнаруживает ни одной внесенной неисправности.",
        "A/B, этапы 2-3: теневой режим в диагностическом ПО, затем сравнение в сервисных центрах.",
        "Кандидат на следующую версию: сглаженные температуры статора и оцененное начальное состояние. "
        "На перекрестной проверке ошибка 3,12 → 2,62 °C, после подключения точность за 5-20 минут вместо 20-40.",
        "В A/B-тест стоит взять и нейронную сеть: на тесте она точнее.",
    ], gap=10)

    # 13. Итог
    set_text(s[12], 158, "ОШИБКА ОЦЕНКИ РОТОРА 3,83 °C НА НЕЗАВИСИМЫХ СЕССИЯХ. ВСЕ СМЕЩЕНИЯ ДАТЧИКА "
                         "ОТ 10 °C ОБНАРУЖЕНЫ. МОДЕЛЬ 1,5 КБ МОЖЕТ РАБОТАТЬ ЛОКАЛЬНО НА КОМПЬЮТЕРЕ ДИАГНОСТА")
    widen(s[12], 159, 14.0)
    set_text(s[12], 159, "Итог: 5 из 6 требований выполнено; 233 теста, покрытие 91 %")

    # Номера слайдов в правом нижнем углу.
    number_shapes = {1: 59, 2: 46, 3: 73, 4: 88, 5: 59, 6: 117, 7: 46, 8: 73, 9: 88, 10: 138, 11: 29, 12: 160}
    for index, shape_id in number_shapes.items():
        set_text(s[index], shape_id, str(index + 1))

    # Свойства файла: шаблон приходит с чужим автором и датой.
    props = deck.core_properties
    props.author = props.last_modified_by = "Тимушев Сергей Алексеевич"
    props.title = "Виртуальный датчик температуры ротора"
    props.modified = datetime.now()

    deck.save(str(out))
    print(f"Сохранено: {out.name}, слайдов: {len(s)}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
