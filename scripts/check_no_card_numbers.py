#!/usr/bin/env python3
"""Block commits that contain a full card number (PAN).

A match is a 13-19 digit number (plain, or in groups split by spaces or dashes) that
starts with a real card-brand range and passes the Luhn check. Digits glued to letters
(hashes, words) are ignored. Found numbers are printed masked, never in full.

Usage: check_no_card_numbers.py FILE...   (prek passes the staged files)
Exit 1 if any file contains a card number.
"""

import re
import sys

# Card-brand ranges (first digits): Visa 4; Mastercard 51-55 and 2221-2720; Amex 34, 37;
# Discover 6011, 644-649, 65; JCB 35; Diners 300-305, 36, 38.
BRAND = re.compile(
    r"^(4|5[1-5]|222[1-9]|22[3-9]\d|2[3-6]\d\d|27[01]\d|2720"  # Visa, Mastercard
    r"|3[47]|6011|64[4-9]|65|35|30[0-5]|36|38)"  # Amex, Discover, JCB, Diners
)

# 13-19 digits, optionally in groups split by single spaces or dashes; not glued to letters/digits.
CANDIDATE = re.compile(r"(?<![0-9A-Za-z])\d(?:[ -]?\d){12,18}(?![0-9A-Za-z])")


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def find(text: str) -> list[str]:
    hits = []
    for m in CANDIDATE.finditer(text):
        digits = re.sub(r"[ -]", "", m.group())
        if 13 <= len(digits) <= 19 and BRAND.match(digits) and luhn_ok(digits):
            hits.append(digits)
    return hits


def mask(digits: str) -> str:
    return "*" * (len(digits) - 4) + digits[-4:]


def main(paths: list[str]) -> int:
    failed = False
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.readlines()
        except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
            continue  # binary or removed files: nothing to read
        for lineno, line in enumerate(lines, 1):
            for digits in find(line):
                print(f"{path}:{lineno}: possible card number {mask(digits)} (Luhn valid)")
                failed = True
    if failed:
        print("Blocked: full card numbers must never be committed.")
        print("See docs/data-classification.md.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
