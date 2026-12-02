"""
Shared utility functions for the NGO Notifier.
Importable by both app.py (Streamlit UI) and notifier.py (automated sender).
"""

import string
from typing import Any


# ---------------------------------------------------------------------------
# Safe template renderer
# ---------------------------------------------------------------------------

class _SafeFormatter(string.Formatter):
    """
    A string.Formatter subclass that leaves unknown {placeholders} untouched
    instead of raising a KeyError.

    Example
    -------
    _SafeFormatter().format("Hi {name}, see you at {event_name}!", name="Alice")
    # → "Hi Alice, see you at {event_name}!"   ← {event_name} is left as-is
    """

    def get_value(self, key: str | int, args: list, kwargs: dict) -> Any:
        try:
            return super().get_value(key, args, kwargs)
        except (KeyError, IndexError):
            # Return the placeholder text unchanged, e.g. "{unknown_key}"
            return "{" + str(key) + "}"


def render_template(text: str, **values: Any) -> str:
    """
    Fill ``{placeholder}`` tokens in *text* with the given keyword values.
    Any placeholder not present in *values* is left as-is — no KeyError.

    Parameters
    ----------
    text   : The template subject or body string.
    values : Key-value pairs to substitute (e.g. name="Raj", event_name="Gala").

    Returns
    -------
    The rendered string.

    Examples
    --------
    >>> render_template("Hi {name}, join us for {event_name}!", name="Raj")
    'Hi Raj, join us for {event_name}!'

    >>> render_template(
    ...     "Dear {name}, see you at {event_name} on {event_date}.",
    ...     name="Priya", event_name="Annual Gala", event_date="15 Jan 2027"
    ... )
    'Dear Priya, see you at Annual Gala on 15 Jan 2027.'
    """
    return _SafeFormatter().format(text, **values)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Canonical list of placeholders the system knows how to fill.
# Used for help text in the UI.
SUPPORTED_PLACEHOLDERS: list[str] = ["{name}", "{event_name}", "{event_date}"]

# Sample values used for the live preview in the Templates UI.
PREVIEW_SAMPLE: dict[str, str] = {
    "name":       "Raj Kumar",
    "event_name": "Annual Gala 2027",
    "event_date": "15 Jan 2027",
}
