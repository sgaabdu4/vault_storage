"""The question and answer pairs of a session log: each question of a question dialog with the answer that its result gives, and the one question of an agent message with the person's next typed message."""

import json
import re

from gate_config import JsonObject
from person_words import _codex_text, folded, tool_blocks, typed_text

SENTENCE_END = re.compile(r"(?<!\.[A-Za-z])[.!]\s|\n[ \t]*\n")


def asked_answers(data: bytes) -> list[tuple[str, str]]:
    """Each question of a question dialog (a Claude Code tool whose name ends in AskUserQuestion) with the folded answer that its result gives for it: the row's `toolUseResult.answers` entry, else the `"<question>"="<answer>"` pair of the result text. The answer is what the person chose or typed; an option that the person did not choose is not in the result."""
    questions: dict[str, list[str]] = {}
    results: list[tuple[str, str, dict[str, str]]] = []
    for entry, block in tool_blocks(data, b"AskUserQuestion"):
        if block.get("type") == "tool_use" and str(block.get("name", "")).endswith(
            "AskUserQuestion"
        ):
            questions[str(block.get("id"))] = _dialog_questions(block)
        elif block.get("type") == "tool_result" and entry.get("type") == "user":
            results.append(_dialog_result(entry, block))
    return [
        (asked, answer)
        for tool, text, chosen in results
        for asked in questions.get(tool, [])
        if (answer := chosen.get(asked) or _bound(text, asked)) is not None
    ]


def _dialog_questions(block: JsonObject) -> list[str]:
    """The folded questions of a question dialog's tool call."""
    given = block.get("input")
    listed = given.get("questions") if isinstance(given, dict) else None
    return [
        folded(str(item.get("question", "")))
        for item in (listed if isinstance(listed, list) else [])
        if isinstance(item, dict)
    ]


def _dialog_result(
    entry: JsonObject, block: JsonObject
) -> tuple[str, str, dict[str, str]]:
    """The tool call id, the folded result text and the folded answers field of a tool result."""
    body = block.get("content")
    text = (
        body
        if isinstance(body, str)
        else " ".join(
            str(part.get("text", ""))
            for part in (body if isinstance(body, list) else [])
            if isinstance(part, dict)
        )
    )
    given = entry.get("toolUseResult")
    answers = given.get("answers") if isinstance(given, dict) else None
    chosen = {
        folded(str(question)): folded(str(answer))
        for question, answer in (answers.items() if isinstance(answers, dict) else [])
    }
    return str(block.get("tool_use_id")), folded(text), chosen


def _bound(text: str, asked: str) -> str | None:
    """The answer that a dialog result binds to this question (`"<question>"="<answer>"`), or None when the result binds none to it."""
    start = text.find(f'"{asked}"="')
    if start < 0:
        return None
    begin = start + len(asked) + 4
    end = text.find('"', begin)
    return text[begin:] if end < 0 else text[begin:end]


def _agent_text(entry: JsonObject) -> str:
    if entry.get("type") == "event_msg":
        return _codex_text(entry, "AgentMessage")
    message = entry.get("message") if entry.get("type") == "assistant" else None
    content = message.get("content") if isinstance(message, dict) else None
    return " ".join(
        str(b.get("text", ""))
        for b in (content if isinstance(content, list) else [])
        if isinstance(b, dict) and b.get("type") == "text"
    )


def _only_question(text: str) -> str | None:
    """The folded sentence that ends at the one `?` of the text, or None when the text asks no question or more than one; a single line break does not end a sentence, a blank line does, so a wrapped question or a list is read whole."""
    if text.count("?") != 1:
        return None
    end = text.index("?") + 1
    starts = [0, *(found.end() for found in SENTENCE_END.finditer(text, 0, end))]
    return folded(text[starts[-1] : end])


def chat_answers(data: bytes) -> list[tuple[str, str]]:
    """Each question that an agent message asks as its only question, with the person's next typed message, both folded; log rows that share a message id are one message, and another agent message between them breaks the pair."""
    found: list[tuple[str, str]] = []
    question: str | None = None
    message = text = ""
    for raw in data.splitlines():
        if (
            b'"assistant"' not in raw
            and b'"user"' not in raw
            and b"event_msg" not in raw
            and b'"attachment"' not in raw
        ):
            continue
        try:
            entry = json.loads(raw.decode(errors="replace"))
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if said := _agent_text(entry).strip():
            row = entry.get("message")
            key = str(row.get("id") or "") if isinstance(row, dict) else ""
            text = f"{text} {said}" if key and key == message else said
            message = key
            question = _only_question(text)
        elif said := typed_text(entry).strip():
            if question:
                found.append((question, folded(said)))
            question = None
            message = ""
    return found


def answer_pairs(data: bytes) -> list[tuple[str, str]]:
    """The question dialog answers and the chat question answers of a transcript."""
    return asked_answers(data) + chat_answers(data)
