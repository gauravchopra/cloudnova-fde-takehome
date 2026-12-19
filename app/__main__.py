"""CLI: `python -m app build` | `python -m app ask "<q>"`."""
import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(prog="app")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build", help="clean raw CSV and load DuckDB")
    ask = sub.add_parser("ask", help="answer a question in plain English")
    ask.add_argument("question")
    args = parser.parse_args(argv)

    if args.cmd == "build":
        from app.build import AcceptanceError, build
        try:
            print(build())
        except AcceptanceError as e:
            raise SystemExit(str(e))
        return
    from app.agent import ask as ask_question
    result = ask_question(args.question)
    print(result.answer)
    print(f"\nSQL:\n{result.sql or '(none)'}")
    if result.rows:
        print(f"\nRows ({len(result.rows)}, first 10):")
        for row in result.rows[:10]:
            print(f"  {row}")
    if result.error:
        print(f"\nError: {result.error}")
    print(f"\nstatus={result.status} latency={result.latency_ms} ms")
    return 1 if result.status == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
