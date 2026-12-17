"""The merge check: it sorts each head of an agent pull request and posts the check runs Merge check and Merge gate."""

from .agent import BODY_KEYS, NAME, check_config, invoke

__all__ = ["BODY_KEYS", "NAME", "check_config", "invoke"]
