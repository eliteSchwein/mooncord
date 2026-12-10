import discord


def display(value: object, limit: int = 250) -> str:
    text = " ".join(str(value).split())[:limit]
    return discord.utils.escape_markdown(text, ignore_links=False)


class Answer(ValueError):
    """An error message that is already safe Markdown (a rendered locale message)."""


def error_text(error: Exception) -> str:
    return str(error)[:1900] if isinstance(error, Answer) else display(error)
