# SPDX-License-Identifier: GPL-3.0-or-later

"""Finds types of usernames that look generated: common among leechers, but (almost) unknown among sharers.

Nothing in here touches Nicotine+, the database or the UI.
"""

import collections
import itertools
import math
import re

MIN_LEECHERS = 5            # A type of name has to occur at least this often
MAX_SHARER_RATIO = 0.02     # Share of users with such a name who may be sharers
MAX_CHANCE = 0.003          # Probability of finding so few sharers by chance
MIN_RANDOM_LENGTH = 8
MAX_WORD_PARTS = 5
RECENT_DAYS = 90            # Sharers are only remembered that long, so recent leechers are compared separately

Leecher = collections.namedtuple("Leecher", "name is_recent is_one_file")
Suggestion = collections.namedtuple("Suggestion", "pattern num_leechers num_one_file num_sharers examples")

CHARACTER_SETS = (("a-z", str.islower), ("A-Z", str.isupper), ("0-9", str.isdigit))


def _character_set(text):
    return "".join(name for name, is_member in CHARACTER_SETS if any(is_member(char) for char in text))


def get_name_patterns(name):
    """Returns the regular expressions describing the types of names that the name belongs to."""

    patterns = set()

    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", name):
        return patterns

    has_digit = any(char.isdigit() for char in name)
    has_letter = any(char.isalpha() for char in name)

    # Random characters, such as K7QX2M9VB4TZ
    if name.isalnum() and has_digit and has_letter and len(name) >= MIN_RANDOM_LENGTH:
        character_set = _character_set(name)
        required = "".join(f"(?=.*[{chars}])" for chars, _is_member in CHARACTER_SETS if chars in character_set)
        patterns.add(f"^{required}[{character_set}]{{{len(name)}}}$")

    # Fixed word, followed by random characters or a number, such as example_0a1b2c3d4e5f6a7b or listener1234
    match = (re.fullmatch(r"([A-Za-z][A-Za-z0-9]+[_.\-])([A-Za-z0-9]{4,})", name)
             or re.fullmatch(r"([A-Za-z]{4,})([0-9]{2,})", name))

    if match:
        word, rest = match.groups()
        patterns.add(f"^{re.escape(word)}[{_character_set(rest)}]{{{len(rest)}}}$")

    # Words and numbers, such as paperPigeon1234
    parts = ["".join(group) for _key, group in itertools.groupby(
        name, key=lambda char: "a" if char.islower() else "A" if char.isupper() else "0" if char.isdigit() else char)]

    if 3 <= len(parts) <= MAX_WORD_PARTS and has_letter and has_digit:
        pattern = ""

        for part in parts:
            if part.isdigit():
                pattern += f"[0-9]{{{len(part)}}}"
            elif part.isalpha():
                pattern += ("[a-z]" if part.islower() else "[A-Z]") + ("+" if len(part) > 1 else "")
            else:
                pattern += re.escape(part)

        patterns.add(f"^{pattern}$")

    return patterns


def _chance(num_leechers, num_sharers, leecher_ratio):
    """Probability that a random group of users of this size has at most this many sharers."""

    total = num_leechers + num_sharers
    return sum(math.comb(total, count) * (1 - leecher_ratio) ** count * leecher_ratio ** (total - count)
               for count in range(num_sharers + 1))


def suggest_patterns(leechers, sharers, known_patterns=()):
    """Returns suggestions for types of names not covered by known patterns yet, the most common one first."""

    def is_known(name):
        return any(pattern.search(name) for pattern in known_patterns)

    sharers = {name for name in sharers if not is_known(name)}
    leechers = [leecher for leecher in leechers if leecher.name not in sharers and not is_known(leecher.name)]

    if not leechers:
        return []

    num_recent = sum(leecher.is_recent for leecher in leechers)
    leecher_ratio = len(leechers) / (len(leechers) + len(sharers))
    recent_leecher_ratio = num_recent / (num_recent + len(sharers)) if num_recent else 1

    leechers_by_pattern = collections.defaultdict(list)
    sharers_by_pattern = collections.Counter()

    for leecher in leechers:
        for pattern in get_name_patterns(leecher.name):
            leechers_by_pattern[pattern].append(leecher)

    candidates = []

    for pattern, matches in leechers_by_pattern.items():
        if len(matches) < MIN_LEECHERS:
            continue

        # Count all users the pattern would really ban, not only those it was made from
        compiled = re.compile(pattern)
        matches = [leecher for leecher in leechers if compiled.search(leecher.name)]
        num_sharers = sharers_by_pattern[pattern] = sum(bool(compiled.search(name)) for name in sharers)

        if num_sharers > MAX_SHARER_RATIO * (len(matches) + num_sharers):
            continue

        chance = min(
            _chance(len(matches), num_sharers, leecher_ratio),
            _chance(sum(leecher.is_recent for leecher in matches), num_sharers, recent_leecher_ratio)
        )

        if chance <= MAX_CHANCE:
            candidates.append((pattern, matches, num_sharers))

    # Several patterns can describe the same users, suggest the one that covers most of them
    suggestions = []
    covered = set()

    for pattern, matches, num_sharers in sorted(candidates, key=lambda item: (-len(item[1]), item[2], item[0])):
        names = {leecher.name for leecher in matches}

        if len(names - covered) < MIN_LEECHERS:
            continue

        covered |= names
        suggestions.append(Suggestion(
            pattern, len(matches), sum(leecher.is_one_file for leecher in matches), num_sharers, sorted(names)[:3]))

    return suggestions
