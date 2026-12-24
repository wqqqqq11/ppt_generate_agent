"""Select build-time Debian mirrors while retaining suites and signed repository settings."""

import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


def mirror_url(value):
    value = value.rstrip("/")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise ValueError("APT mirror URL is invalid") from error
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or any(character.isspace() for character in value) or port == 0:
        raise ValueError("APT mirror must be an HTTP(S) URL without credentials, query, fragment or whitespace")
    return value


def configure(debian, security):
    debian, security = mirror_url(debian), mirror_url(security)
    replacements = {
        f"{scheme}://{host}/debian-security": security
        for scheme in ("http", "https")
        for host in ("deb.debian.org", "security.debian.org")
    }
    replacements.update({f"{scheme}://deb.debian.org/debian": debian for scheme in ("http", "https")})
    pattern = re.compile("(?:" + "|".join(re.escape(origin) for origin in sorted(replacements, key=len, reverse=True)) + r")(?=[/\s]|$)")
    candidates = [Path("/etc/apt/sources.list"), *sorted(Path("/etc/apt/sources.list.d").glob("*.list")), *sorted(Path("/etc/apt/sources.list.d").glob("*.sources"))]
    updates, recognized = [], False
    for path in candidates:
        if not path.is_file():
            continue
        before = path.read_text(encoding="utf-8")
        after, count = pattern.subn(lambda match: replacements[match.group(0)], before)
        recognized = recognized or count > 0 or debian in before or security in before
        if after != before:
            updates.append((path, after))
    if not recognized:
        raise ValueError("No supported Debian APT source was found; refusing to silently ignore mirror configuration")
    for path, content in updates:
        path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: configure_apt.py DEBIAN_MIRROR DEBIAN_SECURITY_MIRROR")
    try:
        configure(sys.argv[1], sys.argv[2])
    except (OSError, ValueError) as error:
        raise SystemExit(f"Cannot configure APT download mirrors: {error}") from error
