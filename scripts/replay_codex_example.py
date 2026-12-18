"""Replay one reviewed synthetic result. No model, outside code or network needed."""

from itertools import product


def first_repeat(values):
    seen = set()
    for value in values:
        if value in seen:
            return value
        seen.add(value)
    return None


class SingleUse:
    def __init__(self, values):
        self.values = values
        self.read = False

    def __iter__(self):
        if self.read:
            raise AssertionError("Input read twice")
        self.read = True
        yield from self.values


def sequences():
    for length in range(8):
        yield from product((-2, 0, 1, 9), repeat=length)
    yield (9, 2, 2, 9)
    yield (2**70, 0, -(2**100), 2**70)
    yield (-1, 0, 0, -1)
    yield (*range(500), 160)


def early_exit():
    yield from (8, 6, 1, 6)
    raise AssertionError("Read past the first repeat")


def main():
    count = 0
    for seq in sequences():
        # A slower, independent reference checks each prefix directly.
        expected = next((x for i, x in enumerate(seq) if x in seq[:i]), None)
        values = list(seq)
        for sample in (values, iter(seq), SingleUse(seq)):
            actual = first_repeat(sample)
            if type(actual) is not type(expected) or actual != expected or tuple(values) != seq:
                raise AssertionError(f"Failed on {seq!r}")
            count += 1
    if first_repeat(early_exit()) != 6:
        raise AssertionError("Incorrect early exit")
    print(f"One reviewed function passed {count + 1:,} checks.")


if __name__ == "__main__":
    main()
