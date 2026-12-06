"""Timezones offered to people and mentors. Everything is stored in UTC and shown in the viewer's zone."""
from zoneinfo import ZoneInfo

TIMEZONE_CHOICES = [
    ("America/New_York", "Eastern Time (ET)"),
    ("America/Chicago", "Central Time (CT)"),
    ("America/Denver", "Mountain Time (MT)"),
    ("America/Phoenix", "Arizona (MST, no daylight saving)"),
    ("America/Los_Angeles", "Pacific Time (PT)"),
    ("America/Anchorage", "Alaska Time (AKT)"),
    ("Pacific/Honolulu", "Hawaii Time (HT)"),
    ("America/Puerto_Rico", "Atlantic Time (Puerto Rico)"),
    ("Europe/London", "UK (GMT/BST)"),
    ("Europe/Madrid", "Central Europe (CET)"),
]
TIMEZONE_NAMES = dict(TIMEZONE_CHOICES)
DEFAULT_TZ = "America/New_York"


def safe_zone(name):
    """A ZoneInfo for a known zone name, falling back to Eastern for anything unexpected."""
    return ZoneInfo(name if name in TIMEZONE_NAMES else DEFAULT_TZ)


def short_label(name):
    label = TIMEZONE_NAMES.get(name, TIMEZONE_NAMES[DEFAULT_TZ])
    return label[label.find("(") + 1:label.find(")")] if "(" in label else label
