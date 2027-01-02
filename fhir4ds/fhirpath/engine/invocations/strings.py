import base64
import functools
import html
import json
import re
from ...engine import util as util
from ...engine.errors import FHIRPathError, FHIRPathFunctionError

# Maximum allowed length for user-supplied regex patterns.
# Prevents excessive compilation time and mitigates ReDoS risk.
_MAX_REGEX_LENGTH = 1000

# Patterns that indicate potential catastrophic backtracking in Python's
# NFA-based re engine.  These detect nested quantifiers and overlapping
# alternations — the two main classes of ReDoS triggers.
_REDOS_PATTERNS = re.compile(
    r"(\((?:[^()]*[+*])[^()]*\)[+*])"   # nested quantifier: (a+)+
    r"|(\([^()]*\|[^()]*\)[+*])"        # quantified alternation: (a|a)+
)


def _validate_regex(pattern: str) -> None:
    """Raise FHIRPathError if a regex pattern exceeds safe limits or
    contains structures known to cause catastrophic backtracking."""
    if len(pattern) > _MAX_REGEX_LENGTH:
        raise FHIRPathError(
            f"Regex pattern too long ({len(pattern)} chars, max {_MAX_REGEX_LENGTH}). "
            "This limit exists to prevent ReDoS attacks."
        )
    if _REDOS_PATTERNS.search(pattern):
        raise FHIRPathError(
            "Regex pattern contains nested quantifiers or quantified alternations "
            "that may cause catastrophic backtracking. Simplify the pattern."
        )


def _regex_flags(flags: str | None = "") -> int:
    """Convert FHIRPath regex flags to Python re flags."""
    if flags is None:
        flags = ""
    if not isinstance(flags, str):
        raise FHIRPathError("Regex flags must be a string")
    invalid = sorted({ch for ch in flags if ch not in {"i", "m"}})
    if invalid:
        raise FHIRPathError(f"Invalid regex flags: {''.join(invalid)}")
    compiled_flags = re.DOTALL
    if "i" in flags:
        compiled_flags |= re.IGNORECASE
    if "m" in flags:
        compiled_flags |= re.MULTILINE
    return compiled_flags


# FP-10 QA-003: FHIRPath §5.6.9 recommends the PCRE dialect, whose default
# character classes are ASCII-only (PCRE_UCP off), matching the native
# std::regex engine. Python re str patterns are Unicode-aware, so \\w/\\d/\\s/
# \\b and POSIX bracket classes are translated textually to their ASCII-PCRE
# equivalents. re.ASCII is deliberately NOT used because it would also disable
# Unicode case-insensitive matching ('É'.matches('é','i') must stay true).
_POSIX_CLASS_EXPANSIONS = {
    "alpha": "a-zA-Z",
    "digit": "0-9",
    "alnum": "0-9a-zA-Z",
    "upper": "A-Z",
    "lower": "a-z",
    "space": r" \t\n\r\f\v",
    "blank": r" \t",
    "punct": r"!-/:-@\[-`{-~",
    "print": r" -~",
    "graph": r"!-~",
    "cntrl": r"\x00-\x1f\x7f",
    "xdigit": "0-9A-Fa-f",
    "word": "0-9A-Za-z_",
}

_ASCII_WORD_CHARS = "0-9A-Za-z_"


def _translate_pcre_ascii_classes(pattern: str) -> str:
    """Translate PCRE-default (ASCII) class semantics into Python re syntax.

    - POSIX bracket classes [[:name:]] (PCRE/std::regex support them; Python
      re does not) expand to their ASCII sets, both standalone and nested
      inside another bracket class.
    - \\w/\\W/\\d/\\D/\\s/\\S outside bracket classes become explicit ASCII
      classes; inside bracket classes \\w/\\d/\\s expand to set members
      (negated shorthand inside a class has no textual equivalent and is
      left untouched, as has \\b, which means backspace there).
    - \\b/\\B outside bracket classes become ASCII word-boundary lookaround
      alternations.
    """

    def posix_sub(match):
        expansion = _POSIX_CLASS_EXPANSIONS.get(match.group(1))
        return expansion if expansion is not None else match.group(0)

    pattern = re.sub(r"\[:([a-z]+):\]", posix_sub, pattern)

    word_boundary = (
        "(?:(?<![" + _ASCII_WORD_CHARS + "])(?=[" + _ASCII_WORD_CHARS + "])"
        "|(?<=[" + _ASCII_WORD_CHARS + "])(?![" + _ASCII_WORD_CHARS + "]))"
    )
    not_word_boundary = (
        "(?:(?<![" + _ASCII_WORD_CHARS + "])(?!=[" + _ASCII_WORD_CHARS + "])"
        "|(?<=[" + _ASCII_WORD_CHARS + "])(?=[" + _ASCII_WORD_CHARS + "]))"
    )

    out = []
    in_bracket = False
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            if not in_bracket and nxt == "w":
                out.append("[" + _ASCII_WORD_CHARS + "]")
            elif not in_bracket and nxt == "W":
                out.append("[^" + _ASCII_WORD_CHARS + "]")
            elif not in_bracket and nxt == "d":
                out.append("[0-9]")
            elif not in_bracket and nxt == "D":
                out.append("[^0-9]")
            elif not in_bracket and nxt == "s":
                out.append(r"[ \t\n\r\f\v]")
            elif not in_bracket and nxt == "S":
                out.append(r"[^ \t\n\r\f\v]")
            elif not in_bracket and nxt == "b":
                out.append(word_boundary)
            elif not in_bracket and nxt == "B":
                out.append(not_word_boundary)
            elif in_bracket and nxt == "w":
                out.append(_ASCII_WORD_CHARS)
            elif in_bracket and nxt == "d":
                out.append("0-9")
            elif in_bracket and nxt == "s":
                out.append(r" \t\n\r\f\v")
            else:
                out.append(pattern[i : i + 2])
            i += 2
            continue
        if c == "[" and not in_bracket:
            in_bracket = True
        elif c == "]" and in_bracket:
            in_bracket = False
        out.append(c)
        i += 1
    return "".join(out)


@functools.lru_cache(maxsize=256)
def _compile_regex(pattern: str, flags: int = 0) -> re.Pattern:
    """Cache compiled regex patterns to avoid recompilation."""
    _validate_regex(pattern)
    try:
        return re.compile(_translate_pcre_ascii_classes(pattern), flags)
    except re.error as exc:
        raise FHIRPathError(f"Invalid regular expression: {exc}") from exc


def matchesFull(ctx, coll, regex):
    """
    Full regex matching with capture group support.

    Returns True if the entire string matches the regex pattern.
    Uses re.fullmatch for complete string matching.

    This is similar to matches() but ensures the entire string matches
    the pattern, not just a portion of it.

    Examples:
    - 'hello'.matchesFull('hel.*') -> true
    - 'hello'.matchesFull('hel') -> false (doesn't match entire string)
    - '123-456'.matchesFull('\\d{3}-\\d{3}') -> true
    """
    if not coll:
        return []

    # Empty regex matches empty string
    if regex == "" or regex is None:
        string = ensure_string_singleton(coll)
        return string == ""

    string = ensure_string_singleton(coll)

    try:
        # Use fullmatch to match the entire string
        valid = _compile_regex(regex, re.DOTALL)
        return re.fullmatch(valid, string) is not None
    except re.error:
        raise FHIRPathError(f"Invalid regular expression: {regex}")


def ensure_string_singleton(x):
    if len(x) == 1:
        d = util.get_data(x[0])
        if type(d) == str:
            return d
        raise FHIRPathError("Expected string, but got " + str(d))

    raise FHIRPathError("Expected string, but got " + str(x))


def index_of(ctx, coll, substr):
    # QA-D01-005 (v0.0.33): a multi-item input is an error (§5 preamble)
    # whatever the argument is, as for `(1|2).indexOf('a')` (native agrees);
    # the §4.4.2 empty-argument result then applies to a singleton input.
    if len(coll) > 1:
        raise FHIRPathError("Expected string, but got " + str(coll))
    if util.is_empty(substr):
        return []
    string = ensure_string_singleton(coll)
    return string.find(substr)


def substring(ctx, coll, start, length=None):
    string = ensure_string_singleton(coll)

    if isinstance(start, list) or start is None:
        return []

    start = int(start)
    if start < 0:
        # FHIRPath §5.6.2: "If start lies outside the length of the string,
        # the function returns an empty collection."
        return []
    if start >= len(string):
        return []

    if length is None or length == []:
        return string[start:]

    length = int(length)
    if length <= 0:
        return ""

    return string[start : start + length]


def starts_with(ctx, coll, prefix):
    if util.is_empty(prefix):
        return []
    string = ensure_string_singleton(coll)
    if not isinstance(prefix, str):
        return False
    return string.startswith(prefix)


def ends_with(ctx, coll, postfix):
    if util.is_empty(postfix):
        return []
    string = ensure_string_singleton(coll)
    if not isinstance(postfix, str):
        return False
    return string.endswith(postfix)


def contains_fn(ctx, coll, substr):
    if util.is_empty(substr):
        return []
    string = ensure_string_singleton(coll)
    return substr in string


def upper(ctx, coll):
    string = ensure_string_singleton(coll)
    return string.upper()


def lower(ctx, coll):
    string = ensure_string_singleton(coll)
    return string.lower()


def split(ctx, coll, delimiter):
    if util.is_empty(delimiter):
        return []
    string = ensure_string_singleton(coll)
    if delimiter == '':
        return list(string)
    return string.split(delimiter)


# QA-D01-006 (v0.0.33): §8.1 Whitespace is tab, LF, CR and space only;
# `str.strip()` without an argument also removes NBSP, U+3000, U+2028, …
_FHIRPATH_WHITESPACE = "\t\n\r "


def trim(ctx, coll):
    string = ensure_string_singleton(coll)
    return string.strip(_FHIRPATH_WHITESPACE)


def encode(ctx, coll, format):
    if util.is_empty(coll):
        return []

    # v0.0.33 (R1 ask 1b): §5.6 preamble / §6.3.2 - a String function given a
    # non-String input signals an error, as `upper`/`split`/`indexOf` do; the
    # official corpus marks it `invalid="semantic"` (testStartsWithNonString1).
    # Native agrees; returning [] here made `fhirpath_is_valid` report it valid.
    str_to_encode = ensure_string_singleton(coll)

    if format in ["urlbase64", "base64url"]:
        encoded = base64.b64encode(str_to_encode.encode()).decode()
        return encoded.replace("+", "-").replace("/", "_")

    if format == "base64":
        return base64.b64encode(str_to_encode.encode()).decode()

    if format == "hex":
        return "".join([hex(ord(c))[2:].zfill(2) for c in str_to_encode])

    return []


def decode(ctx, coll, format):
    if util.is_empty(coll):
        return []

    # v0.0.33 (R1 ask 1b): §5.6 preamble / §6.3.2 - a String function given a
    # non-String input signals an error, as `upper`/`split`/`indexOf` do; the
    # official corpus marks it `invalid="semantic"` (testStartsWithNonString1).
    # Native agrees; returning [] here made `fhirpath_is_valid` report it valid.
    str_to_decode = ensure_string_singleton(coll)

    try:
        if format in ["urlbase64", "base64url"]:
            decoded = str_to_decode.replace("-", "+").replace("_", "/")
            return base64.b64decode(decoded, validate=True).decode()

        if format == "base64":
            return base64.b64decode(str_to_decode, validate=True).decode()
    except (ValueError, UnicodeDecodeError):
        return []

    if format == "hex":
        if len(str_to_decode) % 2 != 0:
            raise ValueError("Decode 'hex' requires an even number of characters.")
        return "".join(
            [chr(int(str_to_decode[i : i + 2], 16)) for i in range(0, len(str_to_decode), 2)]
        )

    return []


def join(ctx, coll, separator=""):
    # QA-D01-005 (v0.0.33): §4.4.2 — an empty argument gives an empty result
    # (was a bare `AttributeError` from `[].join`, swallowed by the UDF
    # wrapper; native used to segfault on the same input, QA-D01-001).
    if util.is_empty(separator):
        return []
    stringValues = []
    for n in coll:
        d = util.get_data(n)
        if isinstance(d, str):
            stringValues.append(d)
        else:
            # QA-D01-005 (v0.0.33): a typed FHIRPath error (§5.6 preamble
            # "an item that is not a String … signal an error"), not a bare
            # TypeError swallowed by the UDF wrapper.
            raise FHIRPathFunctionError("join", "requires a collection of Strings.")

    if not stringValues:
        # v0.0.24 it2 (HISTORIAN, upstream corpus refresh): join of an empty
        # (or all-null) collection is EMPTY, not '' — official pin
        # testJoinEmpty (`name.prefix.join(',')` on patient-example // {}).
        return []
    return separator.join(stringValues)


def _translate_named_groups(regex: str) -> str:
    # Translate (?<name>...) → (?P<name>...) so Python can parse the spec's
    # canonical named-group syntax (FHIRPath §5.6.10 example). Only translates
    # when the char after (?< is an identifier start (skips (?<= and (?<!
    # lookbehind syntax). Falls through to compile error if syntax is invalid.
    return re.sub(r"\(\?<([A-Za-z_][A-Za-z0-9_]*)>", r"(?P<\1>", regex)


def matches(ctx, coll, regex, flags=""):
    """FHIRPath matches() uses regex search semantics."""
    if not coll or util.is_empty(regex) or regex is None:
        return []

    string = ensure_string_singleton(coll)
    # FP-10 HISTORIAN QA-001: named groups must parse in matches() too (the
    # §5.6.10 canonical syntax is shared across §5.6.9/§5.6.10).
    valid = _compile_regex(_translate_named_groups(regex), _regex_flags(flags))
    return valid.search(string) is not None


def replace(ctx, coll, regex, repl):
    string = ensure_string_singleton(coll)
    # Handle empty collection as regex argument
    if util.is_empty(regex):
        return []
    # Handle empty collection as replacement argument
    if util.is_empty(repl):
        return []
    if regex == "" and isinstance(repl, str):
        if string == "":
            return repl
        return repl + repl.join(character for character in string) + repl
    return string.replace(regex, repl)


def replace_matches(ctx, coll, regex, repl, flags=""):
    string = ensure_string_singleton(coll)
    if isinstance(regex, list) or isinstance(repl, list) or isinstance(flags, list):
        return []
    _regex_flags(flags)

    # Empty regex should return the original string unchanged
    if regex == "":
        return string

    # Translate (?<name>...) → (?P<name>...) so Python can parse the spec's
    # canonical named-group syntax (FHIRPath §5.6.10 example); see
    # _translate_named_groups.
    regex_translated = _translate_named_groups(regex)

    try:
        valid = _compile_regex(regex_translated, _regex_flags(flags))
    except (re.error, FHIRPathError):
        # Return empty collection on regex compile errors to match the
        # native C++ extension's graceful-degradation behavior.
        return []

    # Translate FHIRPath/PCRE substitution syntax to Python re.sub syntax,
    # but ONLY for group references that actually exist in the compiled
    # pattern. This matches the native C++ behavior:
    #   - ${name} for existing named group → substitution
    #   - ${name} for unknown name → literal ${name}
    #   - $N for existing numbered group → substitution
    #   - $N for nonexistent number → empty substitution (group missing)
    #   - $$ → literal $
    #   - $<other> → literal $<other>
    # See FHIRPath §5.6.10. Per spec note, PCRE is the recommended dialect.
    group_index = valid.groupindex  # mapping of name → group number
    num_groups = valid.groups  # count of numbered groups

    def translate_repl(match):
        # match.group(1) is the digits for $N, group(2) is the {name} or {N}
        # for ${...}, group(3) is the literal $$.
        if match.group(3) is not None:  # $$
            return "$"
        if match.group(2) is not None:  # ${...}
            ref = match.group(2)
            # ${N} (numeric in braces) → native treats as literal ${N}, so we
            # do NOT translate it. Only ${name} for an existing named group
            # is translated to \g<name>.
            if not ref.isdigit() and ref in group_index:
                return f"\\g<{ref}>"
            # Unknown name or numeric in braces: literal passthrough
            return match.group(0)
        if match.group(1) is not None:  # $N (no braces)
            n = int(match.group(1))
            if 0 <= n <= num_groups:
                return f"\\g<{n}>"
            # Out of range: native substitutes empty for missing group
            return ""
        return match.group(0)

    repl_translated = re.sub(
        r"\$(\d+)|\$\{(\w+)\}|(\$\$)",
        translate_repl,
        repl,
    )

    try:
        return re.sub(valid, repl_translated, string)
    except (re.error, FHIRPathError):
        # Defensive: any residual re.error (e.g. malformed escape) returns
        # empty {} to match native C++ behavior.
        return []


def length(ctx, coll):
    if not coll:
        return []
    string = ensure_string_singleton(coll)
    return len(string)


def toChars(ctx, coll):
    if not coll:
        return []
    string = ensure_string_singleton(coll)
    return list(string)


def escape(ctx, coll, format):
    """
    Escapes a string according to the specified format.
    Supported formats: 'html', 'json'
    """
    if util.is_empty(coll):
        return []

    string = ensure_string_singleton(coll)

    if format == "html":
        # HTML escape: escape &, <, >, ", '
        return html.escape(string, quote=True)
    elif format == "json":
        # JSON escape: use json.dumps and strip the surrounding quotes
        return json.dumps(string)[1:-1]
    else:
        return []


def unescape(ctx, coll, format):
    """
    Unescapes a string according to the specified format.
    Supported formats: 'html', 'json'
    """
    if util.is_empty(coll):
        return []

    string = ensure_string_singleton(coll)

    if format == "html":
        # HTML unescape
        return html.unescape(string)
    elif format == "json":
        # JSON unescape: wrap in quotes and parse
        try:
            return json.loads('"' + string + '"')
        except json.JSONDecodeError:
            return string
    else:
        return []
