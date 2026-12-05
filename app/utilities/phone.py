import re

PHONE_PATTERN = re.compile(r"^\+?(?:[0-9\s.\-()]){7,20}$")
PHONE_E164_PATTERN = re.compile(r"^\+[1-9]\d{6,14}$")


def normalize_phone(value: str) -> str:
    if not PHONE_PATTERN.fullmatch(value):
        raise ValueError("Enter a phone number using digits and common separators.")

    normalized = re.sub(r"[\s().-]", "", value)
    if not normalized.startswith("+"):
        normalized = f"+{normalized}"
    if not PHONE_E164_PATTERN.fullmatch(normalized):
        raise ValueError(
            "Enter a valid international phone number, such as +15555550199."
        )
    return normalized
