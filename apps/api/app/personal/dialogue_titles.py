"""Bind explicit title amendments to the turn they revise. No inferred actions or permissions."""
from __future__ import annotations

import re
import unicodedata

from . import cycle_intent

_EMPTY = re.compile(r"(?:首次提问|首问)前(?:会话|对话)?(?:无标题(?:[（(]空标题[）)])?|标题(?:为)?空(?:标题)?)")
_IMMEDIATE = re.compile(r"收到回复后(?:会话)?标题立即自动更新[，,]无需刷新或重开(?:会话)?")
_TOPIC = re.compile(
    r"(?P<mode>[\w-]{1,24}?)?标题(?:从|根据)(?:首次提问|首问)(?:内容)?中?提取主题词(?:生成)?(?:即可)?"
    r"[，,]不(?P<verb>保证|要求)(?:必须)?包含(?P<keyword>原词|" + cycle_intent._QUOTE.pattern + ")")
_KEYWORD = re.compile(r"(?:会话|对话)标题(?:应)?包含\s*(" + cycle_intent._QUOTE.pattern + r")\s*[。.]?$")


def keyword(expected):
    """Only a final, explicit containment check can be revised this way."""
    parts = list(cycle_intent._parts(expected))
    if parts and (match := _KEYWORD.fullmatch(parts[-1])):
        return cycle_intent._text(match[1])


def bind(lines, modes):
    """All lines must be accounted for. A general remark cannot retract a specific keyword.

    Keep the user's text in the original order. Each mode must explicitly
    remove its own literal, and none of the old assertions may be lost.
    """
    selected = {name: [] for name in modes}
    amended, shared = set(), set()
    for original in lines:
        line = original.strip().rstrip("。.")
        if not line:
            return None
        if _EMPTY.fullmatch(line):
            shared.add("empty")
        elif _IMMEDIATE.fullmatch(line):
            shared.add("immediate")
        elif match := _TOPIC.fullmatch(line):
            mode, word = match["mode"], match["keyword"]
            if mode:
                if (mode not in modes or mode in amended or word == "原词"
                        or cycle_intent._text(word) != modes[mode] or match["verb"] != "要求"):
                    return None
                selected[mode].append(original)
                amended.add(mode)
                continue
            if word != "原词":
                return None
        else:
            return None
        for group in selected.values():
            group.append(original)
    if shared == {"empty", "immediate"} and amended == modes.keys():
        return selected


def split(expected, mode):
    """Rebind again when compiling a stored case. Never weaken an unrelated expectation."""
    lines = expected.splitlines()
    for i, line in enumerate(lines[1:], 1):
        # Answer order follows the questions shown by the reviewer.
        if not any(pattern.fullmatch(line.strip().rstrip("。.")) for pattern in (_EMPTY, _IMMEDIATE, _TOPIC)):
            continue
        original = "\n".join(lines[:i])
        word = keyword(original)
        if not mode or not word or not bind(lines[i:], {mode: word}):
            raise ValueError("标题补充与当前模式或原关键词不一致。")
        return original, word
    return expected, None


def applies_to(line):
    """Return the typed checks governed by one validated amendment."""
    text = line.strip().rstrip("。.")
    if _EMPTY.fullmatch(text):
        return ("expect_changed",)
    if _IMMEDIATE.fullmatch(text):
        return ("expect_changed", "expect_topic")
    if _TOPIC.fullmatch(text):
        return ("expect_topic",)
    raise ValueError("无法绑定当前标题补充。")


def topic_match(query, title):
    """Positive local evidence only. Do not infer semantic equivalence from a changed heading."""
    def clean(value):
        return unicodedata.normalize("NFKC", value).casefold().strip()

    question = re.split(r"[?！!。\n]|[，,;；]?\s*请(?:只|仅|用|回答)", clean(query), 1)[0]
    heading = clean(title)
    if not question or not heading or question in heading:
        return False
    # Prefer intact subject terms. Exclude question words, superlatives and
    # instructions on response format. A synonym without lexical evidence
    # requires review rather than a guessed pass or product failure.
    subject = re.split(r"是(?:哪|什么|多少|谁|几)|有(?:多少|几)|为什么|如何|怎么", question, 1)[0]
    parts = re.split(r"[\W_]+|的|中最|[是与及和在]|(?:请问|关于|求助|查询|介绍|什么|哪个|哪些)", subject)
    for term in parts:
        term = re.sub(r"^最[大小高低长短多少快慢]", "", term)
        if len(term) < 2 or term in {"问题", "名称", "描述", "答案", "情况", "中文", "英文", "回答", "提问",
                                    "what", "where", "how", "when", "why", "who", "which", "the", "of", "to",
                                    "is", "are", "and", "in", "an", "for", "most", "biggest", "largest"}:
            continue
        if term.isascii():
            if re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", heading):
                return True
        elif term in heading:
            return True
    return False
