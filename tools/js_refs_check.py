"""Ищет в app.js вызовы функций, для которых нет объявления в этом же файле."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "app.js"
OUT = ROOT / "tools" / "js_refs_check.txt"

BUILTINS = {
    "if", "for", "while", "switch", "catch", "return", "typeof", "new", "function",
    "await", "async", "do", "else", "try", "finally", "throw", "delete", "void",
    "yield", "in", "of", "instanceof", "case", "with", "super", "import",
    "parseInt", "parseFloat", "isNaN", "isFinite", "setTimeout", "clearTimeout",
    "setInterval", "clearInterval", "requestAnimationFrame", "cancelAnimationFrame",
    "fetch", "alert", "confirm", "prompt", "encodeURIComponent", "decodeURIComponent",
    "btoa", "atob", "structuredClone", "queueMicrotask", "getComputedStyle",
    "matchMedia", "reportError", "require", "Error", "String", "Number", "Boolean",
    "Array", "Object", "JSON", "Math", "Date", "Promise", "Map", "Set", "WeakMap",
    "WeakSet", "Symbol", "RegExp", "Intl", "BigInt", "Uint8Array", "Int16Array",
    "Float32Array", "Float64Array", "ArrayBuffer", "DataView", "TextEncoder",
    "TextDecoder", "AudioContext", "AudioWorkletNode", "GainNode", "MediaStream",
    "RTCPeerConnection", "RTCSessionDescription", "RTCIceCandidate", "WebSocket",
    "Event", "CustomEvent", "Image", "URL", "Blob", "File", "FileReader",
    "FormData", "Headers", "Request", "Response", "AbortController",
    "createImageBitmap", "crypto", "performance", "navigator", "document", "window",
    "globalThis", "console", "process", "S", "C",
}


def main() -> int:
    src = JS.read_text(encoding="utf-8")
    declared = set(re.findall(r"function\s+([A-Za-z_$][\w$]*)\s*\(", src))
    declared |= set(re.findall(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function|\()", src))
    declared |= set(re.findall(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=", src))
    calls = set(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(", src))
    keywords = set(re.findall(r"\b([A-Za-z_$][\w$]*)\s*\(", src))
    unknown = sorted(
        name
        for name in (calls | keywords)
        if name not in declared and name not in BUILTINS
    )
    report = [
        f"объявлено сущностей: {len(declared)}",
        f"вызовов без объявления: {len(unknown)}",
        "подозрительные: " + (", ".join(unknown) if unknown else "нет"),
    ]
    text = "\n".join(report) + "\n"
    OUT.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
