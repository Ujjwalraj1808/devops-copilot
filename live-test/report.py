"""Small script for the live test of the failure doctor."""

ROWS = [("build", "ok"), ("test", "ok")]


def main() -> None:
    for name, status in ROWS:
        print(f"{name}: {status}")


if __name__ == "__main__":
    main()
