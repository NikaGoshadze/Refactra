import pytest

from refactra.repository_content import contains_secret

# Assembled at runtime so the repository never holds anything that looks like a real credential.
R = "Q7xLm2Vb9TzKp4Wn8Rj3Hd6Fs1Yc5Ug0Ea"  # 34 mixed characters


def j(*parts):
    return "".join(parts)


@pytest.mark.parametrize(
    "line",
    [
        j("client = OpenAI(api_key=os.getenv('K') or '", "sk-", "proj-", R, "')"),
        j("ANTHROPIC = '", "sk-", "ant-", R, "'"),
        j("TOKEN_FOR_CI = '", "gh", "p_", R, "AB", "'"),
        j("headers = {'Authorization': '", "Bearer ", R, "'}"),
        j("aws = '", "AK", "IA", "ABCDEFGHIJKLMNOP", "'"),
        j("stripe.api = '", "sk_", "live_", R, "'"),
        j("SLACK = 'xo", "xb-", "1234567890-", R, "'"),
        j("maps = '", "AI", "za", R, "x'"),
        j("HF = '", "hf", "_", R, "'"),
        j(
            "jwt = '",
            "eyJ",
            "hbGciOiJIUzI1NiJ9",
            ".",
            "eyJ",
            "zdWIiOiIxMjM0NTY3ODkwIn0",
            ".",
            R,
            "'",
        ),
        j("config = {'webhook': '", "https://hooks.slack.com/services/", "T000/B000/", R, "'}"),
        # A random-looking string under an ordinary name.
        j("CONFIG_VALUE = '", R, "'"),
        # The existing markers still apply.
        "password = 'hunter2hunter2'",
        "-----BEGIN RSA PRIVATE KEY-----",
    ],
)
def test_credentials_are_detected_whatever_they_are_called(line):
    assert contains_secret(f"import os\n{line}\n")


@pytest.mark.parametrize(
    "line",
    [
        "COMMIT = '0123456789abcdef0123456789abcdef01234567'",  # a commit SHA
        "DIGEST = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'",  # sha256
        "RUN_ID = '367dfc44-100b-4af2-9ed7-ddf97ae24d52'",  # a UUID
        "MESSAGE = 'Refactra could not read the repository archive, please retry'",
        "PLACEHOLDER = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'",
        "PATH = 'src/refactra/candidate_validation_worker.py'",
        "CLASSES = 'flex items-center justify-between gap-2'",
        "token = request.headers.get('Authorization')",  # code that handles tokens
        "api_key = os.environ['OPENAI_API_KEY']",  # read from the environment, not hard-coded
        "SHORT = 'sk-test'",
    ],
)
def test_ordinary_source_is_not_withheld(line):
    assert not contains_secret(f"import os\n{line}\n")


@pytest.mark.parametrize(
    "token",
    [
        j("sk-", "proj-", R),
        j("sk-", "ant-", R),
        j("gh", "p_", R, "AB"),
        j("AK", "IA", "ABCDEFGHIJKLMNOP"),
        j("sk_", "live_", R),
        j("xo", "xb-", "1234567890-", R),
        j("AI", "za", R, "x"),
        j("hf", "_", R),
        j("eyJ", "hbGciOiJIUzI1NiJ9", ".", "eyJ", "zdWIiOiIxMjM0NTY3ODkwIn0", ".", R),
        j("hooks.slack.com/services/", "T000/B000/", R),
    ],
)
def test_known_formats_are_recognised_even_outside_quotes(token):
    # Unquoted, so only the known-format patterns can match, not the random-string check.
    assert contains_secret(f"# copied from the dashboard: {token}\n")
