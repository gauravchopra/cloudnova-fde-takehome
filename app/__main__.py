"""CLI: `python -m app demo` | `python -m app build` | `python -m app ask "<q>"`."""
import argparse

# Stakeholder questions from data/BUSINESS_CONTEXT.md that the demo walks through (SPEC 04 E3, E2, E6)
DEMO_QUESTIONS = [
    "How much have we given back in refunds?",
    "Which region has the highest average MRR per account?",
    "How many invoices are stuck in pending/failed and what's the exposed $?",
]


def _build() -> None:
    from app.build import AcceptanceError, build
    try:
        print(build())
    except AcceptanceError as e:
        raise SystemExit(str(e))


def _print_answer(result) -> None:
    print(result.answer)
    print(f"\nSQL:\n{result.sql or '(none)'}")
    if result.rows:
        print(f"\nRows ({len(result.rows)}, first 10):")
        for row in result.rows[:10]:
            print(f"  {row}")
    if result.error:
        print(f"\nError: {result.error}")
    print(f"\nstatus={result.status} latency={result.latency_ms} ms")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="app")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="build, then answer a few stakeholder questions (single demo command)")
    sub.add_parser("build", help="clean raw CSV and load DuckDB")
    ask = sub.add_parser("ask", help="answer a question in plain English")
    ask.add_argument("question")
    args = parser.parse_args(argv)

    if args.cmd == "build":
        _build()
        return 0
    from app.agent import ask as ask_question
    if args.cmd == "ask":
        result = ask_question(args.question)
        _print_answer(result)
        return 1 if result.status == "error" else 0

    _build()  # demo
    statuses = []
    for question in DEMO_QUESTIONS:
        print(f"\n{'=' * 80}\nQ: {question}\n")
        result = ask_question(question)
        _print_answer(result)
        statuses.append(result.status)
    return 1 if "error" in statuses else 0


if __name__ == "__main__":
    raise SystemExit(main())
