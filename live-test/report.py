"""Small script for the live test of the failure doctor."""

from tabulate import tabulate

ROWS = [("build", "ok"), ("test", "ok")]


def main() -> None:
    print(tabulate(ROWS, headers=["step", "status"]))


if __name__ == "__main__":
    main()
