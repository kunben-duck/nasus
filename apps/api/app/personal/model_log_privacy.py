"""Remove credentials and private model channels before logging, including SSE splits."""
from __future__ import annotations

import json
import re
from urllib.parse import quote

from .node_output import _visible

MASK = "[已脱敏]"
_PRIVATE = re.compile(
    r"api[-_ ]?key|access[-_ ]?key|secret|password|passwd|passphrase|authorization|cookie|"
    r"(?<![a-z])token$|(?:access|refresh|session|auth|id|csrf|bearer)token|"
    r"session[-_ ]?(?:id|key)|credential|private[-_ ]?key|签名密钥|口令|密码|密钥|令牌|"
    r"^(?:session|auth|pwd|ssn|pin|otp|jwt|cvv|token_value|passcode|client_key)$|"
    r"reasoning(?!_tokens)|thinking(?:_content)?$|chain_of_thought|^analysis$|^thoughts?$|"
    r"image_url|input_image|^audio$|^file_data$|^base64$|^signature$|"
    r"bank[_-]?(card|account)|card[_-]?(number|no)|id[_-]?(card|number)|身份证|银行卡", re.I)
_ASSIGNMENT = re.compile(
    r"""(?i)(?:api[-_ ]?key|access[-_ ]?key|(?:client[_-]?)?secret|password|passwd|passphrase|"""
    r"""(?:access|refresh|auth|session|id|csrf)?[_-]?token|session[-_ ]?id|authorization|cookie|pwd|passcode|"""
    r"""reasoning_content|private[-_ ]?key|credential|口令|密码|密钥|令牌)["']?\s*(?:[:=：]|是|为)\s*""")
_PATTERNS = (
    re.compile(r"-----BEGIN [^\n]*PRIVATE KEY-----.*?(?:-----END [^\n]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"(?i)data:[\w./+-]+;(?:[\w=-]+;)*base64,[a-z0-9+/_=-]+"),
    re.compile(r"(?i)https?://[^/\s@]+@"),
    re.compile(r"(?i)\b(?:bearer|basic)\s+[^\s,;\"']+"),
    re.compile(r"(?i)(?<!\w)(?:sk-|ghp_|github_pat_|xox[baprs]-|AKIA)[a-z0-9._-]+"),
    re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"),
    re.compile(r"(?i)\b[a-z0-9_.%+-]{1,128}@[a-z0-9.-]+\.[a-z]{2,}\b"),
    re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d{9}(?!\d)|(?<!\d)(?:\d[ -]?){14,18}[\dxX](?!\d)"),
)


class Redactor:
    def __init__(self, key):
        self.keys = sorted({part for part in (key, key.strip(), quote(key.strip(), safe="")) if part},
                           key=len, reverse=True)

    def text(self, text, partial=False):
        if not isinstance(text, str):
            return ""
        value = _visible(text, partial)
        for key in self.keys:
            value = value.replace(key, MASK)
            if partial:
                # A live snapshot must not expose the beginning of a split API key.
                n = min(len(value), len(key) - 1)
                while n and not value.endswith(key[:n]):
                    n -= 1
                if n:
                    value = value[:-n] + MASK
        for pattern in _PATTERNS:
            value = pattern.sub(MASK, value)
        if any(c in value for c in ":=：是为"):
            lines = []
            for line in value.split("\n"):
                # Also recognize quoted fields in nested / escaped JSON and pasted headers.
                probe = line.replace('\\"', '"').replace("\\'", "'")
                match = _ASSIGNMENT.search(probe)
                lines.append(probe[:match.start()] + MASK if match else line)
            value = "\n".join(lines)
        return value

    def clean(self, obj, depth=0):
        if depth > 48:
            return MASK
        if isinstance(obj, dict):
            return {self.text(k): MASK if _PRIVATE.search(k) else self.clean(v, depth + 1)
                    for k, v in obj.items() if isinstance(k, str)}
        if isinstance(obj, list):
            return [self.clean(child, depth + 1) for child in obj]
        if isinstance(obj, str):
            # Tool arguments and model-produced JSON often arrive as a string.
            if depth < 10 and obj.lstrip().startswith(("{", "[")):
                try:
                    decoded = json.loads(obj)
                    safe = self.clean(decoded, depth + 1)
                    if decoded != safe:
                        return json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
                except (ValueError, RecursionError):
                    pass
            return self.text(obj)
        return obj if obj is None or type(obj) in (int, float, bool) else MASK

    def frames(self, frames, live):
        # Reassemble each provider choice and tool independently before scrubbing;
        # NEVER write fragments first and try to scrub them after persistence.
        channels = {}

        def collect(node, path):
            if isinstance(node, dict):
                result = {}
                for k, value in node.items():
                    if not isinstance(k, str):
                        continue
                    name = self.text(k)
                    if _PRIVATE.search(k):
                        result[name] = MASK
                    elif isinstance(value, str) and value and "delta" in path and k not in ("role", "type"):
                        result[name] = ""
                        channels.setdefault((*path, k), []).append((result, name, value))
                    else:
                        result[name] = collect(value, (*path, k))
                return result
            if isinstance(node, list):
                return [collect(value, (*path, value.get("index", i) if isinstance(value, dict) else i))
                        for i, value in enumerate(node)]
            return self.clean(node)

        result = [dict(ms=row["ms"], data=collect(row["data"], ())) for row in frames]
        for parts in channels.values():
            raw = "".join(p[2] for p in parts)
            safe = self.clean(raw)
            if live:
                safe = self.text(safe, partial=True)
            # Keep exact frame boundaries for public text. When a secret spans
            # frames, retain the sanitized aggregate once, never a partial secret.
            if safe != raw:
                parts[0][0][parts[0][1]] = safe
            else:
                for parent, name, piece in parts:
                    parent[name] = piece
        return result
