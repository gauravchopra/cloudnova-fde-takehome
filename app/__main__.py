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
    raise NotImplementedError("ask: implemented in T5")


if __name__ == "__main__":
    main()
