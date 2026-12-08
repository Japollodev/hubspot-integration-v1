from email_validator import EmailNotValidError, validate_email


def normalize_email(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        return validate_email(raw.strip().lower(), check_deliverability=False).normalized
    except EmailNotValidError:
        return None
