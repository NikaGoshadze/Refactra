import pytest

from refactra.request_coverage import requested_paths

MAIN = "pizza_app/main.py"
TRACKED = {
    MAIN,
    "pizza_app/chat.py",
    "books_app/chat.py",
    "books_app/book_search.py",
    "books_app/templates/index.html",
    "scripts/deploy",
    "Makefile",
    "README.md",
}


@pytest.mark.parametrize(
    "task, expected",
    [
        # Names of code, in quotes or not.
        (f"Remove `unused_total` from `{MAIN}`.", {}),
        (f"Add `summary_lines` to `{MAIN}` and use it in the chat loop.", {}),
        ("Update `run_chatbot` so the summary branch uses a helper.", {}),
        ("Rename the helper. Remove `old_name` and add `new_name`.", {}),
        ("Move the limit parsing into a helper and add `parse_limit` tests.", {}),
        ("Edit `BookSearchResult` to include a price field.", {}),
        ("Remove `re.escape` and update `self.total` after each order.", {}),
        ("Remove app.run and add config.DEBUG.", {}),
        ("Update `v1.2` to `v1.3` in the README.", {}),
        ("Remove the unused `total` variable.", {}),
        # Prose and folders.
        (f"Add try/except around the file read in `{MAIN}`.", {}),
        ("Update `books_app/templates` so every page has a title.", {}),
        # Requests that do name a file.
        (
            f"Update `{MAIN}` and delete `books_app/book_search.py`.",
            {MAIN: "MODIFY"} | {"books_app/book_search.py": "DELETE"},
        ),
        (
            "Create `pizza_app/chat_summary.py` with the summary helper.",
            {"pizza_app/chat_summary.py": "CREATE"},
        ),
        ("Delete legacy.py and add config.py.", {"legacy.py": "DELETE", "config.py": "CREATE"}),
        ("Delete `.env` and add `.env.example`.", {".env": "DELETE", ".env.example": "CREATE"}),
        (
            "Update `Makefile` and edit `scripts/deploy`.",
            {"Makefile": "MODIFY", "scripts/deploy": "MODIFY"},
        ),
        (
            "Create `Dockerfile` and add `bin/start`.",
            {"Dockerfile": "CREATE", "bin/start": "CREATE"},
        ),
        (
            "Create scripts/rollback and update README.md.",
            {"scripts/rollback": "CREATE", "README.md": "MODIFY"},
        ),
        # A bare name means the one file with that name, or none when several share it.
        ("Update `main.py` so the summary uses a helper.", {MAIN: "MODIFY"}),
        ("Update `chat.py` so the summary uses a helper.", {}),
        ("Delete `main.py` and keep the tests.", {"main.py": "DELETE"}),
        # Georgian, with the English commands this check understands.
        (f"წაშალე `unused_total` ფაილიდან `{MAIN}`.", {}),
        ("გადაიტანე შეჯამების ლოგიკა ცალკე ფუნქციაში.", {}),
        (f"Remove `unused_total` ფაილიდან `{MAIN}`.", {}),
        ("Add `summary_lines` ფუნქცია და გამოიყენე ჩატის ციკლში.", {}),
        ("Update `შეჯამება` ფუნქცია, რომ ცარიელი ტექსტიც დაამუშაოს.", {}),
        (
            "Create `pizza_app/მენიუ.py` და გადაიტანე იქ მენიუს ტექსტი.",
            {"pizza_app/მენიუ.py": "CREATE"},
        ),
        (
            "Delete `books_app/book_search.py` და განაახლე ტესტები.",
            {"books_app/book_search.py": "DELETE"},
        ),
    ],
)
def test_only_named_files_become_file_requirements(task, expected):
    assert requested_paths(task, TRACKED) == expected


def test_feedback_can_withdraw_a_requirement():
    prior = {MAIN: "MODIFY", "unused_total": "DELETE"}
    notes = "Do not update `main.py`. Do not remove `unused_total`."
    assert requested_paths(notes, TRACKED, prior) == {}
