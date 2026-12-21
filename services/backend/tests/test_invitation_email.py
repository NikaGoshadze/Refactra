from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from functools import partial
from socketserver import StreamRequestHandler, TCPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from refactra import github_auth, invitation_email
from refactra.api import create_app
from refactra.auth_sessions import GitHubIdentity, issue_session
from refactra.config import Settings
from refactra.github_user_tokens import GitHubUserToken
from refactra.models import UserAccess

ORIGIN = "http://localhost:3000"
REVIEW = "/api/v1/waitlist/2/review"
ADDRESS = "guest@example.test"
MUTATION = {"Origin": ORIGIN, "X-Refactra-CSRF": "1"}


class Inbox(TCPServer):
    def __init__(self):
        self.messages = []
        self.failure = None
        super().__init__(("127.0.0.1", 0), InboxConnection)


class InboxConnection(StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 local test inbox\r\n")
        for line in self.rfile:
            if line == b"data\r\n":
                if self.server.failure == "reject":
                    self.wfile.write(b"554 relay refused message\r\n")
                    continue
                self.wfile.write(b"354 end with a dot\r\n")
                lines = []
                for data in self.rfile:
                    if data == b".\r\n":
                        break
                    lines.append(data)
                body = b"".join(lines)
                self.server.messages.append(BytesParser(policy=policy.default).parsebytes(body))
                if self.server.failure == "disconnect":
                    return
                self.wfile.write(b"250 accepted\r\n")
            else:
                self.wfile.write(b"250 OK\r\n")


@pytest.fixture
def inbox(monkeypatch):
    with Inbox() as server:
        monkeypatch.setenv(
            "REFACTRA_INVITATION_SMTP_URL", f"smtp://127.0.0.1:{server.server_address[1]}"
        )
        monkeypatch.setenv("REFACTRA_INVITATION_FROM", "invites@example.test")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(
    "failure,delivery", [(None, "sent"), ("reject", "failed"), ("disconnect", "uncertain")]
)
def test_approval_delivers_once_and_only_definite_failures_can_retry(
    failure, delivery, inbox, database, session_factory, monkeypatch
):
    monkeypatch.setenv("REFACTRA_ALLOWED_GITHUB_USER_IDS", "1")
    inbox.failure = failure
    with session_factory.begin() as session:
        owner = issue_session(session, GitHubIdentity(1, "owner"))
        guest = issue_session(session, GitHubIdentity(2, "guest"))
        session.add(
            UserAccess(
                github_user_id=2,
                github_login="guest",
                status="waitlisted",
                invitation_email=ADDRESS,
            )
        )
    with TestClient(create_app(Settings("unused"), database)) as client:
        client.cookies.set("refactra_session", owner)
        opened = client.get(REVIEW).json()
        assert ADDRESS not in str(opened)
        assert inbox.messages == []
        approve = {"decision": "approve", "requested_at": opened["requested_at"]}
        with ThreadPoolExecutor(max_workers=2) as executor:
            requests = [
                executor.submit(client.post, REVIEW, json=approve, headers=MUTATION)
                for _ in range(2)
            ]
            responses = sorted((work.result() for work in requests), key=lambda r: r.status_code)
        assert [response.status_code for response in responses] == [200, 409]
        approved = responses[0].json()
        assert approved["status"] == "invited"
        assert approved["invitation_delivery"] == delivery
        assert approved["invitation_attempt"] == 1
        assert client.post(REVIEW, json=approve, headers=MUTATION).status_code == 409
        retry = {**approve, "decision": "retry_email", "invitation_attempt": 1}
        assert client.post(REVIEW, json=retry).status_code == 403
        client.cookies.set("refactra_session", guest)
        assert client.post(REVIEW, json=retry, headers=MUTATION).status_code == 403
        client.cookies.set("refactra_session", owner)
        if failure == "reject":
            assert inbox.messages == []
            inbox.failure = None
            retried = client.post(REVIEW, json=retry, headers=MUTATION).json()
            assert retried["invitation_delivery"] == "sent"
            assert retried["invitation_attempt"] == 2
        assert client.post(REVIEW, json=retry, headers=MUTATION).status_code == 409
    assert len(inbox.messages) == 1
    message = inbox.messages[0]
    assert message["To"].addresses[0].addr_spec == ADDRESS
    assert message["From"].addresses[0].display_name == "Refactra"
    assert "Refactra" in message["Subject"]
    plain = message.get_body(preferencelist=("plain",)).get_content()
    html = message.get_body(preferencelist=("html",)).get_content()
    assert ORIGIN + "/sign-in" in plain
    assert f'href="{ORIGIN}/sign-in"' in html
    assert ">r/</span>" in html
    for body in (plain, html):
        assert "Your waitlist request has been approved." in body
        assert "Sign in with the same GitHub account" in body
        assert "choose a repository to get started." in body
    with session_factory() as session:
        assert session.get(UserAccess, 2).invitation_email is None


@pytest.mark.parametrize("permitted", [True, False])
def test_auth_captures_only_verified_primary_email_when_available(
    permitted, inbox, database, session_factory, monkeypatch
):
    monkeypatch.setenv("REFACTRA_GITHUB_CLIENT_ID", "fixture-client")
    monkeypatch.setenv("REFACTRA_OAUTH_STATE_SECRET", "a" * 32)
    monkeypatch.setattr(
        github_auth,
        "_github_identity",
        lambda *_: (GitHubIdentity(2, "guest"), GitHubUserToken("fixture-token")),
    )

    def respond(request):
        assert request.url.path == "/user/emails"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        if not permitted:
            return httpx.Response(403, json={"message": "missing permission"})
        return httpx.Response(
            200,
            json=[
                {"email": "secondary@example.test", "primary": False, "verified": True},
                {"email": "unverified@example.test", "primary": True, "verified": False},
                {"email": ADDRESS, "primary": True, "verified": True},
            ],
        )

    monkeypatch.setattr(
        invitation_email, "Client", partial(httpx.Client, transport=httpx.MockTransport(respond))
    )
    with TestClient(create_app(Settings("unused"), database), base_url=ORIGIN) as client:
        start = client.get("/api/v1/auth/github/login", follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["Location"]).query)["state"][0]
        finish = client.get(
            github_auth.CALLBACK_PATH,
            params={"code": "fixture", "state": state},
            follow_redirects=False,
        )
        assert finish.status_code == 302
        assert client.get("/api/v1/auth/session").json()["access"] == "waitlisted"
    assert inbox.messages == []
    with session_factory() as session:
        entry = session.get(UserAccess, 2)
        assert entry.invitation_email == (ADDRESS if permitted else None)


@pytest.mark.parametrize("decision,delivery", [("decline", None), ("approve", "missing_email")])
def test_decline_or_missing_address_does_not_send_email(
    decision, delivery, inbox, database, session_factory, monkeypatch
):
    monkeypatch.setenv("REFACTRA_ALLOWED_GITHUB_USER_IDS", "1")
    with session_factory.begin() as session:
        owner = issue_session(session, GitHubIdentity(1, "owner"))
        session.add(
            UserAccess(
                github_user_id=2,
                github_login="guest",
                status="waitlisted",
                invitation_email=ADDRESS if decision == "decline" else None,
            )
        )
    with TestClient(create_app(Settings("unused"), database)) as client:
        client.cookies.set("refactra_session", owner)
        requested = client.get(REVIEW).json()["requested_at"]
        decided = client.post(
            REVIEW, json={"decision": decision, "requested_at": requested}, headers=MUTATION
        )
        assert decided.status_code == 200
        assert decided.json()["invitation_delivery"] == delivery
        assert decided.json()["status"] == ("removed" if decision == "decline" else "invited")
    assert inbox.messages == []
    with session_factory() as session:
        assert session.get(UserAccess, 2).invitation_email is None
