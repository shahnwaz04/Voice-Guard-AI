import csv
import io
import json
import re
from typing import Any


class TranscriptError(ValueError):
    pass


def _normalize_messages(value: Any) -> list[dict[str, str]]:
    if isinstance(value, dict):
        value = value.get("messages")
    if not isinstance(value, list) or not value:
        raise TranscriptError("Transcript must contain a non-empty messages array.")
    messages = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise TranscriptError(f"Message {index + 1} must be an object.")
        speaker = str(item.get("speaker", item.get("role", ""))).strip().lower()
        text = item.get("text", item.get("content", ""))
        aliases = {"assistant": "agent", "ai": "agent", "user": "customer"}
        speaker = aliases.get(speaker, speaker)
        if speaker not in {"agent", "customer"}:
            raise TranscriptError(f"Message {index + 1} speaker must be customer or agent.")
        if not isinstance(text, str) or not text.strip():
            raise TranscriptError(f"Message {index + 1} must have non-empty text.")
        messages.append({"speaker": speaker, "text": text.strip()})
    return messages


def parse_transcript(filename: str, data: bytes) -> list[dict[str, str]]:
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TranscriptError("File must be valid UTF-8 text.") from exc
    try:
        if extension == "json":
            return _normalize_messages(json.loads(text))
        if extension == "csv":
            reader = csv.DictReader(io.StringIO(text))
            if reader.fieldnames:
                reader.fieldnames = [field.strip() if field else field for field in reader.fieldnames]
            rows = []
            for raw_row in reader:
                rows.append({str(key).strip(): str(value).strip() if value is not None else "" for key, value in raw_row.items()})
            if not rows or not {"speaker", "text"}.issubset(rows[0].keys()):
                raise TranscriptError("CSV must have speaker and text columns.")
            return _normalize_messages(rows)
        if extension == "txt":
            messages = []
            for line_number, line in enumerate(text.splitlines(), start=1):
                if not line.strip():
                    continue
                match = re.match(r"^\s*(customer|agent|assistant|user|ai)\s*:\s*(.+)$", line, re.I)
                if not match:
                    raise TranscriptError(f"Line {line_number} must use 'Customer: ...' or 'Agent: ...'.")
                messages.append({"speaker": match.group(1), "text": match.group(2)})
            return _normalize_messages(messages)
        raise TranscriptError("Unsupported file type. Upload a TXT, CSV, or JSON transcript.")
    except (json.JSONDecodeError, csv.Error) as exc:
        raise TranscriptError("Could not parse transcript file.") from exc
