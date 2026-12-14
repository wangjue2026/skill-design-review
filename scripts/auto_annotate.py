import os
import re
import sys
import json
import subprocess
from PIL import Image, ImageDraw, ImageFont

# Representative Simplified Chinese characters used to verify real CJK glyph support
# (includes both common CJK and Simplified-only glyphs so Latin/partial fonts are rejected).
_CJK_PROBE_CHARS = ("中", "文", "较", "错")
_NOTDEF_PROBE_CHAR = "\ufffe"

_CJK_NAME_PRIORITY = (
    "pingfang",
    "notosanscjk",
    "notosanssc",
    "sourcehansans",
    "msyh",
    "hiragino",
    "wqy-zenhei",
    "wqy-microhei",
    "stheiti",
    "heiti",
    "simhei",
    "deng",
    "droidsansfallback",
    "simsun",
    "songti",
    "uming",
    "ukai",
    "arial unicode",
)

_CJK_FILENAME_RE = re.compile(
    r"(pingfang|noto.*cjk|noto.*(sc|cn|hans)|sourcehan|wqy|heiti|hiragino|"
    r"msyh|simhei|simsun|simkai|simfang|deng|droidsansfallback|uming|ukai|"
    r"arial[\s_-]*unicode|cjk|hans|zh|gb|songti|kaiti|fangsong|yahei)",
    re.IGNORECASE,
)


def _supports_cjk(font):
    """Return True if the Pillow font renders distinct, non-empty glyphs for Chinese text."""
    try:
        notdef_mask = font.getmask(_NOTDEF_PROBE_CHAR)
        notdef_bytes = bytes(notdef_mask) if notdef_mask.size[0] > 0 and notdef_mask.size[1] > 0 else None

        rendered = set()
        for ch in _CJK_PROBE_CHARS:
            mask = font.getmask(ch)
            if mask.size[0] <= 0 or mask.size[1] <= 0:
                return False
            raw = bytes(mask)
            if not any(raw):
                return False
            if notdef_bytes is not None and raw == notdef_bytes:
                return False
            rendered.add((mask.size, raw))

        return len(rendered) == len(_CJK_PROBE_CHARS)
    except Exception:
        return False


def _try_load_truetype(font_path, size, require_cjk=True):
    """Try loading a font file (including multiple TTC indices); return (font, cjk_ok) or (None, False)."""
    if not font_path or not os.path.isfile(font_path):
        return None, False

    ext = os.path.splitext(font_path)[1].lower()
    indices = (0, 1, 2, 3) if ext in (".ttc", ".otc") else (0,)

    first_valid = None
    for idx in indices:
        try:
            font = ImageFont.truetype(font_path, size, index=idx)
        except Exception:
            if idx == 0:
                return None, False
            break
        if first_valid is None:
            first_valid = font
        if _supports_cjk(font):
            return font, True

    if not require_cjk and first_valid is not None:
        return first_valid, False
    return None, False


def _font_priority_score(path):
    name = os.path.basename(path).lower()
    for i, token in enumerate(_CJK_NAME_PRIORITY):
        if token in name:
            return (0, i, name)
    if _CJK_FILENAME_RE.search(name):
        return (1, 0, name)
    return (2, 0, name)


def _discover_via_fc_list():
    """Query fontconfig (Linux/Unix) for installed Simplified Chinese / Chinese fonts."""
    found = []
    seen = set()
    for lang_query in (":lang=zh-cn", ":lang=zh"):
        try:
            proc = subprocess.run(
                ["fc-list", lang_query, "file"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except Exception:
            break
        if proc.returncode != 0 or not proc.stdout:
            continue
        for line in proc.stdout.splitlines():
            path = line.split(":", 1)[0].strip()
            if path and path not in seen and os.path.isfile(path):
                seen.add(path)
                found.append(path)
    found.sort(key=_font_priority_score)
    return found


def _discover_via_font_dirs():
    """Recursively scan standard OS font directories for CJK font files."""
    windir = os.environ.get("WINDIR", "C:/Windows")
    scan_roots = [
        "/usr/share/fonts",
        "/usr/local/share/fonts",
        os.path.expanduser("~/.local/share/fonts"),
        os.path.expanduser("~/.fonts"),
        "/System/Library/Fonts",
        "/System/Library/AssetsV2/com_apple_MobileAsset_Font7",
        "/Library/Fonts",
        os.path.expanduser("~/Library/Fonts"),
        os.path.join(windir, "Fonts"),
    ]
    valid_exts = (".ttc", ".otc", ".ttf", ".otf")
    cjk_named = []
    other_fonts = []
    seen = set()

    for root in scan_roots:
        if not root or not os.path.isdir(root):
            continue
        try:
            for dirpath, _, filenames in os.walk(root):
                for fn in filenames:
                    if not fn.lower().endswith(valid_exts):
                        continue
                    full_path = os.path.join(dirpath, fn)
                    if full_path in seen:
                        continue
                    seen.add(full_path)
                    if _CJK_FILENAME_RE.search(fn):
                        cjk_named.append(full_path)
                    else:
                        other_fonts.append(full_path)
        except Exception:
            continue

    cjk_named.sort(key=_font_priority_score)
    # Limit fallback non-matching probes so huge font dirs stay fast.
    return cjk_named + other_fonts[:40]


def _default_cjk_font_paths():
    windir = os.environ.get("WINDIR", "C:/Windows")
    win_fonts = os.path.join(windir, "Fonts")
    return [
        # Windows Chinese fonts
        os.path.join(win_fonts, "msyh.ttc"),
        os.path.join(win_fonts, "msyhbd.ttc"),
        os.path.join(win_fonts, "msyh.ttf"),
        os.path.join(win_fonts, "simhei.ttf"),
        os.path.join(win_fonts, "simsun.ttc"),
        os.path.join(win_fonts, "Deng.ttf"),
        os.path.join(win_fonts, "Dengb.ttf"),
        # macOS Chinese fonts
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Heiti SC.ttc",
        "/System/Library/Fonts/Supplemental/Hiragino Sans GB.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        # Common Linux Chinese fonts (Debian/Ubuntu/Fedora/RHEL/Arch/Alpine)
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
        "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "/usr/share/fonts/truetype/arphic/ukai.ttc",
        "/usr/share/fonts/opentype/source-han-sans/SourceHanSansSC-Regular.otf",
        "/usr/share/fonts/adobe-source-han-sans/SourceHanSansCN-Regular.otf",
    ]


def load_annotation_font(size=24, font_path=None):
    """Load a verified CJK font across Windows, macOS, and Linux.

    Returns (font, resolved_path, cjk_ok).
    Discovery order:
      0. Explicit --font argument or DR_ANNOTATION_FONT env var
      1. Common cross-platform CJK font paths
      2. Dynamic fontconfig lookup (fc-list :lang=zh-cn / :lang=zh)
      3. Recursive scan of standard OS/user font directories
      4. Non-CJK fallback (cjk_ok=False)
    """
    seen = set()

    def _probe_candidates(candidates, require_cjk=True):
        for candidate in candidates:
            if not candidate:
                continue
            norm = os.path.abspath(os.path.expanduser(candidate))
            if norm in seen:
                continue
            seen.add(norm)
            font, cjk_ok = _try_load_truetype(norm, size, require_cjk=require_cjk)
            if font is not None:
                return font, norm, cjk_ok
        return None, None, False

    # Tier 0: explicit user/env override
    explicit = [font_path, os.environ.get("DR_ANNOTATION_FONT")]
    font, resolved, cjk_ok = _probe_candidates(explicit, require_cjk=True)
    if font is not None:
        return font, resolved, cjk_ok

    # Tier 1: curated cross-platform CJK paths
    font, resolved, cjk_ok = _probe_candidates(_default_cjk_font_paths(), require_cjk=True)
    if font is not None:
        return font, resolved, cjk_ok

    # Tier 2: fontconfig dynamic lookup (Linux / Unix)
    font, resolved, cjk_ok = _probe_candidates(_discover_via_fc_list(), require_cjk=True)
    if font is not None:
        return font, resolved, cjk_ok

    # Tier 3: recursive scan of standard font directories
    font, resolved, cjk_ok = _probe_candidates(_discover_via_font_dirs(), require_cjk=True)
    if font is not None:
        return font, resolved, cjk_ok

    # Tier 4: last-resort non-CJK fallback
    fallback_paths = [
        font_path,
        os.environ.get("DR_ANNOTATION_FONT"),
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    seen.clear()
    font, resolved, cjk_ok = _probe_candidates(fallback_paths, require_cjk=False)
    if font is not None:
        return font, resolved, cjk_ok

    return ImageFont.load_default(), None, False


def _has_non_ascii(text):
    return any(ord(ch) > 127 for ch in (text or ""))


def normalize_color(color):
    color_map = {
        "red": "#dc3545",
        "orange": "#ff8a00",
        "yellow": "#f5b400",
        "blue": "#2364e8",
        "green": "#18a058",
    }
    return color_map.get(color, color)


def annotate_image(image_path, annotations, output_path=None, font_path=None, allow_non_cjk_font=False):
    """
    annotations: list of dicts
    [
        {"rect": [x1, y1, x2, y2], "label": "P2-高危无确认", "color": "orange"},
        ...
    ]

    =============================================================================
    [WARNING FOR AI AGENTS]
    DO NOT guess coordinates blindly! Run this JS snippet in the browser context
    to extract exact physical pixel coordinates (viewport screenshot * DPR):

    const el = document.querySelector('.your-selector');
    const rect = el.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const x1 = Math.round(rect.left * dpr);
    const y1 = Math.round(rect.top * dpr);
    const x2 = Math.round(rect.right * dpr);
    const y2 = Math.round(rect.bottom * dpr);
    console.log(`"rect": [${x1}, ${y1}, ${x2}, ${y2}]`);
    =============================================================================
    """
    if not os.path.exists(image_path):
        print(f"Error: Image {image_path} not found.", file=sys.stderr)
        return None

    needs_cjk = any(_has_non_ascii(ann.get("label", "")) for ann in annotations)
    font, resolved_font, cjk_ok = load_annotation_font(24, font_path=font_path)
    print(f"Loaded annotation font: {resolved_font or '<PIL default>'} (cjk_ok={cjk_ok})")

    if needs_cjk and not cjk_ok:
        msg = (
            "Error: 批注标签包含中文字符，但当前环境未探测到支持中文的字体"
            "（已检查默认路径、fc-list :lang=zh 与系统字体目录）。\n"
            "请通过 `--font <中文字体路径>` 或环境变量 `DR_ANNOTATION_FONT` 指定系统内中文字体；"
            "严禁通过将批注改为英文来绕过字体缺失（若环境确实无任何中文字体，请按 3 次熔断规则降级使用清晰原图 + 中文图注）。"
        )
        print(msg, file=sys.stderr)
        if not allow_non_cjk_font:
            return None

    try:
        img = Image.open(image_path).convert("RGB")
        draw = ImageDraw.Draw(img)
        img_w, img_h = img.size

        for ann in annotations:
            rect = ann.get("rect")
            label = ann.get("label", "")
            color = normalize_color(ann.get("color", "red"))
            if not rect or len(rect) != 4:
                print(f"Skip invalid annotation rect: {ann}")
                continue

            x1, y1, x2, y2 = [int(v) for v in rect]
            rect = [x1, y1, x2, y2]

            # Draw rectangle
            draw.rectangle(rect, outline=color, width=5)

            if not label:
                continue

            # Measure label and clamp it cleanly inside image boundaries
            padding_x = 8
            padding_y = 5
            sample_bbox = draw.textbbox((0, 0), label, font=font)
            text_w = sample_bbox[2] - sample_bbox[0]
            text_h = sample_bbox[3] - sample_bbox[1]
            pill_w = text_w + padding_x * 2
            pill_h = text_h + padding_y * 2

            label_x = max(padding_x, min(x1, max(padding_x, img_w - pill_w + padding_x)))
            if y1 >= pill_h + 4:
                label_y = y1 - pill_h + padding_y - 2
            else:
                label_y = min(max(y1 + 6, padding_y), max(padding_y, img_h - pill_h + padding_y))

            text_bbox = draw.textbbox((label_x, label_y), label, font=font)
            bg_rect = [
                max(0, text_bbox[0] - padding_x),
                max(0, text_bbox[1] - padding_y),
                min(img_w, text_bbox[2] + padding_x),
                min(img_h, text_bbox[3] + padding_y),
            ]
            draw.rectangle(bg_rect, fill=color)
            draw.text((label_x, label_y), label, fill="white", font=font)

        if not output_path:
            base, ext = os.path.splitext(image_path)
            output_path = f"{base}_annotated{ext}"

        out_dir = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(out_dir, exist_ok=True)
        img.save(output_path)
        print(f"Successfully saved annotated image to: {output_path}")
        return output_path

    except Exception as e:
        print(f"An error occurred: {e}", file=sys.stderr)
        return None


DEFAULT_OUT_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', 'Reports', 'assets'
)


def resolve_output_path(image_path, out=None):
    """批注图默认落到 Reports/assets（与 SKILL.md §3.8 批注 SOP 一致）。

    out 允许是目录（自动沿用 `<原图名>_annotated.<ext>`）或完整文件路径。
    """
    stem, ext = os.path.splitext(os.path.basename(image_path))
    default_name = '%s_annotated%s' % (stem, ext or '.png')
    if not out:
        return os.path.join(DEFAULT_OUT_DIR, default_name)
    if os.path.isdir(out) or out.endswith(os.sep) or out.endswith('/'):
        return os.path.join(out, default_name)
    return out


if __name__ == "__main__":
    argv = sys.argv[1:]

    font_path = None
    out = None
    task_dir = None
    allow_non_cjk_font = False
    check_font = False

    cleaned = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == '--dir' and i + 1 < len(argv):
            task_dir = argv[i + 1]
            i += 2
        elif tok == '--out' and i + 1 < len(argv):
            out = argv[i + 1]
            i += 2
        elif tok == '--font' and i + 1 < len(argv):
            font_path = argv[i + 1]
            i += 2
        elif tok == '--allow-non-cjk-font':
            allow_non_cjk_font = True
            i += 1
        elif tok == '--check-font':
            check_font = True
            i += 1
        else:
            cleaned.append(tok)
            i += 1

    if check_font:
        _, resolved, cjk_ok = load_annotation_font(24, font_path=font_path)
        print(json.dumps({"font": resolved, "cjk_ok": cjk_ok}, ensure_ascii=False))
        sys.exit(0 if cjk_ok else 2)

    if len(cleaned) < 2:
        print("Usage: python3 auto_annotate.py <image_path> '<json_annotations>' "
              "[--dir <任务目录>] [--out <file_or_dir>] [--font <font_path>]")
        print("       python3 auto_annotate.py --check-font [--font <font_path>]")
        print("Example: python3 auto_annotate.py shot.png "
              "'[{\"rect\": [10, 10, 100, 100], \"label\": \"P2-高危无确认\", \"color\": \"orange\"}]' "
              "--dir Reports/dem_20261030")
        print("默认输出：<任务目录>/assets/<原图名>_annotated.<ext>；"
              "不传 --dir 时回退到 Reports/assets/")
        sys.exit(1)

    if task_dir and not out:
        out = os.path.join(task_dir, 'assets')

    path = cleaned[0]
    data = json.loads(cleaned[1])
    result = annotate_image(
        path,
        data,
        resolve_output_path(path, out),
        font_path=font_path,
        allow_non_cjk_font=allow_non_cjk_font,
    )
    if not result:
        sys.exit(2)
