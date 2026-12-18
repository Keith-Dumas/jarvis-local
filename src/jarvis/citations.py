"""Read saved citation labels, including multiple labels in one bracket pair."""

import re


def labels(text):
    return {
        label
        for bracket in re.findall(r"\[([^\]\n]+)\]", text)
        for label in re.findall(r"\b[KMRP][0-9a-f]{16,64}\b", bracket)
    }
