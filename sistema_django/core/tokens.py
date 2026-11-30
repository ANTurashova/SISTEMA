def estimate_tokens(text: str) -> int:
    """Оценка, когда модель не вернула числа: символы ÷ 3,5."""
    return int(len(text) / 3.5) + 1
