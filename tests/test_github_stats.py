import asyncio
from typing import Any, Dict, List, Optional

import aiohttp
import pytest

from github_stats import Queries, Stats, _redact_repo_path


class FakeResponse:
    def __init__(
        self,
        status: int,
        payload: Any = None,
        headers: Optional[Dict[str, str]] = None,
        json_error: Optional[Exception] = None,
    ):
        self.status = status
        self._payload = payload
        self.headers = headers or {}
        self._json_error = json_error

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def json(self, content_type: Any = None) -> Any:
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class FakeSession:
    def __init__(
        self,
        post_handler: Any = None,
        get_handler: Any = None,
    ):
        self.post_calls: List[Dict[str, Any]] = []
        self.get_calls: List[Dict[str, Any]] = []
        self._post_handler = post_handler
        self._get_handler = get_handler

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.post_calls.append({"url": url, **kwargs})
        assert self._post_handler is not None
        return self._post_handler(url, **kwargs)

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.get_calls.append({"url": url, **kwargs})
        assert self._get_handler is not None
        return self._get_handler(url, **kwargs)


@pytest.fixture
def fast_sleep(monkeypatch: pytest.MonkeyPatch) -> List[float]:
    sleeps: List[float] = []

    async def _no_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    return sleeps


def test_redact_repo_path() -> None:
    assert _redact_repo_path("repos/secret-org/private-repo/stats/contributors") == (
        "repos/<redacted>/stats/contributors"
    )
    assert _redact_repo_path("/repos/4anti/Stats-Updater/traffic/views") == (
        "/repos/<redacted>/traffic/views"
    )


def test_query_rest_204_stops_immediately(capsys: pytest.CaptureFixture[str]) -> None:
    async def run() -> None:
        session = FakeSession(
            get_handler=lambda url, **kw: FakeResponse(
                204, json_error=ValueError("empty body")
            )
        )
        q = Queries("4anti", "tok", session)  # type: ignore[arg-type]
        res = await q.query_rest("/repos/4anti/secret-empty/stats/contributors")
        assert res == []
        assert len(session.get_calls) == 1

    asyncio.run(run())
    captured = capsys.readouterr()
    assert "secret-empty" not in captured.out


def test_query_rest_403_404_422_stop_immediately_and_redact(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for status in (403, 404, 422):
        async def run(code: int = status) -> None:
            session = FakeSession(
                get_handler=lambda url, **kw: FakeResponse(
                    code, {"message": "blocked"}
                )
            )
            q = Queries("4anti", "tok", session)  # type: ignore[arg-type]
            res = await q.query_rest("/repos/4anti/top-secret-repo/traffic/views")
            assert res == {}
            assert len(session.get_calls) == 1

        asyncio.run(run())
        out = capsys.readouterr().out
        assert "top-secret-repo" not in out
        assert "<redacted>" in out


def test_query_rest_202_bounded_retries(
    fast_sleep: List[float], capsys: pytest.CaptureFixture[str]
) -> None:
    async def run() -> None:
        attempts = 0

        def handler(url: str, **kw: Any) -> FakeResponse:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                return FakeResponse(202)
            return FakeResponse(200, [{"author": {"login": "4anti"}, "weeks": []}])

        session = FakeSession(get_handler=handler)
        q = Queries("4anti", "tok", session)  # type: ignore[arg-type]
        res = await q.query_rest("/repos/4anti/repo1/stats/contributors", max_202_retries=5)
        assert isinstance(res, list)
        assert attempts == 3
        assert len(fast_sleep) == 2

    asyncio.run(run())
    assert capsys.readouterr().out == ""


def test_query_rest_202_exhausted_returns_empty_and_redacts(
    fast_sleep: List[float], capsys: pytest.CaptureFixture[str]
) -> None:
    async def run() -> None:
        session = FakeSession(get_handler=lambda url, **kw: FakeResponse(202))
        q = Queries("4anti", "tok", session)  # type: ignore[arg-type]
        res = await q.query_rest(
            "/repos/4anti/private-repo/stats/contributors", max_202_retries=3
        )
        assert res == {}
        assert len(session.get_calls) == 4

    asyncio.run(run())
    out = capsys.readouterr().out
    assert "private-repo" not in out
    assert "remained 202 Accepted" in out


def test_query_rest_401_raises() -> None:
    async def run() -> None:
        session = FakeSession(get_handler=lambda url, **kw: FakeResponse(401))
        q = Queries("4anti", "tok", session)  # type: ignore[arg-type]
        with pytest.raises(RuntimeError, match="HTTP 401"):
            await q.query_rest("/repos/4anti/repo1/traffic/views")

    asyncio.run(run())


def test_query_rest_client_error_redacts_repo_name(
    fast_sleep: List[float], capsys: pytest.CaptureFixture[str]
) -> None:
    async def run() -> None:
        def failing_get(url: str, **kw: Any) -> FakeResponse:
            raise aiohttp.ClientConnectionError(
                "Connection reset on https://api.github.com/repos/4anti/hidden-repo/traffic/views"
            )

        session = FakeSession(get_handler=failing_get)
        q = Queries("4anti", "tok", session)  # type: ignore[arg-type]
        res = await q.query_rest("/repos/4anti/hidden-repo/traffic/views")
        assert res == {}
        assert len(session.get_calls) == 4

    asyncio.run(run())
    out = capsys.readouterr().out
    assert "hidden-repo" not in out
    assert "<redacted>" in out


def test_graphql_null_data_with_errors_raises() -> None:
    async def run() -> None:
        session = FakeSession(
            post_handler=lambda url, **kw: FakeResponse(
                200, {"data": None, "errors": [{"message": "Bad credentials"}]}
            )
        )
        q = Queries("4anti", "tok", session)  # type: ignore[arg-type]
        with pytest.raises(RuntimeError, match="Bad credentials"):
            await q.query("{ viewer { login } }")

    asyncio.run(run())


def test_stats_concurrent_get_stats_runs_once_and_paginates_cleanly() -> None:
    async def run() -> None:
        post_queries: List[str] = []

        def post_handler(url: str, **kw: Any) -> FakeResponse:
            query_str = kw["json"]["query"]
            post_queries.append(query_str)
            if "contributionYears" in query_str:
                return FakeResponse(
                    200,
                    {
                        "data": {
                            "viewer": {
                                "contributionsCollection": {"contributionYears": []}
                            }
                        }
                    },
                )
            if 'after: "contrib_p1"' in query_str:
                # Page 2 should only request repositoriesContributedTo, not repositories
                assert "repositories(" not in query_str
                return FakeResponse(
                    200,
                    {
                        "data": {
                            "viewer": {
                                "login": "4anti",
                                "name": "4nti",
                                "repositoriesContributedTo": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": [
                                        {
                                            "nameWithOwner": "org/contrib-2",
                                            "isEmpty": False,
                                            "viewerPermission": "READ",
                                            "stargazers": {"totalCount": 5},
                                            "forkCount": 2,
                                            "languages": {"edges": []},
                                        }
                                    ],
                                },
                            }
                        }
                    },
                )

            return FakeResponse(
                200,
                {
                    "data": {
                        "viewer": {
                            "login": "4anti",
                            "name": "4nti",
                            "repositories": {
                                "pageInfo": {"hasNextPage": False, "endCursor": "own_p1"},
                                "nodes": [
                                    {
                                        "nameWithOwner": "4anti/app",
                                        "isEmpty": False,
                                        "viewerPermission": "ADMIN",
                                        "stargazers": {"totalCount": 10},
                                        "forkCount": 3,
                                        "languages": {
                                            "edges": [
                                                {
                                                    "size": 750,
                                                    "node": {"name": "Python", "color": "#3572A5"},
                                                },
                                                {
                                                    "size": 250,
                                                    "node": {"name": "HTML", "color": "#e34c26"},
                                                },
                                            ]
                                        },
                                    },
                                    {
                                        "nameWithOwner": "4anti/empty",
                                        "isEmpty": True,
                                        "viewerPermission": "ADMIN",
                                        "stargazers": {"totalCount": 0},
                                        "forkCount": 0,
                                        "languages": {"edges": []},
                                    },
                                    {
                                        "nameWithOwner": "4anti/ExcludedRepo",
                                        "isEmpty": False,
                                        "viewerPermission": "ADMIN",
                                        "stargazers": {"totalCount": 999},
                                        "forkCount": 999,
                                        "languages": {"edges": []},
                                    },
                                ],
                            },
                            "repositoriesContributedTo": {
                                "pageInfo": {"hasNextPage": True, "endCursor": "contrib_p1"},
                                "nodes": [
                                    {
                                        "nameWithOwner": "org/contrib-1",
                                        "isEmpty": False,
                                        "viewerPermission": "READ",
                                        "stargazers": {"totalCount": 1},
                                        "forkCount": 1,
                                        "languages": {"edges": []},
                                    }
                                ],
                            },
                        }
                    }
                },
            )

        def get_handler(url: str, **kw: Any) -> FakeResponse:
            if url.endswith("/4anti/app/stats/contributors"):
                return FakeResponse(
                    200,
                    [
                        {
                            "author": {"login": "4Anti"},  # mixed case
                            "weeks": [{"a": 100, "d": 25}],
                        }
                    ],
                )
            if url.endswith("/stats/contributors"):
                return FakeResponse(200, {"message": "unexpected dict"})
            if url.endswith("/4anti/app/traffic/views"):
                return FakeResponse(200, {"views": [{"count": 42}]})
            if url.endswith("/traffic/views"):
                return FakeResponse(200, {"views": [{"count": 8}]})
            return FakeResponse(404)

        session = FakeSession(post_handler=post_handler, get_handler=get_handler)
        s = Stats(
            "",
            "tok",
            session,  # type: ignore[arg-type]
            exclude_repos={"4anti/excludedrepo"},
            exclude_langs={"html"},
            ignore_forked_repos=False,
        )

        # Concurrent property access must only invoke the 2-page repos_overview fetch once
        name, stars, forks, langs, repos = await asyncio.gather(
            s.name, s.stargazers, s.forks, s.languages, s.repos
        )
        assert name == "4nti"
        assert s.username == "4anti"
        assert stars == 16
        assert forks == 6
        assert repos == {"4anti/app", "4anti/empty", "org/contrib-1", "org/contrib-2"}
        assert list(langs.keys()) == ["Python"]
        assert langs["Python"]["prop"] == pytest.approx(100.0)
        assert len(post_queries) == 2

        contribs, lines, views = await asyncio.gather(
            s.total_contributions, s.lines_changed, s.views
        )
        assert contribs == 0
        assert lines == (100, 25)
        assert views == 50

        # Ensure empty repo skipped contributors and READ repos skipped traffic/views
        called_urls = [c["url"] for c in session.get_calls]
        assert not any("/4anti/empty/stats/contributors" in u for u in called_urls)
        assert not any("/org/contrib-1/traffic/views" in u for u in called_urls)
        assert not any("/org/contrib-2/traffic/views" in u for u in called_urls)

    asyncio.run(run())


def test_stats_zero_languages_does_not_divide_by_zero() -> None:
    async def run() -> None:
        session = FakeSession(
            post_handler=lambda url, **kw: FakeResponse(
                200,
                {
                    "data": {
                        "viewer": {
                            "login": "4anti",
                            "name": None,
                            "repositories": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [
                                    {
                                        "nameWithOwner": "4anti/docs-only",
                                        "stargazers": {"totalCount": 0},
                                        "forkCount": 0,
                                        "languages": {"edges": []},
                                    }
                                ],
                            },
                        }
                    }
                },
            )
        )
        s = Stats("4anti", "tok", session, ignore_forked_repos=True)  # type: ignore[arg-type]
        assert await s.name == "4anti"
        assert await s.languages_proportional == {}

    asyncio.run(run())
