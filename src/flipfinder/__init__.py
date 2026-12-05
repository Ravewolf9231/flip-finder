"""Flip Finder: sourcing, scoring, and tracking resale flips."""

try:  # written by the release build; a source checkout reports the base version
    from ._version import VERSION as __version__
except ImportError:  # pragma: no cover
    __version__ = "0.2.0"
