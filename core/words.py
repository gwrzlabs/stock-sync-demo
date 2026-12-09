"""Russian number agreement for UI text and log notes."""


def plural(n: int, one: str, few: str, many: str) -> str:
    last, last2 = n % 10, n % 100
    word = one if last == 1 and last2 != 11 else few if 2 <= last <= 4 and not 12 <= last2 <= 14 else many
    return f"{n:,} {word}".replace(",", " ")
