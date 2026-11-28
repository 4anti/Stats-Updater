#!/usr/bin/python3

import asyncio
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple, cast

import aiohttp

_REPO_PATH_RE = re.compile(r"(/?repos/)([^/\s]+)/([^/\s]+)")
_REPO_URL_RE = re.compile(r"(https://api\.github\.com/repos/)([^/\s]+)/([^/\s]+)")


def _redact_repo_path(path: str) -> str:
    """
    Redact owner/repo names from REST paths so private repository names
    are not exposed in public CI logs.
    """
    return _REPO_PATH_RE.sub(r"\1<redacted>", path)


def _sanitize_error(err: BaseException) -> str:
    """
    Format an exception message while redacting repository identifiers.
    """
    msg = f"{type(err).__name__}: {err}"
    msg = _REPO_URL_RE.sub(r"\1<redacted>", msg)
    return _REPO_PATH_RE.sub(r"\1<redacted>", msg)


def _parse_retry_after(headers: Any, default: float) -> float:
    """
    Parse a Retry-After header (if numeric) and clamp to a safe wait window.
    """
    if not headers:
        return default
    raw = headers.get("Retry-After")
    if raw is None:
        return default
    try:
        return max(1.0, min(float(raw), 60.0))
    except (TypeError, ValueError):
        return default


###############################################################################
# Main Classes
###############################################################################


class Queries(object):
    """
    Class with functions to query the GitHub GraphQL (v4) API and the REST (v3)
    API. Also includes functions to dynamically generate GraphQL queries.
    """

    def __init__(
        self,
        username: str,
        access_token: str,
        session: aiohttp.ClientSession,
        max_connections: int = 10,
        request_timeout: float = 30.0,
    ):
        self.username = username
        self.access_token = access_token
        self.session = session
        self.semaphore = asyncio.Semaphore(max_connections)
        self.request_timeout = aiohttp.ClientTimeout(total=request_timeout)

    def _headers(self, accept: str = "application/vnd.github+json") -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": accept,
            "User-Agent": "Stats-Updater",
        }

    async def query(self, generated_query: str) -> Dict[str, Any]:
        """
        Make a request to the GraphQL API using the authentication token from
        the environment.
        :param generated_query: string query to be sent to the API
        :return: decoded GraphQL JSON output
        """
        max_attempts = 4
        last_error: Optional[str] = None

        for attempt in range(max_attempts):
            try:
                async with self.semaphore:
                    async with self.session.post(
                        "https://api.github.com/graphql",
                        headers=self._headers(),
                        json={"query": generated_query},
                        timeout=self.request_timeout,
                    ) as resp:
                        status = resp.status
                        if status == 200:
                            result = await resp.json(content_type=None)
                            if not isinstance(result, dict):
                                raise RuntimeError(
                                    "GitHub GraphQL API returned unexpected JSON payload."
                                )
                            errors = result.get("errors")
                            if errors:
                                messages = "; ".join(
                                    str(e.get("message", "Unknown GraphQL error"))
                                    for e in errors
                                    if isinstance(e, dict)
                                )
                                if result.get("data") is None:
                                    raise RuntimeError(
                                        f"GitHub GraphQL API error: {messages or 'unknown error'}"
                                    )
                                print(
                                    f"Warning: GitHub GraphQL returned partial errors: {messages}"
                                )
                            return result

                        if status == 401:
                            raise RuntimeError(
                                "GitHub GraphQL API authentication failed (HTTP 401). Check ACCESS_TOKEN."
                            )

                        if status == 403:
                            retry_after = resp.headers.get("Retry-After")
                            rate_remaining = resp.headers.get("X-RateLimit-Remaining")
                            if retry_after is not None and attempt < max_attempts - 1:
                                delay = _parse_retry_after(resp.headers, 2.0 ** (attempt + 1))
                                await asyncio.sleep(delay)
                                continue
                            detail = (
                                "rate limit exceeded"
                                if rate_remaining == "0"
                                else "forbidden (check token scopes)"
                            )
                            raise RuntimeError(
                                f"GitHub GraphQL API returned HTTP 403 ({detail})."
                            )

                        if status in (429, 500, 502, 503, 504):
                            last_error = f"HTTP {status}"
                            if attempt < max_attempts - 1:
                                delay = _parse_retry_after(
                                    resp.headers, float(2 ** attempt)
                                )
                                await asyncio.sleep(delay)
                                continue
                            raise RuntimeError(
                                f"GitHub GraphQL API failed after retries (HTTP {status})."
                            )

                        raise RuntimeError(
                            f"GitHub GraphQL API failed with unexpected HTTP {status}."
                        )
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                last_error = _sanitize_error(exc)
                if attempt < max_attempts - 1:
                    await asyncio.sleep(float(2 ** attempt))
                    continue
                raise RuntimeError(
                    f"GitHub GraphQL request failed after {max_attempts} attempts: {last_error}"
                ) from exc

        raise RuntimeError(f"GitHub GraphQL request failed: {last_error or 'unknown error'}")

    async def query_rest(
        self,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        max_202_retries: int = 20,
    ) -> Any:
        """
        Make a request to the REST API with bounded retries for 202 Accepted
        statistics generation and transient network/5xx errors.
        :param path: API path to query
        :param params: Query parameters to be passed to the API
        :param max_202_retries: Maximum number of retries when GitHub returns 202
        :return: deserialized REST JSON output (list or dict)
        """
        clean_path = path.lstrip("/")
        redacted_path = _redact_repo_path(clean_path)
        query_params = tuple(params.items()) if params else None

        retries_202 = 0
        transient_retries = 0
        max_transient_retries = 3

        while True:
            try:
                async with self.semaphore:
                    async with self.session.get(
                        f"https://api.github.com/{clean_path}",
                        headers=self._headers(),
                        params=query_params,
                        timeout=self.request_timeout,
                    ) as resp:
                        status = resp.status

                        if status == 200:
                            try:
                                result = await resp.json(content_type=None)
                            except ValueError:
                                print(
                                    f"Warning: Invalid JSON from /{redacted_path}; skipping."
                                )
                                return dict()
                            return result if result is not None else dict()

                        if status == 202:
                            retries_202 += 1
                            if retries_202 > max_202_retries:
                                print(
                                    f"Warning: /{redacted_path} remained 202 Accepted after {max_202_retries} retries; data will be incomplete."
                                )
                                return dict()
                            delay = min(1.5 + retries_202 * 0.5, 5.0)
                            await asyncio.sleep(delay)
                            continue

                        if status == 204:
                            # Empty repository or uncomputed empty stats
                            return list() if clean_path.endswith("stats/contributors") else dict()

                        if status == 401:
                            raise RuntimeError(
                                "GitHub REST API authentication failed (HTTP 401). Check ACCESS_TOKEN."
                            )

                        if status == 403:
                            retry_after = resp.headers.get("Retry-After")
                            if retry_after is not None and transient_retries < max_transient_retries:
                                transient_retries += 1
                                await asyncio.sleep(
                                    _parse_retry_after(resp.headers, float(2 ** transient_retries))
                                )
                                continue
                            print(
                                f"Warning: /{redacted_path} returned HTTP 403; skipping."
                            )
                            return dict()

                        if status in (404, 422, 451):
                            print(
                                f"Warning: /{redacted_path} returned HTTP {status}; skipping."
                            )
                            return dict()

                        if status in (429, 500, 502, 503, 504):
                            transient_retries += 1
                            if transient_retries > max_transient_retries:
                                print(
                                    f"Warning: /{redacted_path} failed with HTTP {status} after retries; skipping."
                                )
                                return dict()
                            delay = _parse_retry_after(
                                resp.headers, float(2 ** (transient_retries - 1))
                            )
                            await asyncio.sleep(delay)
                            continue

                        print(
                            f"Warning: /{redacted_path} returned unexpected HTTP {status}; skipping."
                        )
                        return dict()

            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                transient_retries += 1
                if transient_retries > max_transient_retries:
                    print(
                        f"Warning: Request to /{redacted_path} failed ({_sanitize_error(exc)}); skipping."
                    )
                    return dict()
                await asyncio.sleep(float(2 ** (transient_retries - 1)))

    @staticmethod
    def repos_overview(
        contrib_cursor: Optional[str] = None,
        owned_cursor: Optional[str] = None,
        include_owned: bool = True,
        include_contrib: bool = True,
        owner_affiliations: Optional[List[str]] = None,
    ) -> str:
        """
        :return: GraphQL query with overview of user repositories
        """
        affiliations_arg = ""
        if owner_affiliations:
            joined = ", ".join(owner_affiliations)
            affiliations_arg = f"\n        ownerAffiliations: [{joined}],"

        owned_block = ""
        if include_owned:
            owned_after = "null" if owned_cursor is None else f'"{owned_cursor}"'
            owned_block = f"""
    repositories(
        first: 100,{affiliations_arg}
        orderBy: {{
            field: UPDATED_AT,
            direction: DESC
        }},
        isFork: false,
        after: {owned_after}
    ) {{
      pageInfo {{
        hasNextPage
        endCursor
      }}
      nodes {{
        nameWithOwner
        isEmpty
        viewerPermission
        stargazers {{
          totalCount
        }}
        forkCount
        languages(first: 10, orderBy: {{field: SIZE, direction: DESC}}) {{
          edges {{
            size
            node {{
              name
              color
            }}
          }}
        }}
      }}
    }}"""

        contrib_block = ""
        if include_contrib:
            contrib_after = "null" if contrib_cursor is None else f'"{contrib_cursor}"'
            contrib_block = f"""
    repositoriesContributedTo(
        first: 100,
        includeUserRepositories: false,
        orderBy: {{
            field: UPDATED_AT,
            direction: DESC
        }},
        contributionTypes: [
            COMMIT,
            PULL_REQUEST,
            REPOSITORY,
            PULL_REQUEST_REVIEW
        ]
        after: {contrib_after}
    ) {{
      pageInfo {{
        hasNextPage
        endCursor
      }}
      nodes {{
        nameWithOwner
        isEmpty
        viewerPermission
        stargazers {{
          totalCount
        }}
        forkCount
        languages(first: 10, orderBy: {{field: SIZE, direction: DESC}}) {{
          edges {{
            size
            node {{
              name
              color
            }}
          }}
        }}
      }}
    }}"""

        return f"""{{
  viewer {{
    login,
    name,{owned_block}{contrib_block}
  }}
}}
"""

    @staticmethod
    def contrib_years() -> str:
        """
        :return: GraphQL query to get all years the user has been a contributor
        """
        return """
query {
  viewer {
    contributionsCollection {
      contributionYears
    }
  }
}
"""

    @staticmethod
    def contribs_by_year(year: str) -> str:
        """
        :param year: year to query for
        :return: portion of a GraphQL query with desired info for a given year
        """
        year_int = int(year)
        return f"""
    year{year_int}: contributionsCollection(
        from: "{year_int}-01-01T00:00:00Z",
        to: "{year_int + 1}-01-01T00:00:00Z"
    ) {{
      contributionCalendar {{
        totalContributions
      }}
    }}
"""

    @classmethod
    def all_contribs(cls, years: List[Any]) -> str:
        """
        :param years: list of years to get contributions for
        :return: query to retrieve contribution information for all user years
        """
        if not years:
            return ""
        by_years = "\n".join(cls.contribs_by_year(str(y)) for y in years)
        return f"""
query {{
  viewer {{
    {by_years}
  }}
}}
"""


class Stats(object):
    """
    Retrieve and store statistics about GitHub usage.
    """

    def __init__(
        self,
        username: str,
        access_token: str,
        session: aiohttp.ClientSession,
        exclude_repos: Optional[Set[str]] = None,
        exclude_langs: Optional[Set[str]] = None,
        ignore_forked_repos: bool = False,
        max_connections: int = 10,
        owner_affiliations: Optional[List[str]] = None,
    ):
        self.username = username
        self._ignore_forked_repos = ignore_forked_repos
        self._exclude_repos = set() if exclude_repos is None else exclude_repos
        self._exclude_langs = set() if exclude_langs is None else exclude_langs
        self._owner_affiliations = owner_affiliations
        self.queries = Queries(
            username, access_token, session, max_connections=max_connections
        )

        self._name: Optional[str] = None
        self._viewer_login: Optional[str] = None
        self._stargazers: Optional[int] = None
        self._forks: Optional[int] = None
        self._total_contributions: Optional[int] = None
        self._languages: Optional[Dict[str, Any]] = None
        self._repos: Optional[Set[str]] = None
        self._empty_repos: Set[str] = set()
        self._no_push_repos: Set[str] = set()
        self._lines_changed: Optional[Tuple[int, int]] = None
        self._views: Optional[int] = None

        self._stats_loaded = False
        self._stats_lock = asyncio.Lock()
        self._contribs_lock = asyncio.Lock()
        self._lines_lock = asyncio.Lock()
        self._views_lock = asyncio.Lock()

    async def to_str(self) -> str:
        """
        :return: summary of all available statistics
        """
        languages = await self.languages_proportional
        formatted_languages = "\n  - ".join(
            [f"{k}: {v:0.4f}%" for k, v in languages.items()]
        )
        lines_changed = await self.lines_changed
        return f"""Name: {await self.name}
Stargazers: {await self.stargazers:,}
Forks: {await self.forks:,}
All-time contributions: {await self.total_contributions:,}
Repositories with contributions: {len(await self.repos)}
Lines of code added: {lines_changed[0]:,}
Lines of code deleted: {lines_changed[1]:,}
Lines of code changed: {lines_changed[0] + lines_changed[1]:,}
Project page views: {await self.views:,}
Languages:
  - {formatted_languages}"""

    async def get_stats(self) -> None:
        """
        Get summary statistics via paginated GraphQL queries.
        Protected by an asyncio.Lock so concurrent callers share one fetch.
        """
        async with self._stats_lock:
            if self._stats_loaded:
                return

            stargazers = 0
            forks = 0
            languages: Dict[str, Any] = dict()
            repos: Set[str] = set()
            empty_repos: Set[str] = set()
            no_push_repos: Set[str] = set()
            resolved_name: Optional[str] = None
            viewer_login: Optional[str] = None

            exclude_repos_lower = {x.lower() for x in self._exclude_repos if x}
            exclude_langs_lower = {x.lower() for x in self._exclude_langs if x}

            include_owned = True
            include_contrib = not self._ignore_forked_repos
            next_owned: Optional[str] = None
            next_contrib: Optional[str] = None

            while include_owned or include_contrib:
                raw_results = await self.queries.query(
                    Queries.repos_overview(
                        owned_cursor=next_owned,
                        contrib_cursor=next_contrib,
                        include_owned=include_owned,
                        include_contrib=include_contrib,
                        owner_affiliations=self._owner_affiliations,
                    )
                )
                data = (raw_results or {}).get("data") or {}
                viewer = data.get("viewer") or {}

                if viewer_login is None:
                    viewer_login = viewer.get("login")
                if resolved_name is None:
                    resolved_name = viewer.get("name") or viewer.get("login")

                owned_repos = (viewer.get("repositories") or {}) if include_owned else {}
                contrib_repos = (
                    (viewer.get("repositoriesContributedTo") or {})
                    if include_contrib
                    else {}
                )

                page_nodes: List[Any] = []
                if include_owned:
                    page_nodes.extend(owned_repos.get("nodes") or [])
                if include_contrib:
                    page_nodes.extend(contrib_repos.get("nodes") or [])

                for repo in page_nodes:
                    if not isinstance(repo, dict):
                        continue
                    repo_name = repo.get("nameWithOwner")
                    if not repo_name:
                        continue
                    if repo_name in repos or repo_name.lower() in exclude_repos_lower:
                        continue

                    repos.add(repo_name)
                    if repo.get("isEmpty") is True:
                        empty_repos.add(repo_name)
                    perm = repo.get("viewerPermission")
                    if perm is not None and perm not in ("ADMIN", "MAINTAIN", "WRITE"):
                        no_push_repos.add(repo_name)

                    stargazers += (repo.get("stargazers") or {}).get("totalCount", 0) or 0
                    forks += repo.get("forkCount") or 0

                    for lang_edge in (repo.get("languages") or {}).get("edges") or []:
                        if not isinstance(lang_edge, dict):
                            continue
                        lang_node = lang_edge.get("node") or {}
                        lang_name = lang_node.get("name") or "Other"
                        if lang_name.lower() in exclude_langs_lower:
                            continue
                        lang_size = lang_edge.get("size") or 0
                        if lang_name in languages:
                            languages[lang_name]["size"] += lang_size
                            languages[lang_name]["occurrences"] += 1
                        else:
                            languages[lang_name] = {
                                "size": lang_size,
                                "occurrences": 1,
                                "color": lang_node.get("color"),
                            }

                if include_owned:
                    owned_page = owned_repos.get("pageInfo") or {}
                    if owned_page.get("hasNextPage") and owned_page.get("endCursor"):
                        next_owned = owned_page["endCursor"]
                    else:
                        include_owned = False

                if include_contrib:
                    contrib_page = contrib_repos.get("pageInfo") or {}
                    if contrib_page.get("hasNextPage") and contrib_page.get("endCursor"):
                        next_contrib = contrib_page["endCursor"]
                    else:
                        include_contrib = False

            langs_total = sum(v.get("size", 0) for v in languages.values())
            for v in languages.values():
                v["prop"] = (
                    100.0 * (v.get("size", 0) / langs_total)
                    if langs_total > 0
                    else 0.0
                )

            self._viewer_login = viewer_login
            if not self.username and viewer_login:
                self.username = viewer_login
            self._name = resolved_name or self.username or "No Name"
            self._stargazers = stargazers
            self._forks = forks
            self._languages = languages
            self._repos = repos
            self._empty_repos = empty_repos
            self._no_push_repos = no_push_repos
            self._stats_loaded = True

    @property
    async def name(self) -> str:
        """
        :return: GitHub user's display name or login
        """
        if self._stats_loaded and self._name is not None:
            return self._name
        await self.get_stats()
        assert self._name is not None
        return self._name

    @property
    async def stargazers(self) -> int:
        """
        :return: total number of stargazers on user's repos
        """
        if self._stats_loaded and self._stargazers is not None:
            return self._stargazers
        await self.get_stats()
        assert self._stargazers is not None
        return self._stargazers

    @property
    async def forks(self) -> int:
        """
        :return: total number of forks on user's repos
        """
        if self._stats_loaded and self._forks is not None:
            return self._forks
        await self.get_stats()
        assert self._forks is not None
        return self._forks

    @property
    async def languages(self) -> Dict[str, Any]:
        """
        :return: summary of languages used by the user
        """
        if self._stats_loaded and self._languages is not None:
            return self._languages
        await self.get_stats()
        assert self._languages is not None
        return self._languages

    @property
    async def languages_proportional(self) -> Dict[str, float]:
        """
        :return: summary of languages used by the user, with proportional usage
        """
        langs = await self.languages
        return {k: v.get("prop", 0.0) for (k, v) in langs.items()}

    @property
    async def repos(self) -> Set[str]:
        """
        :return: set of names of user's repos
        """
        if self._stats_loaded and self._repos is not None:
            return self._repos
        await self.get_stats()
        assert self._repos is not None
        return self._repos

    @property
    async def total_contributions(self) -> int:
        """
        :return: count of user's total contributions as defined by GitHub
        """
        async with self._contribs_lock:
            if self._total_contributions is not None:
                return self._total_contributions

            years_raw = await self.queries.query(Queries.contrib_years())
            years = (
                ((years_raw or {}).get("data") or {})
                .get("viewer")
                or {}
            ).get("contributionsCollection", {}).get("contributionYears") or []

            if not years:
                self._total_contributions = 0
                return 0

            all_contribs_query = Queries.all_contribs(years)
            contribs_raw = await self.queries.query(all_contribs_query)
            by_year = (
                ((contribs_raw or {}).get("data") or {}).get("viewer") or {}
            ).values()

            total = 0
            for year_data in by_year:
                if not isinstance(year_data, dict):
                    continue
                total += (
                    (year_data.get("contributionCalendar") or {}).get(
                        "totalContributions", 0
                    )
                    or 0
                )

            self._total_contributions = total
            return cast(int, self._total_contributions)

    async def _repo_lines_changed(
        self, repo: str, target_logins: Set[str]
    ) -> Tuple[int, int]:
        if repo in self._empty_repos:
            return (0, 0)
        r = await self.queries.query_rest(f"/repos/{repo}/stats/contributors")
        if not isinstance(r, list):
            return (0, 0)

        additions = 0
        deletions = 0
        for author_obj in r:
            if not isinstance(author_obj, dict):
                continue
            author_dict = author_obj.get("author")
            if not isinstance(author_dict, dict):
                continue
            login = (author_dict.get("login") or "").lower()
            if login not in target_logins:
                continue

            for week in author_obj.get("weeks") or []:
                if isinstance(week, dict):
                    additions += week.get("a", 0) or 0
                    deletions += week.get("d", 0) or 0
        return (additions, deletions)

    @property
    async def lines_changed(self) -> Tuple[int, int]:
        """
        :return: count of total lines added and removed by the user
        """
        async with self._lines_lock:
            if self._lines_changed is not None:
                return self._lines_changed

            repos = await self.repos
            target_login = (self.username or self._viewer_login or "").lower()
            target_logins = {target_login} if target_login else set()

            results = await asyncio.gather(
                *(
                    self._repo_lines_changed(repo, target_logins)
                    for repo in sorted(repos)
                )
            )
            additions = sum(a for a, _ in results)
            deletions = sum(d for _, d in results)
            self._lines_changed = (additions, deletions)
            return self._lines_changed

    async def _repo_views(self, repo: str) -> int:
        if repo in self._no_push_repos:
            return 0
        r = await self.queries.query_rest(f"/repos/{repo}/traffic/views")
        if not isinstance(r, dict):
            return 0
        total = 0
        for view in r.get("views") or []:
            if isinstance(view, dict):
                total += view.get("count", 0) or 0
        return total

    @property
    async def views(self) -> int:
        """
        Note: only returns views for the last 14 days (as-per GitHub API)
        :return: total number of page views the user's projects have received
        """
        async with self._views_lock:
            if self._views is not None:
                return self._views

            repos = await self.repos
            results = await asyncio.gather(
                *(self._repo_views(repo) for repo in sorted(repos))
            )
            self._views = sum(results)
            return self._views


###############################################################################
# Main Function
###############################################################################


async def main() -> None:
    """
    Used mostly for testing; this module is not usually run standalone
    """
    access_token = os.getenv("ACCESS_TOKEN")
    if not access_token:
        raise RuntimeError("ACCESS_TOKEN environment variable cannot be empty!")
    user = os.getenv("GITHUB_USERNAME") or os.getenv("GITHUB_ACTOR") or ""
    async with aiohttp.ClientSession() as session:
        s = Stats(user, access_token, session)
        print(await s.to_str())


if __name__ == "__main__":
    asyncio.run(main())
