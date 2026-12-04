import re
import random
import string

# Upper bound on the rendered length of any single {eng:N-M}/{num:N-M}
# placeholder. Keeps one get_proxies call from allocating a huge string.
MAX_PLACEHOLDER_LENGTH = 128

_RANGE_PLACEHOLDER = re.compile(r"\{(eng|num):(\d+)-(\d+)\}")


def validate_template(template: str) -> None:
    """Raise ValueError if any {eng:N-M}/{num:N-M} placeholder is unusable.

    Rejects N > M (which would make `random.randint` raise inside
    get_proxies) and M > MAX_PLACEHOLDER_LENGTH. Called from the admin
    API's request models so a bad template never reaches the database.
    """
    for match in _RANGE_PLACEHOLDER.finditer(template):
        kind, n, m = match.group(1), int(match.group(2)), int(match.group(3))
        if n > m:
            raise ValueError(
                f"invalid placeholder {match.group(0)!r}: minimum length {n} "
                f"is greater than maximum length {m}"
            )
        if m > MAX_PLACEHOLDER_LENGTH:
            raise ValueError(
                f"invalid placeholder {match.group(0)!r}: maximum length {m} "
                f"exceeds the limit of {MAX_PLACEHOLDER_LENGTH}"
            )


def _usable_range(n: int, m: int) -> bool:
    return n <= m <= MAX_PLACEHOLDER_LENGTH


def render_template(template: str) -> str:
    """
    Render template with placeholders:
    - {session}: random alphanumeric string of length 8-12
    - {eng:N-M}: random lowercase ASCII letters, length uniformly sampled from [N, M] inclusive
    - {num:N-M}: random ASCII digits, length uniformly sampled from [N, M] inclusive
    - Multiple placeholders in one template each render independently
    - Unrecognized {...} syntax is left untouched
    - An out-of-range {eng:N-M}/{num:N-M} (N > M, or M too large) is also
      left untouched rather than raising: new templates are rejected up
      front by `validate_template`, but this keeps any row written before
      that validation existed from 500ing get_proxies.
    """

    def replacer(match):
        full_match = match.group(0)

        # Check for {session}
        if full_match == "{session}":
            length = random.randint(8, 12)
            return "".join(random.choices(string.ascii_letters + string.digits, k=length))

        # Check for {eng:N-M}
        eng_match = re.match(r"\{eng:(\d+)-(\d+)\}", full_match)
        if eng_match:
            n, m = int(eng_match.group(1)), int(eng_match.group(2))
            if not _usable_range(n, m):
                return full_match
            length = random.randint(n, m)
            return "".join(random.choices(string.ascii_lowercase, k=length))

        # Check for {num:N-M}
        num_match = re.match(r"\{num:(\d+)-(\d+)\}", full_match)
        if num_match:
            n, m = int(num_match.group(1)), int(num_match.group(2))
            if not _usable_range(n, m):
                return full_match
            length = random.randint(n, m)
            return "".join(random.choices(string.digits, k=length))

        # Unrecognized, return untouched
        return full_match

    # Pattern to match all {...} placeholders
    pattern = r"\{[^}]*\}"
    return re.sub(pattern, replacer, template)
