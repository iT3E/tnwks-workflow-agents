"""The merge check: it sorts each head of an agent pull request and posts the check runs Merge check and Merge gate."""

from .agent import NAME, check_config, invoke

__all__ = ["NAME", "check_config", "invoke"]
