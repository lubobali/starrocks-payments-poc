"""Tests for the card-number commit guard.

Card numbers are built at runtime (prefix + random digits + Luhn check digit), so this file
never contains a literal card number and passes its own guard."""

import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_no_card_numbers as guard  # noqa: E402


def luhn_digit(body: str) -> str:
    total = 0
    for i, ch in enumerate(reversed(body)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def card(prefix: str, length: int, seed: int = 1) -> str:
    rnd = random.Random(seed)
    body = prefix + "".join(rnd.choice("0123456789") for _ in range(length - len(prefix) - 1))
    return body + luhn_digit(body)


@pytest.mark.parametrize(
    "prefix,length",
    [
        ("4", 16),
        ("4", 13),
        ("51", 16),
        ("55", 16),
        ("2221", 16),
        ("2720", 16),
        ("34", 15),
        ("37", 15),
        ("6011", 16),
        ("65", 16),
        ("35", 16),
        ("36", 14),
    ],
)
def test_finds_luhn_valid_card_numbers(prefix, length):
    pan = card(prefix, length)
    assert guard.luhn_ok(pan)
    assert guard.find(f"x = '{pan}'")


def test_finds_spaced_and_dashed_numbers():
    pan = card("4", 16)
    spaced = " ".join(pan[i : i + 4] for i in range(0, 16, 4))
    dashed = "-".join(pan[i : i + 4] for i in range(0, 16, 4))
    assert guard.find(spaced)
    assert guard.find(dashed)


def test_ignores_luhn_invalid_number():
    pan = card("4", 16)
    bad = pan[:-1] + str((int(pan[-1]) + 1) % 10)
    assert not guard.find(bad)


@pytest.mark.parametrize(
    "text",
    [
        "amount_cents = 123456789012",  # money in cents
        "txn_id 20261204235959123",  # timestamp-like: 2026 is not a card range
        "merchant_id = 1000000000000001",  # starts with 1: not a card range
        "phone +1 312 555 0199",
        "sha256:9e529a11d3cfa878cf95b025376bb7cce06db56a9e3854537a33a52c7af568a4",
        "4111",  # last 4 alone is allowed
    ],
)
def test_ignores_normal_numbers(text):
    assert not guard.find(text)


def test_ignores_digits_inside_hex_or_words():
    pan = card("4", 16)
    assert not guard.find(f"abc{pan}def")


def test_output_masks_the_number():
    pan = card("4", 16)
    shown = guard.mask(pan)
    assert pan not in shown
    assert shown.endswith(pan[-4:])


def test_cli_blocks_file_with_card_number(tmp_path):
    pan = card("4", 16)
    f = tmp_path / "leak.txt"
    f.write_text(f"card={pan}\n")
    clean = tmp_path / "ok.txt"
    clean.write_text("nothing here\n")
    script = ROOT / "scripts" / "check_no_card_numbers.py"
    bad = subprocess.run(
        [sys.executable, script, str(f), str(clean)], capture_output=True, text=True
    )
    assert bad.returncode == 1
    assert pan not in bad.stdout + bad.stderr  # never print the full number
    good = subprocess.run([sys.executable, script, str(clean)], capture_output=True, text=True)
    assert good.returncode == 0


def test_well_known_visa_test_number_is_caught():
    pan = "4" + "1" * 15  # the standard Visa test number, built at runtime
    assert guard.find(f"card_number={pan}") == [pan]


def test_repeated_4111_is_not_a_card_number():
    assert not guard.find("4111" * 4)  # fails Luhn: a lookalike, not a card number
