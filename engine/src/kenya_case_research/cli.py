"""Command-line entry point: `kenya-research "your question"`."""

import argparse
import os
import sys
from pathlib import Path

from . import config
from .agent import run
from .logs import configure_logging
from .sources import LocalCorpus


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="kenya-research",
        description="Kenyan case-law research assistant with HITL checkpoints.",
    )
    p.add_argument("question", nargs="*", help="research question (prompted if omitted)")
    p.add_argument(
        "--corpus",
        type=Path,
        help="folder of .txt judgments (default: $CASE_CORPUS_DIR or ./corpus)",
    )
    p.add_argument("--model", help="model name (default: $KCR_MODEL)")
    p.add_argument(
        "--log-level",
        default=os.environ.get("KCR_LOG_LEVEL", "WARNING"),
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="log verbosity on stderr (default: $KCR_LOG_LEVEL or WARNING)",
    )
    p.add_argument("--json-logs", action="store_true", help="emit logs as JSON lines")
    args = p.parse_args(argv)
    configure_logging(args.log_level, json_logs=args.json_logs)

    if args.model:
        os.environ["KCR_MODEL"] = args.model
    corpus = args.corpus or config.corpus_dir()
    if not corpus.is_dir():
        print(f"Corpus folder not found: {corpus}", file=sys.stderr)
        return 2
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set.", file=sys.stderr)
        return 2

    question = " ".join(args.question) or input("Research question > ")
    print(run(question, LocalCorpus(corpus)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
