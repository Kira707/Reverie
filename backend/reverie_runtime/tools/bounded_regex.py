"""Conservative regex subset for bounded Python-side searches."""

import re
from functools import lru_cache
from re import _constants as rx
from re import _parser

MAX_PATTERN_INPUT = 4096
_ATOM = {rx.LITERAL, rx.NOT_LITERAL, rx.IN, rx.ANY, rx.CATEGORY}


@lru_cache(maxsize=128)
def compile_bounded_pattern(pattern: str) -> re.Pattern[str]:
    if not isinstance(pattern, str) or len(pattern) > 256:
        raise ValueError("pattern must contain at most 256 characters")
    try:
        parsed = _parser.parse(pattern, 0)
    except (re.error, OverflowError, RecursionError) as exc:
        raise ValueError("invalid regular expression") from exc

    def choices(items) -> int:
        count = 0
        for op, arg in items:
            if op in _ATOM or op == rx.AT:
                continue
            if op == rx.SUBPATTERN:
                count += choices(arg[-1])
            elif op == rx.BRANCH:
                count += 1 + sum(choices(branch) for branch in arg[1])
            elif op in {rx.MAX_REPEAT, rx.MIN_REPEAT, rx.POSSESSIVE_REPEAT}:
                lower, upper, atoms = arg
                if (len(atoms) != 1 or atoms[0][0] not in _ATOM or lower > MAX_PATTERN_INPUT
                    or (upper != rx.MAXREPEAT and upper > MAX_PATTERN_INPUT)):
                    raise ValueError("only single-character repetition is supported")
                count += lower != upper
            else:
                raise ValueError("unsupported regular expression construct")
            if count > 1:
                raise ValueError("pattern has multiple backtracking choices")
        return count

    choices(parsed)
    return re.compile(pattern)
