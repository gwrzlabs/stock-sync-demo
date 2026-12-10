"""Russian number agreement for UI text and log notes."""


def number(n: int) -> str:
    return f"{n:,}".replace(",", "\u00a0")  # a no-break space between thousands


def plural(n: int, one: str, few: str, many: str) -> str:
    last, last2 = n % 10, n % 100
    word = one if last == 1 and last2 != 11 else few if 2 <= last <= 4 and not 12 <= last2 <= 14 else many
    return f"{number(n)} {word}"
