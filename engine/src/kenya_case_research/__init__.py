"""Kenyan case-law research assistant with human-in-the-loop checkpoints."""

from .agent import run
from .sources import Case, CaseSource, LocalCorpus

__version__ = "0.1.0"
__all__ = ["run", "Case", "CaseSource", "LocalCorpus", "__version__"]
