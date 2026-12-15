"""Public reservation URLs only. Never infer a hotel slug from a display name."""
import json
import os
from urllib.parse import urlsplit


def reservation_url(place_id, tags):
    try:
        registry = json.loads(os.getenv("YATRA_PROVIDER_LINKS", "{}"))
    except ValueError:
        registry = {}
    configured = registry.get(place_id) if isinstance(registry, dict) else None
    for candidate in (configured, tags.get("reservation:website"), tags.get("booking:website")):
        if not isinstance(candidate, str) or len(candidate) > 2000:
            continue
        try:
            u = urlsplit(candidate)
            if (u.scheme == "https" and u.hostname and u.username is None and
                    chr(92) not in candidate and not any(c.isspace() for c in candidate)):
                return candidate
        except ValueError:
            continue
    return None
