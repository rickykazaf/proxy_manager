import re
import random
import string


def render_template(template: str) -> str:
    """
    Render template with placeholders:
    - {session}: random alphanumeric string of length 8-12
    - {eng:N-M}: random lowercase ASCII letters, length uniformly sampled from [N, M] inclusive
    - {num:N-M}: random ASCII digits, length uniformly sampled from [N, M] inclusive
    - Multiple placeholders in one template each render independently
    - Unrecognized {...} syntax is left untouched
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
            length = random.randint(n, m)
            return "".join(random.choices(string.ascii_lowercase, k=length))

        # Check for {num:N-M}
        num_match = re.match(r"\{num:(\d+)-(\d+)\}", full_match)
        if num_match:
            n, m = int(num_match.group(1)), int(num_match.group(2))
            length = random.randint(n, m)
            return "".join(random.choices(string.digits, k=length))

        # Unrecognized, return untouched
        return full_match

    # Pattern to match all {...} placeholders
    pattern = r"\{[^}]*\}"
    return re.sub(pattern, replacer, template)
