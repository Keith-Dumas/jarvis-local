"""Read saved citation labels, including multiple labels in one bracket pair."""

import re


def labels(text):
    return {
        label
        # Consume incomplete lines once, even with thousands of opening brackets.
        for bracket, end in re.findall(r"\[([^\]\n]*)(\]|\n|$)", text)
        if end == "]"
        for label in re.findall(r"\b[KMRP][0-9a-f]{16,64}\b", bracket)
    }
