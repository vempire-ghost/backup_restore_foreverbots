def tr(language: str, portuguese: str, english: str) -> str:
    return english if language == "en" else portuguese
