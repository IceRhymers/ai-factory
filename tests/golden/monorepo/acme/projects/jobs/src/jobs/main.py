"""The `main` job's entry point."""


def greeting() -> str:
    return "Hello from the jobs project."


def main() -> None:
    print(greeting())


if __name__ == "__main__":
    main()
