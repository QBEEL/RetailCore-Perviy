r"""Пересобирает встроенную видеоинструкцию на Windows.

Из корня репозитория запустите:
    .\.venv\Scripts\python.exe -m tools.make_marking_tutorial --voice-model path\ru_RU-dmitri-medium.onnx
Для генерации нужны Pillow, ffmpeg (PATH или --ffmpeg) и Piper (PATH или --piper).
Модель dmitri и её .onnx.json: https://huggingface.co/rhasspy/piper-voices/tree/v1.0.0/ru/ru_RU/dmitri/medium
Профиль RetailCore временный, все коды и наименования вымышлены.
"""
from __future__ import annotations

import argparse
import csv
import os
import subprocess
import tempfile
import wave
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "app" / "ui" / "assets" / "marking-tutorial.mp4"
SIZE = (1280, 720)
INK = "#15213b"
MUTED = "#465877"
ACCENT = "#254fba"
PANEL = "#e8efff"

# Текст на экране передаёт те же действия, что и голос.
SCENES = [
    ("Обычный набор", "Подготовьте состав", [
        "Опубликуйте карточку типа «Набор» в Национальном каталоге.",
        "Укажите GTIN и количество каждого маркируемого товара на одну коробку.",
        "КИН — код коробки. КИ — код конкретного вложения.",
    ], (
        "Начнём с подарочного набора. В Национальном каталоге создайте и опубликуйте карточку типа «Набор».",
        "В карточке укажите, что лежит в одной коробке: код каждого маркируемого товара и сколько штук вы кладёте.",
        "У каждой коробки будет свой код набора. У каждого маркированного товара внутри — свой код.",
    )),
    ("Обычный набор", "Закажите КИН и отчитайтесь о нанесении", [
        "«Заказ кодов» → GTIN набора → тип SET.",
        "Для этого сценария выберите «Производство в РФ».",
        "«Печать и ввод в оборот» → нанесите этикетки → «Нанесение…». Дождитесь SUCCESS.",
    ], (
        "В «Заказе кодов» укажите код товара из карточки набора. В типе упаковки выберите «Набор».",
        "В этом примере способ выпуска — «Производство в России».",
        "Получите коды, распечатайте этикетки и наклейте их на коробки. Отправьте отчёт кнопкой «Нанесение» и дождитесь, пока его примут.",
    )),
    ("Обычный набор", "Свяжите коробку с вложениями", [
        "Откройте «Формирование наборов», укажите ИНН и группу КИН.",
        "Отсканируйте КИН или загрузите PDF/CSV. Из сохранённого блока можно нажать «В наборы…».",
        "Отдельно отсканируйте или загрузите КИ товаров в блок «Вложения набора (КИ)».",
    ], (
        "Откройте «Формирование наборов». Выберите свою организацию и товарную группу, в которой завели карточку набора.",
        "Отсканируйте код коробки или загрузите файл. Если коды уже есть в полученном блоке, нажмите «В наборы».",
        "Теперь добавьте марки с товаров. Для них есть отдельный блок «Вложения набора».",
    )),
    ("Обычный набор и адвент-календарь", "Проверьте и отправьте", [
        "«Проверить коды в ЧЗ». Для этого сценария вложения должны быть в обороте.",
        "Исправьте замечания. Нажмите «Сформировать набор в ЧЗ», проверьте данные и подпишите.",
        "«Статус документа» → дождитесь успешной обработки. При отказе откройте причину.",
    ], (
        "Проверьте коды в «Честном знаке». Для этого набора товары внутри уже должны быть в обороте.",
        "Если проверка нашла ошибки, исправьте их. Затем нажмите «Сформировать набор», сверьте данные и подпишите документ.",
        "После отправки нажмите «Статус документа» и дождитесь, пока его примут. Если документ отклонили, там будет причина.",
    )),
    ("Адвент-календарь", "Разделите ячейки по типу учёта", [
        "Сверьте GTIN и количество по карточке. Группа КИН должна совпадать с группой хотя бы одного вложения.",
        "Косметика по ОСУ: сканируйте марки с товаров. Парфюмерия: примите УПД и проверьте, что КИ перешли на ваш ИНН.",
        "Аксессуар без марки учтите в локальной спецификации.",
    ], (
        "Теперь соберём адвент-календарь с кремом и духами. Сверьте состав с карточкой: группа хотя бы одного товара должна совпадать с группой самого набора.",
        "Если косметику приняли по объёмно-сортовому учёту, сканируйте марки с упаковок. По духам примите документ поставщика и проверьте, что коды уже числятся за вами.",
        "Если косметичка не подлежит маркировке, укажите её в спецификации для склада.",
    )),
    ("Адвент-календарь", "Загрузите спецификацию и коды", [
        "Нажмите «Спецификация CSV/XLSX…». Укажите ячейку, товар, GTIN, группу и количество на коробку.",
        "Для товара без марки заполните «Маркируемый» = «Нет» и «В наличии».",
        "Добавляйте КИ по мере поставки. Сверяйте готовность по каждой строке и нажмите «Проверить коды в ЧЗ».",
    ], (
        "Загрузите спецификацию через одноимённую кнопку. В таблице укажите ячейку, товар, его код и группу, а также количество на одну коробку.",
        "У косметички в столбце «Маркируемый» поставьте «Нет». В столбце «В наличии» укажите, сколько штук уже приехало.",
        "Добавляйте марки по мере поставок. Таблица покажет, на сколько коробок хватает каждого товара. Перед сборкой проверьте коды в «Честном знаке».",
    )),
    ("Адвент-календарь", "Отправляйте полные коробки партиями", [
        "Пример. Из трёх коробок сейчас можно собрать две полные.",
        "В поле «Сейчас наборов» поставьте 2. Проверьте состав и подпишите документ на две коробки.",
        "Дождитесь успешного статуса. Когда поступит остаток, соберите и отправьте следующую партию.",
    ], (
        "Представьте: коды есть на три коробки, а духов пока хватает только на две.",
        "В поле «Сейчас наборов» поставьте два. Сверьте состав и подпишите документ на эти две полные коробки.",
        "Дождитесь, пока «Честный знак» примет документ. Когда приедут остальные товары, оформите следующую партию.",
    )),
]


def take_screenshots(folder: Path) -> dict[int, list[tuple[str, Image.Image]]]:
    os.environ["APPDATA"] = str(folder)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from app.core.marking import Contour, issue, sets
    from app.core.marking.orders import ReleaseMethod
    from app.core.settings import AppSettings
    from app.ui.marking_page import ORDER_TAB, SETS_TAB, MarkingPage
    from app.ui.theme import STYLESHEET, light_palette
    from app.ui.widgets.order_dialog import OrderDialog

    application = QApplication([])
    application.styleHints().setColorScheme(Qt.ColorScheme.Light)
    application.setStyle("Fusion")
    application.setFont(QFont("Segoe UI", 10))
    application.setPalette(light_palette())
    application.setStyleSheet(STYLESHEET)
    page = MarkingPage(AppSettings(marking_inn="0000000000", marking_tutorial_seen=True),
                       lambda *_: None)
    page.resize(1500, 1060)
    page.show()

    def capture(widget) -> Image.Image:
        application.processEvents()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        widget.grab().save(buffer, "PNG")
        return Image.open(BytesIO(bytes(buffer.data()))).convert("RGB")

    set_gtin, cream_gtin, perfume_gtin = "04610600250062", "04610600250109", "04610600250116"
    set_codes = [f"01{set_gtin}21DEMOSET{i}" for i in range(1, 4)]
    order_form = OrderDialog([], True, parent=page)
    order_form.group_box.setCurrentIndex(order_form.group_box.findData("cosmetics"))
    order_form.method_box.setCurrentIndex(
        order_form.method_box.findData(ReleaseMethod.PRODUCTION.value))
    order_form.cis_type_box.setCurrentIndex(order_form.cis_type_box.findData("SET"))
    order_form.show()
    packaging = capture(order_form.cis_type_box)
    production = capture(order_form.method_box)
    order_form.close()
    issue.save(issue.Batch(id="demo-calendar", contour=Contour.SANDBOX.value,
                          gtin=set_gtin, codes=set_codes, name="Адвент-календарь"))
    page.tabs.setCurrentIndex(ORDER_TAB)
    page.order_tabs.setCurrentIndex(1)
    page.reload_batches()
    page.batches.selectRow(0)
    order = [("Тип упаковки", packaging), ("Способ выпуска", production),
             ("Отчёт по нанесённым кодам", capture(page.batch_application_button))]
    page.tabs.setCurrentIndex(SETS_TAB)
    tab = page.sets_tab
    tab.inn_edit.setText("0000000000")
    tab.set_set_code(set_codes[0], quiet=True)
    load = [("Реквизиты участника", capture(tab.group_box)),
            ("КИН с коробки набора", capture(tab.set_file_button)),
            ("КИ с товаров внутри", capture(tab.file_button))]
    tab.add_code(f"01{cream_gtin}21DEMOITEM1", quiet=True)
    check = [("Перед подписанием", capture(tab.check_button)),
             ("После устранения замечаний", capture(tab.send_button))]
    tab._doc_id = "DEMO"
    tab._sync()
    check.append(("После отправки", capture(tab.poll_button)))
    tab._doc_id = ""
    tab.clear(force=True)
    spec_path = folder / "calendar.csv"
    with spec_path.open("w", encoding="utf-8", newline="") as file:
        csv.writer(file).writerows([
            ("Ячейка", "Наименование", "Маркируемый", "GTIN", "Товарная группа", "Количество", "В наличии"),
            (1, "Крем для рук", "Да", cream_gtin, "cosmetics", 1, ""),
            (2, "Духи", "Да", perfume_gtin, "perfumery", 1, ""),
            (3, "Косметичка", "Нет", "", "", 1, 3),
        ])
    tab._on_spec_loaded(sets.read_spec(str(spec_path)))
    tab.load_set_codes("\n".join(set_codes))
    tab.add_many("\n".join(
        f"01{gtin}21DEMOITEM{i}" for gtin, count in ((cream_gtin, 3), (perfume_gtin, 2))
        for i in range(1, count + 1)
    ))
    tab.spec_table.setFixedWidth(680)
    tab.spec_table.setColumnWidth(0, 54)
    tab.spec_table.setColumnWidth(2, 130)
    tab.spec_table.setColumnWidth(3, 171)
    tab.spec_table.setColumnWidth(4, 145)
    spec = [("Файл состава на одну коробку", capture(tab.spec_file_button)),
            ("Коды и остатки по каждой позиции", capture(tab.spec_table).crop((0, 0, 680, 115)))]
    tab.limit_box.setValue(2)
    batch = [("Готовность по всему тиражу", capture(tab.spec_label)),
             ("Сейчас наборов", capture(tab.limit_box))]
    tab._doc_id = "DEMO"
    tab._sync()
    batch.append(("После отправки", capture(tab.poll_button)))
    page.close()
    return {1: order, 2: load, 3: check, 5: spec, 6: batch}


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", size)


def draw_wrapped(draw: ImageDraw.ImageDraw, text: str, x: int, y: int,
                 width: int, face: ImageFont.FreeTypeFont, fill: str, line_height: int) -> int:
    line = ""
    for word in text.split():
        combined = f"{line} {word}".strip()
        if line and face.getlength(combined) > width:
            draw.text((x, y), line, font=face, fill=fill)
            y += line_height
            line = word
        else:
            line = combined
    draw.text((x, y), line, font=face, fill=fill)
    return y + line_height


def draw_scene(index: int, step: int, captures: list[tuple[str, Image.Image]]) -> Image.Image:
    part, title, bullets, _ = SCENES[index]
    frame = Image.new("RGB", SIZE, "#f4f7ff")
    draw = ImageDraw.Draw(frame)
    draw.text((58, 42), "RetailCore  /  Маркировка", font=font(21, True), fill=ACCENT)
    draw.text((1222, 42), part, font=font(21), fill=MUTED, anchor="ra")
    draw.text((58, 92), title, font=font(44, True), fill=INK)
    draw.rounded_rectangle((58, 179, 623, 599), 20, fill="white", outline=PANEL, width=2)
    y = 210
    for number, bullet in enumerate(bullets):
        active = number == step
        draw.ellipse((83, y + 6, 95, y + 18), fill=ACCENT if active else "#b6c3e1")
        y = draw_wrapped(draw, bullet, 111, y, 479, font(25, active),
                         INK if active else MUTED, 32) + 23

    draw.rounded_rectangle((648, 179, 1222, 599), 20, fill=PANEL)
    if captures:
        draw.text((673, 202), "В RetailCore", font=font(23, True), fill=ACCENT)
        for pos, (label, capture) in enumerate(captures):
            scale = min(1.65, 500 / capture.width, 86 / capture.height)
            sample = capture.resize((round(capture.width * scale), round(capture.height * scale)),
                                    Image.Resampling.LANCZOS)
            x = 683
            preview_y = 280 + pos * (112 if len(captures) == 3 else 128)
            selected = pos == min(step, len(captures) - 1)
            draw.text((x, preview_y - 39), label, font=font(21, selected), fill=INK)
            draw.rounded_rectangle((x - 8, preview_y - 8, x + sample.width + 8,
                                    preview_y + sample.height + 8), 8, fill="white",
                                   outline=ACCENT if selected else "#c3d0ef", width=3 if selected else 1)
            frame.paste(sample, (x, preview_y))
    else:
        rows = (("Коробка набора", "Один КИН на экземпляр"),
                ("Маркируемые товары", "КИ крема и КИ духов"),
                ("Косметичка", "Локальный учёт, если маркировка не требуется")) if index == 4 else (
                    ("Национальный каталог", "Карточка набора и GTIN вложений"),
                    ("Коробка", "КИН — идентификатор набора"),
                    ("Товары внутри", "КИ — идентификаторы вложений"))
        for pos, (label, detail) in enumerate(rows):
            row_y = 222 + pos * 119
            draw.rounded_rectangle((673, row_y, 1197, row_y + 97), 12, fill="white",
                                   outline=ACCENT if pos == step else "#c3d0ef", width=2)
            draw.text((692, row_y + 13), label, font=font(25, True), fill=INK)
            draw.text((692, row_y + 51), detail, font=font(19), fill=MUTED)

    draw.text((58, 636), "Учебный пример", font=font(20), fill=MUTED)
    draw.text((1222, 636), f"Шаг {index + 1} из {len(SCENES)}",
              font=font(20, True), fill=ACCENT, anchor="ra")
    for pos in range(len(SCENES)):
        x = 58 + 167 * pos
        draw.rounded_rectangle((x, 678, x + 161, 684), 3,
                               fill=ACCENT if pos <= index else "#d6e0f7")
    return frame


def render(folder: Path, ffmpeg: str, piper: str, voice_model: Path,
           captures: dict[int, list[tuple[str, Image.Image]]]) -> None:
    cues = [(index, step, line) for index, (_, _, _, narration) in enumerate(SCENES)
            for step, line in enumerate(narration)]
    (folder / "voice.txt").write_text("\n".join(line for _, _, line in cues), encoding="utf-8")
    subprocess.run([piper, "--model", str(voice_model), "--input-file", "voice.txt",
                    "--output-dir", "voice", "--length-scale", "1.04",
                    "--sentence-silence", "0.14"], cwd=folder, check=True)
    # Piper записывает один WAV на строку, в порядке возрастания времени в имени.
    recordings = sorted((folder / "voice").glob("*.wav"), key=lambda path: int(path.stem))
    if len(recordings) != len(cues):
        raise RuntimeError("Число записей Piper не совпало с числом реплик.")

    frames = []
    with wave.open(str(recordings[0])) as first, wave.open(str(folder / "voice.wav"), "wb") as voice:
        channels, width, rate = first.getparams()[:3]
        voice.setparams(first.getparams())
        for (index, step, _), recording in zip(cues, recordings, strict=True):
            with wave.open(str(recording)) as source:
                count = source.getnframes()
                if source.getparams()[:3] != (channels, width, rate) or not count:
                    raise RuntimeError(f"Некорректная дорожка для кадра {index + 1}/{step + 1}.")
                # Подсветка переключается вместе с репликой.
                head = round(rate * 0.25) if not frames else 0
                tail = round(rate * (0.36 if step == 2 else 0.12))
                voice.writeframes(bytes(head * channels * width))
                voice.writeframes(source.readframes(count))
                voice.writeframes(bytes(tail * channels * width))
            frame = f"{index}-{step}.png"
            draw_scene(index, step, captures.get(index, [])).save(folder / frame)
            frames.append(f"file '{frame}'\nduration {(head + count + tail) / rate:.6f}\n")

    (folder / "frames.txt").write_text(
        "".join(frames) + f"file '{frame}'\n", encoding="ascii")
    result = folder / OUTPUT.name
    subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", "frames.txt", "-i", "voice.wav", "-vf", "fps=12",
                    "-af", "highpass=f=70,loudnorm=I=-16:TP=-1.5:LRA=5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "19",
                    "-c:a", "aac", "-ar", "48000", "-b:a", "112k",
                    "-metadata:s:a:0", "language=rus", "-shortest",
                    "-movflags", "+faststart", str(result)], cwd=folder, check=True)
    OUTPUT.write_bytes(result.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--piper", default="piper")
    parser.add_argument("--voice-model", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="retailcore-video-") as temp:
        work = Path(temp)
        render(work, args.ffmpeg, args.piper, args.voice_model.resolve(), take_screenshots(work))
    print(OUTPUT)
