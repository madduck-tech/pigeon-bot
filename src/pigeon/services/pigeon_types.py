"""Per-chat pigeon type decks and draws."""

import random

from pigeon.repo.store import PigeonDeck


def draw(
    rng: random.Random, deck: PigeonDeck | None, adult_enabled: bool = False
) -> tuple[str, PigeonDeck]:
    remaining = list(deck.remaining) if deck else []
    last = deck.last_type if deck else None
    if not remaining:
        specials = ["capped", "sleepy", "golden"]
        remaining = _adult_deck(rng, last) if adult_enabled else _standard_deck(rng, specials, last)
    pigeon_type = remaining.pop(0)
    if pigeon_type == "adult" and not adult_enabled:
        pigeon_type = "normal"
    return pigeon_type, PigeonDeck(remaining, pigeon_type)


def _standard_deck(rng: random.Random, specials: list[str], last: str | None) -> list[str]:
    rng.shuffle(specials)
    slots = list(range(1 if last not in (None, "normal") else 0, 12))
    rng.shuffle(slots)
    chosen = []
    for slot in slots:
        if all(abs(slot - other) > 1 for other in chosen):
            chosen.append(slot)
        if len(chosen) == len(specials):
            break
    remaining = ["normal"] * 12
    for slot, special in zip(chosen, specials, strict=True):
        remaining[slot] = special
    return remaining


def _adult_deck(rng: random.Random, last: str | None) -> list[str]:
    # Backtracking guarantees termination even when a random prefix leaves no valid continuation.
    counts = {"normal": 5, "adult": 4, "capped": 1, "sleepy": 1, "golden": 1}

    def fill(previous: str | None, result: list[str]) -> bool:
        if len(result) == 12:
            return True
        choices = [
            kind
            for kind, count in counts.items()
            if count and (kind == "normal" or kind != previous)
        ]
        rng.shuffle(choices)
        for kind in choices:
            counts[kind] -= 1
            result.append(kind)
            if fill(kind, result):
                return True
            result.pop()
            counts[kind] += 1
        return False

    result: list[str] = []
    if not fill(last, result):
        raise RuntimeError("could not construct adult pigeon deck")
    return result


def restore(deck: PigeonDeck, pigeon_type: str, previous_type: str | None) -> PigeonDeck:
    return PigeonDeck([pigeon_type, *deck.remaining], previous_type)
