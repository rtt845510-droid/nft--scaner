"""Pillow-based Portal gift segmentation and monochrome image analysis."""
import colorsys
import statistics
from collections import deque
from io import BytesIO

from monochrome_rules import MONO_RULE_VERSION, score_area_similarity

try:
    from PIL import Image, ImageFile, ImageOps, ImageFilter
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    PIL_AVAILABLE = True
except ImportError:
    Image = None
    ImageFile = None
    ImageOps = None
    ImageFilter = None
    PIL_AVAILABLE = False

IMAGE_ANALYSIS_SIZE = (192, 192)
MONO_MASK_DELTA_E = 12.0
MONO_BORDER_RATIO = 0.10
MONO_CENTER_MARGIN = 0.10
MONO_MIN_OBJECT_RATIO = 0.025
MONO_MAX_OBJECT_RATIO = 0.88

def _rgb_to_lab(rgb):
    """Преобразует sRGB в CIE Lab (D65), чтобы сравнивать цвета perceptually."""
    r, g, b = [max(0.0, min(1.0, float(v) / 255.0)) for v in rgb]

    def linearize(value):
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b = linearize(r), linearize(g), linearize(b)
    x = (r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047
    y = (r * 0.2126729 + g * 0.7151522 + b * 0.0721750) / 1.00000
    z = (r * 0.0193339 + g * 0.1191920 + b * 0.9503041) / 1.08883

    def pivot(value):
        return value ** (1 / 3) if value > 0.008856451679 else (7.787037037 * value) + (16 / 116)

    fx, fy, fz = pivot(x), pivot(y), pivot(z)
    return (
        116 * fy - 16,
        500 * (fx - fy),
        200 * (fy - fz),
    )


def _delta_e(color_a, color_b):
    lab_a = _rgb_to_lab(color_a)
    lab_b = _rgb_to_lab(color_b)
    return (
        (lab_a[0] - lab_b[0]) ** 2
        + (lab_a[1] - lab_b[1]) ** 2
        + (lab_a[2] - lab_b[2]) ** 2
    ) ** 0.5


def _percentile(values, percentile):
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * max(0.0, min(100.0, percentile)) / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _region_pixels(image, box, alpha_image=None, alpha_min=180):
    x1, y1, x2, y2 = box
    pixels = image.load()
    alpha_pixels = alpha_image.load() if alpha_image is not None else None
    result = []
    for y in range(max(0, y1), min(image.height, y2)):
        for x in range(max(0, x1), min(image.width, x2)):
            if alpha_pixels is not None and alpha_pixels[x, y] < alpha_min:
                continue
            result.append(pixels[x, y])
    return result


def _median_rgb(samples):
    if not samples:
        return None
    channels = [[], [], []]
    for rgb in samples:
        for channel in range(3):
            channels[channel].append(int(rgb[channel]))
    return tuple(int(statistics.median(channel)) for channel in channels)


def _corner_backgrounds(image, alpha_image=None):
    width, height = image.size
    patch_w = max(5, int(width * 0.16))
    patch_h = max(5, int(height * 0.16))

    boxes = (
        (0, 0, patch_w, patch_h),
        (width - patch_w, 0, width, patch_h),
        (0, height - patch_h, patch_w, height),
        (width - patch_w, height - patch_h, width, height),
    )

    colors = []
    for box in boxes:
        samples = _region_pixels(image, box, alpha_image, alpha_min=200)
        colors.append(_median_rgb(samples))

    usable = [color for color in colors if color is not None]
    if not usable:
        all_pixels = list(image.getdata())
        fallback = _median_rgb(all_pixels)
        return [fallback] * 4

    fallback = _median_rgb(usable)
    return [color if color is not None else fallback for color in colors]


def _bilinear_background(corners, x, y, width, height):
    tl, tr, bl, br = corners
    tx = x / max(1, width - 1)
    ty = y / max(1, height - 1)
    result = []
    for channel in range(3):
        top = tl[channel] * (1 - tx) + tr[channel] * tx
        bottom = bl[channel] * (1 - tx) + br[channel] * tx
        result.append(int(round(top * (1 - ty) + bottom * ty)))
    return tuple(result)


def _edge_coordinates(width, height, thickness):
    coords = []
    for y in range(height):
        for x in range(width):
            if (x < thickness or x >= width - thickness
                    or y < thickness or y >= height - thickness):
                coords.append((x, y))
    return coords


def _background_model(image):
    """Выбирает плоскую или bilinear-модель фона по ошибке на краях."""
    width, height = image.size
    thickness = max(3, int(min(width, height) * MONO_BORDER_RATIO))
    rgb_pixels = image.load()
    edge_coords = _edge_coordinates(width, height, thickness)
    edge_samples = [rgb_pixels[x, y] for x, y in edge_coords]

    flat_color = _median_rgb(edge_samples)
    corners = _corner_backgrounds(image)

    flat_errors = []
    gradient_errors = []
    step = max(1, len(edge_coords) // 1800)
    for x, y in edge_coords[::step]:
        actual = rgb_pixels[x, y]
        flat_errors.append(_delta_e(actual, flat_color))
        predicted = _bilinear_background(corners, x, y, width, height)
        gradient_errors.append(_delta_e(actual, predicted))

    flat_error = _percentile(flat_errors, 50)
    gradient_error = _percentile(gradient_errors, 50)

    if gradient_error + 1.5 < flat_error:
        return {
            "kind": "gradient",
            "corners": corners,
            "flat": flat_color,
            "residual": gradient_error,
        }

    return {
        "kind": "flat",
        "corners": corners,
        "flat": flat_color,
        "residual": flat_error,
    }


def _background_at(model, x, y, width, height):
    if model["kind"] == "gradient":
        return _bilinear_background(model["corners"], x, y, width, height)
    return model["flat"]


def _color_match_score(color_a, color_b):
    """
    Сравнивает именно цветовой тон, а не абсолютную яркость.

    У монохромного подарка объект может быть заметно светлее/темнее фона
    из-за бликов, теней и объёма. Поэтому полная Delta E (включая L*)
    не должна доминировать над оценкой. Для цветных областей главные
    признаки — круговая разница Hue и близость насыщенности.
    """
    delta = _delta_e(color_a, color_b)
    hsv_a = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in color_a))
    hsv_b = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in color_b))

    hue_gap = abs(hsv_a[0] - hsv_b[0])
    hue_gap = min(hue_gap, 1.0 - hue_gap)
    sat_a, sat_b = hsv_a[1], hsv_b[1]
    saturation_average = (sat_a + sat_b) / 2.0

    # Монохром — это не просто соседние оттенки одного Hue.
    # Сравниваем Hue, насыщенность и Lab-chroma, но игнорируем яркость L*:
    # блики и тени допустимы, заметно другая цветность — уже нет.
    if saturation_average < 0.10:
        hue_score = 100.0
    else:
        hue_score = max(0.0, 100.0 - hue_gap * 360.0)

    saturation_score = max(0.0, 100.0 - abs(sat_a - sat_b) * 150.0)

    # Сравниваем только цветность Lab (a*, b*), исключая яркость L*.
    lab_a = _rgb_to_lab(color_a)
    lab_b = _rgb_to_lab(color_b)
    chroma_delta = ((lab_a[1] - lab_b[1]) ** 2 + (lab_a[2] - lab_b[2]) ** 2) ** 0.5
    chroma_score = max(0.0, 100.0 - chroma_delta * 1.8)

    # Сильный вес цветности не позволяет принять просто гармонирующие цвета
    # за монохром. Яркость по-прежнему не участвует в штрафе.
    score = hue_score * 0.55 + saturation_score * 0.20 + chroma_score * 0.25
    return max(0.0, min(100.0, score)), delta


def _close_binary_mask(delta_values, width, height, threshold):
    raw = bytes(255 if value >= threshold else 0 for value in delta_values)
    mask = Image.frombytes("L", (width, height), raw)
    # Закрываем небольшие щели в контуре: dilation затем erosion.
    mask = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    return list(mask.getdata())


def _flood_background(mask, width, height):
    """Находит область фона, связанную с внешней рамкой изображения."""
    visited = bytearray(width * height)
    queue = deque()

    def add(index):
        if not visited[index] and mask[index] < 128:
            visited[index] = 1
            queue.append(index)

    for x in range(width):
        add(x)
        add((height - 1) * width + x)
    for y in range(height):
        add(y * width)
        add(y * width + width - 1)

    while queue:
        index = queue.popleft()
        x = index % width
        y = index // width
        if x > 0:
            add(index - 1)
        if x + 1 < width:
            add(index + 1)
        if y > 0:
            add(index - width)
        if y + 1 < height:
            add(index + width)

    return visited


def unknown_monochrome(reason, **metrics):
    result = {
        "is_monochrome": None,
        "score": 0,
        "confidence": "none",
        "reason": reason,
    }
    result.update(metrics)
    return result


def analyze_image_monochrome(image_bytes):
    """
    Определяет, совпадает ли цвет самого подарка с цветом его фона.

    Этапы:
      1. Нормализация ориентации, прозрачности и размера.
      2. Оценка фона по краям: плоский цвет или линейный градиент.
      3. Сегментация объекта по Delta E в CIE Lab и закрытие разрывов контура.
      4. Flood-fill фона от краёв, чтобы захватить и внутренности объекта.
      5. Сравнение распределения цветов объекта с локальным цветом фона.
      6. Оценка уверенности и отказ от угадывания при плохом изображении.

    Важно: если объект пиксельно неотличим от фона и не имеет видимого контура,
    никакой анализ одного изображения не сможет достоверно восстановить его цвет.
    В таких случаях возвращается UNKNOWN, а не случайное Да/Нет.
    """
    if not PIL_AVAILABLE:
        return unknown_monochrome("Pillow не установлен")
    if not image_bytes:
        return unknown_monochrome("Пустое изображение")

    try:
        source = Image.open(BytesIO(image_bytes))
        source.load()
        source = ImageOps.exif_transpose(source)
        resampling = getattr(Image, "Resampling", Image)
        source.thumbnail(IMAGE_ANALYSIS_SIZE, resampling.LANCZOS)
        rgba = source.convert("RGBA")
        width, height = rgba.size

        if width < 48 or height < 48:
            return unknown_monochrome("Изображение слишком маленькое")

        alpha = rgba.getchannel("A")
        alpha_values = list(alpha.getdata())
        opaque_ratio = sum(1 for value in alpha_values if value >= 180) / max(1, len(alpha_values))

        # Находим цвет под прозрачными областями по непрозрачным углам.
        initial_rgb = rgba.convert("RGB")
        corners = _corner_backgrounds(initial_rgb, alpha)
        transparent_base = _median_rgb([c for c in corners if c]) or (32, 32, 32)
        base = Image.new("RGBA", rgba.size, (*transparent_base, 255))
        base.alpha_composite(rgba)
        image = base.convert("RGB")

        if opaque_ratio < 0.15:
            return unknown_monochrome(
                "Слишком много прозрачных пикселей",
                opaque_ratio=round(opaque_ratio, 3),
            )

        model = _background_model(image)
        rgb_pixels = image.load()
        total = width * height
        delta_values = [0.0] * total
        local_backgrounds = [None] * total

        for y in range(height):
            row_offset = y * width
            for x in range(width):
                index = row_offset + x
                bg = _background_at(model, x, y, width, height)
                local_backgrounds[index] = bg
                delta_values[index] = _delta_e(rgb_pixels[x, y], bg)

        closed_mask = _close_binary_mask(
            delta_values,
            width,
            height,
            MONO_MASK_DELTA_E,
        )
        background_reachable = _flood_background(
            closed_mask,
            width,
            height,
        )

        margin_x = int(width * MONO_CENTER_MARGIN)
        margin_y = int(height * MONO_CENTER_MARGIN)
        x_min, x_max = margin_x, width - margin_x
        y_min, y_max = margin_y, height - margin_y

        enclosed_indices = []
        contour_indices = []
        for y in range(y_min, y_max):
            for x in range(x_min, x_max):
                index = y * width + x
                if not background_reachable[index]:
                    enclosed_indices.append(index)
                if delta_values[index] >= 7.0:
                    contour_indices.append(index)

        roi_area = max(1, (x_max - x_min) * (y_max - y_min))
        enclosed_ratio = len(enclosed_indices) / roi_area
        contour_ratio = len(contour_indices) / roi_area

        # Предпочитаем заполненную область, найденную внутри замкнутого контура.
        # Если контур не замкнулся, используем реальные пиксели контрастной части.
        if (MONO_MIN_OBJECT_RATIO <= enclosed_ratio <= MONO_MAX_OBJECT_RATIO
                and len(enclosed_indices) >= 100):
            object_indices = enclosed_indices
            segmentation = "контур + заполнение"
        elif (MONO_MIN_OBJECT_RATIO <= contour_ratio <= MONO_MAX_OBJECT_RATIO
              and len(contour_indices) >= 100):
            object_indices = contour_indices
            segmentation = "контрастные пиксели"
        else:
            return unknown_monochrome(
                "Не удалось надёжно отделить подарок от фона",
                background_model=model["kind"],
                background_residual=round(model["residual"], 2),
                object_ratio=round(enclosed_ratio, 3),
                contour_ratio=round(contour_ratio, 3),
            )

        object_colors = []
        background_colors = []
        pixel_scores = []
        pixel_deltas = []
        hue_gaps = []
        chroma_gaps = []
        saturation_gaps = []
        object_saturations = []
        background_saturations = []
        object_chromas = []
        background_chromas = []
        off_color_pixels = 0
        strong_off_color_pixels = 0
        for index in object_indices:
            x = index % width
            y = index // width
            color = rgb_pixels[x, y]
            bg_color = local_backgrounds[index]
            score, delta = _color_match_score(color, bg_color)
            object_colors.append(color)
            background_colors.append(bg_color)
            pixel_scores.append(score)
            pixel_deltas.append(delta)

            # Отдельно проверяем цветовую согласованность каждого участка.
            # Разница яркости (свет/тень/блик) допустима, но другой Hue —
            # признак цветной детали, а не монохромного оформления.
            hsv_obj = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in color))
            hsv_bg = colorsys.rgb_to_hsv(*(channel / 255.0 for channel in bg_color))
            hue_gap = abs(hsv_obj[0] - hsv_bg[0])
            hue_gap = min(hue_gap, 1.0 - hue_gap)
            sat_obj = hsv_obj[1]
            sat_bg = hsv_bg[1]
            object_saturations.append(sat_obj)
            background_saturations.append(sat_bg)

            lab_obj = _rgb_to_lab(color)
            lab_bg = _rgb_to_lab(bg_color)
            object_chroma = (lab_obj[1] ** 2 + lab_obj[2] ** 2) ** 0.5
            background_chroma = (lab_bg[1] ** 2 + lab_bg[2] ** 2) ** 0.5
            object_chromas.append(object_chroma)
            background_chromas.append(background_chroma)
            chroma_gap = (
                (lab_obj[1] - lab_bg[1]) ** 2
                + (lab_obj[2] - lab_bg[2]) ** 2
            ) ** 0.5
            saturation_gap = abs(sat_obj - sat_bg)
            hue_gaps.append(hue_gap)
            chroma_gaps.append(chroma_gap)
            saturation_gaps.append(saturation_gap)

            # Не штрафуем почти серые блики/тени: Hue у них нестабилен.
            # Но если оба участка цветные, учитываем не только Hue,
            # но и отличие насыщенности/цветности. Это отделяет монохром
            # от двух разных, просто гармонирующих между собой цветов.
            both_colored = min(sat_obj, sat_bg) >= 0.22
            hue_mismatch = both_colored and hue_gap > 0.075
            saturation_mismatch = both_colored and saturation_gap > 0.24
            chroma_mismatch = both_colored and chroma_gap > 24.0

            if hue_mismatch or saturation_mismatch or chroma_mismatch:
                off_color_pixels += 1
                if (hue_gap > 0.12 or saturation_gap > 0.40
                        or chroma_gap > 40.0):
                    strong_off_color_pixels += 1

        off_color_ratio = off_color_pixels / max(1, len(object_indices))
        strong_off_color_ratio = strong_off_color_pixels / max(1, len(object_indices))

        object_color = _median_rgb(object_colors)
        background_color = _median_rgb(background_colors)
        if object_color is None or background_color is None:
            return unknown_monochrome("Не удалось получить цвета объекта и фона")

        dominant_score, dominant_delta = _color_match_score(
            object_color,
            background_color,
        )

        # Итоговая оценка — взвешенная доля ПЛОЩАДИ объекта, совпадающей
        # с локальным цветом фона в перцептивном Lab-пространстве.
        # ΔE учитывает и цветность, и заметное отличие яркости; Hue защищает
        # от ложного совпадения разных цветов с похожей яркостью.
        # Нейтральные детали (металл, блики, палочка) получают малый вес,
        # а не превращают весь подарок в «не монохром».
        area_score = score_area_similarity(
            pixel_deltas,
            hue_gaps,
            object_chromas,
            background_chromas,
        )
        similar_fraction = area_score["score"]
        base_score = similar_fraction * 100.0
        color_penalty = 0.0
        final_score = int(round(max(0, min(100, base_score))))

        object_ratio = len(object_indices) / roi_area
        border_quality = model["residual"]

        if (segmentation != "контур + заполнение"):
            # При незамкнутом контуре у нас есть только заметные краевые
            # пиксели, но нет надёжной площади всего подарка.
            confidence = "low"
        elif (border_quality <= 5.0 and 0.06 <= object_ratio <= 0.72
              and len(object_indices) >= 500 and opaque_ratio >= 0.90):
            confidence = "high"
        elif (border_quality <= 11.0 and 0.035 <= object_ratio <= 0.82
              and len(object_indices) >= 250):
            confidence = "medium"
        else:
            confidence = "low"

        is_monochrome = area_score["is_monochrome"]
        if confidence == "low":
            is_monochrome = None
            verdict_text = "Недостаточная уверенность в выделении всей площади подарка"
        elif is_monochrome is True:
            verdict_text = (
                "Большая часть площади подарка близка к цвету фона; "
                "малые нейтральные и контрастные детали допустимы"
            )
        elif is_monochrome is False:
            verdict_text = "Большая часть площади подарка отличается от цвета фона"
        else:
            verdict_text = "Пограничное сходство: доля совпадения недостаточна для уверенного вывода"

        return {
            "is_monochrome": is_monochrome,
            "score": final_score,
            "confidence": confidence,
            "reason": verdict_text,
            "background_model": model["kind"],
            "background_residual": round(border_quality, 2),
            "object_ratio": round(object_ratio, 3),
            "segmentation": segmentation,
            "dominant_delta_e": round(dominant_delta, 2),
            "similar_pixel_ratio": round(area_score["matched_ratio"], 3),
            "background_match_ratio": round(similar_fraction, 3),
            "matched_color_ratio": round(area_score["matched_ratio"], 3),
            "neutral_accent_ratio": round(area_score["neutral_accent_ratio"], 3),
            "mismatched_area_ratio": round(area_score["mismatched_ratio"], 3),
            "mono_rule_version": MONO_RULE_VERSION,
            "off_color_ratio": round(off_color_ratio, 3),
            "strong_off_color_ratio": round(strong_off_color_ratio, 3),
            "base_score": round(base_score, 1),
            "color_penalty": round(color_penalty, 1),
            "object_median_rgb": object_color,
            "background_median_rgb": background_color,
            "median_delta_e": round(_percentile(pixel_deltas, 50), 2),
            "p75_delta_e": round(_percentile(pixel_deltas, 75), 2),
            "median_hue_gap": round(_percentile(hue_gaps, 50), 4),
            "p85_hue_gap": round(_percentile(hue_gaps, 85), 4),
            "median_object_chroma": round(_percentile(object_chromas, 50), 2),
            "median_background_chroma": round(_percentile(background_chromas, 50), 2),
            "median_chroma_gap": round(_percentile(chroma_gaps, 50), 2),
            "p85_chroma_gap": round(_percentile(chroma_gaps, 85), 2),
            "median_saturation_gap": round(_percentile(saturation_gaps, 50), 3),
            "p85_saturation_gap": round(_percentile(saturation_gaps, 85), 3),
        }

    except Exception as error:
        print("Ошибка анализа изображения:", repr(error))
        return unknown_monochrome("Ошибка декодирования или анализа изображения")
