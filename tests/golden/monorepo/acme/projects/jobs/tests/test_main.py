from jobs.main import greeting


def test_greeting() -> None:
    assert greeting() == "Hello from the jobs project."
