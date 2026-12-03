"""Arabic and English for both applications (NFR-04).

The interface is written in English. When a user picks Arabic, Django's own
strings (form errors, month names, "3 days ago") come from Django's Arabic
catalogue, and every other piece of interface text is looked up in one
English-to-Arabic dictionary (core/locale/ar.json, plus the platform's own
list in b2b/i18n.py) as the page leaves the server. The page is then laid out
right to left. Text that is data rather than interface, such as product
names, batch numbers and free-text notes, is left as entered.

A phrase with figures in it ("Showing 12 of 40") is matched with the figures
replaced by "#" ("Showing # of #") and the figures put back in order. A phrase
built around a name ("Approve {}") is listed with "{}" for the name; in the
Arabic, "{1}", "{2}" ... place the names and figures in the order they appear
in the English. Long generated text is matched sentence by sentence.
"""
import html
import json
import re
from functools import lru_cache
from pathlib import Path

from django.utils import translation

LANGS = ("en", "ar")
COOKIE = "kubbar_lang"
DATA = Path(__file__).resolve().parent / "locale" / "ar.json"

NUM = re.compile(r"(?<![A-Za-z])[-+]?\d(?:[\d,]*\d)?(?:\.\d+)?")
LATIN = re.compile(r"[A-Za-z]{2,}")
TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b([^>]*)>|<!--.*?-->", re.S)
ATTR = re.compile(r'\b(placeholder|title|aria-label|alt|data-confirm|data-label)="([^"]*)"')
SUBMIT_VALUE = re.compile(r'\bvalue="([^"]*)"')
CONFIRM = re.compile(r"confirm\('([^']*)'\)")
CHART_CALL = re.compile(r"(renderAll\()(.*?)(\);)", re.S)
SKIP = {"script", "style", "textarea", "pre", "code"}


SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\u0600-\u06FF])")
SLOT = re.compile(r"\{(\d+)\}")
NUM_RE = r"([-+]?\d(?:[\d,]*\d)?(?:\.\d+)?)"


def _first_word(key):
    m = re.match(r"[A-Za-z']+", key)
    return m.group(0) if m else ""


@lru_cache(maxsize=1)
def catalogue():
    words = {}
    if DATA.exists():
        words.update(json.loads(DATA.read_text(encoding="utf-8")))
    try:
        from b2b.i18n import AR
        for k, v in AR.items():
            words.setdefault(" ".join(k.split()), v)
    except ImportError:  # pragma: no cover - the IMS runs without the platform app
        pass
    words = {" ".join(k.split()): v for k, v in words.items() if not k.startswith("_")}
    numeric = {k: v for k, v in words.items() if "#" in k and "{" not in k}
    wild = {}
    for k, v in words.items():
        if "{}" not in k and "{w}" not in k and "{*}" not in k:
            continue
        rx = re.escape(k).replace(r"\{w\}", "([a-z][a-z ]*?)").replace(r"\{\*\}", "(.*?)").replace(r"\{\}", "(.+?)") \
            .replace(r"\#", NUM_RE)
        wild.setdefault(_first_word(k), []).append((re.compile(rx + r"\Z"), v))
    for group in wild.values():
        group.sort(key=lambda p: -len(p[0].pattern))
    return words, numeric, wild


def _fill(template, values, kinds=None):
    if SLOT.search(template):
        out = SLOT.sub(lambda m: values[int(m.group(1)) - 1]
                       if int(m.group(1)) <= len(values) else m.group(0), template)
        # Figures written as "#" in the Arabic take the numeric slots in order.
        numbers = [v for v, k in zip(values, kinds or []) if k == "num"]
        if "#" in out and numbers:
            for n in numbers:
                out = out.replace("#", n, 1)
        # Arabic joins: "لـ" + "المدير" is written "للمدير", "الـ" + "المنتج" is "المنتج".
        return re.sub(r"الـ(?=ال)", "", re.sub(r"لـ ?ال", "لل", out))
    for v in values:
        template = template.replace("#", v, 1)
    return template


def _plain(key):
    words, numeric, _ = catalogue()
    if key in words and "{" not in key:
        return words[key]
    nums = NUM.findall(key)
    if nums:
        shape = NUM.sub("#", key)
        if shape in numeric:
            return _fill(numeric[shape], nums)
    return None


@lru_cache(maxsize=None)
def _kinds(rx):
    """The kind of each slot in a compiled pattern, in order: any, word or number."""
    kinds = re.findall(r"\(\.\+\?\)|\(\.\*\?\)|\(\[a-z\]|\(\[-\+\]", rx.pattern)
    names = {"(.+?)": "any", "(.*?)": "text", "([a-z]": "word"}
    return [names.get(k, "num") for k in kinds]


def _wild(key):
    _, _, wild = catalogue()
    for group in (wild.get(_first_word(key), []), wild.get("", [])):
        for rx, value in group:
            m = rx.match(key)
            # A slot holds a name, code, date or figure, never a lower-case phrase.
            free = [g for g, kind in zip(m.groups(), _kinds(rx)) if kind == "any"] if m else []
            if m and not any(g[:1].islower() or len(g) > 80 or " · " in g or ". " in re.sub(r"\b(Dr|Mr|Mrs|Ms|St)\. ", "", g) for g in free) \
                    and not (rx.pattern.startswith("(.+?)") and len(m.group(1)) > 60):
                parts = [_slot(g) for g in m.groups()]
                return _fill(value, parts, _kinds(rx))
    return None


def _slot(value):
    """Arabic for what fills a slot: a listed word, a list of them, or as is."""
    if not LATIN.search(value):
        return value
    found = lookup(value)
    if found is None and (", " in value or " and " in value):
        items = re.split(r",? and |, ", value)
        out = [lookup(i) for i in items]
        if any(out):
            return "، ".join(o or i for o, i in zip(out, items))
    return found or value


def _phrase(key):
    found = _plain(key) or _wild(key)
    if found is not None:
        return found
    # "Title · Kubbar IMS", "Lot X · Vaccines": translate each part on its own.
    for sep in (" · ", " – ", " — ", " | "):
        if sep in key:
            parts = key.split(sep)
            out = [lookup(p) for p in parts]
            if any(out):
                return sep.join(o or p for o, p in zip(out, parts))
    # "· lot X" and "Vaccines ·" keep the separator around the translated part.
    for edge in ("· ",):
        if key.startswith(edge) and len(key) > 2:
            found = lookup(key[len(edge):])
            if found is not None:
                return edge + found
    # "Label:" and "Label *" reuse the plain label.
    for tail in (":", " *", "…", ".", "?", " ·"):
        if key.endswith(tail) and len(key) > len(tail):
            found = _phrase(key[:-len(tail)].strip())
            if found is not None:
                return found + ("؟" if tail == "?" else tail)
    return None


@lru_cache(maxsize=20000)
def lookup(text):
    """Arabic for one piece of interface text, or None when it is not listed."""
    key = " ".join(text.split())
    if not key:
        return None
    sentences = SENTENCE.split(key) if len(key) >= 40 else [key]
    if len(sentences) < 2:
        return _phrase(key)
    # Whole-text patterns first; otherwise sentence by sentence, before the
    # separator split can cut a sentence in half.
    found = _plain(key) or _wild(key)
    if found is not None:
        return found
    out = [_phrase(s) for s in sentences]
    if not any(out):
        return None
    return " ".join(o or s for o, s in zip(out, sentences))


def translate(text, lang="ar"):
    if lang != "ar":
        return text
    return lookup(str(text)) or text


def _text(segment):
    if not LATIN.search(segment):
        return segment
    raw = html.unescape(segment)
    found = lookup(raw)
    if found is None:
        return segment
    lead = segment[:len(segment) - len(segment.lstrip())]
    trail = segment[len(segment.rstrip()):]
    return lead + html.escape(found, quote=False) + trail


def _attr(match):
    value = html.unescape(match.group(2))
    found = lookup(value) if LATIN.search(value) else None
    if found is None:
        return match.group(0)
    return f'{match.group(1)}="{html.escape(found)}"'


def _confirm(match):
    found = lookup(match.group(1))
    if found is None:
        return match.group(0)
    return "confirm('" + html.escape(found.replace("'", "\u2019")) + "')"


def _json_strings(node):
    if isinstance(node, str):
        return lookup(node) or node if LATIN.search(node) else node
    if isinstance(node, list):
        return [_json_strings(n) for n in node]
    if isinstance(node, dict):
        return {k: _json_strings(v) for k, v in node.items()}
    return node


def _charts(script):
    def swap(m):
        try:
            data = json.loads(m.group(2))
        except ValueError:
            return m.group(0)
        return m.group(1) + json.dumps(_json_strings(data), ensure_ascii=False) + m.group(3)
    return CHART_CALL.sub(swap, script)


def translate_html(page):
    """Translate the interface text of a rendered HTML page into Arabic."""
    out, pos, skip = [], 0, None
    for m in TAG.finditer(page):
        between = page[pos:m.start()]
        if skip == "script":
            out.append(_charts(between))
        elif skip:
            out.append(between)
        else:
            out.append(_text(between))
        tag = m.group(0)
        name = (m.group(2) or "").lower()
        closing = m.group(1) == "/"
        if name and not closing:
            tag = ATTR.sub(_attr, tag)
            if "confirm('" in tag:
                tag = CONFIRM.sub(_confirm, tag)
            low = tag.lower()
            if name == "input" and ('type="submit"' in low or 'type="button"' in low):
                tag = SUBMIT_VALUE.sub(lambda v: _attr(re.match(r'(value)="([^"]*)"', v.group(0))), tag)
            if name in SKIP and skip is None:
                skip = name
        elif closing and name == skip:
            skip = None
        out.append(tag)
        pos = m.end()
    out.append(_text(page[pos:]) if not skip else page[pos:])
    return "".join(out)


def request_language(request):
    lang = None
    session = getattr(request, "session", None)
    if session is not None:
        lang = session.get("lang")
    lang = lang or request.COOKIES.get(COOKIE)
    return lang if lang in LANGS else "en"


class LanguageMiddleware:
    """Pick the user's language, switch Django to it and translate the page."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        lang = request_language(request)
        request.LANG = lang
        translation.activate(lang)
        response = self.get_response(request)
        if lang == "ar" and not getattr(response, "streaming", False) \
                and response.get("Content-Type", "").startswith("text/html") \
                and not response.has_header("Content-Disposition"):
            charset = response.charset or "utf-8"
            response.content = translate_html(response.content.decode(charset)).encode(charset)
            if response.has_header("Content-Length"):
                response["Content-Length"] = str(len(response.content))
        response.setdefault("Content-Language", lang)
        translation.deactivate()
        return response
