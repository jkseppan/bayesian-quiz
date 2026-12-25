def main() -> None:
    """Run the development server.

    The app is imported here, not at package import, because it needs the quizmaster
    password; tools such as `bayesian-quiz-check` must work without it.
    """
    from .app import main as run

    run()


__all__ = ["main"]
