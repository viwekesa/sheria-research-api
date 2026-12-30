"""Kenyan case-law research assistant with human-in-the-loop checkpoints."""

from .agent import run
from .sources import Case, CaseSource, InMemoryCorpus, LocalCorpus

__version__ = "0.1.0"
__all__ = ["run", "Case", "CaseSource", "InMemoryCorpus", "LocalCorpus", "__version__"]
