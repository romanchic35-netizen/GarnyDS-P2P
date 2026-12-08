# -*- coding: utf-8 -*-
"""Собирает русские строки интерфейса для словаря EN_TEXT.

Скрипт нужен только разработчику: он вытаскивает текстовые узлы и подписи
атрибутов из index.html, а из app.js — строковые литералы с кириллицей,
чтобы ничего не потерять при переводе интерфейса на английский.

Кроме списка фраз скрипт пишет tools/i18n_missing.txt — строки, для которых
в EN_TEXT нет ключа и которые не покрыты правилами EN_RULES.
"""
import io
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(BASE, "app", "static", "index.html")
JS = os.path.join(BASE, "app", "static", "app.js")

CYR = re.compile(r"[\u0400-\u04FF]")


def html_phrases(path):
    with io.open(path, encoding="utf-8") as handle:
        source = handle.read()
    source = re.sub(r"<script.*?</script>", " ", source, flags=re.S)
    source = re.sub(r"<style.*?</style>", " ", source, flags=re.S)
    out = []
    for value in re.findall(r">([^<>]+)<", source):
        text = " ".join(value.split())
        if text and CYR.search(text):
            out.append(text)
    for name in ("title", "placeholder", "aria-label", "alt", "value"):
        pattern = name + r'="([^"]*)"'
        for value in re.findall(pattern, source):
            text = " ".join(value.split())
            if text and CYR.search(text):
                out.append(text)
    return out


def js_phrases(path):
    with io.open(path, encoding="utf-8") as handle:
        source = handle.read()
    out = []
    for value in re.findall(r'"((?:[^"\\\n]|\\.)*)"', source):
        if CYR.search(value):
            out.append(value)
    for value in re.findall(r"'((?:[^'\\\n]|\\.)*)'", source):
        if CYR.search(value):
            out.append(value)
    for value in re.findall(r"`([^`]*)`", source):
        for line in value.split("\n"):
            text = " ".join(line.split())
            if text and CYR.search(text):
                out.append(text)
    return out


def unique(items):
    seen = set()
    out = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def block(source, header):
    """Текст объекта-словаря от заголовка до закрывающей скобки."""
    start = source.find(header)
    if start < 0:
        return ""
    end = source.find("\n  };", start)
    if end < 0:
        return source[start:]
    return source[start:end]


def en_keys(source):
    """Ключи EN_TEXT (русские строки) и текст правил EN_RULES."""
    keys = set()
    text_block = block(source, "const EN_TEXT = {")
    for value in re.findall(r'"((?:[^"\\\n]|\\.)*)"\s*:', text_block):
        keys.add(" ".join(value.split()))
    rules_block = block(source, "const EN_RULES = [")
    return keys, rules_block


def rule_covered(text, rules_block):
    """Попадает ли строка под один из регексов EN_RULES."""
    for pattern in re.findall(r"\[(/.+?/),", rules_block):
        body = pattern[1:-1]
        try:
            if re.search(body, text):
                return True
        except re.error:
            continue
    return False


def main():
    with io.open(JS, encoding="utf-8") as handle:
        source = handle.read()
    keys, rules_block = en_keys(source)
    html = unique(html_phrases(HTML))
    js = unique(js_phrases(JS))

    stream = io.open(os.path.join(BASE, "tools", "i18n_phrases.txt"), "w", encoding="utf-8")
    stream.write("### index.html (%d)\n" % len(html))
    for item in html:
        stream.write(item + "\n")
    stream.write("\n### app.js (%d)\n" % len(js))
    for item in js:
        stream.write(item + "\n")
    stream.close()

    # Фразы, которые могут попасть на экран как есть: без ключа и вне правил.
    # HTML-фрагменты (innerHTML) сюда не входят: правила игр переводятся целиком
    # в GAME_RULES_EN, а остальная разметка собирается из уже переведённых частей.
    candidates = unique([" ".join(item.split()) for item in html + js])
    missing = []
    for text in candidates:
        if not CYR.search(text):
            continue
        if "<" in text or ">" in text:
            continue
        if len(text) < 3 or text in keys:
            continue
        if rule_covered(text, rules_block):
            continue
        missing.append(text)

    stream = io.open(os.path.join(BASE, "tools", "i18n_missing.txt"), "w", encoding="utf-8")
    stream.write("### без перевода (%d) ###\n" % len(missing))
    for item in missing:
        stream.write(item + "\n")
    stream.close()

    sys.stdout.write(
        "index.html: %d, app.js: %d, ключей EN_TEXT: %d, без перевода: %d\n"
        % (len(html), len(js), len(keys), len(missing))
    )


if __name__ == "__main__":
    main()
