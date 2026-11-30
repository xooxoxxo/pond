"""Pure validators for board posts and typed replies. Errors never contain message text."""

from datetime import date
import re

from mailbox import answers, instructable

TOO_LONG = "This is an ask, not a post: use hook_post."
COMMANDS = "Commands go in an ask's `code`: use hook_post."
_COMMAND = re.compile(
    r"^\s*(?:\$\s+|(?:sudo|ssh|curl|wget|docker|kubectl|git|npm|pip|brew|chmod|systemctl)\s+)", re.I
)
_POINTER = re.compile(
    r"(?:please\s+)?(?:approve|confirm|tap|accept)\b[^.?!\n]{0,100}\b(?:telegram|2fa|mfa|authenticator|system dialog)\b[.! ]*",
    re.IGNORECASE,
)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _date(value):
    if isinstance(value, str) and _DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _text_errors(name, value, limit, *, multiline=False):
    errors = []
    instructable._text(
        errors,
        name,
        value,
        limit,
        required=True,
        kind=instructable.MULTI if multiline else instructable.SINGLE,
    )
    if isinstance(value, str) and instructable.looks_secret(value):
        errors.append(f"{name}: secret-like value")
    return errors


def validate_control(control):
    if not isinstance(control, dict):
        return ["reply: expected an object"]
    kind = control.get("kind")
    if kind not in ("yesno", "choice", "date", "text"):
        return ["reply.kind: choose yesno, choice, date or text"]
    fields = {"kind"}
    errors = []
    if kind == "date":
        fields.update(("min", "max"))
        for name in ("min", "max"):
            if name in control and _date(control[name]) is None:
                errors.append(f"reply.{name}: expected a calendar date")
        if not errors and "min" in control and "max" in control and control["min"] > control["max"]:
            errors.append("reply.min: later than the maximum")
    if kind == "choice":
        fields.update(("choices", "multi"))
        choices = control.get("choices")
        if not isinstance(choices, list) or not 1 <= len(choices) <= 6:
            errors.append("reply.choices: expected one to six choices")
        else:
            question = {**control, "prompt": "Choose"}
            del question["kind"]
            instructable._question(errors, "reply", question)
            instructable._secrets(errors, "reply.choices", choices)
    if control.keys() - fields:
        errors.append("reply: unexpected fields")
    return errors


def validate_message(body):
    text = body.get("text")
    if isinstance(text, str):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if len(text) > 1000 or text.count("\n") >= 12:
            return [TOO_LONG]
        if "```" in text or "~~~" in text or any(_COMMAND.match(line) for line in text.split("\n")):
            return [COMMANDS]
        if _POINTER.fullmatch(text.strip()):
            return ["The approval prompt already reaches the owner."]
    errors = _text_errors("text", text, 1000, multiline=True)
    if "reply" in body:
        errors.extend(validate_control(body["reply"]))
    return errors


def validate_post(body):
    if not isinstance(body, dict):
        return ["post: expected an object"]
    errors = validate_message(body) + instructable.validate_project(body.get("project"))
    source = body.get("from")
    if not isinstance(source, dict) or set(source) != {"agent", "machine", "session"}:
        errors.append("from: expected agent, machine and session")
    else:
        for field in ("agent", "machine", "session"):
            errors.extend(_text_errors("from." + field, source[field], 200))
    if body.get("urgency", "normal") not in ("normal", "now"):
        errors.append("urgency: expected normal or now")
    if "ask" in body:
        errors.extend(_text_errors("ask", body["ask"], 64))
    return errors


def validate_reply(control, answer):
    if not isinstance(answer, dict):
        return ["answer: expected an object"]
    kind = control["kind"] if control else "text"
    if kind == "date":
        value = answer.get("date")
        if set(answer) != {"date"} or _date(value) is None:
            return ["answer.date: expected a calendar date"]
        if ("min" in control and value < control["min"]) or ("max" in control and value > control["max"]):
            return ["answer.date: outside the requested range"]
        return []
    if kind == "text":
        if set(answer) != {"text"}:
            return ["answer: expected a text reply"]
        return _text_errors("answer.text", answer["text"], 8000, multiline=True)
    if set(answer) - {"picked", "text"}:
        return ["answer: unexpected fields"]
    question = {"choices": ["Yes", "No"]} if kind == "yesno" else control
    doc = {"steps": [{"do": "Answer", "question": {"prompt": "Choose", **question}}]}
    _, errors = answers.validate_answers(doc, [{"step": "1", **answer}])
    return errors
